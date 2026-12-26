"""How many runs the machine may hold, decided from presence, room and pressure (GH-1626).

Pure: the caller takes the readings, owns the state between calls and says what `now` is.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal

GIB = 1024**3

Reason = Literal[
    "manual",
    "stop_requested",
    "owner_pressure",
    "low_memory",
    "low_disk",
    "owner_back",
    "raised",
    "unmeasured",
    "present",
    "away",
]
Cut = Literal["owner_pressure", "low_memory", "low_disk"]


@dataclass(frozen=True)
class Unknown:
    """A reading that could not be taken. It is never `None`, zero or false."""


@dataclass(frozen=True)
class Readings:
    """What the caller read from the machine. No rule reads `owner_load`, which is there
    for the log. `runs_share` decides only whether a run is asked to stop. Pressure and
    share are percents, memory and disk are free bytes."""

    idle: timedelta | Unknown
    media_or_call: bool | Unknown
    microphone_in_use: bool | Unknown
    owner_load: float | Unknown
    owner_pressure: float | Unknown
    runs_share: float | Unknown
    free_memory: int | Unknown
    free_disk: int | Unknown


@dataclass(frozen=True)
class LiveRun:
    """A run that counts against the limit, identified by `root_key` and `task_id`
    together. `stoppable` only says whether it may be asked to stop; the caller computes it
    through `rules.interrupted_run`."""

    root_key: str
    task_id: str
    product: str
    pid: int
    boot_id: str | None
    started_at: datetime
    stoppable: bool


@dataclass(frozen=True)
class StopRequest:
    """The one run asked to stop, identified by `root_key` and `task_id` together, as the
    `LiveRun` it names."""

    id: str
    root_key: str
    task_id: str
    product: str
    pid: int
    boot_id: str | None
    started_at: datetime
    requested_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class Facts:
    """What the system knows about its own work; `manual` is the value a person forced.
    `counted_runs` holds exactly the runs that count against the limit, no other: the
    caller filters them with `rules.counts_against_cap`."""

    counted_runs: tuple[LiveRun, ...]
    waiting_to_land: int
    manual: int | None = None


@dataclass(frozen=True)
class Settings:
    present_ceiling: int = 5
    # No effect while the away ceiling is `min(away, present)`: a later part supplies the
    # landed-tasks figure that lets the limit climb to it.
    away_ceiling: int = 8
    minimum: int = 1
    presence_window: timedelta = timedelta(minutes=15)
    raise_interval: timedelta = timedelta(minutes=15)
    cut_interval: timedelta = timedelta(minutes=5)
    pressure_threshold: float = 20.0  # declared, not yet measured
    max_tick_gap: timedelta = timedelta(minutes=5)  # declared, not yet measured
    memory_floor: int = 4 * GIB  # declared, not yet measured
    disk_floor: int = 10 * GIB  # declared, not yet measured
    max_waiting_to_land: int = 2  # declared, not yet measured
    runs_share_floor: float = 15.0  # declared, not yet measured
    stop_ticks: int = 5  # declared, not yet measured
    min_tick_spacing: timedelta = timedelta(seconds=50)  # declared, not yet measured
    request_expiry: timedelta = timedelta(minutes=5)  # declared, not yet measured


@dataclass(frozen=True)
class State:
    """What one call hands to the next: the automatic limit, the instants and the stop
    request's progress."""

    limit: int
    last_raise: datetime | None
    last_cut: datetime | None
    calm_since: datetime | None
    last_tick: datetime | None
    counted_ticks: int = 0
    last_counted_tick: datetime | None = None
    open_request: StopRequest | None = None


@dataclass(frozen=True)
class Decision:
    limit: int
    reason: Reason
    next_state: State
    stop: StopRequest | None = None


def fresh_state(limit: int) -> State:
    """The first state, from the fixed setting the caller passes."""
    return State(limit=limit, last_raise=None, last_cut=None, calm_since=None, last_tick=None)


def decide(
    readings: Readings, facts: Facts, state: State, settings: Settings, now: datetime
) -> Decision:
    """The run limit at `now`, why, and the state for the next call.

    `decide` does not observe the owner's return: `owner_back` only says that the owner
    is present and the incoming limit is above the present ceiling. Runs already past the
    limit continue.
    """
    seen = _as_of(state, readings.owner_pressure, settings, now)
    present = _present(readings, settings)
    ceiling = _ceiling(present, settings)
    bounded = max(settings.minimum, min(state.limit, ceiling))
    asked = _requested(seen, readings, facts, settings, now)
    request = asked.open_request
    limit, cut = _cut(bounded, readings, seen.last_cut, settings, now)
    raised = cut is None and bounded < ceiling and request is None
    raised = raised and _may_raise(bounded, readings, facts, asked, settings, now)
    limit += raised
    if request is not None:
        limit = min(limit, max(settings.minimum, len(facts.counted_runs) - 1))
    reason = _reason(
        manual=facts.manual is not None,
        stopping=request is not None,
        cut=cut,
        owner_back=present and state.limit > settings.present_ceiling,
        raised=raised,
        unmeasured=isinstance(readings.owner_pressure, Unknown),
        present=present,
    )
    after = replace(
        asked,
        limit=limit,
        last_raise=now if raised else seen.last_raise,
        last_cut=seen.last_cut if cut is None else now,
    )
    return Decision(limit if facts.manual is None else facts.manual, reason, after, request)


def _as_of(state: State, pressure: float | Unknown, settings: Settings, now: datetime) -> State:
    """The state as of this tick, which every rule and the next state start from: no
    stored instant is later than `now`, and `calm_since` says since when the owner's
    pressure has been known and not above the threshold. A gap since the last tick, or a
    clock that went back, starts that period again. A host whose pressure cannot be read
    never climbs."""
    last = state.last_tick
    broken = last is not None and (now < last or now - last > settings.max_tick_gap)
    calm_since = None
    if not isinstance(pressure, Unknown) and pressure <= settings.pressure_threshold:
        stored = None if broken else _not_after(state.calm_since, now)
        calm_since = now if stored is None else stored
    if broken:
        state = replace(state, counted_ticks=0, last_counted_tick=None)
    return replace(
        state,
        last_raise=_not_after(state.last_raise, now),
        last_cut=_not_after(state.last_cut, now),
        calm_since=calm_since,
        last_tick=now,
    )


def _requested(
    state: State, readings: Readings, facts: Facts, settings: Settings, now: datetime
) -> State:
    """The state with this tick counted and, when the count is reached, a request. A
    manual value keeps the count at 0."""
    if facts.manual is not None:
        return replace(state, counted_ticks=0, last_counted_tick=None)
    counted = _counted(state, _squeezed(readings, settings), settings, now)
    return _issued(counted, facts, settings, now)


def _squeezed(readings: Readings, settings: Settings) -> bool:
    """The owner is squeezed and the runs are a real part of the cause."""
    pressure, share = readings.owner_pressure, readings.runs_share
    if isinstance(pressure, Unknown) or isinstance(share, Unknown):
        return False
    return pressure > settings.pressure_threshold and share > settings.runs_share_floor


def _counted(state: State, squeezed: bool, settings: Settings, now: datetime) -> State:
    if not squeezed:
        return replace(state, counted_ticks=0, last_counted_tick=None)
    last = state.last_counted_tick
    if last is not None and now - last < settings.min_tick_spacing:
        return state
    return replace(state, counted_ticks=state.counted_ticks + 1, last_counted_tick=now)


def _issued(state: State, facts: Facts, settings: Settings, now: datetime) -> State:
    """At most one request is open. It names the youngest stoppable run."""
    if state.open_request is not None or state.counted_ticks < settings.stop_ticks:
        return state
    if len(facts.counted_runs) <= settings.minimum:
        return state
    candidates = [run for run in facts.counted_runs if run.stoppable]
    if not candidates:
        return state
    run = min(candidates, key=lambda run: (now - run.started_at, run.root_key, run.task_id))
    return replace(state, open_request=_request_for(run, settings, now))


def _request_for(run: LiveRun, settings: Settings, now: datetime) -> StopRequest:
    return StopRequest(
        id=f"{now.isoformat()}/{run.root_key}/{run.task_id}",
        root_key=run.root_key,
        task_id=run.task_id,
        product=run.product,
        pid=run.pid,
        boot_id=run.boot_id,
        started_at=run.started_at,
        requested_at=now,
        expires_at=now + settings.request_expiry,
    )


def _not_after(instant: datetime | None, now: datetime) -> datetime | None:
    return None if instant is None else min(instant, now)


def _present(readings: Readings, settings: Settings) -> bool:
    idle = readings.idle
    media = readings.media_or_call
    microphone = readings.microphone_in_use
    if isinstance(idle, Unknown) or isinstance(media, Unknown) or isinstance(microphone, Unknown):
        return True
    return idle <= settings.presence_window or media or microphone


def _ceiling(present: bool, settings: Settings) -> int:
    if present:
        return settings.present_ceiling
    return min(settings.away_ceiling, settings.present_ceiling)


def _cut(
    limit: int, readings: Readings, last_cut: datetime | None, settings: Settings, now: datetime
) -> tuple[int, Cut | None]:
    """The limit after this tick's cut and what it was cut for. A tick that lowers
    nothing is not a cut."""
    if last_cut is not None and now - last_cut < settings.cut_interval:
        return limit, None
    cause = _cut_cause(readings, settings)
    if cause is None:
        return limit, None
    lower = limit // 2 if cause == "owner_pressure" else limit - 1
    lowered = max(settings.minimum, lower)
    return (lowered, cause) if lowered < limit else (limit, None)


def _cut_cause(readings: Readings, settings: Settings) -> Cut | None:
    """Halving wins over a step down, and memory and disk share one step."""
    pressure = readings.owner_pressure
    if not isinstance(pressure, Unknown) and pressure > settings.pressure_threshold:
        return "owner_pressure"
    if _below(readings.free_memory, settings.memory_floor):
        return "low_memory"
    if _below(readings.free_disk, settings.disk_floor):
        return "low_disk"
    return None


def _below(free: int | Unknown, floor: int) -> bool:
    return not isinstance(free, Unknown) and free < floor


def _may_raise(
    limit: int, readings: Readings, facts: Facts, state: State, settings: Settings, now: datetime
) -> bool:
    """Every condition of a raise but the ceiling and this tick's cut."""
    changes = [at for at in (state.last_raise, state.last_cut) if at is not None]
    return (
        facts.manual is None
        and len(facts.counted_runs) >= limit
        and facts.waiting_to_land <= settings.max_waiting_to_land
        and _has_room(readings.free_memory, settings.memory_floor)
        and _has_room(readings.free_disk, settings.disk_floor)
        and state.calm_since is not None
        and now - state.calm_since >= settings.raise_interval
        and (not changes or now - max(changes) >= settings.raise_interval)
    )


def _has_room(free: int | Unknown, floor: int) -> bool:
    return not isinstance(free, Unknown) and free >= floor


def _reason(
    *,
    manual: bool,
    stopping: bool,
    cut: Cut | None,
    owner_back: bool,
    raised: bool,
    unmeasured: bool,
    present: bool,
) -> Reason:
    """The first reason that applies, in the order of `Reason`."""
    if manual:
        return "manual"
    if stopping:
        return "stop_requested"
    if cut is not None:
        return cut
    if owner_back:
        return "owner_back"
    if raised:
        return "raised"
    if unmeasured:
        return "unmeasured"
    return "present" if present else "away"
