"""The round of a landing batch in three steps (ADR-0121, GH-1690): `read` before the registry
lock, `decide` inside it and `launch` after it. `poll_batch` calls them from the poller.

`domain/landing_batch` judges; this module reads facts and applies its patches. The one record it
builds itself is the initial one, saved before anything is published."""

from __future__ import annotations

import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, assert_never

from agentic.shared.configuration import Configuration

from ..domain import rules
from ..domain.ci_push import scrub
from ..domain.landing_batch import (
    Base,
    Batch,
    BatchCause,
    BatchFacts,
    BatchPatch,
    BatchVerdict,
    Dissolved,
    MemberNow,
    Merge,
    MergeBatch,
    MergedTree,
    RoundFacts,
    Running,
    candidates,
    compose,
    health_for_compose,
    latest_green_tree,
    next_probe,
    next_record,
    parse_batch_green,
    parse_merge_batch,
    serialize_merge_batch,
)
from ..domain.landing_order import Member, Order
from ..domain.merge_trust import MasterHealth
from ..domain.presubmit import CiDispatch
from . import ci_push
from .landing_batch_verdict import BatchRead, read_batch, stored_batch
from .ports import (
    BatchGit,
    GitError,
    LiveSnapshot,
    LockHeld,
    MergeStepClean,
    MergeStepConflict,
    MergeStepUnread,
    Ports,
    RunLock,
)

MERGE_STEPS_PER_ROUND = 8
"""The most `merge_step` calls of one round: they run under the registry lock."""

HEAD_FETCHES_PER_ROUND = 8
"""The most missing heads one round fetches."""


@dataclass(frozen=True)
class ComposeFacts:
    """What the caller read to compose with: `allowed` is whether it lets this round compose,
    `order`, `queue` and `facts` are `landing_batch.candidates`' and `health` is master's."""

    allowed: bool
    order: Order
    queue: tuple[Member, ...]
    facts: Mapping[int, BatchFacts]
    health: MasterHealth | None


@dataclass(frozen=True)
class Launch:
    """A batch whose initial record was saved in this round, and how to start its run."""

    owner_task_id: str
    record: MergeBatch
    dispatch: CiDispatch


@dataclass(frozen=True)
class DissolvedBatch:
    """A batch this round dissolved: its owner issue and why."""

    owner: int
    cause: BatchCause


@dataclass(frozen=True)
class Decision:
    """`holds`: the issues of the live batch; `missing`: the heads to fetch after the lock;
    `dissolved`: the stored batch this round dissolved, only once its patches were written."""

    holds: tuple[int, ...] = ()
    launch: Launch | None = None
    missing: tuple[str, ...] = ()
    dissolved: DissolvedBatch | None = None


@dataclass(frozen=True)
class Launched:
    """`dissolved`: the batch could not be started and its record was resolved in this round.
    `failed`: it could not be started, resolved or not."""

    dissolved: bool = False
    failed: bool = False


def read(
    *,
    ports: Ports,
    git: BatchGit,
    cfg: Configuration,
    snapshot: LiveSnapshot,
    key: bool,
    dry: bool,
    ended_owners: Collection[int],
) -> BatchRead:
    """Before the registry lock; may use the network. `key` is the stack switch `merge_batch` at
    the caller's tip. `ended_owners` are the owner issues whose merge child had already ended:
    they are taken before this call fetches master, so a child that merged is never read as
    stopped."""
    return read_batch(
        ports=ports,
        git=git,
        cfg=cfg,
        snapshot=snapshot,
        key=key,
        dry=dry,
        ended_owners=ended_owners,
    )


def decide(
    seen: BatchRead,
    *,
    ports: Ports,
    git: BatchGit,
    lock: RunLock,
    snapshot: LiveSnapshot,
    members: Mapping[int, MemberNow],
    composing: ComposeFacts,
    dry: bool,
    starts_nothing: bool,
) -> Decision:
    """The caller holds `registry.exclusive()`: local git and documents only. Whatever is remote
    comes from `seen`; `snapshot` is the corpus as it is now.

    Member facts contract: `members` has every member the caller knows. A merged or unreadable
    member stays in it as `MemberNow(head=None, waits_on_human=False)`. A member is left out
    only on positive evidence that it neither merged nor has an open pull request.

    A `dry` or `starts_nothing` round writes nothing and returns only the holds."""
    stored = stored_batch(ports, snapshot)
    writes = not (dry or starts_nothing)
    if stored.record is not None:
        return _resolve_stored(seen, stored.record, members, ports, lock, writes)
    blocked = stored.unreadable or seen.unreadable_owner or not composing.allowed or not seen.key
    if blocked or not seen.ci_names or seen.dispatch is None:
        return Decision()
    if seen.master_sha is None or seen.master_tree is None:
        return Decision()
    base = Base(seen.master_sha, seen.master_tree)
    batch, head, missing = _walk_row(git, base, composing, _green_tree(ports, snapshot))
    if batch is None:
        return Decision(missing=missing if writes else ())
    holds = tuple(m.issue for m in batch.members)
    if not writes:
        return Decision(holds=holds)
    owner = ports.inbox.task_id(holds[0])
    record = MergeBatch(
        id=head,
        base=batch.base,
        members=batch.members,
        prefix_trees=batch.prefix_trees,
        ci_ref=rules.ci_dispatch_ref(rules.batch_dispatch_id(owner)),
        run_id=None,
        runs=1,
        at=datetime.fromisoformat(ports.now()),
    )
    initial = BatchPatch(merge_batch=serialize_merge_batch(record))
    if not _write(ports, lock, {holds[0]: initial}, holds[0]):
        return Decision(missing=missing)
    return Decision(holds, Launch(owner, record, seen.dispatch), missing)


def _resolve_stored(
    seen: BatchRead,
    record: MergeBatch,
    members: Mapping[int, MemberNow],
    ports: Ports,
    lock: RunLock,
    writes: bool,
) -> Decision:
    """Apply `next_record` to the stored batch: the holds it leaves, or what it dissolved."""
    owner = record.members[0].issue
    judged = (seen.owner, seen.record_id) == (owner, record.id)
    verdict: BatchVerdict = seen.verdict if judged else "pending"
    facts = RoundFacts(
        verdict=verdict,
        key=seen.key,
        master_tree=seen.master_tree,
        members=members,
        merge_ended=judged and seen.merge_ended,
        now=datetime.fromisoformat(ports.now()),
    )
    outcome = next_record(record, facts)
    # A failed write changes no hold: the record stays and the next round repeats it.
    written = writes and _write(ports, lock, outcome.patches, owner)
    match outcome:
        case Dissolved():
            return Decision(dissolved=DissolvedBatch(owner, outcome.cause) if written else None)
        case Running() | Merge():
            return Decision(holds=tuple(m.issue for m in record.members))
        case _ as unreachable:
            assert_never(unreachable)


def launch(
    decision: Decision,
    *,
    ports: Ports,
    git: BatchGit,
    lock: RunLock,
    log: Callable[[str], None],
    sleep: Callable[[float], None] = time.sleep,
) -> Launched:
    """After the registry lock; may use the network. It starts only the batch this round saved,
    once: no later round reruns or republishes it. Then it fetches the missing heads."""
    dissolved = failed = False
    if decision.launch is not None and not _start(decision.launch, ports, git, log, sleep):
        failed = True
        dissolved = _cancel(decision.launch, ports, lock)
    for head in decision.missing[:HEAD_FETCHES_PER_ROUND]:
        if not git.fetch_commit(head):
            break
    return Launched(dissolved, failed)


def _start(
    batch: Launch,
    ports: Ports,
    git: BatchGit,
    log: Callable[[str], None],
    sleep: Callable[[float], None],
) -> bool:
    """Publish the batch head and dispatch its one run; `False`: one of the two failed."""
    head = batch.record.id
    try:
        ci_push.publish_with_retry(
            lambda: git.publish_batch(batch.owner_task_id, head), sleep=sleep
        )
    except GitError as exc:
        # Git's words reach the log only through `scrub`.
        said = scrub(exc.stderr or str(exc))
        log(f"agentic: merge batch: {batch.owner_task_id}: could not publish: " + said)
        return False
    dispatch = batch.dispatch
    refused = ports.tracker.dispatch_ci(dispatch.workflow, "", {dispatch.sha_input: head})
    if refused is not None:
        log(f"agentic: merge batch: {batch.owner_task_id}: CI dispatch: {refused.cause}")
    return refused is None


def _cancel(batch: Launch, ports: Ports, lock: RunLock) -> bool:
    """Resolve the record of a batch that did not start, if it is still the stored one."""
    try:
        loaded = ports.documents.load(batch.owner_task_id) or {}
    except (OSError, ValueError):
        return False
    record = parse_merge_batch(loaded.get("merge_batch"))
    if record is None or record.id != batch.record.id:
        return False
    facts = RoundFacts(
        verdict="cancelled",
        key=True,
        master_tree=record.base.tree,
        members={m.issue: MemberNow(m.head, False) for m in record.members},
        merge_ended=False,
        now=datetime.fromisoformat(ports.now()),
    )
    outcome = next_record(record, facts)
    return _write(ports, lock, outcome.patches, record.members[0].issue)


def _green_tree(ports: Ports, snapshot: LiveSnapshot) -> str | None:
    """The last prefix tree of the newest green batch the corpus records."""
    found = []
    for task_id in snapshot.ids_with("batch_green"):
        try:
            loaded = ports.documents.load(task_id) or {}
        except (OSError, ValueError):
            continue
        found.append(parse_batch_green(loaded.get("batch_green")))
    return latest_green_tree(found)


def _walk_row(
    git: BatchGit, base: Base, known: ComposeFacts, green_tree: str | None
) -> tuple[Batch | None, str, tuple[str, ...]]:
    """The batch of the row, the merge commit of its last member and the heads the object
    database lacks. A missing head spends none of the merges. Only called with the key on.

    With master not green nothing can compose, so it merges nothing and reports no head."""
    green = health_for_compose(known.health, base.sha, base.tree, green_tree)
    if not green:
        return None, "", ()
    row = candidates(known.order, known.queue, known.facts, True)
    merged: dict[tuple[tuple[int, ...], int], MergedTree | Literal["conflict", "unread"]] = {}
    commits: dict[tuple[int, ...], str] = {(): base.sha}
    missing: list[str] = []
    merges = 0
    while (probe := next_probe(row, base, merged)) is not None:
        position = [c.issue for c in row].index(probe.issue)
        head = row[position].head
        at = (probe.prefix, probe.issue)
        if git.tree_of(head) is None:
            missing.append(head)
            merged[at] = "unread"
            continue
        if merges == MERGE_STEPS_PER_ROUND:
            row = row[:position]
            continue
        merges += 1
        step = git.merge_step(commits[probe.prefix], head)
        match step:
            case MergeStepClean():
                merged[at] = MergedTree(step.tree)
                commits[(*probe.prefix, probe.issue)] = step.commit
            case MergeStepConflict():
                merged[at] = "conflict"
            case MergeStepUnread():
                merged[at] = "unread"
            case _ as unreachable:
                assert_never(unreachable)
    batch = compose(row, base, merged, green)
    last = "" if batch is None else commits[tuple(m.issue for m in batch.members)]
    return batch, last, tuple(missing)


def _write(
    ports: Ports, lock: RunLock, batch_patches: Mapping[int, BatchPatch], owner: int
) -> bool:
    """Each document under its own task's lock, the owner's last, so its record outlives a
    partial failure. `False`: it stopped at a held lock or a failed write."""
    for issue in sorted(batch_patches, key=lambda each: each == owner):
        task_id = ports.inbox.task_id(issue)
        try:
            lock.acquire(task_id, "merge_batch")
        except (LockHeld, OSError):
            return False
        try:
            ports.documents.record_closure(task_id, batch_patches[issue])
        except (OSError, ValueError):
            return False
        finally:
            lock.release(task_id)
    return True
