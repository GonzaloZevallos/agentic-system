"""The definition-side design branch (ADR-0040): UX Designer writes the flow, UX Lead
validates it with a walk of the prototype, UI Designer writes the screens design over
the validated flow, UI Lead validates it, and PM consolidates both into the PRD.
All five run in the task's own checkout, between PM's own validation and the plan,
with `status` left at `definition_ready` throughout (ADR-0026 freezes `Status`);
`rules.design_step` is the only place that says which of them runs next, and these
use cases never decide routing themselves.

A design role never edits the product's code or its own knowledge (read-only, like
`TECH_LEAD_INTERVIEWEE`): it reads and writes its own structured output. The product's
optional `design` block reaches a role only as data, in its own turn message, built
here from `domain.design.design_facts`/`compare_facts` -- never named in a prompt. A
lead additionally gets `design_rules(design)` folded into its `allowed`, the one `Bash`
prefix its own `compare` command needs, nothing wider; with no block at all,
`NO_DESIGN_NOTE` is prepended to its own section, the same system-written-line
treatment `denial_note`/`cold_fallback_note` already get."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace

from agentic.shared.configuration import Configuration

from ..domain import design_answer, design_reference, rules
from ..domain.design import NO_DESIGN_NOTE, compare_facts, design_facts, design_rules
from ..domain.refusal import OutputRefusal
from ..domain.roles import (
    PAIR_PM_PA,
    PAIR_UI_LEAD,
    PAIR_UX_LEAD,
    PM_CONSOLIDATOR,
    UI_DESIGNER,
    UI_LEAD,
    UX_DESIGNER,
    UX_LEAD,
    Pair,
    Role,
)
from ..domain.schemas import DesignQuestion
from ..domain.task import WAITING_ON_HUMAN, DesignOption, TaskState, design_item_record
from .checkouts import SetupFailed, task_base, task_checkout_in_thread
from .design_direction import cite_items_check, direction_facts, direction_read, direction_text
from .ports import Ports
from .run_role import Check, finish, run_role, with_context


async def ux_flow(state: TaskState, cfg: Configuration, ports: Ports) -> TaskState:
    """UX Designer writes the flow of each job the PRD describes, or rewrites it on a
    return from UX Lead's own walk -- which it reads as `extra_sections`, since it is
    not among its own declared `reads` (the same seam `develop.py` already uses for a
    Developer's review)."""
    text = await asyncio.to_thread(direction_text, state, ports)
    try:
        task = await task_checkout_in_thread(state, cfg, ports)
    except SetupFailed as unprepared:
        return finish(state, unprepared.patch(UX_DESIGNER), ports)
    extra = ("UX Lead",)
    facts = design_facts(ports.stack.design(task_base(state, ports)))
    prompt = with_context(state, UX_DESIGNER, ports, task.path, facts, extra) if facts else None
    _, patch = await run_role(
        state,
        UX_DESIGNER,
        cfg,
        ports,
        cwd=task.path,
        extra_sections=extra,
        prompt=prompt,
        extra_input=direction_facts(text),
    )
    return finish(state, patch, ports)


def joined(*blocks: str) -> str:
    """The non-empty `blocks` of an `extra_input`, a blank line apart: with only one, that block
    as it is, so a role with no closed question gets the bytes it always got."""
    return "\n\n".join(block for block in blocks if block)


def _ask_check(state: TaskState, ports: Ports, text: str, moodboard: tuple[str, ...]) -> Check:
    """UI Designer's own rule over a draft that carries a `design_question`; a draft without one
    passes untouched. It refuses, in this order: a choice the owner already closed
    (`design_question_closed`), a question with no ready recorded direction or no judge to read its
    Referencias (`design_reference_unknown`), and a reference that is not an entry of Referencias.
    It fails closed: nothing it cannot verify reaches `ask_patch`."""

    def check(data: dict) -> None:
        if data.get("design_question") is None:
            return
        question = DesignQuestion.model_validate(data["design_question"])
        if (closed := design_answer.closed_choice(state, question)) is not None:
            raise OutputRefusal(
                "design_question_closed",
                "design_question",
                "the owner already closed this choice as "
                f"{design_answer.token(closed)}: do not ask it again",
                value=question.choice,
            )
        record = state.get("design_direction")
        if record is None or record["state"] != "ready" or record["commit"] is None:
            raise OutputRefusal(
                "design_reference_unknown", "design_question", "no ready design direction recorded"
            )
        judge = ports.design_direction_judge
        if judge is None:
            raise OutputRefusal(
                "design_reference_unknown",
                "design_question",
                "the direction's Referencias cannot be read",
            )
        known = judge.reference_keys(text, moodboard)
        bad = design_reference.unknown_references(
            question, known, lambda reference: judge.key_of(reference, moodboard)
        )
        if bad:
            raise design_reference.refusal(bad)

    return check


def _asked(state: TaskState, question: dict) -> TaskState:
    """The patch that records UI Designer's validated `question`, asked at the commit the
    direction was read at; empty when the same open question is already there. Never called with
    no commit: the check refused a question without one."""
    record = state.get("design_direction")
    commit = None if record is None else record["commit"]
    if commit is None:
        return {}
    options: list[DesignOption] = [
        {"letter": o["letter"], "text": o["text"], "references": list(o["references"])}
        for o in question["options"]
    ]
    patch = design_answer.ask_patch(
        state, question["choice"], options, question["recommended"], commit
    )
    return {} if patch is None else {"design_questions": patch["design_questions"]}


async def ui_screens(state: TaskState, cfg: Configuration, ports: Ports) -> TaskState:
    """UI Designer writes the screens design over the flow UX Lead already validated,
    or rewrites it on a return from UI Lead's own comparisons.

    It may also put one design question to the owner. It fails closed: a question is recorded
    only when its choice is not already closed, a ready direction is recorded at a commit, the
    judge can read its Referencias and every reference is one of them; otherwise the draft is
    refused and, past the retries, the task pauses as a failure. The direction is read once, at
    the commit `state["design_direction"]` records, and the closed questions reach the role as
    their own block."""
    text, moodboard = await asyncio.to_thread(direction_read, state, ports)
    try:
        task = await task_checkout_in_thread(state, cfg, ports)
    except SetupFailed as unprepared:
        return finish(state, unprepared.patch(UI_DESIGNER), ports)
    extra = ("UI Lead",)
    facts = design_facts(ports.stack.design(task_base(state, ports)))
    prompt = with_context(state, UI_DESIGNER, ports, task.path, facts, extra) if facts else None
    output, patch = await run_role(
        state,
        UI_DESIGNER,
        cfg,
        ports,
        cwd=task.path,
        extra_sections=extra,
        prompt=prompt,
        extra_input=joined(direction_facts(text), design_answer.closed_block(state)),
        check=_ask_check(state, ports, text, moodboard),
    )
    if output is not None and output.data.get("design_question") is not None:
        patch |= _asked(state, output.data["design_question"])
    return finish(state, patch, ports)


async def _lead_walk(
    state: TaskState,
    cfg: Configuration,
    ports: Ports,
    role: Role,
    pair: Pair,
    closed: str = "",
    check_for: Callable[[TaskState, Ports, str], Check] | None = None,
) -> TaskState:
    """The shape UX Lead's walk and UI Lead's comparisons share: validate the
    thinker's latest write, with the product's `design` block as data and, when it
    declares `compare`, the one `Bash` rule to run it; return to the thinker within the
    pair's limit, or escalate past it; record every item -- blocking or observation --
    into `design_items`, from structured output alone, approved or returned alike
    (ADR-0040; a lead never returns to a Developer, README.md, 4, §13). `check_for`, when given,
    builds the in-turn check of the lead's output from the direction text read above (UI Lead's
    cites, GH-1354); UX Lead's walk passes none."""
    text = await asyncio.to_thread(direction_text, state, ports)
    try:
        task = await task_checkout_in_thread(state, cfg, ports)
    except SetupFailed as unprepared:
        return finish(state, unprepared.patch(role), ports)
    design_block = ports.stack.design(task_base(state, ports))
    widened = replace(role, allowed=role.allowed + design_rules(design_block))
    limit = cfg.max_changes_requested_per_pair
    facts = "\n\n".join(filter(None, [design_facts(design_block), compare_facts(design_block)]))
    prompt = with_context(state, widened, ports, task.path, facts) if facts else None
    output, patch = await run_role(
        state,
        widened,
        cfg,
        ports,
        cwd=task.path,
        prompt=prompt,
        extra_input=joined(direction_facts(text), closed),
        check=check_for(state, ports, text) if check_for else None,
    )
    if output is None:
        return finish(state, patch, ports)
    data = output.data
    patch["design_items"] = [
        design_item_record(role.slug, item["step"], item) for item in data["items"]
    ]
    if design_block is None:
        patch["sections"] = {
            **patch["sections"],
            role.name: f"{rules.system_note(NO_DESIGN_NOTE)}\n\n{patch['sections'][role.name]}",
        }
    if data["verdict"] == "returned":
        if rules.on_return_limit(state, pair, limit) == "count":
            patch["changes_requested"] = rules.record_return(state, pair)
            patch["change_history"] = [rules.change_entry(pair, rules.PRD_RETURN, data["reason"])]
        else:
            said = rules.limit_reached(pair, limit, data["reason"], rows=state.get("findings", []))
            patch |= rules.escalation("returns", said)
            patch = rules.logged(patch, at=ports.now())
            patch["status"] = WAITING_ON_HUMAN
    return finish(state, patch, ports)


async def ux_walk(state: TaskState, cfg: Configuration, ports: Ports) -> TaskState:
    return await _lead_walk(state, cfg, ports, UX_LEAD, PAIR_UX_LEAD)


async def design_review(state: TaskState, cfg: Configuration, ports: Ports) -> TaskState:
    return await _lead_walk(
        state,
        cfg,
        ports,
        UI_LEAD,
        PAIR_UI_LEAD,
        closed=design_answer.closed_block(state),
        check_for=cite_items_check,
    )


async def consolidate(state: TaskState, cfg: Configuration, ports: Ports) -> TaskState:
    """PM folds the validated flow and screens design into the PRD: what UX marked as
    impeding the job becomes a question for the human, escalated under the existing
    `questions` class; the rest becomes an `observation`, travelling to the pull
    request, never pausing the task. May return to Product Analyst under
    `PAIR_PM_PA`, within its limit, like any other PRD return (ADR-0040)."""
    try:
        task = await task_checkout_in_thread(state, cfg, ports)
    except SetupFailed as unprepared:
        return finish(state, unprepared.patch(PM_CONSOLIDATOR), ports)
    limit = cfg.max_changes_requested_per_pair
    remaining = rules.remaining_changes(state, PAIR_PM_PA, limit)
    output, patch = await run_role(
        state, PM_CONSOLIDATOR, cfg, ports, cwd=task.path, remaining_changes=remaining
    )
    if output is None:
        return finish(state, patch, ports)
    data = output.data
    patch["design_items"] = [
        {
            "role_slug": PM_CONSOLIDATOR.slug,
            "kind": item["kind"],
            "step": item["step"],
            "text": item["text"],
        }
        for item in data["observations"]
    ]
    if data["verdict"] == "approved":
        if data["questions_for_human"]:
            patch["questions_for_human"] = data["questions_for_human"]
            patch |= rules.escalation(
                "questions",
                f"{PM_CONSOLIDATOR.name} could not complete the job without "
                f"{len(data['questions_for_human'])} point(s) UX marked as impeding it; "
                "see the questions",
                spec=state.get("spec"),
            )
            patch = rules.logged(patch, at=ports.now())
            patch["status"] = WAITING_ON_HUMAN
    elif rules.on_return_limit(state, PAIR_PM_PA, limit) == "count":
        patch["changes_requested"] = rules.record_return(state, PAIR_PM_PA)
        patch["change_history"] = [rules.change_entry(PAIR_PM_PA, rules.PRD_RETURN, data["reason"])]
        patch["status"] = "returned"
    else:
        said = rules.limit_reached(
            PAIR_PM_PA, limit, data["reason"], rows=state.get("findings", [])
        )
        patch |= rules.escalation("returns", said)
        patch = rules.logged(patch, at=ports.now())
        patch["status"] = WAITING_ON_HUMAN
    return finish(state, patch, ports)
