"""How many runs the machine may hold: decided from presence, room and pressure (GH-1626),
and which limit is in force among the manual, the automatic and the setting.

Pure: the caller takes the readings, owns the state between calls and says what `now` is.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal

GIB = 1024**3

Reason = Literal[
    "manual",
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
LimitSource = Literal["manual", "automatic", "setting"]

AUTOMATIC_FRESH = timedelta(minutes=5)


@dataclass(frozen=True)
class Unknown:
    """A reading that could not be taken. It is never `None`, zero or false."""


@dataclass(frozen=True)
class Readings:
    """What the caller read from the machine. No rule reads `owner_load`, which is there
    for the log, and no rule reads `runs_share` yet. Pressure and share are percents,
    memory and disk are free bytes."""

    idle: timedelta | Unknown
    media_or_call: bool | Unknown
    microphone_in_use: bool | Unknown
    owner_load: float | Unknown
    owner_pressure: float | Unknown
    runs_share: float | Unknown
    free_memory: int | Unknown
    free_disk: int | Unknown


@dataclass(frozen=True)
class Facts:
    """What the system knows about its own work; `manual` is the value a person forced."""

    counted_runs: int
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


@dataclass(frozen=True)
class State:
    """What one call hands to the next: the automatic limit and the instants."""

    limit: int
    last_raise: datetime | None
    last_cut: datetime | None
    calm_since: datetime | None
    last_tick: datetime | None


@dataclass(frozen=True)
class Decision:
    limit: int
    reason: Reason
    next_state: State


@dataclass(frozen=True)
class ManualLimit:
    """The limit a person set. `until=None` means it has no end."""

    value: int
    set_at: datetime
    until: datetime | None

    def __post_init__(self) -> None:
        _check_limit(self.value)
        _check_instant("set_at", self.set_at)
        if self.until is not None:
            _check_instant("until", self.until)


@dataclass(frozen=True)
class AutomaticLimit:
    """The limit the system computed."""

    limit: int
    reason: str
    written_at: datetime

    def __post_init__(self) -> None:
        _check_limit(self.limit)
        if not isinstance(self.reason, str) or not self.reason:
            raise ValueError("reason is not a non-empty string")
        _check_instant("written_at", self.written_at)


def _check_limit(limit: object) -> None:
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise ValueError("the limit is not an integer of 1 or more")
    str(limit)  # `ValueError` past Python's digit cap: such a limit cannot be stored as text


def _check_instant(name: str, instant: object) -> None:
    if not isinstance(instant, datetime) or instant.utcoffset() is None:
        raise ValueError(f"{name} is not an instant with a timezone")


@dataclass(frozen=True)
class LimitInForce:
    """`until` is the manual value's end, and `None` for the other sources."""

    limit: int
    source: LimitSource
    until: datetime | None


def limit_in_force(
    manual: ManualLimit | None, automatic: AutomaticLimit | None, setting: int, now: datetime
) -> LimitInForce:
    """The manual value until its end, else the automatic one while fresh, else `setting`.
    The freshness window is symmetric: a value may be written slightly after `now` was taken."""
    if manual is not None and (manual.until is None or now < manual.until):
        return LimitInForce(manual.value, "manual", manual.until)
    if automatic is not None and abs(now - automatic.written_at) < AUTOMATIC_FRESH:
        return LimitInForce(automatic.limit, "automatic", None)
    return LimitInForce(setting, "setting", None)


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
    limit, cut = _cut(bounded, readings, seen.last_cut, settings, now)
    raised = cut is None and bounded < ceiling
    raised = raised and _may_raise(bounded, readings, facts, seen, settings, now)
    limit += raised
    reason = _reason(
        manual=facts.manual is not None,
        cut=cut,
        owner_back=present and state.limit > settings.present_ceiling,
        raised=raised,
        unmeasured=isinstance(readings.owner_pressure, Unknown),
        present=present,
    )
    after = replace(
        seen,
        limit=limit,
        last_raise=now if raised else seen.last_raise,
        last_cut=seen.last_cut if cut is None else now,
    )
    return Decision(limit if facts.manual is None else facts.manual, reason, after)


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
    return replace(
        state,
        last_raise=_not_after(state.last_raise, now),
        last_cut=_not_after(state.last_cut, now),
        calm_since=calm_since,
        last_tick=now,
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
        and facts.counted_runs >= limit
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
    cut: Cut | None,
    owner_back: bool,
    raised: bool,
    unmeasured: bool,
    present: bool,
) -> Reason:
    """The first reason that applies, in the order of `Reason`."""
    if manual:
        return "manual"
    if cut is not None:
        return cut
    if owner_back:
        return "owner_back"
    if raised:
        return "raised"
    if unmeasured:
        return "unmeasured"
    return "present" if present else "away"
