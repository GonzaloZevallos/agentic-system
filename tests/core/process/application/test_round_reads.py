"""GH-1238: `RoundReads`, the round's one read of each issue the blocker readers share."""

from __future__ import annotations

import functools
from datetime import UTC, datetime

import pytest

from agentic.core.process.application import poll
from agentic.core.process.application.ports import IssueState, TrackerRateLimited, Upstream
from agentic.core.process.application.round_reads import RoundReads
from agentic.core.process.application.stack_facts import StackMemo
from agentic.core.process.domain import rules
from agentic.shared.configuration import Configuration
from tests.core.process.application import test_poll_stack_hold as stack_hold
from tests.core.process.application.test_poll import (
    _cfg,
    _Locks,
    _round,
    _seed_body,
)
from tests.core.process.application.test_poll_landing_order import _stuck as landing_stuck
from tests.core.process.application.test_poll_merge import MASTER as landing_master
from tests.core.process.application.test_poll_merge import _ports as merge_ports
from tests.core.process.application.test_poll_stacked_parent import (
    CHILD as STACKED_CHILD,
)
from tests.core.process.application.test_poll_stacked_parent import (
    PARENT as STACKED_PARENT,
)
from tests.core.process.application.test_poll_stacked_parent import (
    _ports as stacked_ports,
)
from tests.fakes import FakeLauncher, MemoryRunRegistry, MemoryTracker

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


# --- through the gatherers and `run_once` ---

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
SHARED = 50
SHARERS = tuple(range(101, 121))
CHAIN = (130, 131, 132)  # 130 is blocked by 131, which is blocked by 132: all queued
ORPHANS = (201, 202, 203)


def _scenario():
    """A queue of: 20 launch candidates sharing one open blocker, a chain of three, a candidate
    whose only blocker is a Ready stacked parent (switch on), and three orphan-eligible issues
    that share the same open blocker."""
    ports = stacked_ports()
    ports.stack.declared_stacking = True
    ports.documents.save(
        {
            "id": f"GH-{STACKED_PARENT}",
            "status": "ready_for_review",
            "subtasks": {"a": {"reviewed_head": "a" * 40}},
        }
    )
    ports.tracker.states[SHARED] = IssueState("OPEN", "", (), None)
    for number in SHARERS + ORPHANS:
        ports.tracker.states[number] = IssueState("OPEN", "", (SHARED,), None)
    ports.tracker.states[130] = IssueState("OPEN", "", (131,), None)
    ports.tracker.states[131] = IssueState("OPEN", "", (132,), None)
    ports.tracker.states[132] = IssueState("OPEN", "", (), None)
    _seed_body(ports, 132)
    for number in ORPHANS:
        ports.documents.save({"id": f"GH-{number}", "status": "planned"})
    ports.tracker._queue = [STACKED_CHILD, *SHARERS, *CHAIN, *ORPHANS]
    return ports


def _passes(ports, reads):
    cfg = Configuration(product_dir="/p")
    queued = poll.queue_documents(ports)
    upstream = functools.cache(lambda: Upstream("origin/master", "b" * 40, None))
    reports: list[rules.BlockerReport] = []
    by_issue: dict[int, rules.BlockerReport] = {}
    blockers_of: dict[int, tuple[int, ...]] = {}
    hints: dict = {}
    launches = poll.gather_launches(
        cfg,
        ports,
        MemoryRunRegistry(),
        upstream,
        reports,
        by_issue,
        queued,
        None,
        blockers_of,
        None,
        hints,
        reads=reads,
    )
    o_reports: list[rules.BlockerReport] = []
    o_by_issue: dict[int, rules.BlockerReport] = {}
    orphans, lines = poll.gather_orphans(
        cfg,
        ports,
        _Locks(),
        queued,
        frozenset(),
        frozenset(),
        NOW,
        upstream,
        o_reports,
        o_by_issue,
        reads=reads,
    )
    return (launches, reports, by_issue, blockers_of, hints, orphans, lines, o_reports, o_by_issue)


def test_the_launch_and_orphan_passes_decide_as_today_and_read_each_number_once():
    live, with_reader = _scenario(), _scenario()

    today = _passes(live, None)
    shared = _passes(with_reader, RoundReads(with_reader.tracker))

    assert shared == today
    assert today[2][STACKED_CHILD] == rules.BlockerReport(stacked_on=STACKED_PARENT)
    assert today[2][130] == rules.BlockerReport(open=(131,))
    assert today[2][101] == rules.BlockerReport(open=(SHARED,))
    assert today[3][130] == (131,) and today[3][131] == (132,)
    assert max(live.tracker.issue_state_calls.values()) > 1
    assert set(with_reader.tracker.issue_state_calls.values()) == {1}
    assert with_reader.tracker.issue_state_calls[SHARED] == 1


def _flaky(ports, number, failure):
    """`number`'s first read raises `failure`; the second would answer open."""
    answer = ports.tracker.issue_state
    seen: list[int] = []

    def read(asked):
        if asked == number and not seen:
            seen.append(asked)
            raise failure
        return answer(asked)

    ports.tracker.issue_state = read


def test_a_read_that_failed_once_stays_doubt_for_every_sharer_of_the_round():
    ports = _scenario()
    _flaky(ports, SHARED, ValueError("gh failed"))

    _, _, by_issue, _, _, _, _, o_reports, o_by_issue = _passes(ports, RoundReads(ports.tracker))

    unknown = rules.BlockerReport(unknown=(SHARED,))
    assert {by_issue[n] for n in SHARERS} == {unknown}
    assert {o_by_issue[n] for n in ORPHANS} == {unknown}
    control = _scenario()
    _flaky(control, SHARED, ValueError("gh failed"))
    live = _passes(control, None)
    assert {live[2][n] for n in SHARERS} == {unknown, rules.BlockerReport(open=(SHARED,))}


def test_a_blocker_whose_first_read_failed_is_still_read_live_for_needs_human_in_the_round():
    """A delivered `needs-human` task that blocks others: the launch pass's read of it fails, the
    landing pass reads it live (so it is not the head), and the orphan pass still doubts it."""
    ports = merge_ports(5, 7)
    queued_at = {7: "2026-11-10T08:00:00+00:00", 5: "2026-11-10T10:00:00+00:00"}
    for number, at in queued_at.items():
        ports.documents.record_closure(f"GH-{number}", {"landing_queued_at": at})
    landing_stuck(ports, 7)
    ports.tracker.states[7] = IssueState("OPEN", "", (), None, ("needs-human",))
    ports.tracker.states[5] = IssueState("OPEN", "", (), None, ())
    ports.tracker.states[8] = IssueState("OPEN", "", (7,), None)  # an orphan blocked by 7
    ports.tracker.states[9] = IssueState("OPEN", "", (7,), None)  # a launch candidate too
    ports.documents.save({"id": "GH-8", "status": "planned"})
    ports.tracker._queue = [8, 9]
    _flaky(ports, 7, OSError("gh down"))
    reads = RoundReads(ports.tracker)
    cfg = Configuration(product_dir="/p")
    upstream = functools.cache(lambda: Upstream("origin/master", "b" * 40, None))
    queued = poll.queue_documents(ports)
    unknown = rules.BlockerReport(unknown=(7,))

    by_launch: dict[int, rules.BlockerReport] = {}
    poll.gather_launches(
        cfg, ports, MemoryRunRegistry(), upstream, [], by_launch, queued, reads=reads
    )
    assert by_launch[9] == unknown and reads.failed(7)

    lands: list[rules.LandCandidate] = []
    found = poll.gather_merges(
        ports,
        frozenset(),
        landing_master,
        _Locks(),
        [],
        lands,
        dry_run=False,
        memo=StackMemo(),
        reads=reads,
    )
    assert found == [5]  # 7 needs a person: it is not the Cabeza, 5 is
    assert 7 not in [candidate.issue for candidate in lands]
    assert reads.failed(7)  # the live read stored nothing

    by_orphan: dict[int, rules.BlockerReport] = {}
    poll.gather_orphans(
        cfg,
        ports,
        _Locks(),
        queued,
        frozenset(),
        frozenset(),
        NOW,
        upstream,
        [],
        by_orphan,
        reads=reads,
    )
    assert by_orphan[8] == unknown


def test_needs_human_with_unreadable_labels_is_false_and_a_key_error_still_escapes():
    ports = merge_ports(5)
    ports.tracker.states[5] = IssueState("OPEN", "", (), None, None)
    assert poll._needs_human(ports, 5, reads=RoundReads(ports.tracker)) is False

    ports.tracker.states.pop(5)
    answer = ports.tracker.issue_state

    def missing(number):
        raise KeyError(number) if number == 5 else answer(number)

    ports.tracker.issue_state = missing
    with pytest.raises(KeyError):
        poll._needs_human(ports, 5, reads=RoundReads(ports.tracker))
    with pytest.raises(KeyError):
        poll._needs_human(ports, 5)


def _run(ports, tmp_path):
    return _round(_cfg(tmp_path), ports, MemoryRunRegistry(), FakeLauncher(), NOW)


def test_a_blocker_that_is_also_a_landing_member_is_read_once_across_the_whole_round(tmp_path):
    ports = merge_ports(5)
    ports.tracker.states[5] = IssueState("OPEN", "", (), None, ())
    for number in SHARERS + (201,):
        ports.tracker.states[number] = IssueState("OPEN", "", (5,), None)
    ports.documents.save({"id": "GH-201", "status": "planned"})
    ports.tracker._queue = [*SHARERS, 201]

    _run(ports, tmp_path)

    assert ports.tracker.issue_state_calls[5] == 1


def test_a_stack_parent_read_by_stack_hold_and_blocking_twenty_issues_is_read_twice(tmp_path):
    ports = stack_hold._world(stack_hold.CHILD, escalated=False)
    for number in SHARERS:
        ports.tracker.states[number] = IssueState("OPEN", "", (stack_hold.PARENT,), None)
    ports.tracker._queue = [stack_hold.CHILD, *SHARERS]

    _round(_cfg(tmp_path), ports, MemoryRunRegistry(), FakeLauncher(), stack_hold.NOW)

    assert ports.tracker.issue_state_calls[stack_hold.PARENT] == 2
