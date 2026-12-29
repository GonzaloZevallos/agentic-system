"""The technical solution (README.md, 4; ADR-0014): the ephemeral Tech Lead
interviews Tech Lead, who then writes the plan from its own session. The ADRs the
interview leaves are committed on the task branch (ADR-0011); the subtasks enter the
state pending, each to get its branch when a Developer starts it.

The plan also leaves the invariants, the rules every subtask honours (issue #42), and
what the subtasks need beyond a merge to work together. The invariants are the one
channel between reviews that works in the first wave: the findings table is empty
while the first Developers build, and these are written before anybody codes. The
ephemeral proposes them from what the grill uncovered; the Tech Lead adopts them or
rejects them with a reason in the plan, which is what makes the ephemeral's grilling
measurable (issue #28)."""

from __future__ import annotations

import copy
import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from agentic.shared.configuration import Configuration, experiment_snapshot

from ..domain import (
    carve_out,
    ci_workflow,
    cost_history,
    docs,
    drawing,
    drawing_answer,
    plan_revision,
    plan_route,
    plan_view,
    rules,
    schemas,
    size_budget,
    spec_assumptions,
    surface_derivation,
    task_path,
    tracker_items,
)
from ..domain.design import Design
from ..domain.output_repair import REPAIRS, Repair
from ..domain.roles import (
    INTERVIEW_SOLUTION,
    INTERVIEW_SOLUTION_PLATFORM,
    PLAN_SIZER,
    TECH_LEAD_CRITIC,
    TECH_LEAD_CRITIC_PLATFORM,
    TECH_LEAD_REVIEWER,
    Interview,
)
from ..domain.task import (
    INTEGRATION,
    WAITING_ON_HUMAN,
    PlanHeld,
    PlanRoute,
    RefusalRule,
    Subtask,
    TaskState,
    apply,
)
from . import base_workflows, plan_carve_out, promotion
from .checkouts import SetupFailed, task_base, task_checkout_in_thread
from .interview import interview
from .plan_carve_out import carved
from .ports import Ports
from .reflect_run import closed_documents
from .run_role import Check, Output, finish, run_role, soft_failure

# How the comment that said a part was built whole without asking started. Legacy (GH-592):
# nothing posts it any more, but issues carry it and a resume still looks past it
# (`resume.SYSTEM_COMMENTS`).
PART_BUILT_WHOLE = "Part built whole: "

# The ephemeral-arm skip path's own value for the existing `{{proposed_invariants}}`
# placeholder (issue #28): no prompt file is edited -- doing so would move
# `prompts.fingerprint` for both arms and every future task (ADR-0005, ADR-0008) -- so
# what changes is this value, never the text around it.
_SKIPPED_PROPOSAL = (
    "No ephemeral interview ran this time (issue #28, ephemeral-arm): there is nothing "
    "proposed to adopt or reject. Write the invariants yourself, from the definition "
    "and the product knowledge alone."
)


async def plan(state: TaskState, cfg: Configuration, ports: Ports) -> TaskState:
    spec = solution_interview(state)
    try:
        task = await task_checkout_in_thread(state, cfg, ports)
    except SetupFailed as unprepared:
        return finish(state, unprepared.patch(spec.author), ports)
    history = cost_history.build(closed_documents(ports))
    # Read once per call, on every route; an unreadable stack raises here, it is never no design.
    design = ports.stack.design(task_base(state, ports))
    carried: TaskState = {}
    pre_estimate: float | None = None
    files: int | None = None
    if carve_out.carve_out_pending(state):
        # An earlier run left a carve-out unfinished (GH-722): it ends before any role runs.
        steps = _steps(cfg, state, history, _part_of(state), ports, None)
        return _finished(state, await carved(state, {}, {}, None, steps, ports), ports)
    if plan_revision.revising(state):
        return await _replan(state, spec, cfg, ports, task.path, history, design)
    if plan_route.sizes(state.get("assignment"), cfg.plan_review):
        carried, size = await _size(state, cfg, ports, task.path, history)
        if carried.get("escalation_class") is not None:
            return finish(state, carried, ports)
        pre_estimate = size["estimated_cost_usd"] if size else None
        files = size["estimated_files"] if size else None
        route = plan_route.route(cfg.plan_review, pre_estimate, cfg.plan_interview_min_usd)
        recorded = _route_record(pre_estimate, files, cfg, route)
        if plan_route.takes_critic(route):
            return await _plan_with_critic(
                state, spec, cfg, ports, task.path, history, carried, recorded, design
            )
        carried = apply(carried, {"plan_route": recorded})
    if cfg.skip_ephemeral:
        return await _plan_cold(state, spec, cfg, ports, task.path, history, design, carried)
    return await _interview_and_plan(state, spec, cfg, ports, task.path, history, carried, design)


async def _replan(
    state: TaskState,
    spec: Interview,
    cfg: Configuration,
    ports: Ports,
    cwd: Path,
    history: cost_history.History,
    design: Design | None,
) -> TaskState:
    """The plan stage of a promoted task (GH-591): it revises, it never starts a new
    interview. `plan_route.after_promotion` picks the existing interview's resume (the retake
    gives it two rounds of margin) or the critic once; `plan_route` records `after_promotion`."""
    stage = plan_route.after_promotion(bool(state.get("sections", {}).get(spec.section)))
    prior = state.get("plan_route")
    recorded: PlanRoute = {
        **(prior or _route_record(None, None, cfg, "interview" if stage == "resume" else "critic")),
        "after_promotion": True,
    }
    if stage == "critic":
        return await _plan_with_critic(state, spec, cfg, ports, cwd, history, {}, recorded, design)
    carried = apply({}, {"plan_route": recorded})
    return await _interview_and_plan(state, spec, cfg, ports, cwd, history, carried, design)


def _plan_over_cap(landed: TaskState) -> task_path.PromoteRequest | None:
    """The `plan_over_cap` request (GH-591): `rules.plan_over_cap_request` decides when a light
    plan has more subtasks than the cap; it is applied in the same node after any role request."""
    return rules.plan_over_cap_request(landed)


def _declared(
    plan: Mapping[str, Any] | None, design: Design | None
) -> tuple[drawing.Departure, ...]:
    """The departures the plan that stands declares, as `drawing.Departure`; none without a
    `design`, where they are ignored, or when nothing was delivered."""
    if design is None or plan is None:
        return ()
    return tuple(drawing.Departure(**raw) for raw in plan.get("drawing_departures") or [])


def _finished(
    state: TaskState,
    patch: TaskState,
    ports: Ports,
    *,
    design: Design | None = None,
    plan: Mapping[str, Any] | None = None,
    holdable: bool = False,
) -> TaskState:
    """`finish` after the plan node's system step, in a fixed order. (a) A patch that already
    escalated goes on as it is. (b) With a `design`, a plan that stands with subtasks and
    declares a departure the owner has not answered is escalated before anything is built:
    `drawing_answer.escalation_patch` words and records it, and the patch loses its subtasks, its
    promotion request and its cleared `plan_due`, so nothing is dispatched or promoted and the
    re-plan the owner's answer owes stays owed. (c) Otherwise a promotion the model asked for, or
    the cap asked for, is applied here through `task_path.promote` (the node is serialized) and
    never left in the document; a refusal's notice goes to the Tech Lead's section.

    `plan` is the accepted `output.data` and `holdable` says the plan that stands is the one the
    node judged (no carve-out replaced it): only then does the escalation of (b) keep the plan in
    `plan_held` (GH-1004), with the departures it declared, the round just composed and the
    estimate the patch stored. No other branch writes it."""
    departures = _declared(plan, design)
    landed = apply(state, patch)
    if (
        design is not None
        and not patch.get("escalated")
        and "subtasks" in patch
        and not landed.get("parts")
        and not rules.tracker_only_plan(landed)
    ):
        split = drawing_answer.plan_split(landed, departures)
        if split.open:
            unbuilt: TaskState = {
                k: v
                for k, v in patch.items()
                if k not in ("subtasks", "plan_promote_request", "plan_due")
            }
            asked = drawing_answer.escalation_patch(landed, split.open, ports.now(), stage="plan")
            paused = rules.logged({**unbuilt, **asked}, at=ports.now())
            if holdable and plan is not None:
                paused["plan_held"] = PlanHeld(
                    # Deep copies: no object of the record is shared with the patch or with
                    # another field, or one `yaml.safe_dump` would write anchors and aliases.
                    plan=copy.deepcopy(dict(plan)),
                    departures=copy.deepcopy(list(plan.get("drawing_departures") or [])),
                    round=asked["drawing_escalation"]["round"],
                    estimate=copy.deepcopy(patch["estimate"]),
                )
            paused["status"] = WAITING_ON_HUMAN
            return finish(state, cast(TaskState, paused), ports)
    request = patch.get("plan_promote_request") or _plan_over_cap(landed)
    kept: TaskState = {k: v for k, v in patch.items() if k != "plan_promote_request"}
    if request is None:
        return finish(state, _asked(state, kept, False, ports), ports)
    moved, notice = task_path.promote(
        landed, request["from_role"], request["kind"], ports.now(), request["text"]
    )
    kept = apply(kept, dict(moved))
    # The system is no section of the document: its notice, if any, goes to the Tech Lead's.
    section = (
        request["from_role"] if request["from_role"] != "system" else promotion.NOTICE_FALLBACK
    )
    kept = apply(kept, promotion.refusal_notice(apply(state, kept), section, notice))
    return finish(state, _asked(state, kept, "promotion" in moved, ports), ports)


async def _stand(
    state: TaskState,
    delivered: TaskState,
    judged: TaskState,
    output: Output | None,
    steps: plan_carve_out.PlanSteps,
    ports: Ports,
    design: Design | None,
) -> TaskState:
    """`_finished` over what the carve-out leaves of the plan. The plan stands as judged only when
    `carved` hands back `judged` itself, which is when the plan may be held (GH-1004)."""
    stood = await carved(state, delivered, judged, output, steps, ports)
    return _finished(
        state,
        stood,
        ports,
        design=design,
        plan=output.data if output else None,
        holdable=stood is judged,
    )


def _asked(state: TaskState, kept: TaskState, applied: bool, ports: Ports) -> TaskState:
    """`kept` with the plan's `human` tracker items raised as a `questions` escalation (GH-784):
    the owner is asked at the end of a plan that stands, before anything is built. A plan that
    escalated, split into parts, was promoted (it is re-planned), has only tracker work, or
    belongs to a spec task asks nothing here. A refused or no-op promotion request still asks.
    The guards read `landed`, the state after the patch: a standing plan has cleared `plan_due`."""
    landed = apply(state, kept)
    if (
        kept.get("escalated")
        or landed.get("parts")
        or applied
        or rules.tracker_only_plan(landed)
        or state.get("spec")
    ):
        return kept
    human = tracker_items.escalate_human(landed, ports.now())
    return apply(kept, human) if human else kept


async def _interview_and_plan(
    state: TaskState,
    spec: Interview,
    cfg: Configuration,
    ports: Ports,
    cwd: Path,
    history: cost_history.History,
    carried: TaskState,
    design: Design | None,
) -> TaskState:
    """The full solution stage (ADR-0014): the interview, then the Tech Lead from its own
    session. `carried` is what earlier calls of this node already put in the patch (the
    sizer, a cold draft); the roles read `state` with it applied and every cap sees its spend."""
    base = apply(state, carried) if carried else state
    transcript, patch = await interview(base, spec, cfg, ports, cwd=cwd)
    ports.workspace.commit_all(cwd, f"{state['id']}: solution interview")
    patch = _joined(carried, patch)
    if transcript is None:
        return finish(state, patch, ports)
    interviewed = apply(state, patch)
    part_of = _part_of(state)
    output, written = await run_role(
        interviewed,
        spec.author,
        cfg,
        ports,
        check=estimate_check(cfg, interviewed, history, part_of, ports, design),
        repair=plan_repair(),
        cwd=cwd,
        resume=transcript.sessions.get(spec.author_side.slug),
        proposed_invariants=_proposed(state, spec, transcript.invariants),
        cost_history=history.text(),
        plan_shape_rule=rules.plan_shape_text(cfg.plan_shape),
        size_budget=size_budget.budget_text(rules.part_size_ratio(history, part_of)),
        split_part=rules.split_part_text(part_of),
        docs_plan=docs.plan_text(ports.stack.docs(task_base(state, ports))),
        parts_remedy=rules.parts_remedy_text(part_of),
        parts_step=rules.parts_step_text(part_of),
        parts_field=rules.parts_field_text(part_of),
        tracker_with_parts=rules.TRACKER_WITH_PARTS,
        tracker_item_kinds=tracker_items.kinds_text(),
    )
    output, floored = _floored(output, interviewed, history)
    gate = _spec_gate(state, output, spec.author.name, ports.now())
    if _escalated(gate):
        return finish(state, apply(apply(patch, written), gate or {}), ports)
    delivered = apply(
        patch,
        _delivered(
            cfg,
            output,
            written,
            spec.author.name,
            floored,
            plan_revision.revised_from(state),
            stored_surfaces=state.get("security_surfaces", []),
        ),
    )
    delivered = _covered(state, apply(delivered, gate) if gate else delivered, floored)
    judged = _after_delivery(state, delivered, part_of, output, history, at=ports.now())
    steps = _steps(
        cfg,
        state,
        history,
        part_of,
        ports,
        _lazy_check(cfg, interviewed, history, part_of, ports, design),
        output,
    )
    return await _stand(state, delivered, judged, output, steps, ports, design)


def _joined(carried: TaskState, patch: TaskState) -> TaskState:
    """`patch` after what the node carried: the reducers fold both, and with nothing carried
    the patch is returned untouched, so the default path builds exactly what it always did."""
    return apply(carried, patch) if carried else patch


def _route_record(
    pre_estimate: float | None,
    files: int | None,
    cfg: Configuration,
    route: plan_route.Route,
    *,
    misrouted: bool = False,
    critic: plan_route.CriticState = "skipped",
) -> PlanRoute:
    return {
        "pre_estimate_usd": pre_estimate,
        "files": files,
        "threshold_usd": cfg.plan_interview_min_usd,
        "route": route,
        "misrouted": misrouted,
        "critic": critic,
    }


async def _size(
    state: TaskState,
    cfg: Configuration,
    ports: Ports,
    cwd: Path,
    history: cost_history.History,
) -> tuple[TaskState, dict | None]:
    """The sizer's pre-estimate (GH-472): its patch and its data, `None` when it failed. It
    writes no section, so the run is the only trace it leaves besides its cost. A stop
    (cap) comes back as the escalation itself, with `escalation_class` set."""
    output, patch = await run_role(
        state, PLAN_SIZER, cfg, ports, cwd=cwd, cost_history=history.text()
    )
    if output is None:
        kept, _ = soft_failure(patch)
        return kept, None
    patch.pop("sections", None)
    return patch, output.data


def _part_of(state: TaskState) -> tuple[str, int, int] | None:
    """The `(task id, part, depth)` of a task that is a part of a split, else `None`."""
    return rules.split_part_of(state.get("description", ""))


def estimate_check(
    cfg: Configuration,
    state: TaskState,
    history: cost_history.History,
    part_of: tuple[str, int, int] | None,
    ports: Ports,
    design: Design | None,
) -> Check:
    """The plan check both arms share: the structural one plus the estimate's refusals,
    which read the history, what the task has spent so far and whether the task is a part
    (ADR-0054). It also holds the names the base's workflows can report, so a `ci_required`
    name no check run carries is refused while the plan is written (GH-485). With a `design` a
    departure the owner rejected may not be declared again; without one the map is empty."""
    base = task_base(state, ports)
    return schemas.plan_check_for(
        history,
        _spent(state),
        fit_waived=bool(state.get("fit_waived")),
        part_of=part_of,
        workflow=ci_workflow.check_run_names(base_workflows.workflow_texts(ports, base)),
        stack_ci=_stack_ci(ports, base),
        plan_shape=cfg.plan_shape,
        # The integration unit is the system's, not the model's: a plan never lists it.
        existing_ids=(
            tuple(i for i in state["subtasks"] if i != INTEGRATION)
            if plan_revision.revising(state)
            else ()
        ),
        path=task_path.path_of(state),
        path_label=task_path.path_label_of(state),
        size_ratio=rules.part_size_ratio(history, part_of),
        has_spec=bool(state.get("spec")),
        spec_path=state["spec"]["path"] if state.get("spec") else None,
        rejected=drawing_answer.rejected_keys(state) if design is not None else {},
    )


def plan_repair() -> Mapping[RefusalRule, Repair]:
    """The repairs of a plan's raw output (`output_repair.REPAIRS`, GH-1016), for every role call
    that passes `estimate_check`: the draft after the interview and the cold draft. The fit
    and the size budget stay in the check, which names the rule; a repair applies that rule
    alone and never recomputes them. The carve-out's remainder check never gets it: the remainder
    is composed by the system, not a role's raw output (`plan_carve_out`)."""
    return REPAIRS


def _spec_gate(state: TaskState, output: Output | None, role: str, at: str) -> TaskState | None:
    """What the spec makes of a plan that raised `spec_conflict` (GH-594). Pure. `None` when the
    task has no spec, nothing was delivered or the plan raised no conflict: the route then runs
    exactly as it does without a spec. Otherwise `spec_assumptions.conflict_step` decides: an
    undecided conflict is the escalation patch (`conflict_escalation` builds it, so the plan
    builds nothing); one the owner decided is one assumption row under `role`."""
    if not state.get("spec") or output is None:
        return None
    cause = output.data.get("spec_conflict")
    if not cause:
        return None
    step = spec_assumptions.conflict_step(state, cause)
    if step == spec_assumptions.ESCALATE:
        return spec_assumptions.conflict_escalation(
            state, cause, f"Spec {cause} raised in the plan", "plan", at
        )
    return {"assumptions": [{"role": role, "text": step}]}


def _escalated(gate: TaskState | None) -> bool:
    return gate is not None and gate.get("escalation_class") is not None


def _spent(state: TaskState) -> float:
    """What the task has spent before the call that `state` is read for: the one figure the
    plan check and the raise of the estimate share (GH-529)."""
    return state.get("cost_usd", 0.0) + state.get("landing_cost_carried", 0.0)


@dataclass(frozen=True)
class _Floored:
    """An estimate the system raised, with the line the plan's section carries about it."""

    raised: cost_history.Raise
    line: str


def _floored(
    output: Output | None, state: TaskState, history: cost_history.History
) -> tuple[Output | None, _Floored | None]:
    """The delivered output with its estimate raised, when the Tech Lead's figure is below a
    floor. `state` is the one the plan check was built from, so the spent figure and the
    subtask count are the ones the check judged fit with, and `cost_history.raised_estimate`
    is the only place that computes the figure (GH-529). Everything downstream reads the
    returned output: the regate, the fit for parts and the estimate write."""
    if output is None:
        return None, None
    data = output.data
    spent = _spent(state)
    size = schemas.floor_size(data)
    raised = cost_history.raised_estimate(data["estimated_cost_usd"], spent, history, size)
    if raised is None:
        return output, None
    median = None if size is None else cost_history.bucket_median(history, size)
    line = plan_view.raised_estimate_line(
        raised.declared_usd, raised.cost_usd, raised.cause, spent, median
    )
    floored = dataclasses.replace(output, data={**data, "estimated_cost_usd": raised.cost_usd})
    return floored, _Floored(raised, line)


def _covered(state: TaskState, patch: TaskState, floored: _Floored | None) -> TaskState:
    """A raised estimate never stays below what the task has spent once the plan node's own
    calls are paid: its stored figure is lifted to the cost after the node. A plan the
    system did not raise is left as the Tech Lead wrote it."""
    if floored is None:
        return patch
    after = state.get("cost_usd", 0.0) + patch.get("cost_usd", 0.0)
    after += state.get("landing_cost_carried", 0.0)
    estimate = patch["estimate"]
    return {**patch, "estimate": {**estimate, "cost_usd": max(estimate["cost_usd"], after)}}


def _stack_ci(ports: Ports, base: str) -> tuple[str, ...]:
    """The stack's `ci:` names at the base; none when the stack cannot be read."""
    try:
        return ports.stack.ci(base)
    except ValueError:
        return ()


def _after_delivery(
    state: TaskState,
    patch: TaskState,
    part_of: tuple[str, int, int] | None,
    output: Output | None,
    history: cost_history.History,
    *,
    at: str,
) -> TaskState:
    """The one place a part's plan is judged over the line (ADR-0054, GH-592), on both arms.
    Pure. A part below the depth cap splits again, and the plan check already refused
    subtasks that do not fit, so nothing is judged here. A part at the cap (`rules.
    MAX_SPLIT_DEPTH`) that delivered subtasks the fit does not accept, with no waiver
    recorded before this change, pauses once to ask the human to narrow it or stop: the plan
    stays in the Tech Lead's section and no subtask is queued, so a resume plans again and
    nothing is built whole; `schemas.plan_fits` decides, so the text quotes its figures. A
    part at the cap that fits as declared comes back as a new patch, `no_size_margin` true."""
    if (
        output is None
        or part_of is None
        or part_of[2] < rules.MAX_SPLIT_DEPTH
        or state.get("fit_waived")
        or not patch.get("subtasks")
    ):
        return patch
    fit = schemas.plan_fits(
        output.data, history, size_ratio=rules.part_size_ratio(history, part_of)
    )
    if fit.fits:  # with no declared size, no margin was lifted
        return patch if fit.size is None else {**patch, "no_size_margin": True}
    # A plan that is not built leaves nothing alive: no subtasks, no tracker items (GH-798;
    # they would read as a tracker-only plan once the question is answered) and no cleared
    # `plan_due`, which only a plan that stands writes.
    unbuilt = {
        key: value
        for key, value in patch.items()
        if key not in ("subtasks", "tracker_items", "plan_due")
    }
    return apply(unbuilt, rules.part_over_line(state["id"], part_of, fit, at=at))


def _judged_remainder(
    history: cost_history.History,
    data: Mapping[str, object],
    state: TaskState,
    part_of: tuple[str, int, int] | None,
) -> plan_carve_out.Judged:
    """The one place a carve-out's remainder is judged (GH-722): its estimate raised by
    `_floored` once, over `state`, then `schemas.plan_fits` with the plan's own history and the
    ratio of the task's marker `part_of` (`rules.part_size_ratio`). The raise travels in
    `Judged.floor` to `land`, which never recomputes it."""
    raised, floor = _floored(Output(text="", data=dict(data)), state, history)
    assert raised is not None
    fit = schemas.plan_fits(
        raised.data, history, size_ratio=rules.part_size_ratio(history, part_of)
    )
    return plan_carve_out.Judged(raised, fit, floor)


def _lazy_check(
    cfg: Configuration,
    state: TaskState,
    history: cost_history.History,
    part_of: tuple[str, int, int] | None,
    ports: Ports,
    design: Design | None,
) -> Check:
    """`estimate_check`, built only when a remainder is checked: a plan with no carve-out
    reads nothing more than it did."""

    def check(data: dict) -> None:
        estimate_check(cfg, state, history, part_of, ports, design)(data)

    return check


def _steps(
    cfg: Configuration,
    state: TaskState,
    history: cost_history.History,
    part_of: tuple[str, int, int] | None,
    ports: Ports,
    check: Check | None,
    output: Output | None = None,
) -> plan_carve_out.PlanSteps:
    """What the plan lends the carve-out (GH-722). `land` routes the remainder through the plan's
    own delivery: what `_delivered` produces replaces the delivered patch's own, key by key, and
    `_covered` and `_after_delivery` judge it as they judge any plan. `output` is the plan the
    carve-out starts from, whose fit is the decision the pause quotes. `part_of` is the task's
    own marker and alone decides the ratio; the stand-in marker of `PlanSteps` only words the
    pause."""
    section = solution_interview(state).author.name

    def land(
        current: TaskState, base: TaskState, judged: plan_carve_out.Judged, written: TaskState
    ) -> TaskState:
        floor = judged.floor if isinstance(judged.floor, _Floored) else None
        fresh = _delivered(
            cfg,
            judged.output,
            written,
            section,
            floor,
            plan_revision.revised_from(current),
            stored_surfaces=current.get("security_surfaces", []),
        )
        patch = {**base, **fresh, "sections": {**base.get("sections", {}), **fresh["sections"]}}
        if "ci_required" in base and "ci_required" not in fresh:
            patch["ci_required"] = []
        covered = _covered(current, cast(TaskState, patch), floor)
        return _after_delivery(current, covered, part_of, judged.output, history, at=ports.now())

    return plan_carve_out.PlanSteps(
        judge_remainder=lambda data, at: _judged_remainder(history, data, at, part_of),
        land=land,
        check=check,
        part_of=part_of or (state["id"], 0, rules.MAX_SPLIT_DEPTH),
        cfg=cfg,
        fit=None
        if output is None
        else schemas.plan_fits(
            output.data, history, size_ratio=rules.part_size_ratio(history, part_of)
        ),
    )


async def _plan_cold(
    state: TaskState,
    spec: Interview,
    cfg: Configuration,
    ports: Ports,
    cwd: Path,
    history: cost_history.History,
    design: Design | None,
    carried: TaskState | None = None,
) -> TaskState:
    """The ephemeral-arm skip path (issue #28): no interviewer, no interviewee, no
    consultation, no transcript -- the Tech Lead's own cold call is the whole solution
    stage, with no `resume` and the interview's section absent from `state["sections"]`
    (`run_role.context_for` already tolerates a `reads` entry the state lacks; a test at
    that seam proves it, since this brief asks it never be assumed).

    `commit_all` still runs, on the checkout `task_checkout` just prepared: the tree is
    clean, so it returns `None` and no branch is needed, the same call the interview
    path makes right before its own Tech Lead call -- kept here for the same reason,
    not special-cased away. `carried` is what the node already put in its patch (the sizer)."""
    ports.workspace.commit_all(cwd, f"{state['id']}: solution interview")
    part_of = _part_of(state)
    base = apply(state, carried) if carried else state
    output, written = await _cold_draft(
        base, spec, cfg, ports, cwd, history, _SKIPPED_PROPOSAL, design
    )
    output, floored = _floored(output, base, history)
    gate = _spec_gate(state, output, spec.author.name, ports.now())
    if _escalated(gate):
        return finish(state, _joined(carried or {}, apply(written, gate or {})), ports)
    delivered = _joined(
        carried or {},
        _delivered(
            cfg,
            output,
            written,
            spec.author.name,
            floored,
            plan_revision.revised_from(state),
            stored_surfaces=state.get("security_surfaces", []),
        ),
    )
    delivered = _covered(state, apply(delivered, gate) if gate else delivered, floored)
    judged = _after_delivery(state, delivered, part_of, output, history, at=ports.now())
    steps = _steps(
        cfg,
        state,
        history,
        part_of,
        ports,
        _lazy_check(cfg, base, history, part_of, ports, design),
        output,
    )
    return await _stand(state, delivered, judged, output, steps, ports, design)


async def _cold_draft(
    state: TaskState,
    spec: Interview,
    cfg: Configuration,
    ports: Ports,
    cwd: Path,
    history: cost_history.History,
    proposed_invariants: str,
    design: Design | None,
    *,
    resume: str | None = None,
    extra_input: str = "",
) -> tuple[Output | None, TaskState]:
    """One Tech Lead call over `state` with no interview behind it: the whole solution stage
    of the skip arm, the draft of the critic arm and, with `resume` and `extra_input`, its one
    revision. It delivers nothing and saves nothing: `_delivered` and `finish` are the
    caller's, once."""
    part_of = _part_of(state)
    return await run_role(
        state,
        spec.author,
        cfg,
        ports,
        check=estimate_check(cfg, state, history, part_of, ports, design),
        repair=plan_repair(),
        cwd=cwd,
        resume=resume,
        extra_input=extra_input,
        proposed_invariants=proposed_invariants,
        cost_history=history.text(),
        plan_shape_rule=rules.plan_shape_text(cfg.plan_shape),
        size_budget=size_budget.budget_text(rules.part_size_ratio(history, part_of)),
        split_part=rules.split_part_text(part_of),
        docs_plan=docs.plan_text(ports.stack.docs(task_base(state, ports))),
        parts_remedy=rules.parts_remedy_text(part_of),
        parts_step=rules.parts_step_text(part_of),
        parts_field=rules.parts_field_text(part_of),
        tracker_with_parts=rules.TRACKER_WITH_PARTS,
        tracker_item_kinds=tracker_items.kinds_text(),
    )


async def _plan_with_critic(
    state: TaskState,
    spec: Interview,
    cfg: Configuration,
    ports: Ports,
    cwd: Path,
    history: cost_history.History,
    carried: TaskState,
    recorded: PlanRoute,
    design: Design | None,
) -> TaskState:
    """The critic arm (GH-472, ADR-0086): the Tech Lead plans cold, one critic reviews the
    draft in a fresh session, the Tech Lead revises once from its own session. A draft whose
    estimate reaches the threshold was misrouted and gets the full interview instead.

    Every call adds its run and its cost to the one patch the node returns, and the caps of
    each see the spend before it. Exactly one delivery and one `finish`, over the final plan."""
    ports.workspace.commit_all(cwd, f"{state['id']}: solution interview")
    part_of = _part_of(state)
    name = spec.author.name
    # Recorded from the start, so a node that escalates before it delivers still says its route.
    carried = apply(carried, {"plan_route": recorded})
    drafting = apply(state, carried)
    draft, draft_patch = await _cold_draft(
        drafting, spec, cfg, ports, cwd, history, _SKIPPED_PROPOSAL, design
    )
    carried = apply(carried, draft_patch)
    if draft is None:
        return finish(state, carried, ports)
    draft, draft_floored = _floored(draft, drafting, history)
    drafted = apply(state, carried)
    drafted_gate = _spec_gate(state, draft, name, ports.now())
    if _escalated(drafted_gate):
        # An undecided conflict in the draft stops here: no critic, no revision, no interview.
        return finish(state, apply(carried, drafted_gate or {}), ports)
    regated = plan_route.regate(draft.data["estimated_cost_usd"], cfg.plan_interview_min_usd)
    if not recorded.get("after_promotion") and not plan_route.takes_critic(regated):
        carried = apply(carried, {"plan_route": {**recorded, "route": regated, "misrouted": True}})
        return await _interview_and_plan(state, spec, cfg, ports, cwd, history, carried, design)
    draft_text = drafted["sections"][name]
    if spec is INTERVIEW_SOLUTION_PLATFORM:
        critique, critic_patch = await run_role(
            drafted, TECH_LEAD_CRITIC_PLATFORM, cfg, ports, cwd=cwd, plan_draft=draft_text
        )
    else:
        critique, critic_patch = await run_role(
            drafted, TECH_LEAD_CRITIC, cfg, ports, cwd=cwd, plan_draft=draft_text
        )
    critic_state: plan_route.CriticState = "ran"
    final, floored = draft, draft_floored
    if critique is None:
        critic_patch, stopped = soft_failure(critic_patch)
        carried = apply(carried, critic_patch)
        if stopped:
            return finish(state, carried, ports)
        written, critic_state = {"sections": {name: drafted["sections"][name]}}, "failed"
    else:
        carried = apply(carried, critic_patch)
        revising = apply(state, carried)
        revision, revised = await _cold_draft(
            revising,
            spec,
            cfg,
            ports,
            cwd,
            history,
            _critic_proposed(critique.data["invariants_proposed"]),
            design,
            resume=draft.session_id or None,
            extra_input=_critique_input(critique.data["findings"]),
        )
        if revision is not None:
            final, floored = _floored(revision, revising, history)
            written = revised
        else:
            # The draft stands; the failed revision's attempts were paid and are kept.
            revised, stopped = soft_failure(revised)
            carried = apply(carried, revised)
            if stopped:
                return finish(state, carried, ports)
            written = {"sections": {name: drafted["sections"][name]}}
    gate = _spec_gate(state, final, name, ports.now())
    if _escalated(gate):
        return finish(state, apply(apply(carried, written), gate or {}), ports)
    delivered = _delivered(
        cfg,
        final,
        written,
        name,
        floored,
        plan_revision.revised_from(state),
        stored_surfaces=state.get("security_surfaces", []),
    )
    if gate:
        delivered = apply(delivered, gate)
    route_state: TaskState = {"plan_route": {**recorded, "critic": critic_state}}
    covered = _covered(state, apply(apply(carried, delivered), route_state), floored)
    judged = _after_delivery(state, covered, part_of, final, history, at=ports.now())
    checking = _lazy_check(cfg, apply(state, carried), history, part_of, ports, design)
    steps = _steps(cfg, state, history, part_of, ports, checking, final)
    return await _stand(state, covered, judged, final, steps, ports, design)


def _critique_input(findings: list[dict]) -> str:
    """The critic's findings as the Tech Lead reads them on its one revision."""
    lines = [
        "## Plan critic: findings",
        "",
        "A critic reviewed your draft in a fresh context. Revise the plan once: fix what is "
        "blocking, take what is important unless you can say why not, and leave an "
        "observation if it does not change the plan.",
        "",
    ]
    for number, finding in enumerate(findings, 1):
        lines.append(f"{number}. [{finding['severity']}] {finding['place']}: {finding['claim']}")
        if finding.get("evidence"):
            lines.append(f"   Evidence: {finding['evidence']}")
    if not findings:
        lines.append("The critic found nothing it could back; deliver the plan as it stands.")
    return "\n".join(lines)


def _critic_proposed(invariants: list[str]) -> str:
    """What the critic proposed, for the revision's `{{proposed_invariants}}`: the Tech Lead
    adopts or rejects each one with a reason, as with the ephemeral's."""
    listed = "\n".join(f"- {line}" for line in invariants) or "- none"
    return (
        "The plan critic proposed these invariants after reading your draft. Adopt or reject "
        f"each one, with a reason, in the plan:\n\n{listed}"
    )


def _delivered(
    cfg: Configuration,
    output: Output | None,
    written: TaskState,
    section: str,
    floored: _Floored | None = None,
    revising: Mapping[str, Subtask] | None = None,
    *,
    stored_surfaces: object,
) -> TaskState:
    """What a successful plan call adds to its own patch, on either path: the subtasks,
    the invariants, the integration brief, the estimate (ADR-0054), the status -- or, for a
    plan that does not fit, the parts instead of the subtasks -- and the
    experiment snapshot
    (issue #28) -- `{}` when both switches are at their default, which
    `document.render` then omits, so the default path's document does not move.

    `section` is the Tech Lead's own section key (`spec.author.name`, the same on both
    paths): once `written["subtasks"]` exists, that section's markdown is repaired in
    place to carry a complete `### Subtasks` block (issue #152, `plan_view.with_
    subtasks_block`), never touching `Tech Lead (vN)` or any other section -- the text
    being written here is never versioned (`rules.sections_for` versions only the
    earlier delivery).

    `floored` is set when the system raised the estimate (GH-529): the Tech Lead's own figure
    is kept as `declared_usd` and its section says so; it is `None`, and the document
    unchanged, for a plan that cleared both floors.

    `stored_surfaces` is the security declaration the task already holds; it has no default, so
    no caller can forget it and lose an area (GH-1579)."""
    if output is not None:
        # The union, never a replacement: a re-plan or a carve-out remainder may describe only
        # the pending work. A plan record saved before the field has none to add.
        written["security_surfaces"] = surface_derivation.union(
            stored_surfaces, output.data.get("security_surfaces", [])
        )
        written["invariants"] = output.data["invariants"]
        written["integration_brief"] = output.data["integration"].strip()
        if output.data.get("performance"):
            written["performance"] = output.data["performance"]
        if output.data.get("ci_required"):
            # The checks the issue's done criteria need green (GH-371); absent otherwise,
            # so the document of an old task, or of one with no such check, is unchanged.
            written["ci_required"] = list(output.data["ci_required"])
        # GH-610: the approved API break's sanitized reason; a re-plan replaces it, an empty one
        # included (no break), and `document.render` omits an empty one.
        written["api_break"] = str(output.data.get("api_break") or "").strip()
        # Always written, an empty list included: a re-plan replaces the list it found
        # (GH-538). `document.render` omits an empty one.
        written["required_paths"] = list(output.data.get("required_paths") or [])
        written["no_size_margin"] = False  # reset by every delivery; `_after_delivery` sets True
        written["estimate"] = {
            "cost_usd": output.data["estimated_cost_usd"],
            "files": output.data["estimated_files"],
        }
        if (declared := schemas.declared_size(output.data)) is not None:
            written["planned_size"] = declared
        if floored is not None:
            written["estimate"]["declared_usd"] = floored.raised.declared_usd
            written["sections"][section] = (
                f"{written['sections'][section].rstrip()}\n\n{floored.line}"
            )
        written["status"] = "planned"
        # The re-plan the owner's decision owed is done (GH-798); only a delivered plan clears it.
        written["plan_due"] = False
        # A promotion the Tech Lead asks for (GH-591): stored, never applied here; the plan
        # node's serialized system step applies it after the model ran.
        written.update(promotion.plan_requested(written, section, output.data.get("promote")))
        # Always written, an empty list included: a re-plan clears the items an earlier plan
        # left (GH-663). The block is added only when there are items.
        written["tracker_items"] = list(output.data.get("tracker_items") or [])
        if written["tracker_items"]:
            written["sections"][section] = plan_view.with_system_items_block(
                plan_view.with_tracker_items_block(
                    written["sections"][section], written["tracker_items"]
                ),
                written["tracker_items"],
            )
        reviewer_model = cfg.model_for(TECH_LEAD_REVIEWER.slug, TECH_LEAD_REVIEWER.kind)
        written["experiment"] = experiment_snapshot(cfg, reviewer_model)
        if output.data.get("parts"):
            # A plan that does not fit (ADR-0054) builds nothing: no subtasks, no fan-out.
            # `rules.after_plan` sends the state holding `parts` to `split`.
            written["parts"] = list(output.data["parts"])
            written["sections"][section] = plan_view.with_parts_block(
                written["sections"][section], written["parts"]
            )
            return written
        if not output.data["subtasks"]:
            # Tracker work only (GH-336): the plan check let it through with no subtasks.
            return written
        written["subtasks"] = plan_revision.written_subtasks(revising, output.data["subtasks"])
        listed = list(
            written["subtasks"].values()
            if revising is None
            else {**revising, **written["subtasks"]}.values()
        )
        written["sections"][section] = plan_view.with_subtasks_block(
            written["sections"][section], listed
        )
    return written


def solution_interview(state: TaskState) -> Interview:
    """Which solution interview this task gets. A feature and a bug have a PM behind
    them to consult (issue #65); a platform enhancement has none, so the same two Tech
    Leads run with the human as the only door for a question that is really about the
    product (issue #46)."""
    if state.get("type") == "platform_enhancement":
        return INTERVIEW_SOLUTION_PLATFORM
    return INTERVIEW_SOLUTION


def _proposed(state: TaskState, spec: Interview, invariants: list[str]) -> str:
    """What the ephemeral proposed, for the plan's prompt. The Tech Lead decides on each
    one; the empty case says so plainly instead of leaving a dangling heading.

    A migration window (issue #42): a document written before `proposed_invariants`
    existed has no key for a retake to seed from, so a retake of an old interview
    resumes with `invariants` holding only what this resumption's own rounds proposed
    — the earlier rounds' invariants never left `state`, but they are still in the
    transcript section `state` already carries (`interview_progress`'s seeding, on
    `state` before this call): the note says so, instead of the Tech Lead reading a
    short list as if it were the whole proposal."""
    listed = "\n".join(f"- {line}" for line in invariants) or "- none"
    migrating = "proposed_invariants" not in state and bool(
        state.get("sections", {}).get(spec.section)
    )
    if migrating:
        return (
            "This task predates recording proposed invariants across a retake: earlier "
            f"rounds' invariants are already in the `{spec.section}` section above, not "
            "repeated here. Below is only what this resumption's own rounds proposed.\n\n"
            f"{listed}"
        )
    return listed
