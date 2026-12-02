"""GH-1239 part 2: the issue-read cache's pure policy and strict codec."""

from dataclasses import dataclass, fields
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from agentic.core.process.domain.issue_cache import (
    ISSUE_CACHE_TTL,
    ISSUE_CACHE_VERSION,
    IssueCacheEntry,
    decode,
    encode,
    entry_of,
    pruned,
    rejudge_due,
    served,
    ttl_for,
)

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
STAMP = "2026-11-30T11:00:00Z"


def make(number: int = 10, **changes: Any) -> IssueCacheEntry:
    fields_ = {
        "number": number,
        "updated_at": STAMP,
        "blocked_by": (3,),
        "labels": ("agentic",),
        "body_blocked_by": (6,),
        "read_at": NOW,
    }
    return IssueCacheEntry(**{**fields_, **changes})


@dataclass(frozen=True)
class Read:
    state: str = "OPEN"
    blocked_by: tuple[int, ...] | None = None
    labels: tuple[str, ...] | None = None
    body_blocked_by: tuple[int, ...] | None = None


def raw_entry(**changes: Any) -> dict[str, Any]:
    return {**encode({1: make(1)})["entries"][0], **changes}


def raw_file(*entries: Any) -> dict[str, Any]:
    return {"version": ISSUE_CACHE_VERSION, "entries": list(entries)}


def test_ttl_is_staggered_by_the_last_digit() -> None:
    assert ttl_for(10) == ISSUE_CACHE_TTL == timedelta(minutes=30)
    assert ttl_for(17) == timedelta(minutes=23)
    assert ttl_for(9) == timedelta(minutes=21)


def test_served_needs_a_non_empty_stamp_equal_to_the_entry() -> None:
    entry = make()
    assert served(entry, STAMP, NOW)
    assert not served(entry, "", NOW)
    assert not served(entry, "2026-11-30T11:30:00Z", NOW)


def test_served_expires_with_the_stagger() -> None:
    ten, nine = make(10), make(9)
    later = NOW + timedelta(minutes=29)
    assert served(ten, STAMP, later)
    assert not served(nine, STAMP, later)
    assert not served(ten, STAMP, NOW + timedelta(minutes=30))
    assert served(nine, STAMP, NOW + timedelta(minutes=20, seconds=59))
    assert not served(nine, STAMP, NOW + timedelta(minutes=21))


def test_served_misses_a_read_in_the_future() -> None:
    assert not served(make(), STAMP, NOW - timedelta(minutes=1))


def test_served_ignores_blocked_by() -> None:
    assert served(make(blocked_by=(3,)), STAMP, NOW)
    assert served(make(blocked_by=None), STAMP, NOW)


def test_entry_of_keeps_open_reads_with_a_stamp() -> None:
    read = Read(blocked_by=(2,), labels=("a",), body_blocked_by=(8,))
    assert entry_of(5, STAMP, read, NOW) == IssueCacheEntry(5, STAMP, (2,), ("a",), (8,), NOW)


@pytest.mark.parametrize(("stamp", "state"), [("", "OPEN"), (STAMP, "CLOSED")])
def test_entry_of_is_none_for_empty_stamp_or_closed(stamp: str, state: str) -> None:
    assert entry_of(5, stamp, Read(state=state), NOW) is None


def test_pruned_keeps_only_the_numbers_to_keep() -> None:
    entries = {1: make(1), 2: make(2), 3: make(3)}
    assert pruned(entries, {1, 3, 9}) == {1: make(1), 3: make(3)}
    assert pruned(entries, []) == {}


@pytest.mark.parametrize(
    ("was_served", "held", "due"),
    [(True, False, True), (True, True, False), (False, False, False), (False, True, False)],
)
def test_rejudge_due_truth_table(was_served: bool, held: bool, due: bool) -> None:
    assert rejudge_due(was_served, held) is due


@pytest.mark.parametrize("blocked_by", [None, (), (4,), (4, 7)])
@pytest.mark.parametrize("labels", [None, (), ("a", "b")])
def test_codec_round_trip_keeps_null_and_empty_distinct(
    blocked_by: tuple[int, ...] | None, labels: tuple[str, ...] | None
) -> None:
    entries = {7: make(7, blocked_by=blocked_by, labels=labels)}
    assert decode(encode(entries)) == entries


@pytest.mark.parametrize("body_blocked_by", [None, (), (4,), (4, 7)])
def test_codec_round_trip_keeps_body_blocked_by(body_blocked_by: tuple[int, ...] | None) -> None:
    entries = {7: make(7, body_blocked_by=body_blocked_by)}
    wire = encode(entries)["entries"][0]["body_blocked_by"]
    assert wire == (None if body_blocked_by is None else list(body_blocked_by))
    assert decode(encode(entries)) == entries


def test_a_version_1_file_reads_empty() -> None:
    v1 = {k: v for k, v in raw_entry().items() if k != "body_blocked_by"}
    assert decode({"version": 1, "entries": [v1]}) == {}


def test_encode_writes_the_version_and_utc_instants() -> None:
    body = encode({7: make(7)})
    assert body["version"] == ISSUE_CACHE_VERSION
    assert body["entries"][0]["read_at"] == "2026-11-30T12:00:00+00:00"


@pytest.mark.parametrize(
    "bad",
    [
        {k: v for k, v in raw_entry().items() if k != "labels"},
        raw_entry(state="OPEN"),
        raw_entry(number="1"),
        raw_entry(number=True),
        raw_entry(number=0),
        raw_entry(updated_at=""),
        raw_entry(updated_at=5),
        raw_entry(blocked_by=[True]),
        raw_entry(blocked_by="3"),
        raw_entry(body_blocked_by=[True]),
        raw_entry(body_blocked_by=["7"]),
        raw_entry(body_blocked_by="7"),
        {k: v for k, v in raw_entry().items() if k != "body_blocked_by"},
        raw_entry(labels=[1]),
        raw_entry(read_at="not a date"),
        raw_entry(read_at="2026-11-30T12:00:00"),
        raw_entry(read_at="2026-11-30T12:00:00+02:00"),
        raw_entry(read_at=5),
        "text",
        None,
    ],
)
def test_decode_drops_a_bad_entry_alone(bad: object) -> None:
    good = encode({2: make(2)})["entries"][0]
    assert decode(raw_file(bad, good)) == {2: make(2)}


def test_decode_drops_a_non_utc_instant_even_if_aware() -> None:
    zone = timezone(timedelta(hours=2))
    body = raw_file(raw_entry(read_at=NOW.astimezone(zone).isoformat()))
    assert decode(body) == {}


@pytest.mark.parametrize(
    "raw",
    [
        {"version": 1, "entries": []},
        {"version": 3, "entries": []},
        {"version": True, "entries": []},
        {"version": 1.0, "entries": []},
        {"version": "1", "entries": []},
        {"entries": []},
        {"version": ISSUE_CACHE_VERSION, "entries": [], "extra": 1},
        {"version": ISSUE_CACHE_VERSION, "entries": {}},
        [],
        "text",
        None,
    ],
)
def test_decode_loads_a_foreign_shape_as_empty(raw: object) -> None:
    assert decode(raw) == {}


def test_the_entry_shape_is_pinned_to_the_version() -> None:
    shape = tuple(field.name for field in fields(IssueCacheEntry))
    assert (shape, ISSUE_CACHE_VERSION) == (
        ("number", "updated_at", "blocked_by", "labels", "body_blocked_by", "read_at"),
        2,
    ), "the cache entry shape changed: bump ISSUE_CACHE_VERSION, then update this pin"
