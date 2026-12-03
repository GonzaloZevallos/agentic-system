"""Seam: `thread_memo.store` and `thread_memo.served` (GH-1212), pure functions over a
`ThreadMemo` with the clock passed in."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from agentic.core.process.domain.thread_memo import ThreadMemo, served, store

READ_AT = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)


def stamp_older_by(seconds: int) -> str:
    return (READ_AT - timedelta(seconds=seconds)).isoformat()


def test_an_equal_stamp_serves_what_was_stored() -> None:
    memo: ThreadMemo[str] = ThreadMemo()
    old = stamp_older_by(3600)

    store(memo, 7, old, ["a", "b"], READ_AT)

    assert served(memo, 7, old) == ("a", "b")


def test_a_different_stamp_misses() -> None:
    memo: ThreadMemo[str] = ThreadMemo()
    store(memo, 7, stamp_older_by(3600), ["a"], READ_AT)

    assert served(memo, 7, stamp_older_by(3000)) is None


def test_another_issue_misses() -> None:
    memo: ThreadMemo[str] = ThreadMemo()
    old = stamp_older_by(3600)
    store(memo, 7, old, ["a"], READ_AT)

    assert served(memo, 8, old) is None


def test_an_empty_stamp_neither_stores_nor_serves() -> None:
    memo: ThreadMemo[str] = ThreadMemo()
    store(memo, 7, "", ["a"], READ_AT)
    assert served(memo, 7, "") is None

    old = stamp_older_by(3600)
    store(memo, 7, old, ["a"], READ_AT)
    assert served(memo, 7, "") is None


def test_a_stamp_59_seconds_old_is_not_stored_and_60_is() -> None:
    memo: ThreadMemo[str] = ThreadMemo()
    store(memo, 7, stamp_older_by(59), ["a"], READ_AT)
    assert served(memo, 7, stamp_older_by(59)) is None

    store(memo, 7, stamp_older_by(60), ["a"], READ_AT)
    assert served(memo, 7, stamp_older_by(60)) == ("a",)


def test_a_stamp_later_than_the_read_is_not_stored() -> None:
    memo: ThreadMemo[str] = ThreadMemo()
    later = (READ_AT + timedelta(seconds=5)).isoformat()

    store(memo, 7, later, ["a"], READ_AT)

    assert served(memo, 7, later) is None


def test_an_unparseable_or_offsetless_stamp_is_not_stored() -> None:
    memo: ThreadMemo[str] = ThreadMemo()
    for bad in ("yesterday", "2026-11-28T10:00:00"):
        store(memo, 7, bad, ["a"], READ_AT)
        assert served(memo, 7, bad) is None


def test_a_naive_read_instant_stores_nothing_and_does_not_raise() -> None:
    memo: ThreadMemo[str] = ThreadMemo()
    old = stamp_older_by(3600)

    store(memo, 7, old, ["a"], READ_AT.replace(tzinfo=None))

    assert served(memo, 7, old) is None


def test_a_refused_store_keeps_the_entry_already_there() -> None:
    memo: ThreadMemo[str] = ThreadMemo()
    old = stamp_older_by(3600)
    store(memo, 7, old, ["a"], READ_AT)

    store(memo, 7, stamp_older_by(10), ["b"], READ_AT)

    assert served(memo, 7, old) == ("a",)


def test_mutating_the_input_or_the_returned_list_leaves_the_stored_value_unchanged() -> None:
    memo: ThreadMemo[str] = ThreadMemo()
    old = stamp_older_by(3600)
    given = ["a"]
    store(memo, 7, old, given, READ_AT)

    given.append("later")
    hit = served(memo, 7, old)
    assert hit is not None
    copy = list(hit)
    copy.append("mutated")

    assert served(memo, 7, old) == ("a",)
