"""How many runs the machine may hold: decided from presence, room and pressure (GH-1626),
with which one of them to ask to stop when the owner is squeezed (GH-1627). Also which
limit is in force among the manual, the automatic and the setting.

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
LimitSource = Literal["manual", "automatic", "setting"]
ReplyOutcome = Literal["done", "declined", "ended"]
StopOutcome = Literal["done", "declined", "ended", "expired", "withdrawn"]
# Why a reading was not taken. A closed set: no text from the host ever becomes a reason.
UnreadCause = Literal["missing_tool", "not_runnable", "timed_out", "refused", "unparseable"]

AUTOMATIC_FRESH = timedelta(minutes=5)


@dataclass(frozen=True)
class Unknown:
    """A reading that could not be taken. It is never `None`, zero or false."""

    reason: UnreadCause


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
class RecentStop:
    """A closed request, kept until `until`, of the run `root_key` and `task_id` name
    together. A `withdrawn` one only serves to recognise a late reply: its run can be
    asked again."""

    root_key: str
    task_id: str
    request_id: str
    outcome: StopOutcome
    until: datetime


@dataclass(frozen=True)
class Reply:
    """What became of a request, worked out by the caller. `ended` means the run finished
    on its own and counts as `done`."""

    request_id: str
    outcome: ReplyOutcome


@dataclass(frozen=True)
class Facts:
    """What the system knows about its own work; `manual` is the value a person forced.
    `counted_runs` holds exactly the runs that count against the limit, no other: the
    caller filters them with `rules.counts_against_cap`."""

    counted_runs: tuple[LiveRun, ...]
    waiting_to_land: int
    manual: int | None = None
    reply: Reply | None = None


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
    completed_stop_recent: timedelta = timedelta(hours=2)  # declared, not yet measured
    # A declined, expired or withdrawn request.
    unstopped_recent: timedelta = timedelta(minutes=30)  # declared, not yet measured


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
    recent: tuple[RecentStop, ...] = ()
    last_stop: datetime | None = None  # the last completed one


@dataclass(frozen=True)
class Decision:
    limit: int
    reason: Reason
    next_state: State
    stop: StopRequest | None = None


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

    `stop` names one run when the owner was squeezed and the runs were part of the cause
    for `stop_ticks` counted ticks. Five of them, `min_tick_spacing` apart, span at least
    200 s, about 4 min at the normal pace, plus the averaging window of `avg60`. A stop
    already past the poller's identity check goes ahead: a withdrawal cannot call it back.
    """
    seen = _as_of(state, readings.owner_pressure, settings, now)
    replied = _replied(seen, facts.reply, settings, now)
    current = _expired(replied, settings, now)
    present = _present(readings, settings)
    ceiling = _ceiling(present, settings)
    bounded = max(settings.minimum, min(state.limit, ceiling))
    asked = _requested(current, readings, facts, settings, now)
    request = asked.open_request
    limit, cut = _cut(bounded, readings, seen.last_cut, settings, now)
    raised = cut is None and bounded < ceiling
    raised = raised and _may_raise(bounded, readings, facts, asked, settings, now)
    limit += raised
    # An open request means squeezed, which empties `calm_since`: nothing was raised.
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
    stored instant of the past is later than `now`, and `calm_since` says since when the
    owner's pressure has been known and not above the threshold. A gap since the last
    tick, or a clock that went back, starts that period and the count again. A host whose
    pressure cannot be read never climbs. The open request's own instants are never
    rewritten."""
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
        last_stop=_not_after(state.last_stop, now),
        recent=_still_recent(state.recent, settings, now),
    )


def _still_recent(
    recent: tuple[RecentStop, ...], settings: Settings, now: datetime
) -> tuple[RecentStop, ...]:
    """The entries not over at `now`, none lasting longer from `now` than its outcome
    does: a clock step cannot extend one."""
    clamped = (
        replace(entry, until=min(entry.until, now + _recency(entry.outcome, settings)))
        for entry in recent
    )
    return tuple(entry for entry in clamped if now < entry.until)


def _replied(state: State, reply: Reply | None, settings: Settings, now: datetime) -> State:
    """A reply acts on the open request with its id or, when it says the run is over, on
    the expired or withdrawn entry with its id. Any other reply changes nothing."""
    if reply is None:
        return state
    if state.open_request is not None and reply.request_id == state.open_request.id:
        return _answered(state, reply.outcome, settings, now)
    if reply.outcome == "declined":
        return state
    return _upgraded(state, reply.request_id, reply.outcome, settings, now)


def _answered(state: State, outcome: ReplyOutcome, settings: Settings, now: datetime) -> State:
    """The open request closed by its reply. A completed stop starts the count and the
    raise clock again."""
    closed = _closed(state, outcome, settings, now)
    if outcome == "declined":
        return closed
    return replace(closed, counted_ticks=0, last_counted_tick=None, last_stop=now)


def _upgraded(
    state: State, request_id: str, outcome: ReplyOutcome, settings: Settings, now: datetime
) -> State:
    """A late completion: the entry takes its outcome, so a repeat finds nothing to
    upgrade, and the raise clock starts again. It does not call back a newer request, so
    a second stop can go ahead."""
    late = tuple(
        entry
        for entry in state.recent
        if entry.request_id == request_id and entry.outcome in ("expired", "withdrawn")
    )
    if not late:
        return state
    until = now + _recency(outcome, settings)
    recent = tuple(
        replace(entry, outcome=outcome, until=until) if entry in late else entry
        for entry in state.recent
    )
    return replace(state, recent=recent, last_stop=now)


def _expired(state: State, settings: Settings, now: datetime) -> State:
    """A request is over at its deadline, and also before it was made."""
    request = state.open_request
    if request is None or request.requested_at <= now < request.expires_at:
        return state
    return _closed(state, "expired", settings, now)


def _closed(state: State, outcome: StopOutcome, settings: Settings, now: datetime) -> State:
    """The open request, if any, moved to the recent entries."""
    request = state.open_request
    if request is None:
        return state
    closed = RecentStop(
        root_key=request.root_key,
        task_id=request.task_id,
        request_id=request.id,
        outcome=outcome,
        until=now + _recency(outcome, settings),
    )
    return replace(state, open_request=None, recent=(*state.recent, closed))


def _recency(outcome: StopOutcome, settings: Settings) -> timedelta:
    if outcome in ("done", "ended"):
        return settings.completed_stop_recent
    return settings.unstopped_recent


def _requested(
    state: State, readings: Readings, facts: Facts, settings: Settings, now: datetime
) -> State:
    """The state with this tick counted and the request withdrawn or issued. A manual
    value expires the request and keeps the count at 0."""
    if facts.manual is not None:
        expired = _closed(state, "expired", settings, now)
        return replace(expired, counted_ticks=0, last_counted_tick=None)
    squeezed = _squeezed(readings, settings)
    counted = _counted(state, squeezed, settings, now)
    kept = _withdrawn(counted, squeezed, facts, settings, now)
    return _issued(kept, facts, settings, now)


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


def _withdrawn(
    state: State, squeezed: bool, facts: Facts, settings: Settings, now: datetime
) -> State:
    """A request lasts while the squeeze does and there is a run over the minimum."""
    if squeezed and len(facts.counted_runs) > settings.minimum:
        return state
    return _closed(state, "withdrawn", settings, now)


def _issued(state: State, facts: Facts, settings: Settings, now: datetime) -> State:
    """At most one request is open. It names the youngest stoppable run that has no recent
    entry, a withdrawn one aside."""
    if state.open_request is not None or state.counted_ticks < settings.stop_ticks:
        return state
    if len(facts.counted_runs) <= settings.minimum:
        return state
    excluded = {
        (entry.root_key, entry.task_id) for entry in state.recent if entry.outcome != "withdrawn"
    }
    candidates = [
        run
        for run in facts.counted_runs
        if run.stoppable and (run.root_key, run.task_id) not in excluded
    ]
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
    instants = (state.last_raise, state.last_cut, state.last_stop)
    changes = [at for at in instants if at is not None]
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
