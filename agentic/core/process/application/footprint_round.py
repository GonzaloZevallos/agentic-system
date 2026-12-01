"""The pre-lock reads of footprint admission (GH-1230, GH-1290): what one poll round needs to
know, read before the run lock is taken, so the decision (`assemble`, GH-1292) is pure.

`read_round` reads the four stack keys at the fetched upstream tip, the task documents under
`.agentic/tasks` and, per task in flight, the paths its recorded heads changed against that
tip (`Workspace.changed_paths`: three dots, from the merge-base, so a head that synced master
contributes only its own paths). It takes no tracker and makes no gh call: the issues come in
as `open_refs`, the one read of the round. It writes nothing: no document, label or tracker.

Every path is returned exactly as read. Cleaning, the generated and `footprint_ignore` globs
and the union with the running tasks are `assemble`'s. Heads are only the shas a document
records (an integration unit's or a subtask's `reviewed_head`): a branch name is never
resolved, and unreviewed work and uncommitted work are never read.

`FootprintStack` copies the signatures of the three keys from the #1254 branch
(`origin/agentic/GH-1254`, commit 443dc538779016d7f16aad69432ef58168aed091, `ports.py`), and
`generated` and `docs` from the `Stack` port on master; no adapter is imported."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Literal, Protocol, get_args, get_type_hints

from ..domain import footprint
from ..domain.docs import Docs
from ..domain.landing import IssueRef
from ..domain.task import INTEGRATION, FinishedPatch
from .ports import GitError

FOOTPRINT_DOCS_MAX = 40
FOOTPRINT_DIFFS_MAX = 40

# The statuses of a task that finished with no delivery, as `rules.finished` writes them.
_FINISHED: frozenset[str] = frozenset(get_args(get_type_hints(FinishedPatch)["status"]))

DiffKey = tuple[str, str]


class FootprintCause(StrEnum):
    """Why a round's footprints are incomplete: the closed set of notes `RoundFootprints`
    carries. `admission_refused` is defined here and produced by `assemble`, not by the reads."""

    REFS_CUT = "refs_cut"
    REFS_UNREAD = "refs_unread"
    DOC_UNREADABLE = "doc_unreadable"
    DIFF_UNREADABLE = "diff_unreadable"
    DOCS_CAPPED = "docs_capped"
    DIFFS_CAPPED = "diffs_capped"
    STACK_UNREADABLE = "stack_unreadable"
    ADMISSION_REFUSED = "admission_refused"


class FootprintStack(Protocol):
    """The stack keys footprint admission reads, each as the commit `revision` declares it.
    The three footprint keys are the #1254 signatures; `generated` is the `Stack` port's."""

    def hotspots(self, revision: str) -> tuple[str, ...]: ...

    def footprint_ignore(self, revision: str) -> tuple[str, ...]: ...

    def footprint_admission(self, revision: str) -> bool: ...

    def generated(self, revision: str) -> tuple[str, ...]: ...

    def docs(self, revision: str) -> Docs | None: ...


class FootprintWorkspace(Protocol):
    """The one git read of the round: `Workspace.changed_paths`. Raises `GitError`."""

    def changed_paths(self, base: str, head: str) -> tuple[str, ...]: ...


class FootprintDocuments(Protocol):
    """The task documents, read only: `TaskDocuments.ids` and `TaskDocuments.load`."""

    def ids(self) -> list[str]: ...

    def load(self, task_id: str) -> Mapping[str, object] | None: ...


@dataclass
class FootprintCarry:
    """What the poller keeps between rounds: the diffs read so far, by `(upstream_sha, head)`
    exactly as stored (shas only, never a branch name), and the keys that failed in the round
    in hand. A failure is never in `memo` and never outlives its round."""

    memo: dict[DiffKey, tuple[str, ...]] = field(default_factory=dict)
    failed: set[DiffKey] = field(default_factory=set)

    def prune(self, seen_keys: Collection[DiffKey]) -> None:
        """Keeps the successful entries whose key was seen this round; drops every failure."""
        for key in [key for key in self.memo if key not in seen_keys]:
            del self.memo[key]
        self.failed.clear()


@dataclass(frozen=True)
class StackKeys:
    """The stack's globs as read at the upstream tip; `docs_globs` are the paths of its docs block,
    which `assemble` treats as generated."""

    hotspots: tuple[str, ...]
    footprint_ignore: tuple[str, ...]
    generated: tuple[str, ...]
    docs_globs: tuple[str, ...]


@dataclass(frozen=True)
class TaskPaths:
    """The paths one task in flight holds, as read: what its recorded heads changed, its
    plan's `required_paths`, and whether its document could not be read (held as live)."""

    diff_paths: tuple[str, ...]
    required_paths: tuple[str, ...]
    forced_live: bool


@dataclass(frozen=True)
class RoundFootprints:
    """The pre-lock reads of one round, which `assemble` turns into an `Admission`. Paths are
    exactly as read. `seen_keys` is what the carry is pruned to; `None` when the round read
    nothing (admission off or the stack unreadable)."""

    admission_off: bool
    stack: StackKeys | None
    in_flight: Mapping[int, TaskPaths]
    candidates: Mapping[int, tuple[str, ...]]
    bodies: Mapping[int, tuple[str, ...] | None]
    notes: frozenset[FootprintCause]
    seen_keys: frozenset[DiffKey] | None


@dataclass(frozen=True)
class HolderFacts:
    """What the poller knows of one task in flight, to decide how it holds its footprint.
    `waits_on_human` and `pause_kind` are computed by the caller (`landing.waits_on_human`,
    `rules.pause_kind`); `labels` is None when the labels were not read (not established)."""

    running: bool = False
    forced_live: bool = False
    delivered_judged: bool = False
    waits_on_human: bool = False
    pause_kind: Literal["human", "external"] | None = None
    labels: frozenset[str] | None = None


@dataclass(frozen=True)
class _Doc:
    """The part of a document in flight the reads need."""

    heads: tuple[str, ...]
    required_paths: tuple[str, ...]


def read_round(
    carry: FootprintCarry,
    workspace: FootprintWorkspace,
    stack: FootprintStack,
    documents: FootprintDocuments,
    upstream_sha: str,
    open_refs: Sequence[IssueRef],
    refs_cut: bool,
    refs_failed: bool,
    candidates: Sequence[int],
    docs_max: int = FOOTPRINT_DOCS_MAX,
    diffs_max: int = FOOTPRINT_DIFFS_MAX,
) -> RoundFootprints:
    """The round's reads. Zero gh calls: nothing here takes a tracker. At most `diffs_max`
    `changed_paths` calls and `docs_max` candidate documents; a memo hit is free."""
    keys = _stack_keys(stack, upstream_sha)
    if keys is None:
        return _off({FootprintCause.STACK_UNREADABLE})
    if isinstance(keys, bool):
        return _off(set())
    notes: set[FootprintCause] = set()
    complete = not (refs_cut or refs_failed)
    if refs_cut:
        notes.add(FootprintCause.REFS_CUT)
    if refs_failed:
        notes.add(FootprintCause.REFS_UNREAD)
    bodies_of = _bodies_of(open_refs) if complete else {}
    queued = sorted(set(candidates))
    carry.failed.clear()
    seen: set[DiffKey] = set()
    in_flight = _in_flight(
        carry,
        workspace,
        documents,
        upstream_sha,
        set(bodies_of) if complete else None,
        set(queued),
        diffs_max,
        notes,
        seen,
    )
    required = _candidate_required(documents, queued, docs_max, notes)
    bodies = {issue: bodies_of.get(issue) for issue in (*in_flight, *queued)}
    return RoundFootprints(
        admission_off=False,
        stack=keys,
        in_flight=in_flight,
        candidates=required,
        bodies=bodies,
        notes=frozenset(notes),
        seen_keys=frozenset(seen),
    )


def _off(notes: set[FootprintCause]) -> RoundFootprints:
    """A round that reads nothing more: no document, no diff, no keys to keep."""
    return RoundFootprints(
        admission_off=True,
        stack=None,
        in_flight={},
        candidates={},
        bodies={},
        notes=frozenset(notes),
        seen_keys=None,
    )


def _stack_keys(stack: FootprintStack, revision: str) -> StackKeys | bool | None:
    """The stack's globs; `False` when the switch is off; `None` when any read raised."""
    try:
        enabled = stack.footprint_admission(revision)
        keys = StackKeys(
            hotspots=tuple(stack.hotspots(revision)),
            footprint_ignore=tuple(stack.footprint_ignore(revision)),
            generated=tuple(stack.generated(revision)),
            docs_globs=docs.paths if (docs := stack.docs(revision)) is not None else (),
        )
    except Exception:
        return None
    return keys if enabled else False


def _bodies_of(refs: Sequence[IssueRef]) -> dict[int, tuple[str, ...] | None]:
    """The body footprint of each open issue, by the number its URL ends in; an unreadable
    URL gives no entry, so no body footprint."""
    found: dict[int, tuple[str, ...] | None] = {}
    for ref in refs:
        number = footprint.issue_number(ref.url)
        if number is not None and number not in found:
            found[number] = footprint.parse_body(ref.body)
    return found


def _issue_of(task_id: str) -> int | None:
    digits = task_id.removeprefix("GH-")
    return int(digits) if task_id.startswith("GH-") and digits.isdigit() else None


def _in_flight(
    carry: FootprintCarry,
    workspace: FootprintWorkspace,
    documents: FootprintDocuments,
    upstream_sha: str,
    open_issues: set[int] | None,
    queued: set[int],
    diffs_max: int,
    notes: set[FootprintCause],
    seen: set[DiffKey],
) -> dict[int, TaskPaths]:
    """The paths of every task in flight, by issue. `open_issues` is None when the refs are
    cut or unread: then no document is dropped for being absent. A queued candidate is not in
    flight here (it holds nothing until it runs, and two candidates must not hold each other)."""
    reads = 0
    held: dict[int, TaskPaths] = {}
    numbered = sorted(
        (issue, task_id) for task_id in documents.ids() if (issue := _issue_of(task_id)) is not None
    )
    for issue, task_id in numbered:
        if issue in queued or (open_issues is not None and issue not in open_issues):
            continue
        try:
            raw = documents.load(task_id)
            doc = None if raw is None else _in_flight_doc(raw)
        except Exception:
            notes.add(FootprintCause.DOC_UNREADABLE)
            held[issue] = TaskPaths((), (), True)
            continue
        if doc is None:
            continue
        found: dict[str, None] = {}
        for head in doc.heads:
            key = (upstream_sha, head)
            seen.add(key)
            if key in carry.memo:
                found.update(dict.fromkeys(carry.memo[key]))
                continue
            if key in carry.failed:
                continue
            if reads >= diffs_max:
                notes.add(FootprintCause.DIFFS_CAPPED)
                continue
            reads += 1
            try:
                paths = tuple(workspace.changed_paths(upstream_sha, head))
            except GitError:
                carry.failed.add(key)
                notes.add(FootprintCause.DIFF_UNREADABLE)
                continue
            carry.memo[key] = paths
            found.update(dict.fromkeys(paths))
        held[issue] = TaskPaths(tuple(found), doc.required_paths, False)
    return held


def _in_flight_doc(raw: Mapping[str, object]) -> _Doc | None:
    """The reads a document in flight needs, or None when the task is over: finished with no
    delivery, closed, delivered or merged. Raises `ValueError` for a shape it cannot read."""
    if (
        raw.get("status") in _FINISHED
        or raw.get("closed_at")
        or raw.get("delivery_outcome")
        or raw.get("auto_merged_at")
        or raw.get("closed_by_slices")
    ):
        return None
    subtasks = raw.get("subtasks") or {}
    if not isinstance(subtasks, Mapping):
        raise ValueError("subtasks is not a mapping")
    order = [INTEGRATION, *(name for name in subtasks if name != INTEGRATION)]
    heads: list[str] = []
    for name in order:
        unit = subtasks.get(name)
        if unit is None:
            continue
        if not isinstance(unit, Mapping):
            raise ValueError(f"subtask {name} is not a mapping")
        head = unit.get("reviewed_head")
        if head is None:
            continue
        if not isinstance(head, str):
            raise ValueError(f"subtask {name} reviewed_head is not a string")
        if head:
            heads.append(head)
    return _Doc(tuple(dict.fromkeys(heads)), _strings(raw.get("required_paths")))


def _strings(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError("required_paths is not a list of strings")
    return tuple(value)


def _candidate_required(
    documents: FootprintDocuments, queued: list[int], docs_max: int, notes: set[FootprintCause]
) -> dict[int, tuple[str, ...]]:
    """The plan `required_paths` of the first `docs_max` queued candidates (issue order) that
    have a document; the rest keep only their body footprint."""
    found: dict[int, tuple[str, ...]] = {}
    for position, issue in enumerate(queued):
        if position >= docs_max:
            notes.add(FootprintCause.DOCS_CAPPED)
            break
        try:
            raw = documents.load(f"GH-{issue}")
            if raw is not None:
                found[issue] = _strings(raw.get("required_paths"))
        except Exception:
            notes.add(FootprintCause.DOC_UNREADABLE)
    return found


def holder_of(facts: HolderFacts) -> footprint.Holder | None:
    """How a task in flight holds its footprint, the first of these that applies: `live` when
    it is running or forced live; `landing` when a delivered PR was judged by the merge pass and
    does not wait on a human; `human` when it waits on a human, is paused for a human or carries
    `needs-human` among labels already read; `external` when paused for an external cause;
    otherwise None, which `assemble` reads as `live`. An unestablished fact (labels None, no
    pause kind) can only strengthen a hold, never make a task `human` or drop its row."""
    if facts.running or facts.forced_live:
        return "live"
    if facts.delivered_judged and not facts.waits_on_human:
        return "landing"
    if (
        facts.waits_on_human
        or facts.pause_kind == "human"
        or (facts.labels is not None and "needs-human" in facts.labels)
    ):
        return "human"
    if facts.pause_kind == "external":
        return "external"
    return None


def assemble(
    round_footprints: RoundFootprints,
    running_task_ids: Collection[str],
    holder_facts: Mapping[int, HolderFacts],
    stack_parents: Mapping[int, int],
    docs_globs: Sequence[str],
) -> tuple[footprint.Admission | None, FootprintCause | None]:
    """The round's `Admission`: the documents read pre-lock united with the running tasks of
    this product, and the candidates. Pure: no port, no I/O, no gh call; the cost is linear in
    the tasks in flight plus the candidates. Every row reaches Admission, including a running
    task that is also a candidate. Any `ValueError` from `normalise` or `Admission` gives
    `(None, ADMISSION_REFUSED)`, never an exception."""
    keys = round_footprints.stack
    if round_footprints.admission_off or keys is None:
        unreadable = FootprintCause.STACK_UNREADABLE in round_footprints.notes
        return None, FootprintCause.STACK_UNREADABLE if unreadable else None
    generated = (*keys.generated, *docs_globs)
    ignore = keys.footprint_ignore
    running = {issue for task_id in running_task_ids if (issue := _issue_of(task_id)) is not None}
    in_flight = round_footprints.in_flight
    bodies = round_footprints.bodies
    queued = round_footprints.candidates
    try:
        rows: list[tuple[int, footprint.Holder, footprint.Footprint]] = []
        for issue in sorted({*in_flight, *running}):
            held = in_flight.get(issue) or TaskPaths((), queued.get(issue, ()), False)
            paths = footprint.normalise(
                (*held.diff_paths, *held.required_paths, *(bodies.get(issue) or ())),
                generated,
                ignore,
            )
            facts = holder_facts.get(issue, HolderFacts())
            if issue in running and not facts.running:
                facts = replace(facts, running=True)
            rows.append((issue, holder_of(facts) or "live", paths))
        candidates = {
            issue: footprint.normalise(
                (*(bodies.get(issue) or ()), *queued.get(issue, ())), generated, ignore
            )
            for issue in sorted({*(bodies.keys() - in_flight.keys()), *queued})
        }
        parents = {issue: parent for issue, parent in stack_parents.items() if issue in candidates}
        admission = footprint.Admission(
            rows=rows, candidates=candidates, parents=parents, hotspots=keys.hotspots
        )
    except ValueError:
        return None, FootprintCause.ADMISSION_REFUSED
    return admission, None
