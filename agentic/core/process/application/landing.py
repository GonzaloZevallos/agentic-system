"""`agentic land --issue N` (GH-239, ADR-0048): what the system does with an approved pull
request that `rules.auto_merge_decision` refused to merge, instead of leaving it for a
human.

The step is `domain.landing.landing_step`'s; this module only carries it out in the order
that keeps it safe to run twice: take the task's run lock, decide, read the pull request
again, and only then write `(head, step)` into the document's `landing` list -- before the
dispatch, so a crash after the write never repeats the step and a second pass finds the
key. Nothing is written when the head moved since the decision."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, assert_never

from agentic.shared.configuration import Configuration

from ..domain import conflict_lane, instant, merge_ci, rules
from ..domain import landing as landing_rules
from ..domain.landing import LandingStepKind
from ..domain.landing_order import Turn
from ..domain.rules import RunKind
from ..domain.task import UPSTREAM_KEY, ReleasePatch, TaskState, apply
from . import (
    landing_adr,
    landing_body,
    landing_fix,
    landing_plan,
    landing_regenerate,
    landing_slice,
    landing_sync,
)
from .checkouts import SetupFailed, objects_failure, task_checkout
from .escalate import NEEDS_HUMAN
from .landing_plan import LandingContext
from .poll import Abandoned, StackUnreadable, assess_merge, evaluate_landing_order
from .ports import (
    CheckoutCorrupt,
    GitError,
    Launcher,
    LockHeld,
    Ports,
    RunLock,
    Upstream,
)
from .registration import ResumeStart
from .resume import state_from
from .stack_facts import StackMemo


@dataclass(frozen=True)
class LandResult:
    """`dispatched`: the step was recorded and handed to its executor; `skipped`: nothing
    was written, `reason` says why (no step, not built, already taken, head moved...);
    `stopped`: nothing could be decided, `reason` says what failed."""

    kind: Literal["dispatched", "skipped", "stopped"]
    reason: str | None = None
    step: LandingStepKind | None = None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def land(
    task_id: str,
    cfg: Configuration,
    ports: Ports,
    lock: RunLock,
    upstream: Upstream,
    eval_set: frozenset[int] | None,
    log: Callable[[str], None],
    *,
    clock: Callable[[], str] = _now,
    live: frozenset[LandingStepKind] = landing_plan.LIVE_STEPS,
    resume: Callable[[int], int | None] | None = None,
    launcher: Launcher | None = None,
    argv0: str = "agentic",
    role_span: landing_plan.RoleSpanOpener | None = None,
    run_kind: RunKind = "land_model",
    await_resume: Callable[[str], ResumeStart] | None = None,
    turn: Turn,
) -> LandResult:
    """Takes `task_id`'s run lock (`LockHeld` if another process holds it) and releases it
    on the way out, whatever happens. `run_kind` is the kind this process registered under
    at spawn: a step it does not admit (`landing_rules.run_kind_admits`) is refused before
    anything is recorded or dispatched. The lock is released right before `resume` spawns
    (GH-1555): the child refuses a task whose lock a live pid holds, so the land must not be
    that pid when the child starts, however fast it starts. A resume that does not start is
    `stopped` and its spawn mark is put back; one alive but not seen to register is `stopped`
    too, its mark kept."""

    lock.acquire(task_id, "land")
    try:
        if (stopped := _objects_guard(task_id, cfg, ports, log)) is not None:
            return stopped
        _note_order(task_id, cfg, ports, lock, upstream, eval_set, log)
        return _land(
            task_id,
            cfg,
            ports,
            upstream,
            eval_set,
            log,
            clock,
            live,
            _releasing_first(lock, task_id, resume),
            launcher,
            argv0,
            role_span,
            run_kind,
            await_resume,
            turn,
        )
    except landing_sync.ResumeNotStarted as failed:
        _undo_mark(task_id, ports, lock, failed, log)
        return LandResult("stopped", f"resume_not_started: {failed}")
    except landing_sync.ResumeNotRegistered as unseen:
        return LandResult("stopped", f"resume_not_registered: {unseen}")
    finally:
        lock.release(task_id)


def _undo_mark(
    task_id: str,
    ports: Ports,
    lock: RunLock,
    failed: landing_sync.ResumeNotStarted,
    log: Callable[[str], None],
) -> None:
    """Takes the task lock again and puts the spawn mark back (GH-1555). A lock record means
    the document is somebody else's (another process, or a crashed run the poller retakes):
    it is left alone."""
    left_alone = f"agentic: land: {task_id}: resume not started, document left alone"
    holder = lock.read(task_id)
    if holder is not None:
        log(f"{left_alone}: locked by pid {holder.pid}")
        return
    try:
        lock.acquire(task_id, "land")
    except LockHeld as held:
        log(f"{left_alone}: {held}")
        return
    landing_sync.put_mark_back(ports, task_id, failed)


def _objects_guard(
    task_id: str, cfg: Configuration, ports: Ports, log: Callable[[str], None]
) -> LandResult | None:
    """GH-1296: the heal of the product checkout, before the landing reads or writes anything.
    `CheckoutCorrupt` escalates as a setup pause on the document, whose status stays what it was
    (a delivered task stays `ready_for_review`); an outcome that is not `none` leaves the pass for
    the next round, quietly. Nothing here writes a `landing` entry or spends a pass or a sync."""
    try:
        report = ports.workspace.heal_objects()
    except CheckoutCorrupt as error:
        now = instant.parse_instant(ports.now()) or datetime.now(UTC)
        failed = objects_failure(
            rules.task_branch(task_id), str(error.common_dir), error.fsck_tail, now
        )
        patch = rules.logged(failed.escalation_patch(), at=ports.now())
        landing_fix.escalate_document(task_id, patch, cfg, ports, log)
        return LandResult("stopped", "objects unhealable: escalated")
    if report.outcome == "none":
        return None
    log(f"agentic: land: {task_id}: checkout objects {report.outcome}: next round")
    return LandResult("skipped", f"{report.outcome}: next round")


def _note_order(
    task_id: str,
    cfg: Configuration,
    ports: Ports,
    lock: RunLock,
    upstream: Upstream,
    eval_set: frozenset[int] | None,
    log: Callable[[str], None],
) -> None:
    """GH-588: a `land` of a task that is not the head of the landing order runs anyway (it is
    the owner's call) and says so once. The order is the poller's own (`evaluate_landing_order`);
    nothing is decided from it here."""
    number = ports.inbox.issue_of(task_id)
    if number is None or upstream.sha is None:
        return
    # The task itself is ours: it is at work, and a task at work is a member. The other tasks'
    # run locks are read as the poller reads them, so the Head is the same one.
    head = evaluate_landing_order(
        ports,
        eval_set,
        upstream.sha,
        lock,
        frozenset({task_id}),
        cfg,
        datetime.now(UTC),
        memo=StackMemo(),
    ).head
    if head is not None and head != number:
        log("not the head of the landing order: run by the owner")


def _releasing_first(
    lock: RunLock, task_id: str, resume: Callable[[int], int | None] | None
) -> Callable[[int], int | None] | None:
    """`resume` preceded by letting go of the task's lock (`release` is a no-op the second
    time, so the `finally` in `land` stays harmless)."""
    if resume is None:
        return None

    def spawn(number: int) -> int | None:
        lock.release(task_id)
        return resume(number)

    return spawn


def _land(
    task_id: str,
    cfg: Configuration,
    ports: Ports,
    upstream: Upstream,
    eval_set: frozenset[int] | None,
    log: Callable[[str], None],
    clock: Callable[[], str],
    live: frozenset[LandingStepKind],
    resume: Callable[[int], int | None] | None,
    launcher: Launcher | None,
    argv0: str,
    role_span: landing_plan.RoleSpanOpener | None,
    run_kind: RunKind,
    await_resume: Callable[[str], ResumeStart] | None,
    turn: Turn,
) -> LandResult:
    # The port answers a bare `dict`: the document carries keys beyond the state, and every
    # reader below takes it as the state (`.get` for the keys that may be absent).
    loaded: Any = ports.documents.load(task_id)
    number = ports.inbox.issue_of(task_id)
    if loaded is None or not loaded.get("pull_request") or number is None:
        return LandResult("stopped", "no_pull_request")
    if not landing_rules.run_kind_admits(run_kind, None, None) and landing_plan.stranded_now(
        ports, task_id, loaded
    ):
        return _refused(task_id, loaded, run_kind, "recovery", None, log)
    raw: TaskState = _freed(task_id, loaded, ports, log, clock)
    reference = raw["pull_request"]
    # GH-1347: the one comparison on the turn. A lane turn never recovers the head's reopened
    # pass, never releases an escalation and takes only a `sync_master`: those are the head's.
    lane = turn == "conflict_lane"
    recover = _continue_lane if lane else _recover
    settled = _settle_unsettled(task_id, cfg, raw, str(reference), ports, upstream, log, lane)
    if settled is not None:
        return settled
    recovered = recover(
        task_id, raw, str(reference), ports, log, clock, resume, run_kind, await_resume
    )
    if recovered is not None:
        return recovered
    master = upstream.sha
    if master is None:
        return LandResult("stopped", "no_upstream")
    try:
        assessed = assess_merge(
            ports, task_id, raw, number, eval_set, master, cfg=cfg, memo=StackMemo()
        )
    except StackUnreadable as exc:
        return LandResult("stopped", f"stack_unreadable: {exc}")
    if isinstance(assessed, Abandoned):
        return LandResult("skipped", "pr_abandoned")
    decision, facts = assessed.decision, assessed.facts
    if decision.kind != "refuse" or decision.reason is None:
        return LandResult("skipped", f"decision_{decision.kind}")
    head = facts.pr_head
    if head is None:
        return LandResult("skipped", "no_head")
    resumed = landing_slice.open_entry(landing_plan.live_entries(raw), head)
    # GH-610: a `fix_pr_body` a crash or a failed call left open is taken again from what the
    # tracker shows, never decided again.
    fixing = (
        landing_plan.open_fix(landing_plan.live_entries(raw), head) if resumed is None else None
    )
    read: list[landing_rules.SliceInputs] = []

    def slice_inputs() -> landing_rules.SliceInputs:
        read.append(landing_plan.slice_inputs(raw, cfg, ports, master, head))
        return read[-1]

    if resumed is not None:
        # A slice a crash or a CI wait left open: continued as recorded, never decided again.
        units = resumed.get("slice_units")
        step = landing_rules.LandingStep(
            "land_slice",
            decision.reason,
            tuple(str(u) for u in units) if isinstance(units, list) else (),
        )
    elif fixing is not None:
        resumed = fixing
        step = landing_rules.LandingStep("fix_pr_body", decision.reason)
    else:
        step = landing_plan.step_for(
            raw,
            decision.reason,
            facts,
            slice_inputs,
            landing_plan.head_ancestry(ports, cfg, head, master),
            turn=turn,
            non_code=landing_plan.non_code_state(ports, raw, decision.reason, facts),
            regenerable=not lane and landing_plan.regenerable_for(ports, raw, facts, master),
        )
    if lane and step.kind != "sync_master":
        log(f"agentic: land: {task_id}: {head} {step.kind}: no conflict to sync, lane has no turn")
        return LandResult("skipped", "lane_no_sync", step.kind)
    try:
        now: datetime | None = datetime.fromisoformat(clock())
    except ValueError:
        now = None
    released: ReleasePatch = {}
    outcome: landing_plan.Release | None = None
    if not lane and landing_plan.release_asked(
        raw, step.kind, refusal=decision.reason, facts=facts
    ):
        outcome = landing_plan.release(ports, cfg, task_id, raw, number, head=head, upstream=master)
        if not outcome.released:
            if not landing_rules.run_kind_admits(run_kind, step.kind, step.refusal):
                return _refused(task_id, raw, run_kind, step.kind, head, log)
            return _waiting_on_human(task_id, head, outcome.why, log, step.kind)
        # The step after the release is the table's on the document as the release leaves it
        # (a sync, a rerun, a wait, an `apply_adr_decision`), never the diagnose the escalated
        # view gave; it must be one this run may take before anything is written.
        at = clock()
        released = landing_plan.release_patch(raw, outcome, master, at)
        answer = outcome.answer
        if answer is not None and answer.outcome == "reasked":
            # GH-610: the owner's answer was refused with a re-ask left; the question is published
            # again with the reason, and the task stays escalated.
            ports.documents.save(apply(state_from(dict(raw)), released))
            landing_body.escalate_api_break(
                LandingContext(
                    task_id,
                    cfg,
                    ports,
                    landing_rules.LandingStep("escalate_api_break", decision.reason),
                    head,
                    upstream,
                    facts,
                    log,
                    role_span=role_span,
                    clock=clock,
                ),
                rejected=answer.reason,
            )
            return LandResult("dispatched", step="escalate_api_break")
        view = apply(raw, released) if released else raw
        step = landing_plan.released_step(
            raw,
            outcome,
            facts,
            decision.reason,
            at=at,
            slicing=slice_inputs,
            ancestry=landing_plan.head_ancestry(ports, cfg, head, master),
            turn=turn,
            non_code=landing_plan.non_code_state(ports, view, decision.reason, facts),
        )
    if not landing_rules.run_kind_admits(run_kind, step.kind, step.refusal):
        return _refused(task_id, raw, run_kind, step.kind, head, log)
    if outcome is not None:
        if step.kind == "wait" and released and step.refusal == "ci_no_verdict":
            # GH-463: the release of a `ci_no_verdict` escalation has no step of its own; the
            # gate decides again next round. Persisting it is what grants the pair.
            ports.documents.save(apply(state_from(dict(raw)), released))
            if outcome.decision is None:
                ports.tracker.drop_label(task_id, NEEDS_HUMAN)
            log(f"agentic: land: {task_id}: {head} ci_no_verdict: released, one more pair")
            return LandResult("dispatched", step=step.kind)
    if not landing_plan.takes_action(step.kind, live):
        log(f"agentic: land: {task_id}: {head} {step.kind}: nothing to do")
        return LandResult("skipped", "not_live", step.kind)
    # What the restart comment calls "(integration work)": the integrator's paths are what kept
    # every slice from landing (stamped on the diagnose entry, read by landing_fix).
    integration_work = (
        step.kind == "diagnose"
        and step.restart_why is not None
        and bool(read)
        and landing_rules.integration_blocked(read[-1])
    )
    # The document as the release leaves it: the gate and the entry below read this view, the
    # file keeps the escalation until everything else has agreed (head, merge).
    current: TaskState = apply(raw, released) if released else raw
    gate = landing_plan.diagnose_gate(current, step.kind, now)
    if gate == "skip":
        log(f"agentic: land: {task_id}: {head} {step.kind}: diagnosis not due")
        return LandResult("skipped", "diagnose_waiting", step.kind)
    if gate == "escalate":
        context = LandingContext(
            task_id, cfg, ports, step, head, upstream, assessed.facts, log, role_span=role_span
        )
        landing_fix.escalate_failed_diagnosis(context)
        return LandResult("dispatched", step=step.kind)
    # GH-544: the owner's decision an `apply_adr_decision` answers, the key of its idempotency.
    decision_at = (
        landing_plan.adr_decision_at(landing_plan.live_entries(current), head)
        if step.kind == "apply_adr_decision"
        else None
    )
    if resumed is None and landing_rules.already_dispatched(
        landing_plan.live_entries(current),
        head,
        step.kind,
        master,
        unstarted=landing_rules.landing_pass(current) == "unstarted",
        names=step.names,
        decision_at=decision_at,
        stack_since=step.stack_since,
    ):
        log(f"agentic: land: {task_id}: {head} {step.kind}: already taken")
        return LandResult("skipped", "already_dispatched", step.kind)
    if (
        foreign := _foreign_merge(task_id, cfg, ports, raw, step.kind, head, master, log)
    ) is not None:
        return foreign
    # The last look at the pull request before anything is written: a push since the
    # decision makes it stale, and the next round decides again.
    try:
        again = ports.tracker.pull_request(str(reference))
    except (ValueError, OSError) as exc:
        return LandResult("stopped", f"tracker_error: {exc}")
    if again is None or again.head_oid != head:
        log(f"agentic: land: {task_id}: head moved since the decision ({head})")
        return LandResult("skipped", "head_moved", step.kind)
    entry: dict[str, object] = {
        "head": head,
        "step": step.kind,
        "refusal": step.refusal,
        "at": clock(),
    }
    if step.kind in ("sync_master", "diagnose", "regenerate_master") and upstream.sha is not None:
        # A sync: what it is for, `deliver` resolves it only if the head holds this sha. A
        # diagnosis: the master it is made against, which its `sync` verdict is served for.
        entry[UPSTREAM_KEY] = upstream.sha
    if step.kind == "escalate":
        # What the escalation was about, so its release reads the same names and pair
        # (`landing.escalation_checks`): the failing checks and the master they were seen at.
        verdict = facts.ci_verdict
        entry["checks"] = list(dict.fromkeys(verdict.red_names if verdict else ()))
        if step.names:
            entry["names"] = list(step.names)
        if step.stack_since is not None:
            # GH-885: the unfetchable-head clock this escalation was asked for, so a released
            # wait that runs out again is asked again (`already_dispatched`).
            entry["stack_since"] = step.stack_since
        if upstream.sha is not None:
            entry[UPSTREAM_KEY] = upstream.sha
        if step.refusal == "ci_no_verdict":
            # The cause the gate's fresh run recorded on its pair, not the pull request's own
            # report's: `merge_ci` holds the closed `CiCause`.
            pair = merge_ci.latest(raw.get("merge_ci", []), head)
            if pair is not None and "cause" in pair:
                entry["cause"] = pair["cause"]
    if lane:
        entry = conflict_lane.conflict_lane_entry(entry)
    if decision_at is not None:
        entry["decision_at"] = decision_at
    elif step.kind == "apply_adr_decision":
        entry["decided_by"] = "rule"  # D-be76583a: nobody decided, the rule did
    if step.kind == "land_slice":
        entry["slice_units"] = list(step.units)
    if step.restart_why is not None:
        entry["restart_why"] = step.restart_why
        if integration_work:
            entry["integration_work"] = True
    if released and outcome is not None:
        # One write holds the release (the unescalation, `ci_released` on the `escalate`
        # entry) and the next step's entry, so no crash leaves a release with no next step
        # (the head and the merge were checked above).
        saved = apply(state_from(dict(raw)), released)
        whole: dict[str, Any] = {
            **saved,
            "landing": [*landing_plan.all_entries(saved), entry],
        }
        ports.documents.save(state_from(whole))
        if outcome.decision is None:
            # Nobody decided: the label goes with the escalation (Nota al tracker, best effort).
            ports.tracker.drop_label(task_id, NEEDS_HUMAN)
            log(
                f"agentic: land: {task_id}: {head} {step.kind}: escalation released, "
                "the base branch CI is green"
            )
        else:
            log(
                f"agentic: land: {task_id}: {head} {step.kind}: "
                "escalation released by a human decision"
            )
    elif resumed is None and (lane or not _is_unstarted_entry(current, head, step.kind)):
        # An `unstarted` pass (GH-450) keeps its entry: the executor stamps it, no pass is
        # counted twice. A lane turn always appends: an `unstarted` entry is the head's.
        ports.documents.record_closure(
            task_id, {"landing": [*landing_plan.all_entries(current), entry]}
        )
    elif not lane:
        _stamp_head_turn(task_id, ports)
    context = LandingContext(
        task_id,
        cfg,
        ports,
        step,
        head,
        upstream,
        facts,
        log,
        resume=resume,
        launcher=launcher,
        argv0=argv0,
        role_span=role_span,
        await_resume=await_resume,
        clock=clock,
        lane=lane,
    )
    try:
        _dispatch(context)
    except GitError as exc:
        # A merge the step could not clear (`landing_sync.merges_cleared`): nothing was
        # reopened or spawned on a tree still mid-merge.
        log(f"agentic: land: {task_id}: {head} {step.kind}: git failed: {exc}")
        return LandResult("stopped", f"git_error: {exc}", step.kind)
    return LandResult("dispatched", step=step.kind)


def _stamp_head_turn(task_id: str, ports: Ports) -> None:
    """A head turn that reuses its last head entry (a resumed slice or fix, an `unstarted` pass)
    appends nothing, so a lane entry written after it would still read as the last one
    (`rules.lane_last`): the head's entry is stamped with the lane entries seen (GH-1347,
    ADR-0118). Read again here, under the run lock and right before the write, never from the
    state the verb read first, so a lane entry written in between is kept; nothing is written
    when the lane did not move last."""
    fresh: Any = ports.documents.load(task_id)
    if fresh is None or not rules.lane_last(fresh):
        return
    ports.documents.record_closure(
        task_id, {"landing": landing_rules.stamp_head_turn(landing_plan.all_entries(fresh))}
    )


def _is_unstarted_entry(document: TaskState, head: str, kind: LandingStepKind) -> bool:
    """The last live `landing` entry is the `unstarted` pass (`rules.landing_pass`, GH-450)
    keyed `(head, kind)`: the step reuses it instead of appending a second one."""
    entries = landing_plan.live_entries(document)
    return (
        landing_rules.landing_pass(document) == "unstarted"
        and entries[-1].get("head") == head
        and entries[-1].get("step") == kind
    )


_WAITING_ON: dict[landing_plan.ReleaseWhy, tuple[str, str]] = {
    "waiting_on_human": (
        "escalated_waiting_on_human",
        "a human comment after the Escalated: comment, the needs-human label removed, "
        "the issue open",
    ),
    "needs_restart": (
        "escalated_needs_restart",
        "restart it with `agentic run --fresh`: a comment does not release this one",
    ),
    "task_cap": ("escalated_task_cap", "raise the task budget: the task cap is spent"),
    "waiting_on_base_ci": (
        "escalated_waiting_on_base_ci",
        "waiting for the base branch CI to turn green, or an owner comment",
    ),
    "released": ("escalated_waiting_on_human", ""),
    "released_by_ci": ("escalated_waiting_on_human", ""),
    "released_by_naming": ("escalated_waiting_on_human", ""),
    "released_no_verdict": ("escalated_waiting_on_human", ""),
    "waiting_on_upstream": (
        "escalated_waiting_on_upstream",
        "waiting for a new base branch sha, or an owner comment",
    ),
}


def _waiting_on_human(
    task_id: str,
    head: str,
    why: landing_plan.ReleaseWhy,
    log: Callable[[str], None],
    kind: LandingStepKind = "diagnose",
) -> LandResult:
    """An escalated diagnose that stays escalated (GH-328): nothing is written, and the line
    says what releases it instead of reading as a retry that is waiting."""
    reason, needs = _WAITING_ON[why]
    log(f"agentic: land: {task_id}: {head} {kind}: escalated, waiting on a human ({needs})")
    return LandResult("skipped", reason, kind)


MERGING_STEPS: frozenset[LandingStepKind] = frozenset({"sync_master", "re_review", "renumber"})


def _foreign_merge(
    task_id: str,
    cfg: Configuration,
    ports: Ports,
    document: TaskState,
    kind: LandingStepKind,
    head: str,
    master: str,
    log: Callable[[str], None],
) -> LandResult | None:
    """A merge in the task worktree that is not the system's (`landing_rules.merge_owner`):
    a step that merges would collide with it, and aborting it would throw a person's work
    away, so nothing is recorded or aborted and the next round looks again. `None` when the
    step does not merge, nothing is in progress or the merge is the landing's own."""
    if kind not in MERGING_STEPS:
        return None
    try:
        checkout = task_checkout(document, cfg, ports)
    except SetupFailed:
        # The step itself reports a worktree that cannot be made (it reopens the unit).
        return None
    try:
        merging = ports.workspace.merge_head(checkout.path)
    except GitError as exc:
        return LandResult("stopped", f"merge_head_unreadable: {exc}", kind)
    owner = landing_rules.merge_owner(merging, master, head, landing_plan.all_entries(document))
    if owner != "foreign":
        return None
    log(f"agentic: land: {task_id}: merge in progress ({merging}) is not the system's, left alone")
    return LandResult("skipped", "foreign_merge", kind)


def _refused(
    task_id: str,
    document: TaskState,
    run_kind: RunKind,
    step: LandingStepKind | Literal["recovery"],
    head: str | None,
    log: Callable[[str], None],
) -> LandResult:
    """The child was registered for steps that spend no model and the step it recomputed
    does (the head moved since the poller classified it, or a recovery is owed): nothing is
    recorded, no resume or diagnoser is spawned, and the next round decides again. `head`
    is the one the step answers; a recovery has none, so the last entry's stands in."""
    entries = landing_plan.all_entries(document)
    shown = head or (str(entries[-1].get("head")) if entries else "-")
    log(
        f"agentic: land: {task_id}: {shown} skipped: run_kind_mismatch "
        f"(registered {run_kind}, step {step})"
    )
    return LandResult("skipped", "run_kind_mismatch")


def _freed(
    task_id: str, loaded: Any, ports: Ports, log: Callable[[str], None], clock: Callable[[], str]
) -> TaskState:
    """A stranded legacy diagnose (`landing_rules.stranded_diagnose`, GH-257) is freed with
    one `record_closure` call and read again; any other document, or one a comment says a
    human was told of, is returned as it is. The comments are read only for a document
    already shaped like the stranded one."""
    document: TaskState = loaded
    if not landing_plan.stranded_now(ports, task_id, document):
        return document
    ports.documents.record_closure(task_id, landing_rules.migration(document, at=clock()))
    log(f"agentic: land: {task_id}: stranded diagnosis freed, retrying on the calendar")
    freed: Any = ports.documents.load(task_id)
    again: TaskState = freed if freed is not None else document
    return again


@dataclass(frozen=True)
class _Recovery:
    """What `landing_sync.spawn_and_mark` reads: the recovery branch has no step to hand."""

    task_id: str
    ports: Ports
    resume: Callable[[int], int | None] | None
    log: Callable[[str], None]
    await_resume: Callable[[str], ResumeStart] | None = None


def _respawn(
    task_id: str,
    raw: TaskState,
    reference: str,
    ports: Ports,
    log: Callable[[str], None],
    clock: Callable[[], str],
    resume: Callable[[int], int | None] | None,
    run_kind: RunKind,
    await_resume: Callable[[str], ResumeStart] | None,
    *,
    lane: bool = False,
) -> LandResult:
    """Relaunches the resume of an entry already written (`landing_sync.spawn_and_mark` counts
    the spawn on the last `landing` entry): the head's reopened pass (`_recover`) or, with
    `lane`, the conflict lane's open entry (`_continue_lane`). Never writes an entry."""
    if not landing_rules.run_kind_admits(run_kind, None, None):
        return _refused(task_id, raw, run_kind, "recovery", None, log)
    try:
        pull_request = ports.tracker.pull_request(reference)
    except (ValueError, OSError) as exc:
        return LandResult("stopped", f"tracker_error: {exc}")
    if pull_request is None or pull_request.state != "OPEN":
        return LandResult("skipped", "pr_abandoned")
    written = rules.live_lane_landing(raw) if lane else landing_plan.live_entries(raw)
    last = written[-1] if written else {}
    pid = landing_sync.spawn_and_mark(_Recovery(task_id, ports, resume, log, await_resume), clock)
    if pid is not None:
        spawned = last.get("resume_spawns", 0)
        k = (spawned if isinstance(spawned, int) else 0) + 1
        # The lane's spawns are bounded by the retake budget, not by the head's cap.
        bound = "" if lane else f" of {landing_rules.LANDING_RESUME_SPAWNS_MAX}"
        log(
            f"agentic: land: {task_id}: reopened pass not running, resume -> pid {pid} ({k}{bound})"
        )
    step = next((kind for kind in landing_plan.LIVE_STEPS if kind == last.get("step")), None)
    return LandResult("dispatched", step=step)


def _continue_lane(
    task_id: str,
    raw: TaskState,
    reference: str,
    ports: Ports,
    log: Callable[[str], None],
    clock: Callable[[], str],
    resume: Callable[[int], int | None] | None,
    run_kind: RunKind,
    await_resume: Callable[[str], ResumeStart] | None,
) -> LandResult | None:
    """The lane turn on an open lane entry whose units are reopened (GH-1430): the entry is
    continued as recorded, its resume relaunched, never recomputed as a step and never rewritten
    (its `upstream` stays). `None` when the lane has nothing reopened and the ordinary path
    goes on (which answers `lane_no_sync` for a step that is not a sync)."""
    if not (rules.conflict_lane_live(raw) and rules.lane_open(raw)) or rules.all_approved(raw):
        return None
    return _respawn(
        task_id, raw, reference, ports, log, clock, resume, run_kind, await_resume, lane=True
    )


def _recover(
    task_id: str,
    raw: TaskState,
    reference: str,
    ports: Ports,
    log: Callable[[str], None],
    clock: Callable[[], str],
    resume: Callable[[int], int | None] | None,
    run_kind: RunKind,
    await_resume: Callable[[str], ResumeStart] | None,
) -> LandResult | None:
    """A reopened landing whose resume child is gone (`landing_rules.resume_owed`) is
    respawned, whatever the merge decision would say: its entry is already written, so the
    path below would only answer `already_dispatched` or `not_live` forever. `None` when
    nothing is owed and the ordinary path goes on."""
    written = landing_plan.live_entries(raw)
    last = written[-1] if written else {}
    try:
        now = datetime.fromisoformat(clock())
    except ValueError:
        now = None
    if now is not None and now.tzinfo is not None and landing_rules.resume_owed(raw, now):
        return _respawn(task_id, raw, reference, ports, log, clock, resume, run_kind, await_resume)
    spent = last.get("resume_spawns", 0)
    if (
        landing_rules.landing_pass_live(raw)
        and not raw.get("escalated")
        and isinstance(spent, int)
        and spent >= landing_rules.LANDING_RESUME_SPAWNS_MAX
    ):
        log(f"agentic: land: {task_id}: reopened pass not running, resume spawns spent")
        return LandResult("skipped", "resume_spent")
    return None


def _dispatch(context: LandingContext) -> None:
    """One arm per step kind; `assert_never` makes a ninth kind fail the type check here."""
    kind = context.step.kind
    match kind:
        case "sync_master":
            landing_sync.sync_master(context)
        case "re_review":
            landing_sync.re_review(context)
        case "renumber":
            landing_sync.renumber_adr(context)
        case "fix":
            landing_fix.fix(context)
        case "fix_important":
            landing_fix.fix_important(context)
        case "rerun":
            landing_fix.rerun(context)
        case "file_followups_and_land":
            landing_fix.file_followups_and_land(context)
        case "diagnose":
            landing_fix.diagnose(context)
        case "escalate":
            if context.step.refusal == "ci_no_verdict":
                landing_fix.escalate_no_verdict(context)
            elif context.step.refusal in landing_rules.STACK_ESCALATION or (
                context.facts.stack is not None and context.step.refusal != "ci_unknown_names"
            ):
                landing_fix.escalate_stacked(context)
            else:
                landing_fix.escalate_red_on_base(context)
        case "land_slice":
            landing_slice.land_slice(context)
        case "settle":
            landing_fix.settle(context)
        case "escalate_ledger":
            landing_fix.escalate_ledger(context)
        case "escalate_adr":
            landing_fix.escalate_adr(context)
        case "apply_adr_decision":
            landing_adr.apply_adr_decision(context)
        case "regenerate_master":
            landing_regenerate.regenerate_master(context)
        case "wait" | "none":
            context.log(f"agentic: land: {context.task_id}: {context.head} {kind}: nothing to do")
        case "fix_pr_body":
            landing_body.fix_pr_body(context)
        case "escalate_api_break":
            landing_body.escalate_api_break(context)
        case _:
            assert_never(kind)


@dataclass(frozen=True)
class _Unsettled:
    """What `landing_sync.settle_regeneration` reads when `land` finishes a regeneration cut after
    its push: the turn has assessed nothing yet, so there is no step or facts to hand."""

    task_id: str
    cfg: Configuration
    ports: Ports
    head: str
    upstream: Upstream
    log: Callable[[str], None]
    lane: bool
    resume: Callable[[int], int | None] | None = None
    await_resume: Callable[[str], ResumeStart] | None = None


def _settle_unsettled(
    task_id: str,
    cfg: Configuration,
    raw: TaskState,
    reference: str,
    ports: Ports,
    upstream: Upstream,
    log: Callable[[str], None],
    lane: bool,
) -> LandResult | None:
    """GH-1273: a `regenerate_master` cut after its push (`landing_rules.regeneration_unsettled`)
    is carried and resolved in one write before anything else runs on the turn: no recovery, no
    table, no spawn. `None` when there is nothing unsettled."""
    written = rules.live_lane_landing(raw) if lane else landing_plan.live_entries(raw)
    if not written or written[-1].get("step") != "regenerate_master":
        return None
    try:
        pull_request = ports.tracker.pull_request(reference)
    except (ValueError, OSError):
        return None
    if pull_request is None or pull_request.state != "OPEN" or pull_request.head_oid is None:
        return None
    head = pull_request.head_oid
    if not landing_rules.regeneration_unsettled(
        written, raw.get("reintegrations", []), head, lane=lane
    ):
        return None
    context = _Unsettled(task_id, cfg, ports, head, upstream, log, lane)
    landing_sync.settle_regeneration(context, raw, head)
    return LandResult("dispatched", step="regenerate_master")
