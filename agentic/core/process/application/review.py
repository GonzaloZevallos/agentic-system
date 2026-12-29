"""Tech Lead reviews one delivered subtask, in its checkout, and either approves it or
returns it to the same Developer within the pair's limit (README.md, 3 and 4).

One run, one subtask: the review is the second half of its Developer's branch in the
fan-out (ADR-0004, fifth addendum), so it starts as soon as that Developer delivers
instead of waiting for the slowest one. Which subtask is `state["subtask_id"]`, the
same the Developer before it read. Who notices that every subtask is approved, and
adds the integration, is the fan-in.

The first review of a subtask diffs from its base with the brief as spec. Every
review after a return is incremental (ADR-0015): it diffs from the head the previous
review reached, with that review's list for the Developer as spec, so what a pass
approved is not paid for twice. Each pass records the head it reviewed.

Every finding joins the findings table (issue #42), whatever the verdict: what one
review saw as "worth a remark, not a charge" is what the next one, and the integration
review, need in front of them. The table is appended to here and folded where it is
read, because the sister branches of this wave cannot see this one. It is empty in the
first wave, which is exactly issue #17's case: what carries there are the plan's
invariants, which this review verifies alongside the brief and the seams.

The reviewer hands back findings, not a verdict (ADR-0016): the subtask is returned
only on a blocking finding, and the return takes that finding's category, which is
what measurement counts. A block without evidence, or that this subtask's Developer
cannot fix, is lowered by the system, never a role failure. The system writes the
verdict, and what it lowered, at the head of the review's section."""

from __future__ import annotations

import sys
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio

from agentic.shared.configuration import (
    Configuration,
    ReviewMode,
    experiment_snapshot,
    with_review_mode,
)

from ..domain import (
    ambient_reads,
    ci,
    design_size,
    docs,
    landing,
    presubmit,
    restart,
    rules,
    security_surface,
    speculation,
    surface_derivation,
)
from ..domain.roles import QA_PERFORMANCE, TECH_LEAD, pair_for, reviewer_for
from ..domain.security_surface import SecurityArea
from ..domain.task import (
    INTEGRATION,
    WAITING_ON_HUMAN,
    FindingRecord,
    TaskState,
    apply,
    returns,
    timeout_rows,
)
from . import (
    ci_push,
    ci_trust,
    promotion,
    review_scope,
    security_axis,
    shadow_review,
    spec_guard,
)
from .checkouts import SetupFailed, subtask_checkout_in_thread, task_base
from .ci_review import CI_SECTION, CiEvidence, read_ci
from .ports import Checkout, GitError, Ports
from .presubmit import affected_plan, declared_checks
from .run_role import Output, finish, run_role

SYSTEM_APPROVAL = "approved by the system: review_mode single"


PRD_RECHECK_LINE = "PRD written after this work was approved; review it against the PRD."


async def run_reviewer(
    state: TaskState,
    subtask_id: str,
    cfg: Configuration,
    ports: Ports,
    checkout: Checkout,
    *,
    base: str,
    mode: ReviewMode,
    with_developer: bool,
    ci_names: tuple[str, ...],
    from_base: str | None = None,
    resolution: bool = False,
    head: str | None = None,
    surface: Sequence[SecurityArea] = (),
) -> tuple[Output | None, TaskState]:
    """One reviewer run over `checkout` (GH-473): the role for `mode`, its sections, the
    product's checks and affected forms read at `base`, the plan's invariants, the docs
    review, the landing gate of `ci_names` and the performance table, then `run_role`. The
    one place that builds that call: `review` makes it for the branch and the integration, the
    shadow for each approved branch, so no second list of sections or arguments exists.

    `from_base` replaces the commit the reviewer diffs from (a resolution-only pass starts at
    the accepted tip); `resolution` means `state` already holds `RESOLUTION_SECTION`
    (`review` wrote it), which is added. `head` is the commit under review when the caller
    already read it (no second look); the shadow passes none of the three: its call is unchanged.

    `surface` is the security areas the change touches. It is never derived here: non-empty, the
    one call also carries the security axis (`security_axis.reviewer_with_axis`); empty, the
    default the shadow keeps, the call has nothing of it.

    `with_developer` puts the Developer's own section in front of the reviewer; the
    integration's `single` review leaves it out. A non-empty `ci_names` means `state` already
    holds the system's CI section (`review` read it), which is added. Returns what `run_role`
    returns: the output (or `None` when the role could not run) and its patch; the verdict,
    the lowering, the records and the status are the caller's."""
    subtask = state["subtasks"][subtask_id]
    checks = declared_checks(state, ports)
    # The affected-only forms (ADR-0046) are read at the same base as `checks`, and the
    # `{base}` they carry is the task's start, never the increment under review.
    forms = ports.stack.affected_checks(base)
    # The names only change the text: CI runs the full form of a listed check (ADR-0125).
    plan = affected_plan(ports, base, list(checks), full_on_ci=ports.stack.full_on_ci(base))
    reviewer, tiers = security_axis.reviewer_with_axis(
        reviewer_for(checks, subtask_id, mode=mode, affected=forms or None), surface, ports.prompts
    )
    return await run_role(
        state,
        reviewer,
        cfg,
        ports,
        section=rules.review_section(subtask_id),
        extra_sections=(
            *((rules.developer_section(subtask_id),) if with_developer else ()),
            *rules.return_sections(state, subtask_id),
            *((CI_SECTION,) if ci_names else ()),
            *((review_scope.RESOLUTION_SECTION,) if resolution else ()),
            *_perf_table(state, subtask_id),
        ),
        cwd=checkout.path,
        subtask=subtask_id,
        base=from_base or subtask.get("reviewed_head") or checkout.base,
        review="an incremental review" if subtask.get("reviewed_head") else "a first review",
        remaining_changes=rules.remaining_changes(
            state, pair_for(subtask_id), cfg.max_changes_requested_per_pair
        ),
        invariants=rules.invariants_markdown(state),
        required_paths=(
            rules.required_paths_markdown(state)
            if subtask_id == rules.reviewed_unit_name(state)
            else ""
        ),
        design_sizes=_design_sizes(ports, checkout, head, subtask.get("reviewed_head")),
        checks=presubmit.describe_checks(checks, affected=plan),
        docs_review=docs.review_text(ports.stack.docs(base)),
        landing_gate=rules.landing_gate_text(ci_names),
        extra_input=restart.citable_block(restart.citable(state)),
        tiers=tiers,
    )


DESIGN_FILES_MAX = 40


def _design_sizes(
    ports: Ports, checkout: Checkout, head: str | None, reviewed_head: str | None
) -> str:
    """The `design_sizes` block (GH-1438): the touched `.py` files outside `tests/` (at most
    `DESIGN_FILES_MAX`, the rest named as not read) read at the task's base, the head and the
    reviewed head, measured by the two domain modules and joined. Always measured against
    `checkout.base`, so an incremental review sees the whole branch's growth, with what the
    reviewed head already showed marked."""
    workspace = ports.workspace
    try:
        head = head or workspace.full_head(checkout.path)
        touched = workspace.touched_paths(checkout.base, head)
    except GitError:
        return design_size.unavailable()
    python = [
        path
        for path in dict.fromkeys(touched)
        if path.endswith(".py") and "tests" not in path.split("/")[:-1]
    ]
    files = [
        design_size.Texts(
            path,
            workspace.show(checkout.base, path),
            workspace.show(head, path),
            workspace.show(reviewed_head, path) if reviewed_head else None,
        )
        for path in python[:DESIGN_FILES_MAX]
    ]
    block = design_size.block(files, skipped=python[DESIGN_FILES_MAX:])
    return f"{block}\n\n{ambient_reads.section(files)}"


async def review(
    state: TaskState,
    cfg: Configuration,
    ports: Ports,
    push_sleep: Callable[[float], None] = time.sleep,
) -> TaskState:
    subtask_id = state["subtask_id"]
    subtask = state["subtasks"][subtask_id]
    reviewed_before = bool(subtask.get("reviewed_head"))
    base = task_base(state, ports)
    try:
        checkout = await subtask_checkout_in_thread(state, subtask_id, cfg, ports)
    except SetupFailed as unprepared:
        return finish(state, unprepared.patch(TECH_LEAD), ports)
    pair = pair_for(subtask_id)
    section = rules.review_section(subtask_id)
    version = rules.next_version(state, section)
    head = ports.workspace.full_head(checkout.path)
    if not isinstance(result := spec_guard.check_at(state, ports, head), spec_guard.Intact):
        # The delivery's spec is not what was approved at this head (GH-594, part 4b-3): no
        # push, no reviewer and no counter, only the finding and the escalation for the human.
        return finish(state, _spec_refusal(state, subtask_id, version, head, result, ports), ports)
    if rules.system_approves(state, subtask_id, cfg.review_mode):
        # The `single` arm (GH-473): the branch is approved on the head it delivered, with
        # no role, no push and no finding; the integration review is the one that reads it.
        patch = apply(
            {
                "sections": {section: SYSTEM_APPROVAL},
                "experiment": _experiment(cfg, subtask_id, cfg.review_mode),
            },
            rules.approval_patch(state, subtask_id, subtask, version, [], head),
        )
        return finish(state, patch, ports)
    pushed_at = await _push_speculatively(
        state, subtask_id, base, head, checkout.path, ports, push_sleep
    )
    # A product that declares `ci`, or a plan that requires a check (GH-371), has the
    # system's own CI section in front of the reviewer and its red checks recorded as
    # findings; one that has neither is reviewed exactly as before, with no read of the
    # tracker at all (GH-216). The names come from the one rule that decides them.
    names = rules.ci_gate_names(ports.stack.ci(base), state.get("ci_required") or []).names
    evidence: CiEvidence | None = read_ci(state, names, head, ports) if names else None
    reading = state
    if evidence is not None:
        reading = {**state, "sections": {**state.get("sections", {}), CI_SECTION: evidence.section}}

    # A unit whose approved work met a PRD written after it (GH-591, `plan_revision.revise`) gets a
    # full review from its base, not an incremental one, and its brief says why. Only the reading
    # copy changes; the document's brief stays.
    rechecking = bool(subtask.get("prd_recheck"))
    scoped = state
    if rechecking:
        fresh = {k: v for k, v in subtask.items() if k != "reviewed_head"}
        briefed = {**fresh, "brief": f"{subtask['brief']}\n\n{PRD_RECHECK_LINE}"}
        scoped = {**state, "subtasks": {**state["subtasks"], subtask_id: fresh}}
        reading = {**reading, "subtasks": {**reading["subtasks"], subtask_id: briefed}}

    # What this pass covers (GH-589, ADR-0089): `landing.review_scope` decides it from the
    # facts `review_scope.scope_of` reads. Only a `resolution` changes the call -- its text
    # as a system section, and the diff starting at the accepted tip; every other scope is
    # today's call. A `carried` verdict (a Developer's clean merge with nothing after) still
    # reviews, from the tip; the sync is what records `carried`, here it is `full`/`clean`.
    verdict, tip = review_scope.scope_of(scoped, subtask_id, head, checkout.path, ports)
    resolving = verdict.scope == "resolution"
    # The checks that timed out with no failing test on the head under review (GH-1075), as
    # observation rows the reviewer sees and the table keeps; a carried scope or a head already
    # reviewed adds nothing, and the dedup of `timeout_rows` makes a second pass add none.
    timeouts = _timeout_rows(state, subtask_id, head, verdict.scope, reviewed_before)
    if timeouts:
        reading = {**reading, "findings": [*reading.get("findings", []), *timeouts]}
    if resolving:
        reading = {
            **reading,
            "sections": {
                **reading.get("sections", {}),
                review_scope.RESOLUTION_SECTION: review_scope.section_text(verdict.text),
            },
        }
    from_base = tip if verdict.scope in ("carried", "resolution") else None
    surface = _security_surface(state, base, checkout, head, ports)
    # Resolved once, for the call and for the record of what ran.
    mode = security_axis.review_mode(cfg.review_mode, subtask_id, surface)
    experiment = _experiment(cfg, subtask_id, mode)

    async def reviewed() -> tuple[Output | None, TaskState]:
        return await run_reviewer(
            reading,
            subtask_id,
            cfg,
            ports,
            checkout,
            base=base,
            mode=mode,
            with_developer=not (cfg.review_mode == "single" and subtask_id == INTEGRATION),
            ci_names=names if evidence is not None else (),
            from_base=from_base,
            resolution=resolving,
            head=head,
            surface=surface,
        )

    reviewed_run = reviewed
    reviewed = _with_rows(reviewed_run, timeouts)

    shadows = shadow_review.ShadowOutcome()
    if shadow_review.due(state, subtask_id, cfg):
        # The `single` arm's first pass over the integration (GH-473): the shadow reviews run
        # beside the review and add only their own keys to whatever the node returns.
        (output, patch), shadows = await shadow_review.run_shadows(state, cfg, ports, reviewed)
    else:
        output, patch = await reviewed()

    def done(written: TaskState) -> TaskState:
        return finish(state, apply(written, shadows.patch()), ports)

    if output is None:
        return done(patch)

    # The head and what the pass covered are written together, by the one reducer.
    recorded_scope = "full" if verdict.scope == "carried" else verdict.scope
    subtasks, scope_record = landing.scope_patch(
        state["subtasks"],
        subtask_id,
        recorded_scope,
        verdict.cause,
        checkout.base if rechecking else from_base or subtask.get("reviewed_head") or checkout.base,
        head,
        ports.now(),
    )
    # A promotion this review asks for (GH-591): stored on the unit it reviewed, whatever the
    # verdict, and only applied by the serialized code that reads it (`task_path.promote`).
    subtask = promotion.requested(
        {
            k: v
            for k, v in subtasks[subtask_id].items()
            if k not in ("prd_recheck", "security_surface")
        },
        section,
        output.data.get("promote"),
    )
    if surface:
        # There is an output here, so a reviewer that got the block answered a
        # `SecurityReview`. Written from this pass alone: a later one with no surface keeps it.
        subtask = {**subtask, "security_surface": surface, "security_axis": True}
    # The landing lowering is first (GH-441): a finding that asks for what only the pull
    # request's CI can give is an observation before any other rule reads its severity.
    findings, lowered, detail = security_axis.settle(output.data, surface)
    # Only the reviewer's own findings: the system's rows are added below and carry no marker.
    findings, dropped = restart.verified_markers(findings, restart.citable(state))
    own = findings
    if evidence is not None and evidence.head is not None:
        # After the lowering, so the system's own blocking finding, which always carries
        # its run link, is never lowered; the verdict below is derived from the whole list.
        findings = ci.ci_findings(evidence.head, evidence.master, names, findings)
    revised, refusal = _revised(state, subtask_id, output.data, ports)
    if subtask_id == rules.reviewed_unit_name(state):
        applied = {
            **state,
            "required_paths_revisions": [
                *state.get("required_paths_revisions", []),
                *revised.get("required_paths_revisions", []),
            ],
        }
        findings = _required_paths_findings(applied, base, head, findings, ports)
    system = rules.appended(own, findings)
    category = rules.change_category([f for f in findings if returns(f["category"])])
    # One rebind, after the verdict: the reason is the returning row's, the system's when
    # that is the one that blocks (GH-511), and nothing below reads the reviewer's own.
    reason = rules.verdict_reason(own, system, output.data["reason"])
    markdown = rules.review_markdown(
        category, reason, output.text, lowered, rules.system_blocking(system)
    )
    if refusal:
        markdown += f"\n\nPath revision refused by the system: `{refusal}`."
    markdown += restart.dropped_lines(dropped)
    if detail:
        # The attack path lives only here, in the local task document.
        markdown += f"\n\n### Security findings\n\n{detail}"
    # The section above holds the reviewer's own reason; every later reader gets this one,
    # which names only the areas once any row is a security one.
    rows = [*own, *system, *state.get("findings", [])]
    reason = security_surface.security_reason(rows) or reason
    patch = apply(patch, {"sections": {section: markdown}, **revised})
    # Appended, never folded: a sister branch is reviewing at the same time and cannot
    # see this. Whoever builds the next prompt resolves the table (issue #42).
    patch = apply(
        patch,
        {
            "findings": rules.finding_records(subtask_id, version, findings),
            # A row closes only here, because a reviewer looked and said so. Silence is
            # not a verdict: an incremental pass is told not to re-read what it approved.
            "settled_findings": output.data["settled"],
            # Measurement only (like `subtask_id`): read once by the adapter for
            # `agentic.review.findings`'s `review.kind` label, never persisted.
            "review_kind": rules.review_kind(subtask_id, reviewed_before),
            "review_scopes": [scope_record],
            # `{}` on the default path, so a document written before issue #28 stays
            # byte-identical (`experiment_snapshot`'s own omit-at-default rule); the
            # resolved model travels, not only the two switches, so an operator who ran
            # the light arm on Opus by mistake can be caught reading this key after the
            # run.
            "experiment": experiment,
        },
    )
    if category is None:
        # An approval is a verdict that no blocking exists (ADR-0016), so it closes this
        # subtask's own earlier blocking rows that this review does not raise again. Written
        # into the patch, never derived from the status at read time (ADR-0015, addendum).
        patch = apply(
            patch, rules.approval_patch(state, subtask_id, subtask, version, findings, head)
        )
        if pushed_at is not None and rules.full_commit_id(head):
            patch = apply(patch, {"ci_speculation": {"head": head, "pushed_at": pushed_at}})
        return done(patch)

    returned = {
        # A verifier set's `returned_with` goes with the returners this review replaces.
        **{key: value for key, value in subtask.items() if key != "returned_with"},
        "status": "returned",
        "reason": reason,
        "change_category": category,
    }
    if rules.return_sections(state, subtask_id) != (rules.review_section(subtask_id),):
        # PM's early final validation (ADR-0040) or QA Performance (ADR-0060) was the open
        # return; this review is now, so the next resumed Developer's delta, and the pass
        # after this one's own spec, must both come from this section
        # (`rules.return_sections`), not from theirs. Written only to flip that case: an
        # ordinary return keeps the subtask with no `returned_by` key at all, which
        # `return_section` already reads as `'review'`.
        returned["returned_by"] = "review"
    patch = apply(patch, {"subtasks": {subtask_id: returned}})
    if state.get("ci_speculation") and subtask_id == rules.reviewed_unit_name(state):
        # A return discards the pushed run (GH-465): the head will move, and the record that
        # named the old one must not stand for the next.
        patch = apply(patch, {"ci_speculation": None})
    # The one decision of what a return does (GH-593): count it, restart the subtask clean, or
    # escalate. Nothing here compares the counter with the limit.
    decision, escalation = _return_decision(
        state,
        subtask_id,
        cfg.max_changes_requested_per_pair,
        version=version,
        patch=patch,
        own=own,
        system=system,
        reason=reason,
    )
    if decision == "count":
        attempt = restart.attempt(state, pair)
        patch = apply(
            patch,
            {
                "changes_requested": rules.record_return(state, pair),
                "change_history": [rules.change_entry(pair, category, reason, attempt, version)],
            },
        )
    elif decision == "restart":
        # The pair is at its limit for the first time: the attempt is archived and the subtask
        # starts again from a clean context with a rewritten brief. Built over the state that
        # already holds this review's rows, so they are discarded with the attempt's.
        after = apply(state, patch)
        rows = _rows_of(after, subtask_id)
        first = rows[0]["version"] if rows else 0
        text = restart.brief(
            subtask.get("brief", ""),
            [r for r in rows if r["version"] == first],
            [r for r in rows if r["version"] != first],
            [h for h in state.get("change_history", []) if h["pair"] == pair.key],
        )
        patch = apply(patch, restart.restart_patch(after, subtask_id, pair, text, head))
    else:
        # Returned as well, without counting: the limit is spent, or this return repeats the
        # previous one. The human's answer resets the pair and the resume sends the subtask back
        # to its Developer.
        patch |= rules.escalation("returns", escalation)
        patch = rules.logged(patch, at=ports.now())
        patch["status"] = WAITING_ON_HUMAN
    return done(patch)


def _return_decision(
    state: TaskState,
    subtask_id: str,
    limit: int,
    *,
    version: int,
    patch: TaskState,
    own: list[dict[str, Any]],
    system: list[dict[str, Any]],
    reason: str,
) -> tuple[restart.ReturnLimit, str]:
    """What this return of the unit does, and the escalation text when it escalates. A repeat of
    the previous pass (GH-1489) escalates before the limit is asked, so it wins over `count` and
    over `restart`. `patch` is this review's so far: a row of `before` it closed is progress.
    The new rows are built from this review's findings, never picked from the table by
    `version`, which other verifiers number with their own counters.

    The text is public: `reason` is the public one `review` built, which names only the areas
    once a `security` row exists in this pass or anywhere in the task."""
    pair = pair_for(subtask_id)

    def blocking(findings: list[dict[str, Any]]) -> list[FindingRecord]:
        records = rules.finding_records(subtask_id, version, findings)
        return [r for r in records if r["severity"] == "blocking"]

    def open_rows(document: TaskState) -> dict[tuple[str, str], FindingRecord]:
        rows = rules.findings_rows(document)
        return {(r["location"], r["claim"]): r for r in rows if r["status"] == "open"}

    unit = {
        key: row
        for key, row in open_rows(state).items()
        if subtask_id in row["subtask"].split(", ")
    }
    before = {key: row for key, row in unit.items() if row["severity"] == "blocking"}
    seen: list[Mapping[str, object]] = [*own, *system, *state.get("findings", [])]
    after, added = blocking(own), blocking(system)
    if rules.repeated_return(
        list(before.values()),
        after,
        bool(before.keys() - open_rows(apply(state, patch)).keys()),
        state.get("change_history", []),
        pair,
        restart.attempt(state, pair),
        state.get("repeat_floor", {}).get(subtask_id, 0),
        version=version,
        system=added,
    ):
        keys = [restart.finding_key(row) for row in (*after, *added)]
        raw = [item for item in (*own, *system) if item["severity"] == "blocking"]
        return "escalate", rules.return_repeated(
            pair, keys, reason, rows=raw, task_id=state.get("id", "")
        )
    decision = rules.on_return_limit(state, pair, limit, subtask_id)
    return decision, rules.limit_reached(pair, limit, reason, rows=seen)


def _security_surface(
    state: TaskState, stack_base: str, checkout: Checkout, head: str, ports: Ports
) -> list[SecurityArea]:
    """The security areas the unit stores (GH-1579): the plan's declaration and what the paths of
    the whole branch hit, from `checkout.base` and never the increment of this pass. The
    product's own `security_paths` globs are read at `stack_base`, the task's base, so a branch
    cannot loosen its own review (GH-1585). A diff git cannot read, or a key that cannot be
    read, is every area (`surface_derivation`). Non-empty, the review carries the security
    axis (`security_axis`)."""
    try:
        extra = ports.stack.security_paths(stack_base)
        paths = ports.workspace.touched_paths(checkout.base, head)
    except (GitError, ValueError, OSError):
        return surface_derivation.derive(state.get("security_surfaces", []), None)
    return surface_derivation.derive(state.get("security_surfaces", []), paths, extra)


def _experiment(cfg: Configuration, subtask_id: str, mode: ReviewMode) -> dict[str, str]:
    """The `experiment` record of a review run in `mode`, with the model of the role that runs
    in it. Only the role's slug and kind are read; its tools come from the checks."""
    reviewer = reviewer_for({}, subtask_id, mode=mode)
    model = cfg.model_for(reviewer.slug, reviewer.kind)
    return experiment_snapshot(with_review_mode(cfg, mode), model)


def _timeout_rows(
    state: TaskState, subtask_id: str, head: str, scope: str, reviewed_before: bool
) -> list[FindingRecord]:
    """The `process-check-timeout` rows for the delivery under review (GH-1075): the facts of
    every run of the unit's Developer section whose head is `head`, in runs order, through the
    domain's `timeout_rows`. Nothing for a `carried` scope or a head the unit already had
    reviewed."""
    subtask = state["subtasks"][subtask_id]
    if scope == "carried" or (
        reviewed_before and rules.same_commit(subtask["reviewed_head"], head)
    ):
        return []
    section = rules.developer_section(subtask_id)
    facts = [
        fact
        for run in state.get("runs", [])
        if run.get("section", run["role"]) == section
        for fact in run.get("timeouts", [])
        if rules.same_commit(fact["head"], head)
    ]
    return timeout_rows(subtask_id, facts, state.get("findings", []))


def _with_rows(
    run: Callable[[], Awaitable[tuple[Output | None, TaskState]]], rows: list[FindingRecord]
) -> Callable[[], Awaitable[tuple[Output | None, TaskState]]]:
    """`run` with `rows` added to the patch it returns, so the table keeps what the reviewer saw."""

    async def with_rows() -> tuple[Output | None, TaskState]:
        output, patch = await run()
        return output, apply(patch, {"findings": rows}) if rows else patch

    return with_rows


def _rows_of(state: TaskState, subtask_id: str) -> list[FindingRecord]:
    """The findings `subtask_id`'s reviews raised, oldest pass first: the material of a rewritten
    brief. The first pass is the earliest version that raised any, the second is the rest."""
    return sorted(
        (f for f in state.get("findings", []) if f["subtask"] == subtask_id),
        key=lambda f: f["version"],
    )


async def _push_speculatively(
    state: TaskState,
    subtask_id: str,
    base: str,
    head: str,
    path: Path,
    ports: Ports,
    sleep: Callable[[float], None],
) -> str | None:
    """Publish `head` to the task's CI ref when `speculation.push_due` says so (GH-465), so
    the full tier runs while the Tech Lead reads it; the ISO instant of the push, or `None`
    when nothing was pushed. A product without `ci:` or `delivery_checks` makes no call at
    all. A push that fails never fails the review: nothing is recorded and `full_checks`
    publishes as it always did. The push is retried by what git said (`ci_push`); one that
    still fails leaves one line in the log and nothing in the document."""
    ci_names = ports.stack.ci(base)
    tiered = bool(ports.stack.delivery_checks(base))
    if not ci_names or not tiered or subtask_id != rules.reviewed_unit_name(state):
        return None
    trust = await anyio.to_thread.run_sync(
        lambda: ci_trust.read(
            ports, head, task_base=base, resolve_master=lambda: ports.workspace.upstream()
        )
    )
    if not speculation.push_due(
        state,
        subtask_id,
        ci_names=ci_names,
        tiered=tiered,
        untrusted=rules.ci_untrusted(trust.paths),
        head=head,
    ):
        return None
    ref = rules.ci_ref(state["id"])
    try:
        await anyio.to_thread.run_sync(
            lambda: ci_push.publish_with_retry(
                lambda: ports.workspace.publish_ci_ref(path, ref), sleep=sleep
            )
        )
    except ci_push.PushFailed as failed:
        # The text is already through `scrub`: one line, no credentials. Never a span or label.
        print(
            f"agentic: review: {state['id']}: speculative push failed after "
            f"{failed.attempts} attempt(s) ({failed.kind}): {failed.said}",
            file=sys.stderr,
        )
        return None
    return datetime.now(UTC).isoformat()


def _revised(
    state: TaskState, subtask_id: str, data: dict[str, Any], ports: Ports
) -> tuple[TaskState, str]:
    """The patch for a revision of the plan's `required_paths` the deciding review asked for
    (GH-538), and the closed reason `rules.path_revision` refused it with. Only the deciding
    review's `data` comes here, never a shadow's. Nothing asked is `({}, "")`; a refusal leaves
    the list in force where it was."""
    if not (decision := data.get("revision_decision", 0)) > 0:
        return {}, ""
    revision = rules.path_revision(
        state,
        subtask_id,
        data.get("revised_required_paths", []),
        decision,
        data.get("revision_reason", ""),
        ports.now(),
    )
    if isinstance(revision, str):
        return {}, revision
    return {"required_paths_revisions": [revision]}, ""


def _spec_refusal(
    state: TaskState,
    subtask_id: str,
    version: int,
    head: str,
    result: spec_guard.Changed | spec_guard.Unreadable,
    ports: Ports,
) -> TaskState:
    """The patch of a review that found the spec not intact at `head`: the system section, the
    blocking `spec-scope` row at the spec path, and the escalation. Never a verdict."""
    path = state["spec"]["path"]
    cause = "changed" if isinstance(result, spec_guard.Changed) else f"unreadable ({result.reason})"
    row = {
        "location": path,
        "claim": "the spec changed or could not be read at this head",
        "evidence": f"the spec at {head} is {cause}; recorded at {state['spec']['commit']}",
        "severity": "blocking",
        "scope": "subtask",
        "category": "spec-scope",
    }
    return apply(
        {
            "sections": {
                rules.review_section(subtask_id): f"The spec `{path}` is {cause} at `{head}`; "
                "the review did not run."
            },
            "findings": rules.finding_records(subtask_id, version, [row]),
        },
        spec_guard.refusal_patch(result, path, ports.now()),
    )


def _required_paths_findings(
    state: TaskState, base: str, head: str, findings: list[dict[str, Any]], ports: Ports
) -> list[dict[str, Any]]:
    """`findings` plus the system's own blocking one when the plan names paths the issue's
    done criteria need changed and the integrated diff touches none of them (GH-371).
    Written after the lowering, like the CI findings, so an approval cannot sit over it.
    Nothing is required, or a diff git cannot read, adds nothing: reading never fails the
    review, and a finding that claims a diff it did not see would be false."""
    required = rules.required_paths_in_force(state)
    if not required:
        return findings
    try:
        touched = ports.workspace.changed_paths(base, head)
    except GitError:
        return findings
    missing = rules.required_paths_missing(required, touched)
    if not missing:
        return findings
    hint = rules.revision_hint(state)
    return [
        *findings,
        {
            "location": missing[0],
            "claim": "the integrated diff touches none of the plan's required paths",
            "evidence": (
                f"git diff --name-only {base}...{head} lists: "
                f"{', '.join(touched) if touched else '(no paths)'}; "
                f"the plan requires one of: {', '.join(missing)}" + (f". {hint}" if hint else "")
            ),
            "severity": "blocking",
            "scope": "subtask",
            "category": "spec-scope",
        },
    ]


def _perf_table(state: TaskState, subtask_id: str) -> tuple[str, ...]:
    """The latest QA Performance section (GH-318, ADR-0060), only for the unit whose review
    is the last before QA and only when the plan convened performance. Nothing otherwise, so
    a task that is not convened reads exactly what it read before. It adds no tool: the
    evidence that a performance finding is fixed is the node's re-measurement."""
    if state.get("performance") and subtask_id == rules.reviewed_unit_name(state):
        return (QA_PERFORMANCE.name,)
    return ()
