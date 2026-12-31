"""The readings of a poller round turned into the facts of a landing batch (ADR-0121, GH-1691):
`batch_facts` to compose one and `members_now` to judge the stored one. `domain/landing_batch`
judges; this module transcribes. The poller fills a `Collector`, `None` with the key off.
`stored_records` loads the records a hold reads, for the poller and the slice landing.

Local git and documents only: its callers hold the registry lock."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime

from ..domain import exempt_queue, landing, landing_order, rules, stacking
from ..domain.landing_batch import (
    BatchFacts,
    BatchStack,
    MemberNow,
    MergeBatch,
    ParentUnmerged,
    parse_batch_spent,
    parse_merge_batch,
)
from .ports import GitError, LiveSnapshot, Ports, Workspace


def stored_records(ports: Ports, snapshot: LiveSnapshot, key: bool) -> tuple[MergeBatch, ...]:
    """The `merge_batch` records the corpus holds, closed documents included, for a hold: a
    document that cannot be loaded and an unreadable record are skipped. With the key off nothing
    is loaded."""
    if not key:
        return ()
    found = []
    for task_id in snapshot.ids_with("merge_batch"):
        try:
            document = ports.documents.load(task_id) or {}
        # A broken document raises what its parser does, YAML's errors among them, which this
        # layer may not name.
        except Exception:
            continue
        record = parse_merge_batch(document.get("merge_batch"))
        if record is not None:
            found.append(record)
    return tuple(found)


@dataclass(frozen=True)
class MemberReading:
    """One member the round looked at. `facts` are the `MergeFacts` the decision was taken on
    before CI was read, `decision` that round's decision and `abandoned` that its pull request
    read closed unmerged (no `member` then). A member that was not assessed (busy, locked,
    `StackUnreadable`) has no head, no facts and no decision."""

    raw: Mapping[str, object]
    member: landing_order.Member | None = None
    head: str | None = None
    facts: rules.MergeFacts | None = None
    decision: rules.MergeDecision | None = None
    abandoned: bool = False


@dataclass
class Collector:
    """What the poller round read, by issue, with its landing order and queue."""

    readings: dict[int, MemberReading] = field(default_factory=dict)
    order: landing_order.Order = landing_order.Order(None, ())
    queue: tuple[landing_order.Member, ...] = ()


def batch_facts(
    readings: Mapping[int, MemberReading], workspace: Workspace, master: str, now: datetime
) -> dict[int, BatchFacts]:
    """What `landing_batch.candidates` reads of each member, on `master`."""
    return {issue: _facts(reading, workspace, master, now) for issue, reading in readings.items()}


def _facts(reading: MemberReading, workspace: Workspace, master: str, now: datetime) -> BatchFacts:
    head = reading.head
    return BatchFacts(
        head=head,
        paths=_paths(reading, workspace, master),
        regeneration_unsettled=_unsettled(reading.raw, head),
        spent=parse_batch_spent(reading.raw.get("batch_spent")),
        decision=_decision(reading, master, now),
        stack=_stack(reading),
    )


def _paths(reading: MemberReading, workspace: Workspace, master: str) -> frozenset[str] | None:
    if reading.head is None:
        return None
    if reading.member is not None and reading.member.paths is not None:
        return reading.member.paths
    try:
        return frozenset(workspace.touched_paths(master, reading.head))
    except GitError:
        return None


def _unsettled(raw: Mapping[str, object], head: str | None) -> bool:
    """A regeneration cut after its push, on the head's entries or on the conflict lane's."""
    rows = raw.get("reintegrations")
    if not isinstance(rows, list):
        return False
    return any(
        landing.regeneration_unsettled(entries, rows, head, lane=lane)
        for lane, entries in (
            (False, rules.live_landing(raw)),
            (True, rules.live_lane_landing(raw)),
        )
    )


def _decision(
    reading: MemberReading, master: str, now: datetime
) -> landing_order.LaneDecision | None:
    """The member's decision when it may merge beside the Cabeza. A refusal for its unmerged
    parent is judged again as unstacked, because the batch lands the parent first; the facts were
    taken before CI was read, so under a CI gate that answers `wait`."""
    decision, facts = reading.decision, reading.facts
    if decision is None or facts is None:
        return None
    refusal = reading.raw.get("merge_refusal")
    if isinstance(refusal, Mapping) and exempt_queue.backed_off(refusal, reading.head, master, now):
        return None
    if (decision.kind, decision.reason) == ("refuse", "stack_parent_unmerged"):
        decision = rules.auto_merge_decision(replace(facts, stack=None))
    return landing_order.lane_decision_of(decision.kind, decision.reason)


def _stack(reading: MemberReading) -> BatchStack:
    """Where the member stands, only as far as its stack facts were read."""
    if not stacking.stacked(reading.raw):
        return "upstream"
    stack = reading.facts.stack if reading.facts is not None else None
    if stack is None or stack.record is None:
        return "unread"
    if stack.parent_in_upstream is False:
        return ParentUnmerged(stack.record["issue"])
    if stack.parent_in_upstream is True and stack.child_has_parent is not None:
        return "upstream"
    return "unread"


def members_now(
    record: MergeBatch, readings: Mapping[int, MemberReading], ports: Ports
) -> dict[int, MemberNow]:
    """What is true now of each member of the stored `record`. A member is left out only when it
    neither merged nor has an open pull request; any doubt keeps it with no head."""
    found = {}
    for member in record.members:
        reading = readings.get(member.issue)
        now = _collected(reading) if reading is not None else _uncollected(member.issue, ports)
        if now is not None:
            found[member.issue] = now
    return found


def _collected(reading: MemberReading) -> MemberNow | None:
    if reading.abandoned:
        return None
    member, facts = reading.member, reading.facts
    if (
        member is None
        or member.stack_held
        or facts is None
        or facts.pr_state != "OPEN"
        or reading.head is None
    ):
        return MemberNow(None, False)
    return MemberNow(reading.head, member.waits_on_human)


def _uncollected(issue: int, ports: Ports) -> MemberNow | None:
    """A member the round did not collect: gone only when its document loads and says it was
    never closed and has no pull request."""
    try:
        raw = ports.documents.load(ports.inbox.task_id(issue))
    except (OSError, ValueError):
        raw = None
    if raw is not None and not (raw.get("pull_request") or raw.get("closed_at")):
        return None
    return MemberNow(None, False)
