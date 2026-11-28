"""GH-1238: `RoundReads`, the round's one read of each issue the blocker readers share."""

from __future__ import annotations

import pytest

from agentic.core.process.application.ports import IssueState, TrackerRateLimited
from agentic.core.process.application.round_reads import RoundReads
from tests.fakes import MemoryTracker

OPEN = IssueState("OPEN", "", (), None)


class _Script(MemoryTracker):
    """`issue_state` answers each number from a list of outcomes, one per call: an exception
    instance is raised, an `IssueState` returned; the last one repeats."""

    def __init__(self, script: dict[int, list[IssueState | BaseException]]) -> None:
        super().__init__()
        self.script = script

    def issue_state(self, number: int) -> IssueState:
        self.issue_state_calls[number] += 1
        outcomes = self.script[number]
        outcome = outcomes.pop(0) if len(outcomes) > 1 else outcomes[0]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _depth(error: BaseException) -> int:
    frames, trace = 0, error.__traceback__
    while trace is not None:
        frames, trace = frames + 1, trace.tb_next
    return frames


def test_a_number_is_read_once_and_every_later_caller_gets_the_same_snapshot():
    closed = IssueState("CLOSED", "COMPLETED", (), "abc")
    tracker = _Script({9: [OPEN, closed]})
    reads = RoundReads(tracker)

    first = reads.state(9)
    second = reads.state(9)

    assert first is second and first == OPEN
    assert tracker.issue_state_calls[9] == 1
    assert not reads.failed(9)


def test_a_read_that_failed_is_re_raised_as_the_same_instance_without_a_second_read():
    failure = TrackerRateLimited("rate limited")
    tracker = _Script({9: [failure, OPEN]})
    reads = RoundReads(tracker)

    with pytest.raises(TrackerRateLimited) as first:
        reads.state(9)
    first_depth = _depth(first.value)
    with pytest.raises(TrackerRateLimited) as second:
        reads.state(9)

    assert first.value is failure and second.value is failure
    # The traceback was reset: the second raise shows no frame of the tracker's own read.
    assert _depth(second.value) == first_depth - 1
    assert tracker.issue_state_calls[9] == 1
    assert reads.failed(9)


@pytest.mark.parametrize("error", [ValueError("x"), OSError("x"), KeyError("x")])
def test_value_os_and_key_errors_are_cached(error):
    tracker = _Script({9: [error, OPEN]})
    reads = RoundReads(tracker)

    for _ in range(2):
        with pytest.raises(type(error)):
            reads.state(9)

    assert tracker.issue_state_calls[9] == 1 and reads.failed(9)


def test_an_exception_outside_the_cached_tuple_propagates_and_is_not_cached():
    tracker = _Script({9: [RuntimeError("boom"), OPEN]})
    reads = RoundReads(tracker)

    with pytest.raises(RuntimeError):
        reads.state(9)

    assert not reads.failed(9)
    assert reads.state(9) == OPEN  # the second read was made live
    assert tracker.issue_state_calls[9] == 2


def test_a_number_never_read_has_not_failed():
    assert not RoundReads(_Script({})).failed(3)
