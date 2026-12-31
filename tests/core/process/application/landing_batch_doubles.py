"""The doubles of the landing batch round tests: a `BatchGit` over scripted answers, a lock that
can refuse and the documents of a stored batch."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta

from agentic.core.process.application import landing_batch_round
from agentic.core.process.application.ports import (
    LiveDocument,
    LiveSnapshot,
    LockHeld,
    LockRecord,
    MergeStep,
    MergeStepClean,
    Ports,
    Upstream,
)
from agentic.core.process.domain.ci import CiCheck, DispatchedRun
from agentic.core.process.domain.document import Summary
from agentic.core.process.domain.landing_batch import (
    Base,
    BatchFacts,
    BatchMember,
    MemberNow,
    MergeBatch,
    serialize_merge_batch,
)
from agentic.core.process.domain.landing_order import Member, Order
from agentic.core.process.domain.merge_trust import MasterHealth
from agentic.core.process.domain.presubmit import CiDispatch
from agentic.shared.configuration import Configuration
from tests.fakes import (
    MemoryDocuments,
    MemoryStack,
    MemoryTracker,
    MemoryWorkspace,
    memory_ports,
)

NOW = datetime.fromisoformat("2026-12-30T12:00:00+00:00")
DISPATCH = CiDispatch("ci.yml", "sha")
CFG = Configuration(product_dir="/product")


def sha(label: object) -> str:
    return hashlib.sha1(str(label).encode()).hexdigest()


MASTER, MASTER_TREE = sha("master"), sha("master tree")
BATCH_ID = sha("batch head")


class FakeBatchGit:
    """Every commit is present unless listed in `absent`; a merge is clean unless scripted by its
    member head."""

    def __init__(self, calls: list[str] | None = None) -> None:
        self.calls = [] if calls is None else calls
        self.trees = {MASTER: MASTER_TREE}
        self.absent: set[str] = set()
        self.fetchable: set[str] = set()
        self.scripted: dict[str, MergeStep] = {}
        self.merges: list[tuple[str, str]] = []
        self.fetched: list[str] = []
        self.published: list[tuple[str, str]] = []
        self.publish_error: Exception | None = None

    def merge_step(self, base_commit: str, head: str) -> MergeStep:
        self.merges.append((base_commit, head))
        clean = MergeStepClean(sha(("tree", base_commit, head)), sha(("commit", base_commit, head)))
        return self.scripted.get(head, clean)

    def tree_of(self, commit: str) -> str | None:
        self.calls.append("tree_of")
        return None if commit in self.absent else self.trees.get(commit, sha(("of", commit)))

    def fetch_commit(self, sha: str) -> bool:
        self.fetched.append(sha)
        if sha not in self.fetchable:
            return False
        self.absent.discard(sha)
        return True

    def publish_batch(self, owner_task_id: str, sha: str) -> None:
        self.calls.append("publish")
        if self.publish_error is not None:
            raise self.publish_error
        self.published.append((owner_task_id, sha))


class FakeLock:
    def __init__(self, held: tuple[str, ...] = ()) -> None:
        self.held = set(held)
        self.taken: list[str] = []

    def acquire(self, task_id: str, command: str) -> LockRecord | None:
        if task_id in self.held:
            raise LockHeld(LockRecord(1, "host", "2026-12-30", command), "held")
        self.taken.append(task_id)
        return None

    def release(self, task_id: str) -> None:
        self.taken.remove(task_id)


class CallWorkspace(MemoryWorkspace):
    def __init__(self, calls: list[str]) -> None:
        super().__init__()
        self.calls = calls
        self.upstream_answer = Upstream("origin/master", MASTER, None)

    def upstream(self) -> Upstream:
        self.calls.append("upstream")
        return super().upstream()


def make_ports(
    calls: list[str] | None = None,
    *,
    documents: MemoryDocuments | None = None,
    stack: MemoryStack | None = None,
    tracker: MemoryTracker | None = None,
) -> Ports:
    return memory_ports(
        documents=documents or MemoryDocuments(),
        workspace=CallWorkspace([] if calls is None else calls),
        stack=stack or a_stack(),
        tracker=tracker or MemoryTracker(),
        now=NOW.isoformat,
    )


def a_stack(
    names: tuple[str, ...] = ("test",), dispatch: CiDispatch | None = DISPATCH
) -> MemoryStack:
    stack = MemoryStack(ci=names)
    stack.declared_ci_dispatch = dispatch
    return stack


def snapshot(ports: Ports) -> LiveSnapshot:
    found = []
    for task_id in ports.documents.ids():
        try:
            keys = frozenset(k for k, v in (ports.documents.load(task_id) or {}).items() if v)
            opaque = False
        except ValueError:
            keys, opaque = frozenset(), True
        found.append(LiveDocument(task_id, Summary(False, opaque, keys, None, False)))
    return LiveSnapshot(tuple(found))


def a_record(*, green: bool = False, age_s: float = 600, batch_id: str = BATCH_ID) -> MergeBatch:
    """A stored batch of GH-1 and GH-2 on `MASTER`."""
    return MergeBatch(
        id=batch_id,
        base=Base(MASTER, MASTER_TREE),
        members=(BatchMember(1, sha("head 1")), BatchMember(2, sha("head 2"))),
        prefix_trees=(sha("prefix 1"), sha("prefix 2")),
        ci_ref="refs/agentic-ci-dispatch/batch-GH-1",
        run_id=None,
        runs=1,
        at=NOW - timedelta(seconds=age_s),
        green_at=NOW - timedelta(seconds=60) if green else None,
    )


def store(ports: Ports, record: MergeBatch | None, *issues: int) -> None:
    """A document for each of GH-`issues`, and `record` in its owner's."""
    for issue in issues:
        ports.documents.save({"id": f"GH-{issue}"})
    if record is not None:
        owner = f"GH-{record.members[0].issue}"
        ports.documents.record_closure(owner, {"merge_batch": serialize_merge_batch(record)})


def run(
    conclusion: str = "SUCCESS",
    *,
    job: str = "test",
    status: str = "completed",
    step: str | None = None,
) -> DispatchedRun:
    check = CiCheck(job, status.upper(), conclusion, "", step)
    return DispatchedRun(
        7, "workflow_dispatch", f"ci {BATCH_ID}", status, NOW.isoformat(), "", (check,)
    )


def compose_facts(size: int = 2, *, allowed: bool = True) -> landing_batch_round.ComposeFacts:
    """GH-1..GH-`size` ready to batch on a green master, GH-1 the Cabeza."""
    issues = range(1, size + 1)
    return landing_batch_round.ComposeFacts(
        allowed=allowed,
        order=Order(1, ()),
        queue=tuple(Member(i, NOW + timedelta(seconds=i), False, False) for i in issues),
        facts={
            i: BatchFacts(sha(f"head {i}"), frozenset({f"f{i}"}), False, None, "merge", "upstream")
            for i in issues
        },
        health=MasterHealth(MASTER, NOW, "green", None),
    )


def members_now(*gone: int) -> dict[int, MemberNow]:
    """GH-1 and GH-2 at the heads of `a_record`; those in `gone` merged."""
    return {i: MemberNow(None if i in gone else sha(f"head {i}"), False) for i in (1, 2)}


def a_round(
    ports: Ports,
    git: FakeBatchGit,
    lock: FakeLock | None = None,
    *,
    seen: landing_batch_round.BatchRead | None = None,
    compose: landing_batch_round.ComposeFacts | None = None,
    members: dict[int, MemberNow] | None = None,
    ended: tuple[int, ...] = (),
    on: bool = True,
    dry: bool = False,
    starts_nothing: bool = False,
) -> landing_batch_round.Decision:
    """`read`, unless `seen` was read before, and `decide`."""
    if seen is None:
        seen = landing_batch_round.read(
            ports=ports,
            git=git,
            cfg=CFG,
            snapshot=snapshot(ports),
            key=on,
            dry=dry,
            ended_owners=ended,
        )
    return landing_batch_round.decide(
        seen,
        ports=ports,
        git=git,
        lock=lock or FakeLock(),
        snapshot=snapshot(ports),
        members=members_now() if members is None else members,
        composing=compose or compose_facts(),
        dry=dry,
        starts_nothing=starts_nothing,
    )


def stored(ports: Ports, issue: int, key_name: str = "merge_batch") -> object:
    return (ports.documents.load(f"GH-{issue}") or {}).get(key_name)
