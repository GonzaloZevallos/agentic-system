"""The run limit is a pure function of readings, facts, state and an instant (GH-1626)."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

import pytest

from agentic.core.process.domain.run_limit import (
    AutomaticLimit,
    Decision,
    Facts,
    LimitInForce,
    LiveRun,
    ManualLimit,
    Readings,
    Reason,
    RecentStop,
    Reply,
    ReplyOutcome,
    Settings,
    State,
    StopOutcome,
    Unknown,
    decide,
    fresh_state,
    limit_in_force,
)

NOW = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
SECOND = timedelta(seconds=1)
MINUTE = timedelta(minutes=1)
GIB = 1024**3
UNKNOWN = Unknown("refused")

# The owner at the keyboard, a calm and roomy machine.
HERE = Readings(
    idle=MINUTE,
    media_or_call=False,
    microphone_in_use=False,
    owner_load=1.0,
    owner_pressure=5.0,
    runs_share=10.0,
    free_memory=8 * GIB,
    free_disk=50 * GIB,
)
GONE = replace(HERE, idle=60 * MINUTE)


def live(
    task_id: str,
    root_key: str = "root-a",
    started_at: datetime = NOW - 30 * MINUTE,
    stoppable: bool = True,
) -> LiveRun:
    return LiveRun(
        root_key=root_key,
        task_id=task_id,
        product=f"product-of-{root_key}",
        pid=100,
        boot_id="boot-1",
        started_at=started_at,
        stoppable=stoppable,
    )


def runs(count: int) -> tuple[LiveRun, ...]:
    """`count` stoppable runs, `T-<count>` the youngest."""
    return tuple(live(f"T-{n}", started_at=NOW - (60 - n) * MINUTE) for n in range(1, count + 1))


IDLE_FACTS = Facts(counted_runs=(), waiting_to_land=0)
# Calm for an hour and ticked a minute ago.
STEADY = State(
    limit=3,
    last_raise=None,
    last_cut=None,
    calm_since=NOW - 60 * MINUTE,
    last_tick=NOW - MINUTE,
)


@dataclass(frozen=True)
class Row:
    limit: int
    reason: Reason
    readings: Readings = HERE
    facts: Facts = IDLE_FACTS
    state: State = STEADY
    automatic: int | None = None  # the next state's limit, when it is not `limit`
    cuts: bool = False
    raises: bool = False


def at(limit: int) -> State:
    return replace(STEADY, limit=limit)


PRESENCE = {
    "present": Row(5, "owner_back", state=at(8)),
    "away_is_capped_at_the_present_ceiling": Row(5, "away", GONE, state=at(8)),
    "away_below_the_ceiling": Row(3, "away", GONE),
    "idle_at_the_window_is_present": Row(3, "present", replace(HERE, idle=15 * MINUTE)),
    "idle_past_the_window_is_away": Row(3, "away", replace(HERE, idle=15 * MINUTE + SECOND)),
    "media_or_call_is_present": Row(3, "present", replace(GONE, media_or_call=True)),
    "microphone_is_present": Row(3, "present", replace(GONE, microphone_in_use=True)),
    "idle_unknown_is_present": Row(3, "present", replace(GONE, idle=UNKNOWN)),
    "media_unknown_is_present": Row(3, "present", replace(GONE, media_or_call=UNKNOWN)),
    "microphone_unknown_is_present": Row(3, "present", replace(GONE, microphone_in_use=UNKNOWN)),
    "a_limit_under_the_minimum_is_bounded": Row(1, "present", state=at(0)),
}


BUSY = replace(HERE, owner_pressure=35.0)
NO_MEMORY = replace(HERE, free_memory=4 * GIB - 1)
NO_DISK = replace(HERE, free_disk=10 * GIB - 1)


def cut_ago(limit: int, ago: timedelta) -> State:
    return replace(at(limit), last_cut=NOW - ago)


CUTS = {
    "pressure_at_the_threshold_does_not_cut": Row(
        5, "present", replace(HERE, owner_pressure=20.0), state=at(5)
    ),
    "pressure_above_the_threshold_halves": Row(
        2, "owner_pressure", replace(HERE, owner_pressure=20.1), state=at(5), cuts=True
    ),
    "no_second_cut_inside_the_interval": Row(
        4, "present", BUSY, state=cut_ago(4, 5 * MINUTE - SECOND)
    ),
    "a_second_cut_at_the_interval": Row(
        2, "owner_pressure", BUSY, state=cut_ago(4, 5 * MINUTE), cuts=True
    ),
    "the_cut_takes_the_bounded_limit": Row(2, "owner_pressure", BUSY, state=at(8), cuts=True),
    "low_disk_takes_the_bounded_limit": Row(4, "low_disk", NO_DISK, state=at(8), cuts=True),
    "back_with_eight_counted_runs": Row(
        5, "owner_back", facts=Facts(counted_runs=runs(8), waiting_to_land=0), state=at(8)
    ),
    "back_right_after_a_cut": Row(5, "owner_back", BUSY, state=cut_ago(8, 2 * MINUTE)),
    "nothing_to_lower_is_not_a_cut": Row(1, "present", BUSY, state=cut_ago(1, 60 * MINUTE)),
    "low_memory_lowers_by_one": Row(2, "low_memory", NO_MEMORY, cuts=True),
    "low_disk_lowers_by_one": Row(2, "low_disk", NO_DISK, cuts=True),
    "both_low_lower_by_one": Row(2, "low_memory", replace(NO_MEMORY, free_disk=0), cuts=True),
    "halving_wins_over_low_disk": Row(
        2, "owner_pressure", replace(NO_DISK, owner_pressure=35.0), state=at(5), cuts=True
    ),
    "low_memory_stops_at_the_minimum": Row(1, "present", NO_MEMORY, state=at(1)),
    "unknown_memory_and_disk_never_cut": Row(
        3, "present", replace(HERE, free_memory=UNKNOWN, free_disk=UNKNOWN)
    ),
    "the_floors_are_not_low": Row(
        3, "present", replace(HERE, free_memory=4 * GIB, free_disk=10 * GIB)
    ),
}

FULL = Facts(counted_runs=runs(3), waiting_to_land=2)
NO_PRESSURE = replace(HERE, owner_pressure=UNKNOWN)
BLIND = Readings(
    idle=UNKNOWN,
    media_or_call=UNKNOWN,
    microphone_in_use=UNKNOWN,
    owner_load=UNKNOWN,
    owner_pressure=UNKNOWN,
    runs_share=UNKNOWN,
    free_memory=UNKNOWN,
    free_disk=UNKNOWN,
)


def blocked(readings: Readings = HERE, facts: Facts = FULL, state: State = STEADY) -> Row:
    """A tick that meets every condition of a raise but the one the arguments break."""
    return Row(
        3,
        "unmeasured" if readings.owner_pressure == UNKNOWN else "present",
        readings,
        facts,
        state,
    )


RAISES = {
    "every_condition_met": Row(4, "raised", facts=FULL, raises=True),
    "raise_and_cut_old_enough": Row(
        4,
        "raised",
        facts=FULL,
        state=replace(STEADY, last_raise=NOW - 15 * MINUTE, last_cut=NOW - 15 * MINUTE),
        raises=True,
    ),
    "raised_recently": blocked(state=replace(STEADY, last_raise=NOW - 15 * MINUTE + SECOND)),
    "cut_recently": blocked(state=replace(STEADY, last_cut=NOW - 15 * MINUTE + SECOND)),
    "calm_too_short": blocked(state=replace(STEADY, calm_since=NOW - 15 * MINUTE + SECOND)),
    "limit_not_in_use": blocked(facts=replace(FULL, counted_runs=runs(2))),
    "at_the_ceiling": Row(5, "present", facts=replace(FULL, counted_runs=runs(5)), state=at(5)),
    "memory_below_the_floor": Row(2, "low_memory", NO_MEMORY, FULL, cuts=True),
    # At the minimum nothing is cut, so the floor alone holds the raise back.
    "memory_floor_alone_blocks_the_raise": Row(
        1, "present", NO_MEMORY, Facts(counted_runs=runs(1), waiting_to_land=0), at(1)
    ),
    "disk_floor_alone_blocks_the_raise": Row(
        1, "present", NO_DISK, Facts(counted_runs=runs(1), waiting_to_land=0), at(1)
    ),
    "memory_unknown": blocked(replace(HERE, free_memory=UNKNOWN)),
    "disk_unknown": blocked(replace(HERE, free_disk=UNKNOWN)),
    "pressure_unknown": blocked(NO_PRESSURE),
    "too_many_waiting_to_land": blocked(facts=replace(FULL, waiting_to_land=3)),
    "manual_suspends_the_raise": Row(9, "manual", facts=replace(FULL, manual=9), automatic=3),
}

OTHERS = {
    "manual_zero": Row(0, "manual", facts=replace(IDLE_FACTS, manual=0), automatic=3),
    "manual_over_the_ceiling": Row(12, "manual", facts=replace(IDLE_FACTS, manual=12), automatic=3),
    "manual_keeps_the_ceiling_on_the_automatic_limit": Row(
        7, "manual", facts=replace(IDLE_FACTS, manual=7), state=at(8), automatic=5
    ),
    "manual_keeps_cutting_the_automatic_limit": Row(
        7,
        "manual",
        BUSY,
        replace(IDLE_FACTS, manual=7),
        at(4),
        automatic=2,
        cuts=True,
    ),
    "every_reading_unknown": Row(3, "unmeasured", BLIND, FULL),
    "away_with_unknown_pressure": Row(
        5, "unmeasured", replace(GONE, owner_pressure=UNKNOWN), state=at(8)
    ),
    "present_with_unknown_pressure_is_owner_back": Row(5, "owner_back", NO_PRESSURE, state=at(8)),
}

ROWS = PRESENCE | CUTS | RAISES | OTHERS


@pytest.mark.parametrize("row", [pytest.param(r, id=k) for k, r in ROWS.items()])
def test_decide(row: Row) -> None:
    decision = decide(row.readings, row.facts, row.state, Settings(), NOW)

    after = decision.next_state
    assert (decision.limit, decision.reason) == (row.limit, row.reason)
    assert after.limit == (row.limit if row.automatic is None else row.automatic)
    assert after.last_cut == (NOW if row.cuts else row.state.last_cut)
    assert after.last_raise == (NOW if row.raises else row.state.last_raise)


GAP = 5 * MINUTE
SINCE = NOW - 60 * MINUTE


def ticked(last_tick: datetime | None) -> State:
    return replace(STEADY, last_tick=last_tick)


@pytest.mark.parametrize(
    ("readings", "state", "calm_since"),
    [
        pytest.param(HERE, STEADY, SINCE, id="calm_is_kept"),
        pytest.param(replace(HERE, owner_pressure=20.0), STEADY, SINCE, id="at_20"),
        pytest.param(BUSY, STEADY, None, id="pressure_above_empties_it"),
        pytest.param(NO_PRESSURE, STEADY, None, id="unknown_pressure_empties_it"),
        pytest.param(HERE, replace(STEADY, calm_since=None), NOW, id="calm_starts"),
        pytest.param(HERE, ticked(NOW - GAP), SINCE, id="gap_at_the_maximum"),
        pytest.param(HERE, ticked(NOW - GAP - SECOND), NOW, id="gap_over_it"),
        pytest.param(HERE, ticked(NOW + SECOND), NOW, id="clock_went_back"),
        pytest.param(HERE, ticked(None), SINCE, id="no_tick_is_no_gap"),
        pytest.param(BUSY, ticked(NOW + SECOND), None, id="clock_back_and_busy"),
        pytest.param(HERE, replace(STEADY, calm_since=NOW + MINUTE), NOW, id="future_calm"),
    ],
)
def test_the_calm_period(readings: Readings, state: State, calm_since: datetime | None) -> None:
    decision = decide(readings, FULL, state, Settings(), NOW)

    assert decision.next_state.calm_since == calm_since
    assert decision.next_state.last_tick == NOW
    assert (decision.reason == "raised") == (calm_since == SINCE)


def test_no_stored_instant_stays_later_than_now() -> None:
    ahead = NOW + 60 * MINUTE
    state = State(limit=3, last_raise=ahead, last_cut=ahead, calm_since=ahead, last_tick=ahead)

    after = decide(HERE, FULL, state, Settings(), NOW).next_state

    assert after == State(limit=3, last_raise=NOW, last_cut=NOW, calm_since=NOW, last_tick=NOW)


def test_a_cut_stored_before_the_clock_went_back_still_expires() -> None:
    state = replace(at(4), last_cut=NOW + 60 * MINUTE, last_tick=NOW + 60 * MINUTE)

    first = decide(BUSY, IDLE_FACTS, state, Settings(), NOW)
    second = decide(BUSY, IDLE_FACTS, first.next_state, Settings(), NOW + 5 * MINUTE)

    assert (first.limit, second.limit, second.reason) == (4, 2, "owner_pressure")


def test_a_fresh_state_carries_only_the_callers_limit() -> None:
    state = fresh_state(12)

    decision = decide(HERE, FULL, state, Settings(), NOW)

    assert state == State(limit=12, last_raise=None, last_cut=None, calm_since=None, last_tick=None)
    assert (decision.limit, decision.next_state.calm_since) == (5, NOW)


def by_hand(until: datetime | None) -> ManualLimit:
    return ManualLimit(value=2, set_at=NOW - MINUTE, until=until)


def computed(age: timedelta) -> AutomaticLimit:
    return AutomaticLimit(limit=7, reason="away", written_at=NOW - age)


FRESH = 5 * MINUTE
MICRO = timedelta(microseconds=1)
SETTING = LimitInForce(5, "setting", None)
AUTOMATIC = LimitInForce(7, "automatic", None)


@pytest.mark.parametrize(
    ("manual", "automatic", "expected"),
    [
        pytest.param(None, None, SETTING, id="nothing_stored"),
        pytest.param(None, computed(MINUTE), AUTOMATIC, id="automatic"),
        pytest.param(by_hand(None), computed(MINUTE), LimitInForce(2, "manual", None), id="no_end"),
        pytest.param(
            by_hand(NOW + MICRO),
            computed(MINUTE),
            LimitInForce(2, "manual", NOW + MICRO),
            id="just_before_its_end",
        ),
        pytest.param(by_hand(NOW), computed(MINUTE), AUTOMATIC, id="at_its_end"),
        pytest.param(by_hand(NOW - MICRO), None, SETTING, id="past_its_end"),
        pytest.param(None, computed(FRESH - MICRO), AUTOMATIC, id="almost_stale"),
        pytest.param(None, computed(FRESH), SETTING, id="stale"),
        pytest.param(None, computed(-FRESH + MICRO), AUTOMATIC, id="written_slightly_after_now"),
        pytest.param(None, computed(-FRESH), SETTING, id="written_too_far_ahead"),
    ],
)
def test_the_limit_in_force(
    manual: ManualLimit | None, automatic: AutomaticLimit | None, expected: LimitInForce
) -> None:
    assert limit_in_force(manual, automatic, 5, NOW) == expected


NAIVE = NOW.replace(tzinfo=None)


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda: ManualLimit(0, NOW, None), id="manual_zero"),
        pytest.param(lambda: ManualLimit(True, NOW, None), id="manual_bool"),
        pytest.param(lambda: ManualLimit(3.0, NOW, None), id="manual_float"),
        pytest.param(lambda: ManualLimit("3", NOW, None), id="manual_text"),
        pytest.param(lambda: ManualLimit(10**5000, NOW, None), id="manual_unwritable"),
        pytest.param(lambda: AutomaticLimit(10**5000, "away", NOW), id="automatic_unwritable"),
        pytest.param(lambda: ManualLimit(1, NAIVE, None), id="naive_set_at"),
        pytest.param(lambda: ManualLimit(1, None, None), id="no_set_at"),
        pytest.param(lambda: ManualLimit(1, NOW, NAIVE), id="naive_until"),
        pytest.param(lambda: AutomaticLimit(0, "away", NOW), id="automatic_zero"),
        pytest.param(lambda: AutomaticLimit(False, "away", NOW), id="automatic_bool"),
        pytest.param(lambda: AutomaticLimit(1, "", NOW), id="empty_reason"),
        pytest.param(lambda: AutomaticLimit(1, 7, NOW), id="numeric_reason"),
        pytest.param(lambda: AutomaticLimit(1, "away", NAIVE), id="naive_written_at"),
        pytest.param(lambda: AutomaticLimit(1, "away", None), id="no_written_at"),
    ],
)
def test_a_stored_value_refuses_what_is_not_a_limit_or_an_aware_instant(
    build: Callable[[], object],
) -> None:
    with pytest.raises(ValueError):
        build()


# The owner squeezed, and the runs a real part of the cause.
SQUEEZED = replace(HERE, owner_pressure=35.0, runs_share=30.0)


def ticks(
    readings: list[Readings],
    facts: Facts,
    state: State,
    every: timedelta = MINUTE,
) -> list[Decision]:
    """One decision per reading, `every` apart from `NOW`, each on the last one's state."""
    decisions: list[Decision] = []
    for index, reading in enumerate(readings):
        decisions.append(decide(reading, facts, state, Settings(), NOW + index * every))
        state = decisions[-1].next_state
    return decisions


def test_five_squeezed_ticks_stop_the_youngest_run_and_cap_the_limit() -> None:
    state = replace(at(5), last_cut=NOW)

    *before, fifth = ticks([SQUEEZED] * 5, Facts(runs(5), waiting_to_land=0), state)

    end = NOW + 4 * MINUTE
    assert [decision.stop for decision in before] == [None] * 4
    stop = fifth.stop
    assert stop is not None
    assert (stop.root_key, stop.task_id, stop.product) == ("root-a", "T-5", "product-of-root-a")
    assert (stop.pid, stop.boot_id, stop.started_at) == (100, "boot-1", NOW - 55 * MINUTE)
    assert (stop.requested_at, stop.expires_at) == (end, end + 5 * MINUTE)
    assert stop == fifth.next_state.open_request
    assert (fifth.limit, fifth.reason, fifth.next_state.limit) == (4, "stop_requested", 4)
    # The cap is not a cut.
    assert fifth.next_state.last_cut == NOW


FIVE = Facts(runs(5), waiting_to_land=0)


def squeezed_but(**changed: float | Unknown) -> Readings:
    return replace(SQUEEZED, **changed)


@pytest.mark.parametrize(
    ("readings", "facts", "count"),
    [
        pytest.param([squeezed_but(runs_share=9.0)] * 5, FIVE, 0, id="owner_build"),
        pytest.param([squeezed_but(runs_share=15.0)] * 5, FIVE, 0, id="share_at_the_floor"),
        pytest.param([squeezed_but(owner_pressure=20.0)] * 5, FIVE, 0, id="pressure_at_20"),
        pytest.param([SQUEEZED] * 4, FIVE, 4, id="only_four_ticks"),
        pytest.param(
            [SQUEEZED] * 3 + [squeezed_but(owner_pressure=UNKNOWN)] + [SQUEEZED] * 4,
            FIVE,
            4,
            id="unknown_pressure_in_the_middle",
        ),
        pytest.param(
            [SQUEEZED] * 3 + [squeezed_but(runs_share=UNKNOWN)] + [SQUEEZED] * 4,
            FIVE,
            4,
            id="unknown_share_in_the_middle",
        ),
        pytest.param([SQUEEZED] * 6, Facts(runs(1), 0), 6, id="only_the_minimum_left"),
        pytest.param(
            [SQUEEZED] * 6,
            Facts(tuple(replace(run, stoppable=False) for run in runs(3)), 0),
            6,
            id="nothing_stoppable",
        ),
        pytest.param([SQUEEZED] * 6, replace(FIVE, manual=4), 0, id="manual_value"),
    ],
)
def test_no_stop_is_requested(readings: list[Readings], facts: Facts, count: int) -> None:
    decisions = ticks(readings, facts, at(5))

    assert [decision.stop for decision in decisions] == [None] * len(readings)
    assert decisions[-1].next_state.counted_ticks == count


def test_an_owner_build_lowers_the_limit_and_stops_nothing() -> None:
    decision = decide(squeezed_but(runs_share=9.0), FIVE, at(5), Settings(), NOW)

    assert (decision.limit, decision.reason, decision.stop) == (2, "owner_pressure", None)


@pytest.mark.parametrize(
    ("every", "count"),
    [
        pytest.param(SECOND, 1, id="five_calls_within_seconds"),
        pytest.param(49 * SECOND, 3, id="under_the_spacing"),
        pytest.param(50 * SECOND, 5, id="at_the_spacing"),
    ],
)
def test_ticks_count_only_when_spaced(every: timedelta, count: int) -> None:
    decisions = ticks([SQUEEZED] * 5, FIVE, at(5), every)

    assert decisions[-1].next_state.counted_ticks == count
    assert (decisions[-1].stop is not None) == (count == 5)


@pytest.mark.parametrize(
    ("last_tick", "count"),
    [
        pytest.param(NOW - 5 * MINUTE, 5, id="gap_at_the_maximum"),
        pytest.param(NOW - 5 * MINUTE - SECOND, 1, id="gap_over_it"),
        pytest.param(NOW + SECOND, 1, id="clock_went_back"),
    ],
)
def test_a_broken_tick_starts_the_count_again(last_tick: datetime, count: int) -> None:
    state = replace(at(5), counted_ticks=4, last_counted_tick=NOW - 5 * MINUTE, last_tick=last_tick)

    after = decide(SQUEEZED, FIVE, state, Settings(), NOW).next_state

    assert after.counted_ticks == count


# Four counted ticks behind, and a cut too recent for another: the next one asks.
READY = replace(
    STEADY,
    limit=5,
    last_cut=NOW - MINUTE,
    counted_ticks=4,
    last_counted_tick=NOW - MINUTE,
)
HALF = 30 * MINUTE


def opened() -> State:
    """A request for `T-5` issued at `NOW`."""
    return decide(SQUEEZED, FIVE, READY, Settings(), NOW).next_state


def request_id(state: State) -> str:
    assert state.open_request is not None
    return state.open_request.id


def entry(state: State, outcome: StopOutcome, until: datetime) -> RecentStop:
    """The recent entry that closing `state`'s open request leaves."""
    return RecentStop("root-a", "T-5", request_id(state), outcome, until)


def test_the_same_request_is_returned_while_it_is_open() -> None:
    state = opened()

    decision = decide(SQUEEZED, FIVE, state, Settings(), NOW + MINUTE)

    assert decision.stop == decision.next_state.open_request == state.open_request
    assert (decision.limit, decision.reason) == (4, "stop_requested")


@pytest.mark.parametrize(
    ("count", "limit"),
    [pytest.param(3, 2, id="three_left"), pytest.param(2, 1, id="two_left")],
)
def test_the_cap_follows_the_runs_while_open(count: int, limit: int) -> None:
    decision = decide(SQUEEZED, Facts(runs(count), 0), opened(), Settings(), NOW + MINUTE)

    assert (decision.limit, decision.next_state.limit) == (limit, limit)


def test_nothing_is_raised_while_open() -> None:
    # Room, a limit in use and an old calm instant: the squeeze empties the calm.
    state = replace(opened(), limit=3, calm_since=SINCE)

    decision = decide(SQUEEZED, FIVE, state, Settings(), NOW + MINUTE)

    assert (decision.limit, decision.next_state.last_raise) == (3, None)


@pytest.mark.parametrize(
    ("readings", "facts"),
    [
        pytest.param(squeezed_but(owner_pressure=5.0), FIVE, id="pressure_ends"),
        pytest.param(squeezed_but(runs_share=9.0), FIVE, id="share_drops"),
        pytest.param(squeezed_but(runs_share=UNKNOWN), FIVE, id="share_unknown"),
        pytest.param(SQUEEZED, Facts(runs(1), 0), id="minimum_left"),
    ],
)
def test_a_request_is_withdrawn(readings: Readings, facts: Facts) -> None:
    state = opened()

    decision = decide(readings, facts, state, Settings(), NOW + SECOND)

    assert decision.stop is None and decision.next_state.open_request is None
    assert decision.next_state.recent == (entry(state, "withdrawn", NOW + SECOND + HALF),)
    # The cap stays, and it was never a cut.
    assert (decision.limit, decision.next_state.limit) == (4, 4)
    assert decision.next_state.last_cut == state.last_cut


def test_a_withdrawn_run_can_be_named_again() -> None:
    withdrawn = decide(HERE, FIVE, opened(), Settings(), NOW + MINUTE).next_state

    decisions = ticks([SQUEEZED] * 7, FIVE, withdrawn)

    stop = decisions[-1].stop
    assert stop is not None and stop.task_id == "T-5"


def test_a_manual_value_expires_the_open_request() -> None:
    state = opened()

    decision = decide(SQUEEZED, replace(FIVE, manual=9), state, Settings(), NOW + MINUTE)

    assert (decision.limit, decision.reason, decision.stop) == (9, "manual", None)
    assert decision.next_state.limit == 4
    assert decision.next_state.counted_ticks == 0
    assert decision.next_state.recent == (entry(state, "expired", NOW + MINUTE + HALF),)


def test_an_expired_request_gives_way_to_the_next_run_on_the_same_tick() -> None:
    state = opened()
    later = NOW + 5 * MINUTE

    decision = decide(SQUEEZED, FIVE, replace(state, last_tick=later - MINUTE), Settings(), later)

    assert decision.stop is not None and decision.stop.task_id == "T-4"
    assert decision.stop.id != request_id(state)
    assert decision.next_state.recent == (entry(state, "expired", later + HALF),)


def test_every_run_stopped_recently_leaves_only_the_limit_going_down() -> None:
    recent = tuple(
        RecentStop("root-a", f"T-{n}", f"id-{n}", "done", NOW + 60 * MINUTE) for n in (1, 2)
    )
    state = replace(READY, last_cut=None, recent=recent)

    decision = decide(SQUEEZED, Facts(runs(2), 0), state, Settings(), NOW)

    assert (decision.limit, decision.reason, decision.stop) == (2, "owner_pressure", None)


def test_the_same_task_id_in_two_roots_is_two_runs() -> None:
    both = Facts(
        (live("T-1", "root-a"), live("T-1", "root-b", started_at=NOW - 10 * MINUTE)),
        waiting_to_land=0,
    )
    named = decide(SQUEEZED, both, READY, Settings(), NOW)
    excluded = replace(READY, recent=(RecentStop("root-b", "T-1", "id", "declined", NOW + HALF),))

    other = decide(SQUEEZED, both, excluded, Settings(), NOW)

    assert named.stop is not None and other.stop is not None
    assert (named.stop.root_key, other.stop.root_key) == ("root-b", "root-a")


def test_a_tie_on_the_start_is_broken_by_root_key_and_task_id() -> None:
    tied = Facts((live("T-2", "root-b"), live("T-9"), live("T-3")), waiting_to_land=0)

    stop = decide(SQUEEZED, tied, READY, Settings(), NOW).stop

    assert stop is not None and (stop.root_key, stop.task_id) == ("root-a", "T-3")


LATER = NOW + MINUTE
TWO_HOURS = 120 * MINUTE


def answering(state: State, outcome: ReplyOutcome) -> Facts:
    return replace(FIVE, reply=Reply(request_id(state), outcome))


@pytest.mark.parametrize("outcome", ["done", "ended"])
def test_a_completed_stop_resets_the_count(outcome: ReplyOutcome) -> None:
    state = opened()

    decision = decide(SQUEEZED, answering(state, outcome), state, Settings(), LATER)

    after = decision.next_state
    assert decision.stop is None
    assert after.recent == (entry(state, outcome, LATER + TWO_HOURS),)
    # This tick is squeezed, so it is the first of a new count.
    assert (after.counted_ticks, after.last_stop) == (1, LATER)


def test_a_declined_stop_asks_the_next_run_on_the_same_tick() -> None:
    state = opened()

    decision = decide(SQUEEZED, answering(state, "declined"), state, Settings(), LATER)

    assert decision.stop is not None and decision.stop.task_id == "T-4"
    assert decision.stop.id != request_id(state)
    assert decision.next_state.recent == (entry(state, "declined", LATER + HALF),)
    assert (decision.next_state.counted_ticks, decision.next_state.last_stop) == (6, None)


def closed_as(outcome: str) -> tuple[State, str]:
    """`T-5`'s request closed without a completed stop, and its id."""
    state = opened()
    if outcome == "expired":
        facts, readings = replace(FIVE, manual=4), SQUEEZED
    else:
        facts, readings = FIVE, HERE
    return decide(readings, facts, state, Settings(), LATER).next_state, request_id(state)


@pytest.mark.parametrize("closed", ["expired", "withdrawn"])
@pytest.mark.parametrize("outcome", ["done", "ended"])
def test_a_late_completion_upgrades_the_entry_once(closed: str, outcome: ReplyOutcome) -> None:
    state, asked = closed_as(closed)
    facts = replace(FIVE, reply=Reply(asked, outcome))
    late = NOW + 2 * MINUTE

    upgraded = decide(HERE, facts, state, Settings(), late).next_state
    repeated = decide(HERE, facts, upgraded, Settings(), late + MINUTE).next_state

    [kept] = upgraded.recent
    assert (kept.outcome, kept.until, upgraded.last_stop) == (outcome, late + TWO_HOURS, late)
    assert (repeated.recent, repeated.last_stop) == (upgraded.recent, late)


@pytest.mark.parametrize(
    ("closed", "reply_id", "outcome", "at_"),
    [
        pytest.param("withdrawn", None, "declined", LATER + MINUTE, id="late_declined"),
        pytest.param("withdrawn", "unknown", "done", LATER + MINUTE, id="unknown_id"),
        pytest.param("withdrawn", None, "done", LATER + HALF, id="done_at_until"),
        pytest.param("expired", None, "done", LATER + HALF + SECOND, id="done_after_until"),
    ],
)
def test_a_reply_that_matches_nothing_changes_nothing(
    closed: str, reply_id: str | None, outcome: ReplyOutcome, at_: datetime
) -> None:
    state, asked = closed_as(closed)
    facts = replace(FIVE, reply=Reply(reply_id or asked, outcome))

    assert decide(HERE, facts, state, Settings(), at_) == decide(HERE, FIVE, state, Settings(), at_)


def test_an_unknown_id_leaves_the_open_request() -> None:
    state = opened()
    facts = replace(FIVE, reply=Reply("unknown", "done"))

    assert decide(SQUEEZED, facts, state, Settings(), LATER) == decide(
        SQUEEZED, FIVE, state, Settings(), LATER
    )


def test_an_upgraded_withdrawal_excludes_its_run() -> None:
    state, asked = closed_as("withdrawn")
    facts = replace(FIVE, reply=Reply(asked, "done"))
    upgraded = decide(HERE, facts, state, Settings(), NOW + 2 * MINUTE).next_state

    stop = ticks([SQUEEZED] * 8, FIVE, upgraded)[-1].stop

    assert stop is not None and stop.task_id == "T-4"


def test_a_reply_is_applied_before_the_deadline() -> None:
    state = opened()
    deadline = NOW + 5 * MINUTE
    ticked_before = replace(state, last_tick=deadline - MINUTE)

    after = decide(HERE, answering(state, "done"), ticked_before, Settings(), deadline).next_state

    assert after.recent == (entry(state, "done", deadline + TWO_HOURS),)


def test_a_late_done_leaves_the_newer_request_alone() -> None:
    first = opened()
    # `A` expires and `B`, for `T-4`, is issued on the same tick.
    expiry = NOW + 5 * MINUTE
    state = decide(SQUEEZED, FIVE, replace(first, last_tick=expiry), Settings(), expiry).next_state
    later = expiry + MINUTE
    plain = decide(SQUEEZED, FIVE, state, Settings(), later)

    decision = decide(SQUEEZED, answering(first, "done"), state, Settings(), later)

    after = decision.next_state
    assert decision.stop == state.open_request
    assert (after.counted_ticks, after.last_counted_tick) == (
        plain.next_state.counted_ticks,
        plain.next_state.last_counted_tick,
    )
    assert after.recent == (entry(first, "done", later + TWO_HOURS),)
    assert after.last_stop == later


@pytest.mark.parametrize(
    ("ago", "limit"),
    [
        pytest.param(15 * MINUTE - SECOND, 3, id="too_soon"),
        pytest.param(15 * MINUTE, 4, id="after_15_minutes"),
    ],
)
def test_a_raise_waits_from_a_completed_stop(ago: timedelta, limit: int) -> None:
    decision = decide(HERE, FULL, replace(STEADY, last_stop=NOW - ago), Settings(), NOW)

    assert decision.limit == limit


@pytest.mark.parametrize(
    ("step", "still_open"),
    [
        pytest.param(-SECOND, False, id="before_requested_at"),
        pytest.param(timedelta(), True, id="at_requested_at"),
    ],
)
def test_a_request_across_a_backwards_step(step: timedelta, still_open: bool) -> None:
    state = replace(opened(), last_tick=NOW + MINUTE)

    after = decide(SQUEEZED, FIVE, state, Settings(), NOW + step).next_state

    assert after.counted_ticks == 1
    if still_open:
        assert after.open_request == state.open_request
    else:
        assert after.open_request is None
        assert after.recent == (entry(state, "expired", NOW + step + HALF),)


@pytest.mark.parametrize(
    ("outcome", "duration"),
    [
        pytest.param("done", TWO_HOURS, id="done"),
        pytest.param("ended", TWO_HOURS, id="ended"),
        pytest.param("declined", HALF, id="declined"),
        pytest.param("expired", HALF, id="expired"),
        pytest.param("withdrawn", HALF, id="withdrawn"),
    ],
)
def test_a_backwards_step_does_not_extend_a_recent_entry(
    outcome: StopOutcome, duration: timedelta
) -> None:
    recent = RecentStop("root-a", "T-5", "id", outcome, NOW + duration)
    state = replace(STEADY, recent=(recent,), last_stop=NOW, last_tick=NOW)
    back = NOW - 60 * MINUTE

    after = decide(HERE, FIVE, state, Settings(), back).next_state

    assert after.recent == (replace(recent, until=back + duration),)
    assert after.last_stop == back


def test_a_recent_entry_is_dropped_at_its_until() -> None:
    state = replace(STEADY, recent=(RecentStop("root-a", "T-5", "id", "done", NOW),))

    assert decide(HERE, FIVE, state, Settings(), NOW).next_state.recent == ()


def test_stop_requested_is_reported_over_a_cut_on_the_same_tick() -> None:
    decision = decide(SQUEEZED, FIVE, replace(READY, last_cut=None), Settings(), NOW)

    assert (decision.limit, decision.reason) == (2, "stop_requested")
    assert decision.next_state.last_cut == NOW


@pytest.mark.parametrize(
    ("readings", "facts"),
    [
        pytest.param(HERE, FIVE, id="not_squeezed"),
        pytest.param(SQUEEZED, replace(FIVE, manual=4), id="manual_value"),
    ],
)
def test_a_reset_count_does_not_wait_out_the_spacing(readings: Readings, facts: Facts) -> None:
    state = replace(READY, last_counted_tick=NOW - SECOND)
    reset = decide(readings, facts, state, Settings(), NOW).next_state

    after = decide(SQUEEZED, FIVE, reset, Settings(), NOW + SECOND).next_state

    assert (after.counted_ticks, after.last_counted_tick) == (1, NOW + SECOND)


@pytest.mark.parametrize("outcome", ["done", "ended"])
def test_a_completed_stop_does_not_wait_out_the_spacing(outcome: ReplyOutcome) -> None:
    state = opened()
    soon = NOW + SECOND

    after = decide(SQUEEZED, answering(state, outcome), state, Settings(), soon).next_state

    assert (after.counted_ticks, after.last_counted_tick) == (1, soon)
