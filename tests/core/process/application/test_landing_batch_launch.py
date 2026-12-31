"""`landing_batch_round.launch`: what the round does after the registry lock (GH-1690)."""

from __future__ import annotations

import pytest

from agentic.core.process.application import landing_batch_round
from agentic.core.process.application.ports import GitError
from agentic.core.process.domain.ci import CiUnreadable
from agentic.core.process.domain.landing_batch import parse_batch_spent
from tests.core.process.application.landing_batch_doubles import (
    DISPATCH,
    FakeBatchGit,
    FakeLock,
    a_round,
    make_ports,
    sha,
    store,
    stored,
)
from tests.fakes import MemoryDocuments, MemoryTracker


class _Documents(MemoryDocuments):
    def __init__(self, calls):
        super().__init__()
        self.calls = calls

    def record_closure(self, task_id, values):
        self.calls.append("save")
        return super().record_closure(task_id, values)


class _Tracker(MemoryTracker):
    def __init__(self, calls):
        super().__init__()
        self.calls = calls

    def dispatch_ci(self, workflow, ref, inputs):
        self.calls.append("dispatch")
        return super().dispatch_ci(workflow, ref, inputs)


def _composed():
    calls: list[str] = []
    ports = make_ports(calls, documents=_Documents(calls), tracker=_Tracker(calls))
    store(ports, None, 1, 2)
    git = FakeBatchGit(calls)
    decided = a_round(ports, git)
    assert decided.launch is not None
    return ports, git, decided, calls


def _launch(ports, git, decided, log=None):
    return landing_batch_round.launch(
        decided,
        ports=ports,
        git=git,
        lock=FakeLock(),
        log=log or (lambda line: None),
        sleep=lambda seconds: None,
    )


def test_the_record_is_saved_then_published_then_dispatched():
    ports, git, decided, calls = _composed()

    assert _launch(ports, git, decided).dissolved is False

    assert [c for c in calls if c in ("save", "publish", "dispatch")] == [
        "save",
        "publish",
        "dispatch",
    ]
    batch_id = decided.launch.record.id
    assert git.published == [("GH-1", batch_id)]
    assert ports.tracker.dispatch_calls == [(DISPATCH.workflow, "", {"sha": batch_id})]


@pytest.mark.parametrize("fails", ["publish", "dispatch"])
def test_a_failed_publish_or_a_refused_dispatch_dissolves_in_the_same_round(fails):
    ports, git, decided, _ = _composed()
    if fails == "publish":
        git.publish_error = GitError("x", stderr="remote: permission denied to https://u:pw@host/r")
    else:
        ports.tracker.dispatch_result = CiUnreadable("dispatch_refused")
    said: list[str] = []

    assert _launch(ports, git, decided, said.append).dissolved is True

    assert stored(ports, 1) is None
    for issue in (1, 2):
        used = parse_batch_spent(stored(ports, issue, "batch_spent"))
        assert used is not None and used.cause == "cancelled"
    assert len(ports.tracker.dispatch_calls) == (fails == "dispatch")
    assert len(said) == 1 and "pw@" not in said[0]


def test_a_record_replaced_before_the_failure_is_left_alone():
    ports, git, decided, _ = _composed()
    ports.tracker.dispatch_result = CiUnreadable("dispatch_refused")
    ports.documents.record_closure("GH-1", {"merge_batch": None})

    assert _launch(ports, git, decided).dissolved is False
    assert stored(ports, 2, "batch_spent") is None


def test_a_crash_after_the_save_leads_to_no_second_dispatch():
    ports, git, decided, _ = _composed()
    # The crash: `launch` never runs. The next round only finds the record.
    again = a_round(ports, git)

    assert (again.holds, again.launch) == ((1, 2), None)
    _launch(ports, git, again)
    assert git.published == [] and ports.tracker.dispatch_calls == []


def test_the_missing_heads_are_fetched_at_most_eight_and_until_the_first_failure():
    git = FakeBatchGit()
    heads = tuple(sha(i) for i in range(10))
    git.fetchable = set(heads)
    missing = landing_batch_round.Decision(missing=heads)

    _launch(make_ports(), git, missing)
    assert git.fetched == list(heads[:8])

    git.fetched, git.fetchable = [], {heads[0]}
    _launch(make_ports(), git, missing)
    assert git.fetched == list(heads[:2])


def test_an_owner_that_cannot_be_read_after_a_failure_stays_for_the_next_round():
    ports, git, decided, _ = _composed()
    ports.tracker.dispatch_result = CiUnreadable("dispatch_refused")

    def failing(task_id):
        raise OSError(task_id)

    load, ports.documents.load = ports.documents.load, failing
    assert _launch(ports, git, decided).dissolved is False
    ports.documents.load = load
    assert stored(ports, 1) is not None
