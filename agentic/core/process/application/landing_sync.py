"""The landing steps that move the pull request's head (GH-239, ADR-0048): `sync_master`
and `re_review`, and the `reopen` they and `landing_fix` share.

`sync_master` merges the upstream into the task branch in the task's worktree, never the
product checkout (ADR-0039). A clean merge of the system's own, made on a head the Tech Lead
accepted (`rules.head_reviewed`), carries the Tech Lead's verdict (`landing.review_scope`,
ADR-0089): `reviewed_head` advances, `reviewed_head_carried_from` says where it came from, a
`review_scopes` entry records the pass, and the push lets the merge gate re-run the checks and
the CI on the new head. Anything else reopens the technical stage
under the existing pull request: the reviewed unit goes back to its Developer (a conflict)
or to its review (`re_review`), the task document says so, and `agentic resume` is spawned
to run it. `deliver` re-delivers to the same pull request and closes the landing entry.

No step ends, or reopens and spawns a resume, with a merge in progress in the task
worktree (GH-267): the resume starts at `integrate`, whose fan-in merge refuses on a
`MERGE_HEAD` and aborts it, throwing the conflicted master merge away unseen. The abort is
`merges_cleared`'s, around the body of each step, and the Developer is told to run the merge
itself."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal, Protocol

from agentic.shared.configuration import Configuration

from ..domain import adr_dated, adr_numbers, conflict_lane, landing, rules, spec_delivery, stacking
from ..domain.adr_numbers import Renaming
from ..domain.docs import Docs, conflict_line
from ..domain.roles import pair_for
from ..domain.task import (
    INTEGRATION,
    CarryRefusal,
    ChangeCategory,
    ChangesRequested,
    LandingEntry,
    ReviewScopeRecord,
    ScopeCause,
    StackRestack,
    Subtask,
    TaskState,
    add_review_scopes,
    add_stack_restacks,
)
from . import docs_settlement, drawing_probe, review_scope, spec_guard
from . import resume as resuming
from .adr_collision import adr_collision
from .checkouts import Checkout, SetupFailed, task_base, task_checkout
from .landing_plan import LandingContext, all_entries
from .ports import GitError, Ports, UpstreamMerge, Workspace
from .registration import REGISTER_WAIT_S

CROSSCUT: ChangeCategory = "integration-crosscut"

GENERATE_WALL_S = 600.0
"""The wall, in seconds, of the product's `docs.generate` when a dated rename runs it (GH-611) and
the stack declares no `check_timeouts['docs']`; declared, not measured."""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def reopen(
    state: TaskState,
    units: Sequence[str],
    reason: str,
    category: ChangeCategory,
    status: Literal["returned", "delivered"],
) -> TaskState:
    """The state with the technical stage reopened under its pull request (the whole state,
    not a patch to `apply`: the reducers are folded here, so applying it again would count
    the history twice): `units` become
    `status` (`returned` with `reason` and `category` for a Developer pass, `delivered` for
    a review alone), an `integration` subtask that is not among them goes back to
    `pending`, the task is `developing`, and every unit gets a `return_history` entry
    marked `by: "landing"`. `changes_requested`, the pair's limit, is never in the patch:
    the landing is bounded by its own budgets. `pull_request` is kept."""
    subtasks = state.get("subtasks", {})
    # A name that is not a subtask of the document (a blocking record owned by nothing the
    # document knows) reopens the reviewed unit instead.
    names = [unit for unit in units if unit in subtasks]
    if not names:
        reviewed = _unit(state)
        names = [reviewed] if reviewed is not None else []
    units = names
    reopened: dict[str, Subtask] = {}
    for unit in units:
        sub = subtasks[unit]
        if status == "returned":
            reopened[unit] = {
                **sub,
                "status": status,
                "reason": reason,
                "change_category": category,
            }
        else:
            reopened[unit] = {**sub, "status": status}
    if INTEGRATION in subtasks and INTEGRATION not in units:
        reopened[INTEGRATION] = {**subtasks[INTEGRATION], "status": "pending"}
    history: list[ChangesRequested] = [
        {**rules.change_entry(pair_for(unit), category, reason), "by": "landing"} for unit in units
    ]
    return {
        **state,
        "status": "developing",
        "subtasks": {**subtasks, **reopened},
        "change_history": [*state.get("change_history", []), *history],
    }


def _state(context: LandingContext) -> TaskState | None:
    raw = context.ports.documents.load(context.task_id)
    return resuming.state_from(raw) if raw is not None else None


class HeadContext(Protocol):
    """What reading a scope needs of a landing: its ports and the head it started from."""

    @property
    def ports(self) -> Ports: ...

    @property
    def head(self) -> str: ...


class ResumeNotStarted(Exception):
    """The resume `spawn_and_mark` marked did not start (GH-1555). `spawned_at` is the
    `resume_spawned_at` it had just written (`None` when there was no entry to mark) and
    `previous` what the two mark keys held before, absent keys left out: what `put_mark_back`
    needs. `land` alone catches it, since only the lock's owner may write again. Not a
    `ValueError` nor an `OSError`, which callers on the way catch."""

    def __init__(self, reason: str, spawned_at: str | None, previous: Mapping[str, object]) -> None:
        super().__init__(reason)
        self.spawned_at, self.previous = spawned_at, dict(previous)


class ResumeContext(Protocol):
    """The part of a `LandingContext` that spawning a resume reads: `land`'s recovery branch
    has no step to hand, only the task, its ports and the spawner."""

    @property
    def task_id(self) -> str: ...

    @property
    def ports(self) -> Ports: ...

    @property
    def resume(self) -> Callable[[int], int | None] | None: ...

    @property
    def log(self) -> Callable[[str], None]: ...

    @property
    def await_resume(self) -> Callable[[str], bool] | None:
        """Waits until the resume just spawned shows in the run registry (GH-270), answering
        whether it did in time; `None` waits for nothing."""
        ...


MARK_KEYS = ("resume_spawns", "resume_spawned_at")


def spawn_and_mark(context: ResumeContext, clock: Callable[[], str] = _now) -> int | None:
    """Counts the resume on the last `landing` entry (`resume_spawns`, `resume_spawned_at`),
    spawns it and waits for it to register. The mark comes first because the spawner `land`
    passes releases the task lock before it spawns (GH-1555), and `land` writes nothing once
    it has let go. `None`, with nothing written, when nothing could spawn it (no resumer, no
    issue number); `ResumeNotStarted` when the launcher answered no pid or raised `OSError`."""
    number = context.ports.inbox.issue_of(context.task_id)
    if context.resume is None or number is None:
        context.log(f"agentic: land: {context.task_id}: reopened, nothing to resume it with")
        return None
    spawned_at, previous = _mark_spawn(context, clock)
    try:
        pid = context.resume(number)
    except OSError as exc:
        raise ResumeNotStarted(f"spawn failed: {exc}", spawned_at, previous) from exc
    context.log(f"agentic: land: {context.task_id}: reopened, resume -> pid {pid}")
    if pid is None:
        raise ResumeNotStarted("the launcher answered no pid", spawned_at, previous)
    # The land stays registered through the wait (GH-270), so a poll round in the gap between
    # this child exiting and the resume registering still counts one of the two.
    if context.await_resume is not None and not context.await_resume(context.task_id):
        context.log(
            f"agentic: land: {context.task_id}: resume pid {pid} not registered "
            f"after {REGISTER_WAIT_S:g} s"
        )
    return pid


def _mark_spawn(
    context: ResumeContext, clock: Callable[[], str]
) -> tuple[str | None, dict[str, object]]:
    """Writes the mark, answering the `resume_spawned_at` written and what the two keys held."""
    written = [
        dict(entry) for entry in all_entries(context.ports.documents.load(context.task_id) or {})
    ]
    if not written:
        return None, {}
    last = written[-1]
    previous = {key: last[key] for key in MARK_KEYS if key in last}
    spawns = last.get("resume_spawns", 0)
    spawned_at = clock()
    last["resume_spawns"] = (spawns if isinstance(spawns, int) else 0) + 1
    last["resume_spawned_at"] = spawned_at
    record_landing(context, [landing.entry_of(entry) for entry in written])
    return spawned_at, previous


def put_mark_back(ports: Ports, task_id: str, failed: ResumeNotStarted) -> None:
    """Restores the two mark keys of the last `landing` entry, so a spawn that never started
    is not counted and `landing.resume_owed` stays true; the reopening stands. Nothing is
    written when that entry no longer carries the mark `failed` wrote. The caller holds the
    task lock."""
    written = [dict(entry) for entry in all_entries(ports.documents.load(task_id) or {})]
    if not written or failed.spawned_at is None:
        return
    last = written[-1]
    if last.get("resume_spawned_at") != failed.spawned_at:
        return
    kept = {key: value for key, value in last.items() if key not in MARK_KEYS}
    written[-1] = {**kept, **failed.previous}
    ports.documents.record_closure(
        task_id, {"landing": [landing.entry_of(entry) for entry in written]}
    )


def record_landing(context: ResumeContext, written: Sequence[Mapping[str, object]]) -> None:
    """The `landing` list as the closure key `land` first wrote it: whatever re-renders the
    document, the list that stands is this one."""
    context.ports.documents.record_closure(context.task_id, {"landing": list(written)})


def _reopened(
    context: LandingContext,
    state: TaskState,
    unit: str,
    reason: str,
    status: Literal["returned", "delivered"],
) -> None:
    """Writes the reopened document -- the landing entry carrying the cost it starts from --
    and resumes the task."""
    reopened = reopen(state, [unit], reason, CROSSCUT, status)
    marked = landing.with_cost_base(
        all_entries(state),
        context.head,
        context.step.kind,
        state.get("cost_usd", 0.0),
        len(state.get("runs", [])),
        lane=context.lane,
    )
    context.ports.documents.save({**reopened, "landing": marked})
    record_landing(context, marked)
    spawn_and_mark(context)


def _unit(state: TaskState) -> str | None:
    unit = rules.reviewed_unit(state)
    return unit["id"] if unit is not None and "id" in unit else None


class Merges:
    """The merges one landing pass makes in a task worktree: every sha is remembered, so
    `merges_cleared` knows which `MERGE_HEAD` the pass itself left."""

    def __init__(self, workspace: Workspace, path: Path) -> None:
        self._workspace, self._path = workspace, path
        self.passed: set[str] = set()

    def merge_in(self, sha: str) -> UpstreamMerge:
        """Fetch `sha` and merge it into the worktree; a conflict stays in the tree until
        the `merges_cleared` block exits."""
        self.passed.add(sha)
        self._workspace.fetch_commit(sha)
        return self._workspace.merge_upstream_into(self._path, sha)


def landing_checkout(state: TaskState, cfg: Configuration, ports: Ports) -> Checkout:
    """The task's checkout for a landing step that runs without a role (GH-1248): the one place a
    step module outside this one reaches `task_checkout`, so the creator is traced here once.

    Debt (GH-1248): this hides `landing_regenerate` from `tests/test_checkout_creators.py`. Part 2b
    of GH-1229, where the lock-holding caller appears, lists the module in `ALLOWED`, adds its
    RunLock trace to the ADR-0052 addendum, calls `task_checkout` directly and deletes this."""
    return task_checkout(state, cfg, ports)


@contextmanager
def merges_cleared(
    workspace: Workspace, path: Path, owned: Callable[[str], bool]
) -> Iterator[Merges]:
    """The worktree at `path` has no merge of the landing's in progress, on the way in
    (a `MERGE_HEAD` a killed pass left, when `owned` says it is the system's) and on every
    way out (one this pass made). The only caller of `Workspace.abort_merge`: the abort is a
    property of the steps, not of each branch of them. A merge that is not the system's is
    never touched. An abort that fails raises `GitError` out of the block, so nothing
    reopens or spawns on a tree still mid-merge."""
    stale = workspace.merge_head(path)
    if stale is not None and owned(stale):
        workspace.abort_merge(path)
    merges = Merges(workspace, path)
    try:
        yield merges
    finally:
        left = workspace.merge_head(path)
        if left is not None and (left in merges.passed or owned(left)):
            workspace.abort_merge(path)


def _owned(context: LandingContext, state: TaskState) -> Callable[[str], bool]:
    """Whether a `MERGE_HEAD` is one this task's landing merged (`landing.merge_owner`)."""
    return lambda sha: (
        landing.merge_owner(sha, context.upstream.sha, context.head, all_entries(state)) == "system"
    )


def _bring_in(
    context: LandingContext, state: TaskState, checkout: Checkout, merges: Merges
) -> tuple[str, ...]:
    """The pull request's head in the task worktree, and the paths a conflict left (none for
    a clean one). A foreign push never reached the local branch; merging the head in makes
    the next push a fast-forward."""
    if context.ports.workspace.full_head(checkout.path) == context.head:
        return ()
    return merges.merge_in(context.head).conflicted


def _conflict_reason(paths: Sequence[str], source: str, docs: Docs | None = None) -> str:
    """Why the unit reopens on a merge that conflicted. The product's `docs` (read at the base)
    adds the sentence that sends a conflict in a generated file to `generate`, never a hand
    merge; without it the text is what it always was."""
    listed = ", ".join(paths)
    return (
        f"Merging {source} into the task branch conflicted in: {listed}. The merge was aborted "
        f"and the worktree is clean. In this worktree (the task checkout) run `git merge "
        f"{source}`, resolve the conflicts in {listed}, `git add` the files and commit the "
        "merge." + conflict_line(docs)
    )


def _docs(context: LandingContext, state: TaskState) -> Docs | None:
    """The product's `docs` block at the task's base, where its stack is always read."""
    return context.ports.stack.docs(task_base(state, context.ports))


def _failed_reason(what: str, failed: object, source: str) -> str:
    """A reopen reason for a step git or the setup refused: whatever merge was in progress
    was aborted, and the Developer brings `source` in itself, in the task checkout."""
    return (
        f"{what}: {failed}. Any merge in progress was aborted and the worktree is clean. In "
        f"this worktree (the task checkout) run `git merge {source}`, resolve any conflicts, "
        "`git add` the files and commit the merge."
    )


type Reopening = tuple[str, Literal["returned", "delivered"]]


def re_review(context: LandingContext) -> None:
    """A head the Tech Lead did not review (or an approval that is not one): the reviewed
    unit goes back to its review over the head as it is, never carried."""
    state = _state(context)
    unit = _unit(state) if state is not None else None
    if state is None or unit is None:
        context.log(f"agentic: land: {context.task_id}: re_review: no reviewed unit")
        return
    pending = _re_reviewed(context, state)
    # After the block: a reopen always starts from a tree with no merge in progress.
    _reopened(context, state, unit, *pending)


def _head_failed(context: LandingContext, failed: object) -> str:
    return _failed_reason("the pull request head could not be brought in", failed, context.head)


def _re_reviewed(context: LandingContext, state: TaskState) -> Reopening:
    try:
        checkout = task_checkout(state, context.cfg, context.ports)
        with merges_cleared(
            context.ports.workspace, checkout.path, _owned(context, state)
        ) as merges:
            try:
                conflicted = _bring_in(context, state, checkout, merges)
            except GitError as failed:
                return _head_failed(context, failed), "returned"
    except SetupFailed as failed:
        return _head_failed(context, failed), "returned"
    if conflicted:
        return _conflict_reason(conflicted, context.head, _docs(context, state)), "returned"
    reason = (
        f"The pull request head is {context.head}, which the Tech Lead has not reviewed "
        f"({context.step.refusal}): review it."
    )
    return reason, "delivered"


def sync_master(context: LandingContext) -> None:
    """Merge the upstream into the task branch (see the module docstring)."""
    sha = context.upstream.sha
    state = _state(context)
    unit = _unit(state) if state is not None else None
    if state is None or unit is None or sha is None:
        context.log(f"agentic: land: {context.task_id}: sync_master: nothing to sync")
        return
    pending = _synced(context, state, unit, sha)
    if pending is not None:
        _reopened(context, state, unit, *pending)


def _synced(context: LandingContext, state: TaskState, unit: str, sha: str) -> Reopening | None:
    """The sync inside `merges_cleared`: `None` when master was merged, pushed and the
    entry resolved, else why the unit reopens (the caller does it, with the tree clean)."""
    ports = context.ports
    reviewed = state["subtasks"][unit].get("reviewed_head")
    try:
        checkout = task_checkout(state, context.cfg, ports)
    except SetupFailed as failed:
        return _failed_reason(f"syncing {sha} failed", failed, sha), "returned"
    with merges_cleared(ports.workspace, checkout.path, _owned(context, state)) as merges:
        try:
            if conflicted := _bring_in(context, state, checkout, merges):
                return _conflict_reason(conflicted, context.head, _docs(context, state)), "returned"
            merged = merges.merge_in(sha)
            if not merged.clean:
                # GH-603: in `validate` docs mode a conflict in the generated paths is settled
                # from the upstream's side; the merge is concluded here when nothing else
                # conflicted, and only the other paths go to a Developer.
                docs = _docs(context, state)
                left = docs_settlement.settle_open_merge(
                    ports.workspace, checkout.path, docs, merged.conflicted, sha, master=sha
                )
                if left is None or left:
                    return _conflict_reason(left or merged.conflicted, sha, docs), "returned"
                merged = UpstreamMerge(True, (), ports.workspace.full_head(checkout.path))
        except GitError as failed:
            return _failed_reason(f"syncing {sha} failed", failed, sha), "returned"
        scope = _sync_carries(context, state, unit, reviewed, merged, checkout.path)
        if (
            scope is None
            or scope[0].scope != "carried"
            or not landing.verifier_carry_ok(scope[0], rules.carry_remit(state))
        ):
            return f"Master ({sha}) was merged into the branch; review the result as it is.", (
                "delivered"
            )
        try:
            ports.workspace.push(checkout.branch)
        except GitError as failed:
            return f"pushing the synced branch failed: {failed}", "delivered"
        try:
            contains: bool | None = ports.workspace.is_ancestor(checkout.path, sha, merged.head)
        except GitError:
            contains = None
        written = all_entries(state)
        cost = state.get("cost_usd", 0.0)
        # Defensive: a clean merge always holds its upstream; one that does not is closed
        # as unsynced, never resolved, and the verdict is not carried to it.
        if landing.sync_verdict({"step": "sync_master", "upstream": sha}, contains) != "synced":
            unsynced = landing.close_unsynced(written, _now(), cost, sha, lane=context.lane)
            rows = _restacked(context, state, written, unsynced)
            closed: TaskState = {**state, "landing": unsynced}
            if rows is not None:
                closed["stack_restacks"] = rows
            ports.documents.save(closed)
            record_landing(context, unsynced)
            context.log(f"agentic: land: {context.task_id}: sync closed, {merged.head} lacks {sha}")
            return None
        resolved = landing.resolve_open(written, _now(), cost, lane=context.lane)
        rows = _restacked(context, state, written, resolved)
        result = _carries(
            state,
            unit,
            scope[1],
            merged.head,
            holds=True,
            cause=scope[0].cause,
            ports=ports,
            master=sha,
        )
        noted = result.noting(resolved, context.lane)
        settled: TaskState = {
            **state,
            "subtasks": result.subtasks,
            "review_scopes": result.scopes,
            "landing": noted,
        }
        if rows is not None:
            settled["stack_restacks"] = rows
        ports.documents.save(settled)
        record_landing(context, noted)
        if result.carried:
            context.log(
                f"agentic: land: {context.task_id}: master synced, verdict carried to {merged.head}"
            )
        else:
            context.log(
                f"agentic: land: {context.task_id}: master synced, pushed {merged.head}"
                + result.note()
            )
    return None


def _restacked(
    context: LandingContext,
    state: TaskState,
    before: Sequence[Mapping[str, object]],
    after: Sequence[Mapping[str, object]],
) -> list[StackRestack] | None:
    """The `stack_restacks` to save with the sync that closed between `before` and `after`
    (GH-897): the existing rows plus this one, through the reducer; `None` for a document
    without `stack_parent` or an entry that is not a sync closing now, which saves no key. Both
    lists are cut to the kind this step wrote (`context.lane`) after the writer ran, so the
    entry `restack_close` compares is the one the step closed, never the other kind's (GH-1347)."""

    def mine(entries: Sequence[Mapping[str, object]]) -> list[Mapping[str, object]]:
        return [e for e in entries if conflict_lane.is_conflict_lane(e) == context.lane]

    row = landing.restack_close(mine(before), mine(after), state, stacking.stacked(state))
    if row is None:
        return None
    return add_stack_restacks(state.get("stack_restacks", []), [row])


@dataclass(frozen=True)
class Carried:
    """What `_carries` decided: the `subtasks` and `review_scopes` to store, and whether the
    verdict moved to the new head. A log or a record that says whether a review was carried
    reads `carried`, never the domain verdict alone. `refused` is why a verdict the domain
    would carry was held back (GH-1401): `spec` (the spec changed at the head) or `drawing` (the
    `drawing_checks` record does not settle on it); `None` when it carried or never could."""

    subtasks: dict[str, Subtask]
    scopes: list[ReviewScopeRecord]
    carried: bool
    refused: CarryRefusal | None = None

    def note(self) -> str:
        """The parenthesis a log line ends with when the review was not carried, naming the
        reason `refused` says."""
        if self.refused == "spec":
            return " (spec changed, review not carried)"
        if self.refused == "drawing":
            return " (drawing record does not settle, review not carried)"
        return " (review not carried)"

    def noting(
        self, entries: Sequence[Mapping[str, object]], lane: bool = False
    ) -> list[LandingEntry]:
        """`entries` with the last one of the kind `lane` carrying `carry_refused` when a carry
        was refused (informational: nothing decides from it); otherwise as they were."""
        return landing.with_carry_refused(entries, self.refused, lane=lane)


def _carries(
    state: TaskState,
    unit: str,
    reviewed: str | None,
    head: str,
    *,
    holds: bool,
    cause: ScopeCause,
    ports: Ports,
    master: str | None,
    at: str | None = None,
) -> Carried:
    """The only caller of `landing.scope_patch` in the landings (ADR-0048, ADR-0089): the
    state's `subtasks` and `review_scopes` after a carried verdict. When `holds` (the
    domain's verdict, `landing.review_scope` for a sync, `landing.renumber_carries` for a
    renumber) and the unit has a verdict to carry, `unit`'s `reviewed_head` moves to `head`
    and the `review_scopes` entry (`carried`, `cause`) is appended in the same patch; otherwise
    both are unchanged and nothing is recorded. A delivery under a spec carries only when the
    spec is intact at `head` (`spec_guard.intact_at`, read only when `holds` and `reviewed`),
    checked first. Under a `drawing_checks` record the carry also needs the drawing to settle
    on `head` (GH-1401, `drawing_probe.carry_settles`, the only reader), whatever moved the
    head: `master` is the upstream sha a sync merged and a step with no upstream move passes
    `None`. A refused carry leaves `reviewed_head` where it was, so the next landing step is a
    new review and the final validation runs again on the head."""
    scopes = state.get("review_scopes", [])
    refused: CarryRefusal | None = None
    if holds and reviewed:
        if not spec_delivery.spec_carry_ok(holds, spec_guard.intact_at(state, ports, head)):
            refused = "spec"
        elif not drawing_probe.carry_settles(ports, state, head, master):
            refused = "drawing"
    if not holds or not reviewed or refused is not None:
        return Carried(dict(state["subtasks"]), scopes, False, refused)
    subtasks, record = landing.scope_patch(
        state["subtasks"], unit, "carried", cause, reviewed, head, at or _now()
    )
    return Carried(subtasks, add_review_scopes(scopes, [record]), True)


def _sync_carries(
    context: HeadContext,
    state: TaskState,
    unit: str,
    reviewed: str | None,
    merged: UpstreamMerge,
    path: Path,
) -> tuple[landing.ScopeVerdict, str | None] | None:
    """What the review of the merged head `merged` covers, and the accepted tip it starts from,
    from `review_scope.scope_of`, the only computer of scope (GH-976). `None` when the pull
    request head the merge started from is not one the Tech Lead accepted
    (`rules.head_reviewed`): such a unit carries nothing. Only a `carried` verdict carries."""
    if not reviewed or not rules.head_reviewed(reviewed, state.get("close_docs"), context.head):
        return None
    return review_scope.scope_of(state, unit, merged.head, path, context.ports)


class SettleContext(ResumeContext, Protocol):
    """What `settle_regeneration` reads: `LandingContext` satisfies it, and so does the
    recovery `land` builds before it has assessed the merge."""

    @property
    def cfg(self) -> Configuration: ...

    @property
    def head(self) -> str: ...

    @property
    def lane(self) -> bool: ...


@dataclass(frozen=True)
class _Origin:
    ports: Ports
    head: str


def settle_regeneration(context: SettleContext, state: TaskState, head: str) -> None:
    """Carry the Tech Lead's verdict over a pushed regeneration and resolve its entry, in one
    write (GH-1273). `head` is the pushed head (the regeneration commit, or the merge commit when
    generating changed nothing). The document is read again (`regenerate` wrote its row on it);
    the open entry says the head the regeneration started from and the upstream it merged. The
    scope is `_sync_carries`' and the patch `_carries`': a carried one resolves the entry in the
    same write; a scope that is not carried (or that the verifier's remit refuses) reopens the
    unit as `delivered` and leaves the entry open, marked `regeneration_settled`, so the
    landing pass is `reopened` and the poller's `_recover` relaunches the unit. It never records
    a `re_review` and never spawns a resume itself. The shared tail of the fresh path and of
    `land`'s recovery of a cut one."""
    ports = context.ports
    current = _state_of(ports, context.task_id) or state
    unit = _unit(current)
    written = all_entries(current)
    entry = next(
        (e for e in reversed(written) if conflict_lane.is_conflict_lane(e) == context.lane), None
    )
    if unit is None or entry is None:
        context.log(f"agentic: land: {context.task_id}: regeneration: nothing to settle")
        return
    origin, master = entry.get("head"), entry.get("upstream")
    reviewed = current["subtasks"][unit].get("reviewed_head")
    source = _Origin(ports, origin if isinstance(origin, str) else context.head)
    mastered = master if isinstance(master, str) else None
    result: Carried | None = None
    try:
        checkout = task_checkout(current, context.cfg, ports)
        scope = _sync_carries(
            source, current, unit, reviewed, UpstreamMerge(True, (), head), checkout.path
        )
    except (SetupFailed, GitError):
        scope = None
    if (
        scope is not None
        and scope[0].scope == "carried"
        and landing.verifier_carry_ok(scope[0], rules.carry_remit(current))
    ):
        result = _carries(
            current,
            unit,
            scope[1],
            head,
            holds=True,
            cause=scope[0].cause,
            ports=ports,
            master=mastered,
        )
    if result is not None and result.carried:
        resolved = landing.resolve_open(
            written, _now(), current.get("cost_usd", 0.0), lane=context.lane
        )
        noted = result.noting(resolved, context.lane)
        settled: TaskState = {
            **current,
            "subtasks": result.subtasks,
            "review_scopes": result.scopes,
            "landing": noted,
        }
        said = f"verdict carried to {head}"
    else:
        # Not carried: the unit reopens as `delivered` and the entry stays open, so the landing
        # pass is `reopened` and `resume_owed` is true: the poller's `_recover` relaunches the
        # unit once under `land_model`. The mark keeps `land` from settling it again.
        reason = f"Master ({mastered}) was regenerated onto the branch; review the result as it is."
        marked = landing.with_regeneration_settled(written, head, lane=context.lane)
        noted = result.noting(marked, context.lane) if result is not None else marked
        settled = {**reopen(current, [unit], reason, CROSSCUT, "delivered"), "landing": noted}
        said = f"{head} reopened as delivered" + (result.note() if result else "")
    ports.documents.save(settled)
    record_landing(context, noted)
    context.log(f"agentic: land: {context.task_id}: master regenerated, {said}")


def _state_of(ports: Ports, task_id: str) -> TaskState | None:
    raw = ports.documents.load(task_id)
    return resuming.state_from(raw) if raw is not None else None


def _message(moves: Sequence[tuple[str, str]]) -> str:
    renamed = f"{', '.join(adr_numbers.old_numbers(dict(moves)))} -> "
    renamed += ", ".join(adr_numbers.new_numbers(dict(moves)))
    return (
        f"Renumber ADR {renamed}: master already took the number\n\n"
        "Renamed and rewritten by the landing (ADR-0049); only the ADR files and the lines "
        "the branch added that cite them."
    )


def _changes(workspace: Workspace, head: str, found: Renaming) -> list[landing.LineChange]:
    """The lines `found` changes against what `head` holds: a moved file against its old
    path, under its new one."""
    source = {new: old for old, new in found.moves}
    changes: list[landing.LineChange] = []
    for path, text in found.texts.items():
        before = workspace.show(head, source.get(path, path)) or ""
        changes.extend(landing.line_changes(path, before, text))
    return changes


def renumber_adr(context: LandingContext) -> None:
    """Rename the branch's ADR whose number master took and rewrite what cites it
    (GH-229, ADR-0049): the `Renaming` is `adr_collision`'s, recomputed here against the one
    master sha of the round, written in the task's worktree, committed on exactly its own
    paths and pushed with a lease on the head the decision saw. A lost lease, or anything
    that is no longer a clean renaming, records nothing: the next round decides again."""
    ports, head, sha = context.ports, context.head, context.upstream.sha
    state = _state(context)
    unit = _unit(state) if state is not None else None
    if state is None or unit is None or sha is None:
        context.log(f"agentic: land: {context.task_id}: renumber: nothing to renumber")
        return
    workspace = ports.workspace
    try:
        found = adr_collision(ports, sha, head)
    except GitError as failed:
        context.log(f"agentic: land: {context.task_id}: renumber: collision unreadable: {failed}")
        return
    if isinstance(found, adr_dated.Undated):
        _renamed_by_date(context, state, unit, sha, found)
        return
    if not isinstance(found, Renaming):
        context.log(f"agentic: land: {context.task_id}: renumber: no clean renaming any more")
        return
    reviewed = state["subtasks"][unit].get("reviewed_head")
    try:
        checkout = task_checkout(state, context.cfg, ports)
    except SetupFailed as failed:
        context.log(f"agentic: land: {context.task_id}: renumber: not pushed: {failed}")
        return
    with merges_cleared(workspace, checkout.path, _owned(context, state)) as merges:
        try:
            if _bring_in(context, state, checkout, merges):
                context.log(f"agentic: land: {context.task_id}: renumber: head conflicts locally")
                return
            changes = _changes(workspace, head, found)
            for old, _ in found.moves:
                (checkout.path / old).unlink(missing_ok=True)
            for path, text in found.texts.items():
                target = checkout.path / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
            relatives = sorted({old for old, _ in found.moves} | set(found.texts))
            if workspace.commit_paths(checkout.path, relatives, _message(found.moves)) is None:
                context.log(f"agentic: land: {context.task_id}: renumber: nothing to commit")
                return
            new_head = workspace.full_head(checkout.path)
            workspace.push(checkout.branch, lease=head)
        except GitError as failed:
            context.log(f"agentic: land: {context.task_id}: renumber: not pushed: {failed}")
            return
    result = _carries(
        state,
        unit,
        reviewed,
        new_head,
        holds=landing.renumber_carries(changes) and rules.same_commit(reviewed, head),
        cause="renumber",
        ports=ports,
        master=None,
    )
    record: dict[str, str | bool] = {
        "from": ", ".join(adr_numbers.old_numbers(dict(found.moves))),
        "to": ", ".join(adr_numbers.new_numbers(dict(found.moves))),
        "head_before": head,
        "head_after": new_head,
        "carried": result.carried,
    }
    if result.refused is not None:
        record["carry_refused"] = result.refused
    resolved = result.noting(
        landing.resolve_open(all_entries(state), _now(), state.get("cost_usd", 0.0))
    )
    ports.documents.save(
        {
            **state,
            "subtasks": result.subtasks,
            "review_scopes": result.scopes,
            "landing": resolved,
            "adr_renumbered": [*state.get("adr_renumbered", []), record],
        }
    )
    record_landing(context, resolved)
    context.log(
        f"agentic: land: {context.task_id}: renumbered {record['from']} -> {record['to']}, "
        f"pushed {new_head}" + ("" if result.carried else result.note())
    )


def _dated_texts(
    workspace: Workspace, sha: str, head: str, own: Sequence[adr_numbers.OwnAdr]
) -> dict[str, tuple[str | None, str]]:
    """`(text at master, text at head)` of every file the rename may change: the own ADRs and
    each file at `head` that names one of their old numbers (the product's own `git grep`)."""
    paths = {adr.path for adr in own}
    for adr in own:
        number = adr_numbers.number_of(adr.path.rsplit("/", 1)[-1])
        if number is not None:
            paths.update(workspace.paths_naming(head, number))
    texts: dict[str, tuple[str | None, str]] = {}
    for path in sorted(paths):
        text = workspace.show(head, path)
        if text is not None:
            texts[path] = (workspace.show(sha, path), text)
    return texts


def _record_dated(
    context: LandingContext,
    state: TaskState,
    outcome: landing.RenumberOutcome,
    cause: landing.RenumberCause | None = None,
) -> TaskState:
    """The document with its open `renumber` entry resolved and stamped `mode: dated`, the
    closed `outcome` and, for a decline or a retry, the `cause` (GH-611)."""
    resolved = landing.resolve_open(all_entries(state), _now(), state.get("cost_usd", 0.0))
    if resolved and resolved[-1].get("step") == "renumber":
        resolved[-1]["mode"] = "dated"
        resolved[-1]["outcome"] = outcome
        if cause is not None:
            resolved[-1]["cause"] = cause
    saved: TaskState = {**state, "landing": resolved}
    context.ports.documents.save(saved)
    record_landing(context, resolved)
    return saved


def _renamed_by_date(
    context: LandingContext,
    state: TaskState,
    unit: str,
    sha: str,
    found: adr_dated.Undated,
) -> None:
    """The dated path of `renumber_adr` (GH-611, the owner's rule): the stack is re-read at the
    round's master sha, the rename is recomputed from it, written in the task worktree, the
    product's `docs.generate` is run under a wall, and one commit holds the renamed files, the
    rewritten ones and the generated docs, pushed with a lease on the head. No local gate: the
    merge's full tier judges the pushed head. See `task.RenumberOutcome` for how it ends."""
    ports, head, workspace = context.ports, context.head, context.ports.workspace
    task = context.task_id
    try:
        still_dated = ports.stack.adr_naming(sha) == "dated"
    except ValueError:
        still_dated = False
    if not still_dated:
        context.log(f"agentic: land: {task}: renumber: the product no longer names ADRs by date")
        return
    reviewed = state["subtasks"][unit].get("reviewed_head")
    try:
        checkout = task_checkout(state, context.cfg, ports)
    except SetupFailed as failed:
        context.log(f"agentic: land: {task}: renumber: not pushed: {failed}")
        return
    with merges_cleared(workspace, checkout.path, _owned(context, state)) as merges:
        try:
            if _bring_in(context, state, checkout, merges):
                context.log(f"agentic: land: {task}: renumber: head conflicts locally")
                return
            texts = _dated_texts(workspace, sha, head, found.own)
            first: dict[str, date | None] = {}
            for adr in found.own:
                try:
                    adr_dated.dated_name(adr.path, texts.get(adr.path, (None, ""))[1], None)
                except ValueError:
                    first[adr.path] = workspace.adr_first_date(head, adr.path)
            master_names = workspace.tree_names(sha, adr_numbers.ADR_DIR)
            own_names = {a.path.rsplit("/", 1)[-1] for a in found.own}
            kept = [
                n
                for n in workspace.tree_names(head, adr_numbers.ADR_DIR)
                if n not in own_names and n not in master_names
            ]
            numbers = sorted(
                {n for a in found.own if (n := adr_numbers.number_of(a.path.rsplit("/", 1)[-1]))}
            )
            lines = [
                adr_numbers.OwnLine(x.path, x.commit, x.text)
                for x in workspace.added_lines(sha, head, numbers)
            ]
            trees = {
                commit: workspace.tree_names(commit, adr_numbers.ADR_DIR)
                for commit in sorted({x.commit for x in lines})
            }
            result = adr_dated.rename(
                found.own,
                first,
                texts,
                master_names=master_names,
                kept_names=kept,
                lines=lines,
                trees=trees,
            )
        except GitError as failed:
            context.log(f"agentic: land: {task}: renumber: unreadable: {failed}")
            _record_dated(context, state, "retry", "unreadable")
            return
        if isinstance(result, adr_dated.Declined):
            context.log(
                f"agentic: land: {task}: renumber: declined ({result.cause}): {result.detail}"
            )
            _record_dated(context, state, "declined", result.cause)
            return
        changes = _dated_changes(workspace, head, result)
        try:
            for old, _ in result.moves:
                (checkout.path / old).unlink(missing_ok=True)
            for path, text in result.texts.items():
                target = checkout.path / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
            docs = ports.stack.docs(sha)
            generated: list[str] = []
            if docs is not None:
                wall = ports.stack.check_timeouts(sha).get("docs", GENERATE_WALL_S)
                run = ports.commands.run(checkout.path, docs.generate, wall)
                if not run.passed:
                    workspace.restore_clean(checkout.path)
                    context.log(
                        f"agentic: land: {task}: renumber: docs.generate failed, not pushed"
                    )
                    _record_dated(context, state, "retry", "generate_failed")
                    return
                generated = list(docs.paths)
            relatives = sorted(
                {old for old, _ in result.moves} | set(result.texts) | set(generated)
            )
            message = _dated_message(result.moves)
            if workspace.commit_paths(checkout.path, relatives, message) is None:
                context.log(f"agentic: land: {task}: renumber: nothing to commit")
                return
            new_head = workspace.full_head(checkout.path)
            workspace.push(checkout.branch, lease=head)
        except GitError as failed:
            context.log(f"agentic: land: {task}: renumber: not pushed: {failed}")
            return
    stamped = _record_dated(context, state, "renamed")
    carry = _carries(
        stamped,
        unit,
        reviewed,
        new_head,
        holds=landing.renumber_carries(changes) and rules.same_commit(reviewed, head),
        cause="renumber",
        ports=ports,
        master=None,
    )

    def stem(path: str) -> str:
        return path.rsplit("/", 1)[-1].removesuffix(".md")

    record: dict[str, str | bool] = {
        "mode": "dated",
        "from": ", ".join(stem(old) for old, _ in result.moves),
        "to": ", ".join(stem(new) for _, new in result.moves),
        "head_before": head,
        "head_after": new_head,
        "carried": carry.carried,
    }
    if carry.refused is not None:
        record["carry_refused"] = carry.refused
    ports.documents.save(
        {
            **stamped,
            "subtasks": carry.subtasks,
            "review_scopes": carry.scopes,
            "adr_renumbered": [*state.get("adr_renumbered", []), record],
        }
    )
    context.log(
        f"agentic: land: {task}: renamed {record['from']} -> {record['to']}, pushed {new_head}"
        + ("" if carry.carried else carry.note())
    )


def _dated_message(moves: Sequence[tuple[str, str]]) -> str:
    renamed = ", ".join(
        f"{old.rsplit('/', 1)[-1]} -> {new.rsplit('/', 1)[-1]}" for old, new in moves
    )
    return (
        f"Rename ADR to the dated form: {renamed}\n\n"
        "The product names its ADRs by date (GH-611, the owner's rule); renamed and rewritten by "
        "the landing, the generated docs regenerated."
    )


def _dated_changes(
    workspace: Workspace, head: str, found: adr_dated.DatedRenaming
) -> list[landing.LineChange]:
    source = {new: old for old, new in found.moves}
    changes: list[landing.LineChange] = []
    for path, text in found.texts.items():
        before = workspace.show(head, source.get(path, path)) or ""
        changes.extend(landing.line_changes(path, before, text))
    return changes
