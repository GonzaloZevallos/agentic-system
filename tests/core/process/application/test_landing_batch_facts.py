"""`landing_batch_facts`: the poller's readings as the facts of a landing batch (GH-1691)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from agentic.core.process.application import landing_batch_facts as facts_of_batch
from agentic.core.process.domain.conflict_lane import conflict_lane_entry
from agentic.core.process.domain.landing_batch import BatchSpent, MemberNow, ParentUnmerged
from agentic.core.process.domain.landing_order import Member
from agentic.core.process.domain.rules import MergeDecision, MergeFacts
from agentic.core.process.domain.stacking import StackFacts
from agentic.core.process.domain.task import StackParent
from tests.core.process.application.landing_batch_doubles import (
    MASTER,
    NOW,
    a_record,
    make_ports,
    sha,
    snapshot,
    store,
)
from tests.fakes import MemoryWorkspace

PULL = {"pull_request": "https://github.com/o/r/pull/1"}


def _member(issue: int = 2, **over) -> Member:
    return Member(issue, None, False, **{"waits_on_human": False, **over})


def _merge_facts(**over) -> MergeFacts:
    """A pull request whose decision is `merge`."""
    head = sha("head 2")
    given = {
        "task_id": "GH-2",
        "status": "ready_for_review",
        "reviewed_unit_approved": True,
        "reviewed_head": head,
        "open_blocking": 0,
        "open_important": 0,
        "pr_state": "OPEN",
        "pr_head": head,
        "in_eval_set": False,
        "touched_paths": None,
        "attempts": 1,
        "checks_head": head,
        "checks_master": sha("master"),
        "checks_passed": True,
        "current_master": sha("master"),
        "open_escalation": False,
    }
    return MergeFacts(**{**given, **over})


def _reading(raw=PULL, waits: bool = False, held: bool = False, **over):
    member = Member(2, None, False, waits, stack_held=held)
    given = {"member": member, "head": sha("head 2"), "facts": _merge_facts()}
    return facts_of_batch.MemberReading(raw, **{**given, **over})


def _now(reading=None, document=None):
    """What `members_now` says of GH-2, the second member of the stored record."""
    ports = make_ports()
    store(ports, None, 1)
    if document is not None:
        ports.documents.save({"id": "GH-2", **document})
    readings = {} if reading is None else {2: reading}
    return facts_of_batch.members_now(a_record(), readings, ports).get(2)


GONE = MemberNow(None, False)


@pytest.mark.parametrize("waits", [False, True])
def test_an_assessed_open_member_has_its_real_head_and_its_wait(waits):
    reading = _reading(waits=waits, head=sha("pushed"))

    assert _now(reading) == MemberNow(sha("pushed"), waits)


@pytest.mark.parametrize(
    "reading",
    [
        _reading(waits=True, facts=_merge_facts(pr_state="MERGED")),
        _reading(waits=True, facts=_merge_facts(pr_state=None)),
        _reading(waits=True, head=None, facts=None),
        _reading(waits=True, held=True),
    ],
    ids=["merged", "unreadable pull request", "not assessed", "held by the stack"],
)
def test_a_member_with_no_head_to_say_waits_on_nobody(reading):
    assert _now(reading) == GONE


@pytest.mark.parametrize(
    "document",
    [PULL, {"closed_at": "2026-12-30T00:00:00+00:00"}, None],
    ids=["has a pull request", "closed", "no document"],
)
def test_a_member_the_round_did_not_collect_stays(document):
    assert _now(document=document) == GONE


def test_a_member_whose_document_does_not_load_stays():
    ports = make_ports()

    def broken(task_id: str):
        raise ValueError(task_id)

    ports.documents.load = broken

    assert facts_of_batch.members_now(a_record(), {}, ports) == {1: GONE, 2: GONE}


def test_a_member_abandoned_or_never_delivered_is_left_out():
    assert _now(_reading(abandoned=True, head=None, facts=None)) is None
    assert _now(document={"status": "in_progress"}) is None


PARENT = StackParent(issue=7, task_id="GH-7", head=sha("parent"), started_at=NOW.isoformat())
STACKED = {**PULL, "stack_parent": dict(PARENT)}
PARENT_UNMERGED = StackFacts(PARENT, "open", False, True)
REFUSED_FOR_PARENT = MergeDecision("refuse", "stack_parent_unmerged")


def _facts_of(reading, workspace: MemoryWorkspace | None = None):
    workspace = workspace or MemoryWorkspace()
    return facts_of_batch.batch_facts({2: reading}, workspace, MASTER, NOW)[2]


def test_an_assessed_member_is_transcribed():
    workspace = MemoryWorkspace()
    workspace.touched_by[(MASTER, sha("head 2"))] = ("a.py",)
    raw = {**PULL, "batch_spent": {"head": sha("x"), "batch_id": "b", "cause": "red"}}

    facts = _facts_of(_reading(raw, decision=MergeDecision("merge", None)), workspace)

    assert facts.head == sha("head 2")
    assert facts.paths == frozenset({"a.py"})
    assert facts.decision == "merge"
    assert facts.stack == "upstream"
    assert facts.spent == BatchSpent(sha("x"), "b", "red")
    assert not facts.regeneration_unsettled


def test_the_paths_the_member_carries_are_not_read_again():
    workspace = MemoryWorkspace()
    member = _member(paths=frozenset({"b.py"}))

    assert _facts_of(_reading(member=member), workspace).paths == frozenset({"b.py"})
    assert workspace.touched_reads == []


def test_paths_git_cannot_say_are_unread():
    workspace = MemoryWorkspace()
    workspace.touched_error = "no such commit"

    assert _facts_of(_reading(), workspace).paths is None


def test_a_member_not_assessed_has_nothing_to_batch():
    facts = _facts_of(_reading(head=None, facts=None))

    assert (facts.head, facts.paths, facts.decision) == (None, None, None)


def _stacked_reading(**over):
    facts = _merge_facts(stack=PARENT_UNMERGED, **over)
    return _reading(STACKED, facts=facts, decision=REFUSED_FOR_PARENT)


def test_a_follower_refused_for_its_parent_is_judged_again_as_unstacked():
    facts = _facts_of(_stacked_reading())

    assert (facts.decision, facts.stack) == ("merge", ParentUnmerged(7))


def test_a_stacked_follower_under_a_ci_gate_stays_out():
    """Its CI was never read, so the second judgement is a `wait`."""
    assert _facts_of(_stacked_reading(ci_required=("test",))).decision is None


def test_any_other_refusal_gives_no_decision():
    reading = replace(_stacked_reading(), decision=MergeDecision("refuse", "stack_restack_due"))

    assert _facts_of(reading).decision is None


def test_a_merge_in_backoff_gives_no_decision():
    refusal = {
        "reason": "ci_untrusted_no_dispatch",
        "head": sha("head 2"),
        "master": MASTER,
        "at": NOW.isoformat(),
    }
    reading = _reading({**PULL, "merge_refusal": refusal}, decision=MergeDecision("merge", None))

    assert _facts_of(reading).decision is None


@pytest.mark.parametrize(
    ("stack", "position"),
    [
        (None, "unread"),
        (StackFacts(PARENT, "unknown", None, None), "unread"),
        (StackFacts(None, "unknown", None, None), "unread"),
        (StackFacts(PARENT, "open", True, None), "unread"),
        (StackFacts(PARENT, "closed", True, True), "upstream"),
        (PARENT_UNMERGED, ParentUnmerged(7)),
    ],
    ids=["absent", "not read", "unreadable record", "ancestry unread", "landed", "unmerged"],
)
def test_a_stacked_member_stands_where_it_was_read(stack, position):
    reading = _reading(STACKED, facts=_merge_facts(stack=stack))

    assert _facts_of(reading).stack == position


@pytest.mark.parametrize("lane", [False, True], ids=["head", "conflict lane"])
def test_a_regeneration_cut_after_its_push_is_unsettled(lane):
    entry: dict[str, object] = {"head": sha("old"), "step": "regenerate_master"}
    raw = {
        **PULL,
        "landing": [conflict_lane_entry(entry) if lane else entry],
        "reintegrations": [{"mode": "mechanical", "regeneration": sha("head 2")}],
    }

    assert _facts_of(_reading(raw)).regeneration_unsettled


def test_the_stored_records_are_the_readable_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    ports = make_ports()
    store(ports, a_record(), 1, 2, 3)
    ports.documents.record_closure("GH-2", {"merge_batch": {"id": "half a record"}})
    ports.documents.record_closure("GH-3", {"merge_batch": {"id": "whatever"}})
    seen = snapshot(ports)
    load = ports.documents.load

    def broken(task_id: str):
        if task_id == "GH-3":
            raise ValueError("opaque")
        return load(task_id)

    monkeypatch.setattr(ports.documents, "load", broken)

    assert facts_of_batch.stored_records(ports, seen, True) == (a_record(),)


def test_with_the_key_off_no_document_is_loaded(monkeypatch: pytest.MonkeyPatch) -> None:
    ports = make_ports()
    store(ports, a_record(), 1)
    seen = snapshot(ports)

    def refused(task_id: str):
        raise AssertionError(f"loaded {task_id}")

    monkeypatch.setattr(ports.documents, "load", refused)

    assert facts_of_batch.stored_records(ports, seen, False) == ()
