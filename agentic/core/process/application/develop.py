"""One Developer builds one subtask in its own checkout (README.md, 4; ADR-0011).
The integration is a subtask like the others, built by the integrator on the task
branch once every real subtask is approved.

A delivery is a commit on a clean tree whose product checks pass. The presubmit
checks it when the model hands the delivery back, inside the turn, and refuses it up to
twice with the reason (`presubmit.py`); the checks' results open the Developer's section,
written by the system. A Developer that ends its turn with the branch where it started
has delivered nothing, whatever its section says, and one that leaves changes
uncommitted delivered something else than what it tested (run 4: the suite passed
against a working tree the branch did not hold). Past the presubmit, either is still a role
failure, retried once like any other: the backstop."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path

import anyio

from agentic.shared.configuration import Configuration

from ..domain import check_results as reuse_rules
from ..domain import check_runs, coverage, presubmit, restart, rules, run_check, task
from ..domain.gate_priority import gate_priority
from ..domain.roles import DEVELOPER, DEVELOPER_INTEGRATOR
from ..domain.task import INTEGRATION, TaskState
from . import archive, ci_flakes, ci_rerun, docs_settlement, promotion
from .checkouts import SetupFailed, subtask_checkout_in_thread, task_base
from .coverage_guard import InvariantCoverageGuard, checkout_view
from .ports import GitError, Ports
from .presubmit import (
    CheckoutPresubmit,
    affected_plan,
    declared_checks,
    fast_tier,
    readiness_of,
    reuse_of,
)
from .run_check import RunCheck, hand_run_refusal, resolved_walls
from .run_role import finish, run_role, with_context


def seed_greens(
    ports: Ports, path: Path, before: str, candidates: Mapping[str, str], declared: Iterable[str]
) -> dict[str, str]:
    """The previous run's green heads this run may start from: a name this run declares whose G
    sits on the head it started at (`is_ancestor`, local: `merge_base` would fetch). A `False`
    or a `GitError` drops that entry; it never raises, so a bad record costs a full run."""
    names = frozenset(declared)
    seeds: dict[str, str] = {}
    for name, sha in candidates.items():
        if name not in names:
            continue
        try:
            if ports.workspace.is_ancestor(path, sha, before):
                seeds[name] = sha
        except GitError:
            continue
    return seeds


def _full_greens(ports: Ports, path: Path, heads: Mapping[str, str]) -> dict[str, str]:
    """The gate's `green_heads` with each distinct (short) head resolved to its full sha, once;
    a `GitError` drops the entries of that head. Never called with an empty map."""
    resolved: dict[str, str | None] = {}
    for sha in heads.values():
        if sha not in resolved:
            try:
                resolved[sha] = ports.workspace.full_sha(path, sha)
            except GitError:
                resolved[sha] = None
    return {name: full for name, sha in heads.items() if (full := resolved[sha]) is not None}


async def develop(state: TaskState, cfg: Configuration, ports: Ports) -> TaskState:
    subtask_id = state["subtask_id"]
    subtask = state["subtasks"][subtask_id]
    role = DEVELOPER_INTEGRATOR if subtask_id == INTEGRATION else DEVELOPER
    # A clean restart (GH-593) is finished here, before any checkout: the archived attempt is
    # committed and its branch renamed (`archive_subtask`, idempotent), so the checkout below is
    # made anew from the subtask's base by the dispatch's own function. The patch this node
    # writes clears `restart_pending`.
    pending = state.get("restart_pending")
    restarting = pending is not None and pending["subtask"] == subtask_id
    spent: TaskState = {"restart_pending": None} if restarting else {}
    if restarting:
        await anyio.to_thread.run_sync(archive.archive_subtask, state["id"], subtask_id, ports)
    try:
        checkout = await subtask_checkout_in_thread(state, subtask_id, cfg, ports)
    except SetupFailed as unprepared:
        return finish(state, unprepared.patch(role), ports)
    # A dependency gates the order and provides the code: its approved branch is
    # brought in before the Developer starts. The integration skips this: the fan-in
    # already brought every approved branch into the task branch, and what it could not
    # merge is exactly the integrator's job. A dependency that does not merge clean no
    # longer stops the subtask on the spot (gym #16's own two escalations, an adjacent
    # hunk a human deleted in one turn): the checkout is left conflicted instead of
    # undone (`merge_keeping_conflicts`, never `Workspace.merge`'s own abort), and the
    # Developer that already owns the worktree gets one turn to resolve it before its
    # own brief. Only a merge with nothing for anyone to resolve — an unknown branch, a
    # dirty tree, a git error — still escalates immediately, `rules.unmergeable`'s own
    # message, byte for byte.
    handled_deps: list[tuple[str, str]] = []
    notices: list[str] = []
    conflicted_paths: list[str] = list(subtask.get("conflicted_paths", []))
    if subtask_id != INTEGRATION:
        for dep in subtask.get("depends_on", []):
            branch = state["subtasks"][dep]["branch"]
            dep_state = ports.workspace.dependency_state(checkout.path, branch, conflicted_paths)
            step = rules.dependency_before(dep_state)
            if step == "skip":
                continue
            if step == "attempt":
                outcome = ports.workspace.merge_keeping_conflicts(checkout.path, branch)
                after = rules.dependency_after_attempt(outcome)
                if after == "clean":
                    continue
                if after == "unmergeable":
                    patch = rules.logged(
                        rules.unmergeable(subtask_id, dep, outcome.reason or ""), at=ports.now()
                    )
                    return finish(state, {**patch, **spent}, ports)
                paths = list(outcome.conflicted_paths)
                # GH-603: in `validate` docs mode the generated paths of a conflict are the
                # system's, settled from master's side; what is left is the Developer's, and
                # nothing left concludes the merge with no Developer.
                left = docs_settlement.settle_open_merge(
                    ports.workspace,
                    checkout.path,
                    ports.stack.docs(task_base(state, ports)),
                    outcome.conflicted_paths,
                    branch,
                )
                if left is not None:
                    if not left:
                        continue
                    paths = list(left)
            else:  # "hand_over": a merge already in progress, from a resume
                paths = list(dep_state.marked_paths)
            handled_deps.append((dep, branch))
            conflicted_paths = [*conflicted_paths, *(p for p in paths if p not in conflicted_paths)]
            notices.append(
                rules.merge_notice(dep, branch, paths, ports.stack.docs(task_base(state, ports)))
            )
    # The plan named this subtask's screens (ADR-0040): look at the comparisons before
    # delivering, the product's own declared command when there is a `design` block,
    # or the plain names when there is not (`rules.screens_notice`'s own two shapes).
    if screens := subtask.get("screens", []):
        design_block = ports.stack.design(task_base(state, ports))
        compare = design_block.compare if design_block else None
        notices.append(rules.screens_notice(screens, compare))
    notice_text = "\n\n".join(notices)
    before = ports.workspace.head(checkout.path)
    # The failed CI jobs' excerpt for a Developer a red CI `full_checks` reopened (GH-743) and
    # the plan of the tests CI failed: one log read at most, in a thread. The excerpt goes to
    # `run_role`'s `extra_input` alone. Neither is state.
    base = task_base(state, ports)
    rerun_forms = ports.stack.rerun_checks(base)
    excerpt, rerun_plan = await anyio.to_thread.run_sync(
        ci_rerun.excerpt_and_plan, state, ports, subtask_id, before, rerun_forms
    )
    checks = declared_checks(state, ports)
    # What the previous run of this unit left green (`RoleRun.green_heads`), kept only for the
    # checks declared now and the heads this one started on top of.
    seeds = seed_greens(
        ports, checkout.path, before, task.green_heads_for(state, subtask_id), checks
    )
    # The delivery gate runs the fast tier of a product that declares one (GH-358), the same
    # narrowing `presubmit.delivery_checks` makes over the checks already read here; all of
    # them otherwise. The prompt keeps listing every declared check: the product's.
    fast_names = ports.stack.delivery_checks(base)
    fast = fast_tier(checks, fast_names)
    # The affected-only forms (ADR-0046) and the checks whose full form CI runs (ADR-0125),
    # read at the task's base like every other key and measured against that same base, which
    # only `task_base` computes. A product that declares no form gets no plan: the gate of
    # before, byte for byte. The plan holds the checks the gate runs and the listed ones: a
    # listed check outside the fast tier never runs in the gate, but `run_check` and the Bash
    # hook need its affected form.
    listed = ports.stack.full_on_ci(base)
    plan = affected_plan(ports, base, [*fast, *listed], full_on_ci=listed)
    affected_commands = plan.commands if plan is not None else {}
    on_ci = [n for n in checks if run_check.left_to_ci_listed(n, listed, affected_commands)]
    # One priority per attempt (GH-680): the delivery gate and the `run_check` presubmit ask
    # the same, decided by the step (a live landing pass, the integration, a plain subtask).
    priority = gate_priority(subtask_id, rules.landing_pass_live(state), rules.lane_last(state))
    delivery_presubmit = CheckoutPresubmit(
        ports,
        checkout.path,
        before,
        fast,
        cfg.check_timeout_s,
        priority=priority,
        wait_max_s=cfg.check_wait_max_s,
        witness=ports.stack.witness(task_base(state, ports)),
        parallel=ports.stack.parallel_checks(task_base(state, ports)),
        affected=plan,
        criteria_base=base,
        reuse=reuse_of(ports, base),
        rerun_forms=rerun_forms,
        flake_gate="delivery",
        readiness=readiness_of(ports, base, cfg.check_cores),
        docs=ports.stack.docs(base),
        # The delivery gate alone moves its affected base to the last green head (GH-1125):
        # the integrator shares this function and the `run_check` instance below never does.
        advance_base=True,
        green_heads=seeds,
        # The delivery gate alone runs the tests CI failed: `run_check` never does.
        ci_plan=rerun_plan,
    )
    # The `run_check` tool (ADR-0065): every declared check, not only the fast tier, over a
    # presubmit of its own that shares the gate's checkout, witness, budget and `Reuse`, so
    # the key it stores under is the key the gate reads. A product with no store composed,
    # or a `+dirty` stage0 (no fingerprint: today's `commands.run` calls, exactly, and a
    # reuse the tool's description would promise in vain), gets no tool.
    reuse = delivery_presubmit.reuse
    # The verifications the product declares and the wall of each, with a check's own
    # `check_timeouts` figure (ADR-0065 addendum, GH-451): the tool alone gets them, so the
    # delivery gate and the merge gate run what they always did. Resolved here at the base,
    # through `resolve_wall`, with the ceiling the owner set.
    verifications = ports.stack.verifications(base)
    walls = resolved_walls(
        verifications,
        ports.stack.check_timeouts(base),
        cfg.check_timeout_s,
        cfg.verification_wall_max_s,
    )
    # What opens a full hand run: a check the delivery gate last saw red (a timed-out row is red
    # too) or a `full_checks:` finding still open, for any subtask. Never the model's text.
    by_folded = {name.casefold(): name for name in checks}
    opened: set[str] = set()
    for row in rules.open_findings(state):
        where = rules.finding_key(row["location"], "")[0]
        if where.startswith(rules.FULL_CHECKS_PREFIX):
            opened.add(by_folded.get(where.removeprefix(rules.FULL_CHECKS_PREFIX), ""))
    opened.discard("")

    def red() -> frozenset[str]:
        return opened | presubmit.red_names(delivery_presubmit.results or [])

    check_tool = (
        RunCheck(
            CheckoutPresubmit(
                ports,
                checkout.path,
                before,
                checks,
                cfg.check_timeout_s,
                priority=priority,
                wait_max_s=cfg.check_wait_max_s,
                witness=ports.stack.witness(base),
                reuse=reuse,
                timeouts=walls,
                readiness=readiness_of(ports, base, cfg.check_cores),
                # The same plan object the gate has, built once above (GH-1096): a pass the
                # tool stores under a form's own key is the pass the gate reads. No rerun and
                # no flake gate, and its own `stuck_full`: a red on a tree still being edited
                # must not force the delivered tree to run full.
                affected=plan,
                criteria_base=base,
                via="tool",
            ),
            verifications=verifications,
            delivery=tuple(fast),
            affected=affected_commands,
            base=base,
            red=red,
            # The system's own `LoadReader` and the Cupo de chequeo's cores, so a line for a
            # verification carries the load and the cores even when the product declared no
            # `not_ready_exit` (the gate's classification is then not in play).
            load=ports.load_reader.one_minute if ports.load_reader is not None else None,
            cores=cfg.check_cores,
        )
        if reuse is not None
        and reuse_rules.fingerprint(reuse.setup, reuse.stage0_version, cfg.check_timeout_s)
        is not None
        and checks
        else None
    )

    def refuse_hand_run(command: str) -> str | None:
        return hand_run_refusal(
            command,
            checks=checks,
            delivery=tuple(fast),
            affected=affected_commands,
            verifications=verifications,
            red=red(),
            base=base,
            full_on_ci=listed,
            has_tool=check_tool is not None,
        )

    refuse = refuse_hand_run if check_tool is not None or on_ci else None
    # The product's own declared suppression cage (issue #38), at the task's base like
    # every other key here, never the branch's own: keyword-only through `run_role`, so
    # every other caller of it is untouched. `None`/empty is the explicit no-op, wired
    # exactly where `presubmit` already travels.
    forbidden = ports.stack.forbidden(task_base(state, ports))

    def committed(_: dict) -> None:
        moved = ports.workspace.head(checkout.path) != before
        if reason := presubmit.refusal(moved, ports.workspace.is_clean(checkout.path), []):
            raise ValueError(reason)

    section = rules.developer_section(subtask_id)
    # A restarted attempt reads the rewritten brief alone: neither the archived Developer's
    # section nor the review that returned it (invariant 4).
    extra_sections = (
        rules.return_sections(state, subtask_id)
        if restart.restarted_fresh(subtask)
        else (section, *rules.return_sections(state, subtask_id))
    )
    # A return goes back to the same Developer, over the session that wrote this
    # section, with only what the return added as its new input (README.md, 3; ADR-0004,
    # sixth addendum): the session already holds everything else. `role.name`, not
    # `DEVELOPER.name`: the integrator shares the name but not the slug, and this keys
    # its own session on its own section. No session on record (a fresh subtask, a
    # reseeded document) keeps today's full context, resume and cold prompt both unset.
    #
    # A session can exist with no review ever having run it now (this task's own new
    # shape): a dependency merge escalated `unmergeable` before the Developer's delivery
    # could be reviewed. `returned_developer_delta` reads a review section that is not
    # there, so the gate is the subtask's own status, not merely a session on record.
    resume = rules.last_session(state, role.name, section)
    prompt = cold_prompt = None
    if resume:
        if subtask.get("status") == "returned":
            prompt = rules.returned_developer_delta(state, subtask_id, checkout.branch, before)
        else:
            prompt = rules.resumed_after_unmergeable(state, subtask_id, checkout.branch, before)
        if notice_text:
            prompt = f"{prompt}\n\n{notice_text}"
        cold_prompt = with_context(
            state, role, ports, checkout.path, prompt, extra_sections, subtask_id
        )
    elif notice_text:
        prompt = with_context(
            state, role, ports, checkout.path, notice_text, extra_sections, subtask_id
        )
    # The Developer's coverage map (GH-174): only a subtask's own Developer maps the plan's
    # invariants, never the integrator. The guard is built for every non-integration
    # subtask, also when the plan has no invariants (count 0), because it checks the
    # `brief:` locations too. Built once per run, so its one-denial cap survives the retry.
    mapped = 0 if subtask_id == INTEGRATION else len(state.get("invariants", []))
    output, patch = await run_role(
        state,
        role,
        cfg,
        ports,
        check=committed,
        section=section,
        extra_sections=extra_sections,
        cwd=checkout.path,
        resume=resume,
        prompt=prompt,
        cold_prompt=cold_prompt,
        extra_input=excerpt,
        presubmit=delivery_presubmit,
        delivery_check=None
        if subtask_id == INTEGRATION
        else InvariantCoverageGuard(
            mapped, checkout_view(ports.workspace, checkout.path, base, before)
        ),
        forbidden=forbidden,
        check_tool=check_tool,
        declared_checks=check_runs.declared_forms(
            checks, ports.stack.affected_checks(base), rerun_forms
        ),
        refuse=refuse,
        tiers=presubmit.tier_section(list(fast), [n for n in checks if n not in fast], on_ci)
        if fast_names
        else "",
        subtask=subtask_id,
        invariants=rules.invariants_markdown(state),
        branches=_branches(state),
        # One message per prompt: the tier section says it when there is one.
        checks=presubmit.describe_checks(checks, on_ci=() if fast_names else on_ci),
    )
    if output is not None:
        # What became of the tests CI failed: written on the run, and said first.
        patch, lead = ci_rerun.recorded(
            patch, rerun_plan, delivery_presubmit.ci_verdict, ports, checkout.path
        )
        record = delivery_presubmit.markdown()
        if output.cold_fallback:
            lead.append(rules.cold_fallback_note())
        if record is not None:
            lead.append(record)
            if fast_names:
                lead.append(f"Delivery tier: fast ({', '.join(f'`{name}`' for name in fast)})")
        # The verifications the Developer ran through `run_check`, as the system measured
        # them (ADR-0065 addendum): beside the checks' results, whatever the summary says.
        if check_tool is not None and (verified_runs := check_tool.evidence()) is not None:
            lead.append(verified_runs)
        block = coverage.render(output.data.get("coverage", []), mapped)
        if lead or block:
            text = [*lead, output.text, *([block] if block else [])]
            patch["sections"] = {**patch["sections"], section: "\n\n".join(text)}
    if delivery_presubmit.invocations:
        # Measurement only (like `subtask_id`): read once by the adapter for
        # `agentic.presubmit.checks`/`.duration`, never persisted.
        patch["presubmit_checks"] = delivery_presubmit.invocations
    if delivery_presubmit.gates and patch.get("runs"):
        # The wait for a share apart from the run (GH-361): persisted on the run this
        # delivery wrote, one record per invocation that ran the checks.
        patch["runs"] = [
            *patch["runs"][:-1],
            {**patch["runs"][-1], "gates": list(delivery_presubmit.gates)},
        ]
    tool_forms = check_tool.forms if check_tool is not None else []
    gate_forms = delivery_presubmit.last_forms
    if (tool_forms or gate_forms) and patch.get("runs"):
        # What each check ran and why, at most `FORMS_MAX`: the forms of the tool's calls in
        # call order, then those of the gate's last invocation.
        kept, dropped = presubmit.cap_forms(tool_forms, gate_forms)
        recorded = {**patch["runs"][-1], "forms": kept}
        if dropped:
            recorded["forms_dropped"] = dropped
        patch["runs"] = [*patch["runs"][:-1], recorded]
    if (timeouts := task.capped_timeouts(delivery_presubmit.timeouts())) and patch.get("runs"):
        # The checks that timed out with no failing test on the head this gate checked
        # (GH-1075): the review turns them into observation rows.
        patch["runs"] = [*patch["runs"][:-1], {**patch["runs"][-1], "timeouts": timeouts}]
    if delivery_presubmit.green_heads and patch.get("runs"):
        # The gate's last green head per check, as full shas (GH-1126): only what a later run of
        # this unit may start from, never a verdict. The `unmergeable` path below keeps `runs`.
        full = _full_greens(ports, checkout.path, delivery_presubmit.green_heads)
        if greens := task.recorded_green_heads(full, checks):
            patch["runs"] = [*patch["runs"][:-1], {**patch["runs"][-1], "green_heads": greens}]
    if flakes := delivery_presubmit.flakes():
        # ADR-0066: the checks that went red and then passed on the gate's one rerun. A
        # persisted key, merged by `add_flakes` at the fan-in so a re-delivery of the same head
        # adds nothing; recording it never changes the delivery.
        patch["flakes"] = ci_flakes.dated(flakes, ci_flakes.now())

    # The system decides the dependency landed, never the model's own word for it
    # (README.md's own rule for this task): a marker scan runs only on a delivery whose
    # run merged a dependency or found one already in progress, over the paths the
    # merge itself reported, checking their actual content — never git's own conflict
    # bookkeeping, which a `git add` past a marker already clears. A verified delivery
    # stands and `conflicted_paths` is cleared; anything else composes `unmergeable`
    # onto the patch a delivering Developer already produced, its `runs` and
    # `cost_usd` intact, with the subtask's status left at what it was and the task
    # never moved to `developing`.
    verified = output is not None
    if verified and handled_deps:
        evidence = []
        for dep, branch in handled_deps:
            after_state = ports.workspace.dependency_state(checkout.path, branch, conflicted_paths)
            if after_state.evidence:
                evidence.append(f"Dependency `{dep}` (`{branch}`):\n\n{after_state.evidence}")
            if not rules.dependency_delivered(after_state):
                verified = False
                reason = rules.dependency_unresolved_reason(after_state)
                patch = rules.logged(
                    {**patch, **rules.unmergeable(subtask_id, dep, reason)}, at=ports.now()
                )
                break
        else:
            conflicted_paths = []
        record = "\n\n".join(
            [
                "### Dependency merge",
                f"Conflicted paths: {', '.join(conflicted_paths) or '(none left)'}",
                *evidence,
            ]
        )
        patch["sections"] = {
            **patch["sections"],
            section: f"{patch['sections'][section]}\n\n{record}",
        }

    subtask_patch: dict = {
        **subtask,
        "branch": checkout.branch,
        "base": checkout.base,
        "status": "delivered" if verified else subtask.get("status", "pending"),
    }
    if handled_deps or subtask.get("conflicted_paths"):
        subtask_patch["conflicted_paths"] = conflicted_paths
    if output is not None:
        # A promotion the Developer asks for (GH-591): stored on its own subtask under its
        # section's name, never applied here; the fan-in's serialized step applies it.
        subtask_patch = promotion.requested(subtask_patch, section, output.data.get("promote"))
    patch["subtasks"] = {subtask_id: subtask_patch}
    if verified:
        patch["status"] = "developing"
    return finish(state, {**patch, **spent}, ports)


def _branches(state: TaskState) -> str:
    """The subtask branches, in dependency order, for the integrator's prompt, with the
    ones the fan-in could not bring into the task branch marked: those are the merges
    left to do by hand, and the rest are already in."""
    subtasks = state.get("subtasks", {})
    conflicts = subtasks.get(INTEGRATION, {}).get("conflicts", [])
    lines = [
        f"- `{sub['branch']}` ({sid}: {sub.get('title', '')})"
        + (" — **conflicts, not merged**" if sub["branch"] in conflicts else " — already merged")
        for sid, sub in subtasks.items()
        if sid != INTEGRATION and sub.get("branch")
    ]
    return "\n".join(lines) or "- none"
