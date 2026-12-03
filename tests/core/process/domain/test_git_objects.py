"""The pure decisions for healing empty git loose objects (GH-1295): which names are loose
objects, the heal marker and its two-way text form, when a heal is due, and whether a
refetch fits the disk. A fixed aware-UTC clock throughout."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from agentic.core.process.domain.git_objects import (
    HEAL_CORRUPT_RETRY_S,
    HEAL_RETRY_S,
    HealMarker,
    HealReport,
    HealState,
    heal_due,
    loose_object,
    parse_marker,
    refetch_due,
    refetch_fits,
    refetch_supported,
    render_marker,
)
from agentic.core.process.domain.scratch import INODE_FLOOR, SpaceReading

NOW = datetime(2026, 11, 30, 12, 0, 0, tzinfo=UTC)
STALE = HealMarker("moving", datetime.min.replace(tzinfo=UTC))
WINDOW_S = 60.0
FAILURES: list[HealState] = ["unreachable", "no_space"]


def _marker(state: HealState, age_s: float) -> HealMarker:
    return HealMarker(state, NOW - timedelta(seconds=age_s))


# --- loose_object ---


@pytest.mark.parametrize(
    ("dir_name", "file_name"),
    [
        ("ab", "c" * 38),
        ("00", "0123456789abcdef" * 2 + "012345"),
        ("ff", "f" * 38),
    ],
)
def test_loose_object_accepts_two_and_thirty_eight_lowercase_hex(
    dir_name: str, file_name: str
) -> None:
    assert loose_object(dir_name, file_name) is True


@pytest.mark.parametrize(
    ("dir_name", "file_name"),
    [
        ("a", "c" * 38),
        ("abc", "c" * 38),
        ("ab", "c" * 37),
        ("ab", "c" * 39),
        ("AB", "c" * 38),
        ("ab", "C" * 38),
        ("zz", "c" * 38),
        ("ab", "g" * 38),
        ("ab", "tmp_obj_abc"),
        ("pack", "pack-" + "a" * 40 + ".pack"),
        ("info", "packs"),
        ("ab", "c" * 38 + "\n"),
        ("ab\n", "c" * 38),
        ("", ""),
    ],
)
def test_loose_object_refuses_anything_else(dir_name: str, file_name: str) -> None:
    assert loose_object(dir_name, file_name) is False


# --- HealMarker and HealReport validate themselves ---


def test_marker_refuses_a_naive_at() -> None:
    with pytest.raises(ValueError, match="UTC"):
        HealMarker("moving", datetime(2026, 11, 30, 12, 0, 0))


def test_marker_refuses_a_non_utc_at() -> None:
    with pytest.raises(ValueError, match="UTC"):
        HealMarker("moving", datetime(2026, 11, 30, 12, 0, 0, tzinfo=timezone(timedelta(hours=3))))


def test_marker_refuses_an_unknown_state() -> None:
    state: Any = "healed"
    with pytest.raises(ValueError, match="state"):
        HealMarker(state, NOW)


def test_report_accepts_every_outcome_and_note() -> None:
    report = HealReport("healed", 3, "")
    assert (report.outcome, report.moved, report.note) == ("healed", 3, "")
    assert HealReport("unhealable", 0, "move_failed").note == "move_failed"


def test_report_refuses_an_unknown_outcome() -> None:
    outcome: Any = "fixed"
    with pytest.raises(ValueError, match="outcome"):
        HealReport(outcome, 0, "")


def test_report_refuses_an_unknown_note() -> None:
    note: Any = "boom"
    with pytest.raises(ValueError, match="note"):
        HealReport("healed", 0, note)


def test_report_refuses_a_negative_moved() -> None:
    with pytest.raises(ValueError, match="moved"):
        HealReport("healed", -1, "")


# --- parse_marker and render_marker ---


@pytest.mark.parametrize("state", ["moving", "unreachable", "no_space", "corrupt"])
def test_marker_round_trips_for_every_state(state: HealState) -> None:
    marker = _marker(state, 42)
    assert parse_marker(render_marker(marker)) == marker


def test_render_writes_sorted_json_with_at_in_utc() -> None:
    assert render_marker(HealMarker("no_space", NOW)) == (
        '{"at": "2026-11-30T12:00:00+00:00", "state": "no_space"}'
    )


def test_parse_normalises_an_offset_at_to_utc() -> None:
    text = '{"state": "unreachable", "at": "2026-11-30T15:00:00+03:00"}'
    parsed = parse_marker(text)
    assert parsed == HealMarker("unreachable", NOW)
    assert parsed.at.utcoffset() == timedelta(0)


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "",
        "[]",
        "[1, 2]",
        "42",
        "null",
        '{"state": "moving"}',
        '{"at": "2026-11-30T12:00:00+00:00"}',
        '{"state": "healed", "at": "2026-11-30T12:00:00+00:00"}',
        '{"state": 3, "at": "2026-11-30T12:00:00+00:00"}',
        '{"state": "moving", "at": "2026-11-30T12:00:00"}',
        '{"state": "moving", "at": 1764504000}',
        '{"state": "moving", "at": ""}',
        '{"state": "moving", "at": "yesterday"}',
        '{"state": "moving", "at": "0001-01-01T00:00:00+03:00"}',
        "[" * 100_000,
    ],
)
def test_unreadable_text_parses_to_stale_moving(text: str) -> None:
    assert parse_marker(text) == STALE


def test_stale_marker_is_moving_at_datetime_min_in_utc() -> None:
    assert STALE.state == "moving"
    assert STALE.at == datetime.min.replace(tzinfo=UTC)


# --- heal_due ---


def test_found_with_no_marker_heals() -> None:
    assert heal_due(None, NOW, True, WINDOW_S) == "heal"


def test_nothing_found_with_no_marker_is_none() -> None:
    assert heal_due(None, NOW, False, WINDOW_S) == "none"


@pytest.mark.parametrize("found", [True, False])
def test_young_moving_marker_heals_whatever_found_says(found: bool) -> None:
    assert heal_due(_marker("moving", 10), NOW, found, WINDOW_S) == "heal"


def test_moving_marker_just_under_the_window_is_young() -> None:
    assert heal_due(_marker("moving", WINDOW_S - 0.001), NOW, False, WINDOW_S) == "heal"


def test_moving_marker_at_exactly_the_window_is_old() -> None:
    # Not young (age < window_s is the test) and younger than the retry: it waits.
    assert heal_due(_marker("moving", WINDOW_S), NOW, False, WINDOW_S) == "wait"


def test_old_moving_marker_with_found_heals() -> None:
    assert heal_due(_marker("moving", WINDOW_S), NOW, True, WINDOW_S) == "heal"


def test_stale_moving_marker_with_found_heals() -> None:
    assert heal_due(STALE, NOW, True, WINDOW_S) == "heal"


def test_old_moving_marker_not_found_waits_until_the_retry_boundary() -> None:
    assert heal_due(_marker("moving", HEAL_RETRY_S - 0.001), NOW, False, WINDOW_S) == "wait"
    assert heal_due(_marker("moving", HEAL_RETRY_S), NOW, False, WINDOW_S) == "heal"


def test_stale_moving_marker_not_found_heals_by_age() -> None:
    # The sentinel is about 739,000 days old: far past the retry, and no overflow.
    assert heal_due(STALE, NOW, False, WINDOW_S) == "heal"


@pytest.mark.parametrize("state", FAILURES)
def test_young_failure_marker_waits_even_when_found(state: HealState) -> None:
    assert heal_due(_marker(state, 10), NOW, True, WINDOW_S) == "wait"
    assert heal_due(_marker(state, 10), NOW, False, WINDOW_S) == "wait"


@pytest.mark.parametrize("state", FAILURES)
def test_failure_marker_heals_exactly_at_the_retry(state: HealState) -> None:
    assert heal_due(_marker(state, HEAL_RETRY_S - 0.001), NOW, True, WINDOW_S) == "wait"
    assert heal_due(_marker(state, HEAL_RETRY_S), NOW, True, WINDOW_S) == "heal"
    assert heal_due(_marker(state, HEAL_RETRY_S), NOW, False, WINDOW_S) == "heal"


def test_future_moving_marker_counts_as_age_zero_and_heals() -> None:
    assert heal_due(_marker("moving", -500), NOW, False, WINDOW_S) == "heal"


@pytest.mark.parametrize("state", FAILURES)
def test_future_failure_marker_waits(state: HealState) -> None:
    assert heal_due(_marker(state, -500), NOW, True, WINDOW_S) == "wait"


def test_young_corrupt_marker_heals_only_when_something_was_found() -> None:
    young = _marker("corrupt", HEAL_CORRUPT_RETRY_S - 0.001)
    assert heal_due(young, NOW, True, WINDOW_S) == "heal"
    assert heal_due(young, NOW, False, WINDOW_S) == "wait"


@pytest.mark.parametrize("found", [True, False])
def test_old_corrupt_marker_heals_exactly_at_the_corrupt_retry(found: bool) -> None:
    assert heal_due(_marker("corrupt", HEAL_CORRUPT_RETRY_S), NOW, found, WINDOW_S) == "heal"


def test_corrupt_retry_is_six_hours_and_longer_than_the_failure_retry() -> None:
    assert HEAL_CORRUPT_RETRY_S == 6 * 3600 > HEAL_RETRY_S


def test_future_corrupt_marker_is_young() -> None:
    assert heal_due(_marker("corrupt", -500), NOW, False, WINDOW_S) == "wait"


def test_naive_now_raises() -> None:
    with pytest.raises(ValueError, match="now"):
        heal_due(None, datetime(2026, 11, 30, 12, 0, 0), True, WINDOW_S)


@pytest.mark.parametrize("window_s", [0, -1, -0.5])
def test_non_positive_window_raises(window_s: float) -> None:
    with pytest.raises(ValueError, match="window_s"):
        heal_due(None, NOW, True, window_s)


# --- refetch_fits ---


def _reading(free_bytes: int, free_inodes: int = INODE_FLOOR) -> SpaceReading:
    return SpaceReading(free_bytes=free_bytes, free_inodes=free_inodes)


def test_refetch_fits_at_exactly_floor_plus_pack() -> None:
    assert refetch_fits(_reading(1_500), 1_000, 500) is True


def test_refetch_does_not_fit_one_byte_short() -> None:
    assert refetch_fits(_reading(1_499), 1_000, 500) is False


def test_refetch_fits_at_exactly_the_inode_floor() -> None:
    assert refetch_fits(_reading(10_000, INODE_FLOOR), 1_000, 500) is True


def test_refetch_does_not_fit_one_inode_below_the_floor() -> None:
    assert refetch_fits(_reading(10_000, INODE_FLOOR - 1), 1_000, 500) is False


@pytest.mark.parametrize(("floor_bytes", "pack_bytes"), [(-1, 0), (0, -1)])
def test_refetch_fits_refuses_negative_sizes(floor_bytes: int, pack_bytes: int) -> None:
    with pytest.raises(ValueError, match="bytes"):
        refetch_fits(_reading(10_000), floor_bytes, pack_bytes)


# --- refetch_supported and refetch_due ---


@pytest.mark.parametrize(
    ("text", "supported"),
    [
        ("git version 2.35.9\n", False),
        ("git version 2.36.0\n", True),
        ("git version 2.40.1", True),
        ("git version 2.53.0.windows.1", True),
        ("git version 3.0.0", True),
        ("git version 1.9.0", False),
        ("git version 2.36", True),
        ("git version 2.9", False),
        ("garbage", False),
        ("", False),
        ("git version 2", False),
        ("git version x.y.z", False),
    ],
)
def test_refetch_supported_is_true_only_from_git_2_36(text: str, supported: bool) -> None:
    assert refetch_supported(text) is supported


def test_refetch_is_due_with_no_stamp() -> None:
    assert refetch_due(None, NOW) is True


def test_refetch_is_not_due_with_a_young_stamp_and_due_with_an_old_one() -> None:
    assert refetch_due(NOW - timedelta(seconds=HEAL_CORRUPT_RETRY_S - 1), NOW) is False
    assert refetch_due(NOW - timedelta(seconds=HEAL_CORRUPT_RETRY_S), NOW) is True
    assert refetch_due(NOW + timedelta(hours=1), NOW) is False
