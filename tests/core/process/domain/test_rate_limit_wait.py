"""`RateLimitReading` (GH-1157) and the poller's wait through a GitHub rate limit (GH-988):
the pure functions at the unit seam, `now` and the environment string as arguments."""

import dataclasses
import math
from datetime import UTC, datetime

import pytest

from agentic.core.process.domain import rate_limit
from agentic.core.process.domain.rate_limit_wait import (
    POLLER_RESOURCES,
    RATE_WAIT_ENV,
    RateLimitReading,
    RateWait,
    advance,
    decode,
    encode,
    rate_limit_wait,
    waiting,
)


def test_a_reading_exposes_its_resources_and_cannot_be_changed():
    reading = RateLimitReading({"core": (0, 90.0), "graphql": (4999, 10.0)})
    assert reading.resources["core"] == (0, 90.0)
    assert dict(reading.resources) == {"core": (0, 90.0), "graphql": (4999, 10.0)}
    with pytest.raises(TypeError):
        reading.resources["core"] = (5, 1.0)  # type: ignore[index]
    with pytest.raises(dataclasses.FrozenInstanceError):
        reading.resources = {}  # type: ignore[misc]


def test_a_reading_does_not_follow_the_dict_it_was_built_from():
    source = {"core": (0, 90.0)}
    reading = RateLimitReading(source)
    source["search"] = (1, 2.0)
    assert "search" not in reading.resources


# --- the wait itself (GH-988) ------------------------------------------------------------

NOW = 1_000_000.0
KEY = "apostrophe"
OFFSET = rate_limit.reset_offset(KEY).total_seconds()


def at(epoch: float) -> datetime:
    return datetime.fromtimestamp(epoch, UTC)


def zero(reset: float, name: str = "core") -> RateLimitReading:
    return RateLimitReading({name: (0, reset), "search": (30, NOW + 5)})


def test_the_constants_name_the_poller_resources_and_the_variable():
    assert POLLER_RESOURCES == ("core", "graphql")
    assert RATE_WAIT_ENV == "AGENTIC_RATE_WAIT"


@pytest.mark.parametrize("name", ["core", "graphql"])
def test_a_poller_resource_at_zero_waits_until_its_reset_plus_the_offset(name):
    assert rate_limit_wait(zero(NOW + 120, name), NOW, KEY, 0) == 120 + OFFSET


def test_the_latest_reset_of_the_resources_at_zero_wins():
    reading = RateLimitReading({"core": (0, NOW + 100), "graphql": (0, NOW + 300)})
    assert rate_limit_wait(reading, NOW, KEY, 0) == 300 + OFFSET


def test_a_resource_with_remaining_does_not_count_and_search_at_zero_is_not_a_poller_resource():
    reading = RateLimitReading(
        {"core": (4000, NOW + 100), "graphql": (5000, NOW + 100), "search": (0, NOW + 100)}
    )
    assert rate_limit_wait(reading, NOW, KEY, 0) == 60


def test_the_reading_beats_the_stated_reset():
    assert rate_limit_wait(zero(NOW + 120), NOW, KEY, 0, at(NOW + 500)) == 120 + OFFSET


def test_without_a_zero_the_stated_reset_decides_with_the_same_offset():
    reading = RateLimitReading({"core": (4000, NOW + 10), "graphql": (5000, NOW + 10)})
    assert rate_limit_wait(reading, NOW, KEY, 3, at(NOW + 200)) == 200 + OFFSET
    assert rate_limit_wait(None, NOW, KEY, 3, at(NOW + 200)) == 200 + OFFSET


def test_a_reset_in_the_past_is_floored_at_zero_plus_the_offset():
    assert rate_limit_wait(zero(NOW - 50), NOW, KEY, 0) == OFFSET
    assert rate_limit_wait(None, NOW, KEY, 0, at(NOW - 50)) == OFFSET


def test_a_naive_stated_reset_is_no_reset():
    assert rate_limit_wait(None, NOW, KEY, 0, datetime(2026, 1, 1)) == 60


def test_the_offset_is_the_one_of_rate_limit():
    assert OFFSET == rate_limit.reset_offset(KEY).total_seconds()
    assert rate_limit_wait(zero(NOW), NOW, "other-product", 0) == (
        rate_limit.reset_offset("other-product").total_seconds()
    )


def test_every_branch_is_capped_at_3600():
    assert rate_limit_wait(zero(NOW + 10**6), NOW, KEY, 0) == 3600
    assert rate_limit_wait(None, NOW, KEY, 0, at(NOW + 10**6)) == 3600


def test_a_reset_a_little_under_the_cap_is_capped_with_its_offset_included():
    assert rate_limit_wait(zero(NOW + 3599), NOW, KEY, 0) == min(3599 + OFFSET, 3600)


@pytest.mark.parametrize(
    ("consecutive", "seconds"), [(0, 60), (1, 120), (2, 240), (3, 480), (4, 900), (20, 900)]
)
def test_the_backoff_doubles_and_is_capped_at_900(consecutive, seconds):
    assert rate_limit_wait(None, NOW, KEY, consecutive) == seconds


def test_an_enormous_count_still_gives_the_backoff_cap():
    assert rate_limit_wait(None, NOW, KEY, 10**6) == 900


def test_a_secondary_limit_gives_60_then_120():
    secondary = RateLimitReading({"core": (4000, NOW + 9), "graphql": (5000, NOW + 9)})
    first = advance(None, True, secondary, NOW, KEY)
    assert first == RateWait(until=NOW + 60, consecutive=1)
    second = advance(first, True, secondary, NOW + 60, KEY)
    assert second == RateWait(until=NOW + 60 + 120, consecutive=2)


def test_a_reading_then_two_unreadable_rounds_give_the_reset_then_60_then_120():
    first = advance(None, True, zero(NOW + 3000), NOW, KEY)
    assert first == RateWait(until=NOW + 3000 + OFFSET, consecutive=0)
    second = advance(first, True, None, NOW + 4000, KEY)
    assert second == RateWait(until=NOW + 4000 + 60, consecutive=1)
    third = advance(second, True, None, NOW + 5000, KEY)
    assert third == RateWait(until=NOW + 5000 + 120, consecutive=2)


def test_backoff_then_a_clean_round_then_backoff_gives_60_0_60():
    first = advance(None, True, None, NOW, KEY)
    assert first is not None and first.until - NOW == 60
    assert advance(first, False, None, NOW + 100, KEY) is None
    again = advance(None, True, None, NOW + 200, KEY)
    assert again is not None and again.until - (NOW + 200) == 60


def test_the_stated_reset_branch_keeps_the_count():
    state = RateWait(until=NOW - 1, consecutive=2)
    after = advance(state, True, None, NOW, KEY, at(NOW + 100))
    assert after == RateWait(until=NOW + 100 + OFFSET, consecutive=2)


def test_advance_does_not_read_a_clock_or_mutate_its_state():
    state = RateWait(until=NOW - 1, consecutive=1)
    advance(state, True, None, NOW, KEY)
    assert state == RateWait(until=NOW - 1, consecutive=1)


def test_waiting_is_true_only_before_until():
    state = RateWait(until=NOW + 10, consecutive=0)
    assert waiting(state, NOW + 9.9)
    assert not waiting(state, NOW + 10)
    assert not waiting(state, NOW + 11)
    assert not waiting(None, NOW)


def test_encode_then_decode_round_trips():
    state = RateWait(until=NOW + 123.5, consecutive=3)
    assert decode(encode(state), NOW) == state


def test_a_value_without_a_count_decodes_with_zero():
    assert decode(str(NOW + 5), NOW) == RateWait(until=NOW + 5, consecutive=0)


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "soon",
        "12:x",
        "nan",
        "inf",
        "-inf",
        "-5",
        f"{NOW + 5}:-1",
        str(NOW),
        str(NOW - 1),
        str(NOW + 3600.5),
        str(NOW + 10**9),
    ],
)
def test_decode_rejects_without_raising(raw):
    assert decode(raw, NOW) is None


def test_decode_accepts_exactly_now_plus_3600():
    assert decode(str(NOW + 3600), NOW) == RateWait(until=NOW + 3600, consecutive=0)


def test_what_advance_makes_always_decodes_at_the_same_instant():
    state = advance(None, True, zero(NOW + 10**6), NOW, KEY)
    assert state is not None
    assert math.isfinite(state.until)
    assert decode(encode(state), NOW) == state
