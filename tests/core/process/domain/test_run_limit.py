"""The run limit is a pure function of readings, facts, state and an instant (GH-1626)."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

import pytest

from agentic.core.process.domain.run_limit import (
    AutomaticLimit,
    Facts,
    LimitInForce,
    ManualLimit,
    Readings,
    Reason,
    Settings,
    State,
    Unknown,
    decide,
    fresh_state,
    limit_in_force,
)

NOW = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
SECOND = timedelta(seconds=1)
MINUTE = timedelta(minutes=1)
GIB = 1024**3
UNKNOWN = Unknown()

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
IDLE_FACTS = Facts(counted_runs=0, waiting_to_land=0)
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
        5, "owner_back", facts=Facts(counted_runs=8, waiting_to_land=0), state=at(8)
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

FULL = Facts(counted_runs=3, waiting_to_land=2)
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
    "limit_not_in_use": blocked(facts=replace(FULL, counted_runs=2)),
    "at_the_ceiling": Row(5, "present", facts=replace(FULL, counted_runs=5), state=at(5)),
    "memory_below_the_floor": Row(2, "low_memory", NO_MEMORY, FULL, cuts=True),
    # At the minimum nothing is cut, so the floor alone holds the raise back.
    "memory_floor_alone_blocks_the_raise": Row(
        1, "present", NO_MEMORY, Facts(counted_runs=1, waiting_to_land=0), at(1)
    ),
    "disk_floor_alone_blocks_the_raise": Row(
        1, "present", NO_DISK, Facts(counted_runs=1, waiting_to_land=0), at(1)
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
