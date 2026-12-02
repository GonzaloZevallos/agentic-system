"""`CachedIssueStates` (GH-1239): the decorator serves, stores and drops by the cache's policy.

Seam: `CachedIssueStates.issue_state` over a counting tracker."""

from __future__ import annotations

import inspect
from datetime import UTC, datetime, timedelta

import pytest

from agentic.core.process.application.issue_reads import CachedIssueStates
from agentic.core.process.application.ports import IssueState, Tracker
from agentic.core.process.domain.issue_cache import IssueCacheEntry
from tests.fakes import MemoryTracker

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)


class CountingTracker(MemoryTracker):
    def __init__(self, answer: IssueState) -> None:
        super().__init__()
        self.answer = answer
        self.reads: list[int] = []

    def issue_state(self, number: int) -> IssueState:
        self.reads.append(number)
        return self.answer


def open_state(blocked_by: tuple[int, ...] | None = (3,)) -> IssueState:
    return IssueState("OPEN", "", blocked_by, None, ("agentic",))


def entry(number: int = 5, stamp: str = "t1", age: timedelta = timedelta(minutes=1)):
    return IssueCacheEntry(number, stamp, (9,), ("agentic",), (6,), NOW - age)


def test_a_matching_stamp_serves_the_entry_and_reads_nothing() -> None:
    tracker = CountingTracker(open_state())
    cached = CachedIssueStates(tracker, {5: entry()}, {5: "t1"}, NOW)

    state = cached.issue_state(5)

    assert (state.state, state.blocked_by, state.labels) == ("OPEN", (9,), ("agentic",))
    assert tracker.reads == []
    assert cached.served_numbers == {5}


def test_a_changed_stamp_reads_live_and_stores_the_stamp_known_before_the_read() -> None:
    tracker = CountingTracker(open_state((3,)))
    cached = CachedIssueStates(tracker, {5: entry(stamp="old")}, {5: "new"}, NOW)

    state = cached.issue_state(5)
    cached.issue_state(5)  # the round's memo: one live read

    assert state.blocked_by == (3,)
    assert tracker.reads == [5]
    assert cached.served_numbers == frozenset()
    assert cached.entries == {5: IssueCacheEntry(5, "new", (3,), ("agentic",), None, NOW)}


def test_an_expired_entry_and_an_unstamped_number_read_live() -> None:
    tracker = CountingTracker(open_state())
    cached = CachedIssueStates(tracker, {5: entry(age=timedelta(hours=1))}, {5: "t1"}, NOW)

    cached.issue_state(5)
    cached.issue_state(7)  # not in the queue: no stamp, so nothing is stored for it

    assert tracker.reads == [5, 7]
    assert set(cached.entries) == {5}


def test_a_live_read_that_is_not_open_drops_the_entry() -> None:
    closed = IssueState("CLOSED", "COMPLETED", (), "abc", ())
    tracker = CountingTracker(closed)
    cached = CachedIssueStates(tracker, {5: entry(stamp="old")}, {5: "new"}, NOW)

    assert cached.issue_state(5).state == "CLOSED"
    assert cached.entries == {}


def test_every_other_tracker_method_is_the_wrapped_trackers() -> None:
    tracker = CountingTracker(open_state())
    tracker._queue = [4, 5]
    cached = CachedIssueStates(tracker, {}, {}, NOW)

    assert cached.queue() == [4, 5]


def test_every_method_of_the_tracker_protocol_but_issue_state_is_delegated_explicitly() -> None:
    """A `Tracker` method the decorator does not define would be missing here, not silently
    forwarded: the list is explicit so that mypy checks every signature."""
    methods = {
        name
        for name, _ in inspect.getmembers(Tracker, callable)
        if not name.startswith("_") and name != "issue_state"
    }

    assert len(methods) > 20
    assert methods - set(vars(CachedIssueStates)) == set()


def test_a_name_the_wrapped_tracker_lacks_is_refused() -> None:
    cached = CachedIssueStates(CountingTracker(open_state()), {}, {}, NOW)

    with pytest.raises(AttributeError):
        cached.not_a_tracker_method  # noqa: B018
