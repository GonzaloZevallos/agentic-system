"""`apply_adr_decision` (GH-544, addendum to ADR-0049): the landing step that applies an owner's
decision on an `escalate_adr` question. The step is chosen by `landing_step`, released by
`landing_plan.release`, and recorded by `landing.land` (with its `decision_at`) before it is
dispatched here.

The rule chooses every number: the collision is recomputed against the round's master sha
(`adr_decided`, `adr_numbers.renumber_decided`), the mechanical renaming is written and
committed, and a Developer pass edits only the `spots` -- the own lines the grammar cannot
decide -- told the owner's `### Decision`, never a number to pick. The system checks the
bounds of that edit and that no collision is left, then pushes with a lease on the head it
read. Every outcome but `applied` leaves the checkout at that head and asks again through
`landing_fix.escalate_adr`; `LANDING_PASSES_MAX` is never spent here.

D-be76583a: when the rule settles the collision (`landing.adr_auto_due`) the same step runs with no
owner. Its entry carries `decided_by: rule` and no `decision_at`, the Developer is told a
synthesized decision (`AUTO_DECISION`: keep the rule's moves), and it goes through the same bounded
path and spends the same slot of the collision. A collision with more `spots` than
`ADR_AUTO_SPOTS_MAX` ends `ambiguous` before any write; every non-`applied` outcome asks the
owner's question as always, and the rule never tries that head again."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from ..domain import landing, rules, run_check
from ..domain import landing as landing_rules
from ..domain.adr_numbers import Ambiguous, DecidedRenaming, kept_spots, outside_bounds
from ..domain.gate_priority import landing_step_priority
from ..domain.presubmit import (
    CheckResult,
    RedCheck,
    cap_forms,
    describe_checks,
    gate_verdict,
    red_checks,
)
from ..domain.roles import DEVELOPER
from ..domain.task import AdrDecisionOutcome, RoleRun, TaskState, apply
from .adr_collision import adr_collision, adr_decided
from .adr_commit import renumber_message
from .checkouts import SetupFailed, task_base, task_checkout
from .landing_fix import _accounting, escalate_adr
from .landing_plan import LandingContext, adr_decision_at, all_entries
from .landing_sync import _carries, _owned, merges_cleared, record_landing
from .ports import GitError, Ports, Workspace
from .presubmit import (
    CheckoutPresubmit,
    fast_tier,
    left_to_ci_lines,
    listed_plan,
    readiness_of,
    reuse_of,
)
from .resume import state_from
from .run_check import hand_run_refusal
from .run_role import run_role

Spot = tuple[str, int, str]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _document(context: LandingContext) -> dict[str, object]:
    return dict(context.ports.documents.load(context.task_id) or {})


AUTO_DECISION = (
    "### Decision\n\nNo owner decided this: keep the moves the numbering rule chose, exactly as "
    "listed, and only fix the references on the lines you may change so that they follow them."
)
"""What the Developer is told when the rule applies the renumbering on its own (D-be76583a)."""


def automatic(raw: Mapping[str, object], head: str) -> bool:
    """Whether the `apply_adr_decision` being carried out for `head` is the rule's own
    (D-be76583a): the last of its open entries says `decided_by: rule`."""
    mine = [
        entry
        for entry in all_entries(raw)
        if entry.get("step") == "apply_adr_decision"
        and entry.get("head") == head
        and not entry.get("resolved_at")
    ]
    return bool(mine) and mine[-1].get("decided_by") == "rule"


def decision_text(raw: Mapping[str, object]) -> str:
    """The owner's last `### Decision` of the `Human` section, the whole section when it has no
    such heading."""
    sections = raw.get("sections")
    human = sections.get("Human", "") if isinstance(sections, Mapping) else ""
    text = human if isinstance(human, str) else ""
    marker = "### Decision"
    return text[text.rindex(marker) :].strip() if marker in text else text.strip()


def brief(
    decision: str,
    moves: Sequence[tuple[str, str]],
    spots: Sequence[Spot],
    bound: Sequence[Spot] = (),
) -> str:
    """What the Developer is told: the owner's decision, the renaming already applied, the
    exact lines it may change, and the lines the system already rewrote, which it may move
    inside their file (to keep an index sorted) but not change; never a number to choose."""
    applied = "\n".join(f"- {old} -> {new}" for old, new in moves)
    lines = "\n".join(f"- {path}:{line}: {text}" for path, line, text in spots)
    fixed = "\n".join(f"- {path}:{line}: {text}" for path, line, text in bound)
    return (
        "## Landing: apply the owner's decision on an ADR collision\n\n"
        "The numbering rule already renamed the ADRs below and rewrote every reference it can "
        f"decide; that commit is in your checkout.\n\nMoves already applied:\n{applied}\n\n"
        f"The owner's decision:\n\n{decision}\n\n"
        "You may change ONLY these lines (path:line: text), one for one: no line added or "
        "removed. Never choose an ADR number: the new numbers are the moves "
        f"above. Commit your edit.\n\nLines you may change:\n{lines}\n\n"
        "Every line listed above that the decision leaves unchanged must be named in a line of "
        "a commit message of the form `keep <path>:<line>`, with the path and the line number "
        "exactly as listed. If nothing needs editing, make one empty commit "
        "(`git commit --allow-empty`) whose message has those `keep` lines. A listed line that "
        "is neither edited nor named by a `keep` line fails your delivery.\n\n"
        "The system already rewrote the lines below, among them the ones where an `ADR-NNNN` "
        "or an `ADRs` list was renumbered. You may move them inside their file (for "
        "example, to keep an index sorted) but you must not change their text, and no other "
        f"line may change in any file. Keep line endings and the final newline of every file "
        f"as they are.\n\nLines already rewritten:\n{fixed or '- (none)'}\n"
    )


def _released_entry(raw: Mapping[str, object], head: str) -> Mapping[str, object] | None:
    """The `escalate_adr` entry of `head` the owner's decision released."""
    decided = adr_decision_at(all_entries(raw), head)
    for entry in reversed(all_entries(raw)):
        if entry.get("step") == "escalate_adr" and entry.get("released_at") == decided:
            return landing.entry_of(entry)
    return None


def _recorded_moves(raw: Mapping[str, object], head: str) -> list[list[str]] | None:
    """The `moves` the released `escalate_adr` entry of `head` recorded, `None` for one written
    before GH-544 (read with `.get`, never indexed)."""
    entry = _released_entry(raw, head)
    return entry.get("moves") if entry is not None else None


def _recorded_upstream(raw: Mapping[str, object], head: str) -> str | None:
    """The upstream sha the released `escalate_adr` entry of `head` asked about (GH-579), `None`
    for one written before: such an entry is applied as it always was."""
    entry = _released_entry(raw, head)
    upstream = entry.get("upstream") if entry is not None else None
    return upstream if isinstance(upstream, str) and upstream else None


def _unit(state: TaskState) -> str | None:
    unit = rules.reviewed_unit(state)
    return unit["id"] if unit is not None and "id" in unit else None


GateTier = Literal["delivery", "all"]
"""Which checks the apply gate ran (GH-585): `delivery`, the product's `delivery_checks` (the same
`fast_tier` a Developer delivery runs; what is left is the merge gate's, over the pushed head), or
`all` when the product declares no such tier."""


def gate_tier_of(ports: Ports, base: str) -> GateTier:
    """The tier `_gate` runs for a product at `base`."""
    return "delivery" if ports.stack.delivery_checks(base) else "all"


RedDetail = tuple[list[RedCheck], int]
"""Which checks were red and how many more were left out (`presubmit.red_checks`)."""


@dataclasses.dataclass(frozen=True)
class CheckedRed:
    """The gate left a red check: `checks_red`; `detail` says which checks were red."""

    detail: RedDetail


@dataclasses.dataclass(frozen=True)
class CheckedTimeout:
    """The gate left no red check but one timed out: `checks_timeout`; `detail` says which
    checks timed out (`presubmit.red_checks`, each with `timed_out` true)."""

    detail: RedDetail


@dataclasses.dataclass(frozen=True)
class OutOfBounds:
    """The Developer pass changed lines `outside_bounds` refuses; `pairs` are their
    `(path, line)`, as it returns them."""

    pairs: tuple[tuple[str, int], ...]


Result = tuple[
    AdrDecisionOutcome, str | None, bool, RedDetail | None, OutOfBounds | None, GateTier | None
]
"""The outcome, the head pushed (`applied` only), whether the verdict is carried to it, for
`checks_red` and `checks_timeout` which checks were red or timed out, for `out_of_bounds` only
which lines, and the tier of the gate the run built (`None` when it ended before building it)."""


def apply_adr_decision(context: LandingContext) -> None:
    """Carry out the recorded `apply_adr_decision` of `context.head` (see the module docstring)."""
    raw = _document(context)
    state = state_from(raw)
    sha = context.upstream.sha
    unit = _unit(state)
    if unit is None or sha is None:
        context.log(f"agentic: land: {context.task_id}: apply_adr_decision: nothing to apply")
        return
    outcome, head_after, carried, red, out, tier = _apply(context, state, unit, sha)
    _finish(context, state, unit, outcome, head_after, carried, red, out, tier)


def _refused(
    context: LandingContext,
    outcome: AdrDecisionOutcome,
    check: str,
    tier: GateTier | None = None,
) -> Result:
    """The step ends `outcome` without pushing, and the log names the check that failed."""
    context.log(f"agentic: land: {context.task_id}: apply_adr_decision: {check} -> {outcome}")
    return outcome, None, False, None, None, tier


def _apply(context: LandingContext, state: TaskState, unit: str, sha: str) -> Result:
    ports, head = context.ports, context.head
    workspace = ports.workspace
    asked_upstream = _recorded_upstream(_document(context), head)
    if asked_upstream is not None and asked_upstream != sha:
        return _refused(context, "stale_moves", f"master moved ({asked_upstream} -> {sha})")
    try:
        found = adr_decided(ports, sha, head)
    except GitError as failed:
        return _refused(context, "git_failed", f"adr_decided could not read git ({failed})")
    if found is None:
        return _refused(context, "no_collision", "the head no longer collides with master")
    if isinstance(found, Ambiguous):
        return _refused(context, "ambiguous", f"the rule cannot decide ({found.reason})")
    if len(found.spots) > landing.ADR_AUTO_SPOTS_MAX and automatic(_document(context), head):
        return _refused(
            context,
            "ambiguous",
            f"{len(found.spots)} spots, more than the {landing.ADR_AUTO_SPOTS_MAX} the rule "
            "applies without an owner",
        )
    recorded = _recorded_moves(_document(context), head)
    moves = found.renaming.moves
    if recorded is not None and recorded != [list(pair) for pair in moves]:
        return _refused(context, "stale_moves", "the rule's moves differ from the recorded ones")
    try:
        checkout = task_checkout(state, context.cfg, ports)
    except SetupFailed as failed:
        # Without spots no Developer runs, so the step never ends `role_failed` (GH-582): the setup
        # failure is infrastructure, not the owner's doing, and spends no slot.
        outcome: AdrDecisionOutcome = "role_failed" if found.spots else "git_failed"
        return _refused(context, outcome, f"the task checkout's setup failed ({failed.step})")
    tier = gate_tier_of(ports, task_base(state, ports))
    pushed = False
    try:
        with merges_cleared(workspace, checkout.path, _owned(context, state)):
            try:
                result = _write_and_ask(context, state, unit, checkout.path, found, sha)
                if isinstance(result, CheckedRed):
                    _refused(context, "checks_red", "the checks were red on the result")
                    return "checks_red", None, False, result.detail, None, tier
                if isinstance(result, CheckedTimeout):
                    _refused(context, "checks_timeout", "a check timed out and none was red")
                    return "checks_timeout", None, False, result.detail, None, tier
                if isinstance(result, OutOfBounds):
                    _refused(
                        context,
                        "out_of_bounds",
                        "the Developer pass changed lines outside the bounds",
                    )
                    return "out_of_bounds", None, False, None, result, tier
                if isinstance(result, str):  # `_write_and_ask` logged the check that stopped it
                    return result, None, False, None, None, tier
                new_head, carried = result
                workspace.push(checkout.branch, lease=head)
                pushed = True
                return "applied", new_head, carried, None, None, tier
            except GitError as failed:
                return _refused(context, "git_failed", f"a git write failed ({failed})", tier)
    finally:
        if not pushed:
            try:
                workspace.reset_hard(checkout.path, head)
            except GitError as failed:
                context.log(f"agentic: land: {context.task_id}: apply_adr_decision: {failed}")


def _write_and_ask(
    context: LandingContext,
    state: TaskState,
    unit: str,
    path: Path,
    found: DecidedRenaming,
    sha: str,
) -> tuple[str, bool] | AdrDecisionOutcome | CheckedRed | CheckedTimeout | OutOfBounds:
    """The mechanical commit, the Developer pass and the checks on what it left: the new head
    and whether the verdict carries to it, or the closed outcome that stops the step
    (`CheckedRed` for `checks_red`, with which checks were red, `CheckedTimeout` for
    `checks_timeout`, `OutOfBounds` for `out_of_bounds`, with which lines)."""
    ports = context.ports
    workspace = ports.workspace
    renaming = found.renaming
    for old, _ in renaming.moves:
        (path / old).unlink(missing_ok=True)
    for relative, text in renaming.texts.items():
        target = path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    relatives = sorted({old for old, _ in renaming.moves} | set(renaming.texts))
    if workspace.commit_paths(path, relatives, renumber_message(renaming.moves)) is None:
        return _refused(context, "git_failed", "the mechanical commit made no commit")[0]
    mechanical = workspace.full_head(path)
    if not found.spots:  # rule (d) settled everything: no model pass (GH-582)
        gate = _gate(context, state, path, context.head)
        refusal = gate()
        _log_left_to_ci(context, gate)
        red = _gate_red(context, gate, refusal)
        if red is not None:
            return red
        if adr_collision(ports, sha, mechanical) is not None:
            return _refused(context, "still_colliding", "the result still collides with master")[0]
        return mechanical, _carries_to(context, state, unit, found, mechanical, ())
    outcome = _developer(context, state, path, mechanical, found)
    if outcome is not None:
        return outcome
    new_head = workspace.full_head(path)
    if new_head == mechanical:
        return _refused(context, "role_failed", "the Developer pass made no commit")[0]
    changed = workspace.changed_paths(mechanical, new_head)
    before = {relative: workspace.show(mechanical, relative) or "" for relative in changed}
    after = {relative: workspace.show(new_head, relative) or "" for relative in changed}
    if bad := outside_bounds(before, after, found):
        return OutOfBounds(bad)
    if _unanswered_spots(workspace, mechanical, new_head, found.spots):
        return _refused(context, "role_failed", "a spot was neither edited nor kept")[0]
    if adr_collision(ports, sha, new_head) is not None:
        return _refused(context, "still_colliding", "the result still collides with master")[0]
    return new_head, _carries_to(context, state, unit, found, new_head, changed)


def _carries_to(
    context: LandingContext,
    state: TaskState,
    unit: str,
    found: DecidedRenaming,
    new_head: str,
    changed: Sequence[str],
) -> bool:
    """Whether the reviewed verdict carries to `new_head`: only names and numbers changed
    (`landing.renumber_carries` over the lines `found` and the pass changed) and the head the
    round started on is the reviewed one."""
    workspace, head = context.ports.workspace, context.head
    renaming = found.renaming
    source = {new: old for old, new in renaming.moves}
    combined = [
        change
        for relative in sorted(set(renaming.texts) | set(changed))
        for change in landing.line_changes(
            relative,
            workspace.show(head, source.get(relative, relative)) or "",
            workspace.show(new_head, relative) or "",
        )
    ]
    reviewed = state["subtasks"][unit].get("reviewed_head")
    return landing.renumber_carries(combined) and rules.same_commit(reviewed, head)


def _unanswered_spots(
    workspace: Workspace, mechanical: str, new_head: str, spots: Sequence[Spot]
) -> list[Spot]:
    """The spots a pass neither edited nor named in a `keep <path>:<line>` line of its commit
    messages (GH-579; the line numbers are the mechanical commit's). Judged by content: in one
    file, the lines of one text that are not kept must be fewer at `new_head` than at
    `mechanical`, as many as the spots left to answer. Empty means every spot is answered."""
    kept = kept_spots(workspace.commit_messages(mechanical, new_head), spots)
    unkept: dict[tuple[str, str], list[Spot]] = {}
    for spot in spots:
        if (spot[0], spot[1]) not in kept:
            unkept.setdefault((spot[0], spot[2]), []).append(spot)
    left: list[Spot] = []
    for (path, text), group in sorted(unkept.items()):
        count_before = (workspace.show(mechanical, path) or "").splitlines().count(text)
        count_after = (workspace.show(new_head, path) or "").splitlines().count(text)
        if count_before - count_after < len(group):
            left.extend(group)
    return left


def _gate(context: LandingContext, state: TaskState, path: Path, before: str) -> CheckoutPresubmit:
    """The delivery gate over the checkout at `path`, measured from `before`: the one
    construction both the Developer pass and the no-spots branch go through. It runs the
    delivery tier, as a Developer's delivery does (GH-585), never the product's whole suite;
    a check of that tier whose full form is left to CI runs only its affected one (ADR-0125)."""
    ports, cfg = context.ports, context.cfg
    base = task_base(state, ports)
    checks = fast_tier(ports.stack.checks(base), ports.stack.delivery_checks(base))
    return CheckoutPresubmit(
        ports,
        path,
        before,
        checks,
        cfg.check_timeout_s,
        affected=listed_plan(ports, base, list(checks)),
        priority=landing_step_priority(),
        wait_max_s=cfg.check_wait_max_s,
        witness=ports.stack.witness(base),
        parallel=ports.stack.parallel_checks(base),
        reuse=reuse_of(ports, base),
        rerun_forms=ports.stack.rerun_checks(base),
        readiness=readiness_of(ports, base, cfg.check_cores),
    )


def _log_left_to_ci(context: LandingContext, gate: CheckoutPresubmit) -> None:
    """One line of the landing's log per check whose row carries why its full form was left to
    CI (`left_to_ci_lines`)."""
    for line in left_to_ci_lines(gate.results or []):
        context.log(f"agentic: land: {context.task_id}: apply_adr_decision: {line}")


def _gate_red(
    context: LandingContext, gate: CheckoutPresubmit, refusal: str | None
) -> CheckedRed | CheckedTimeout | None:
    """`CheckedRed` or `CheckedTimeout` when the gate run of the no-spots branch is not green,
    judged by `presubmit.gate_verdict` over `gate.results` alone (a check that ran twice counts
    by its last row; a real red beats a timeout); a refusal with no red row (the witness,
    unstageable paths) or no results at all is red too, with an empty detail and a log line
    naming the cause. `None` when green."""
    results = gate.results
    if results is None:
        context.log(
            f"agentic: land: {context.task_id}: apply_adr_decision: the gate left no results "
            f"({'refused: ' + refusal if refusal else 'not run'})"
        )
        return CheckedRed(([], 0))
    if (verdict := _judged(results)) is not None:
        return verdict
    if refusal is not None:
        context.log(
            f"agentic: land: {context.task_id}: apply_adr_decision: the gate refused with no "
            "red check (witness or paths)"
        )
        return CheckedRed(([], 0))
    return None


def _judged(results: Sequence[CheckResult]) -> CheckedRed | CheckedTimeout | None:
    """What `presubmit.gate_verdict` says of `results`, as the step's own closed value; `None`
    when green. The one place the step turns a verdict into an outcome."""
    match gate_verdict(results):
        case "red":
            return CheckedRed(red_checks(results))
        case "timed_out":
            return CheckedTimeout(red_checks(results))
        case _:
            return None


def _developer(
    context: LandingContext, state: TaskState, path: Path, mechanical: str, found: DecidedRenaming
) -> AdrDecisionOutcome | CheckedRed | CheckedTimeout | None:
    """The Developer pass over the spot lines, through the delivery gate every Developer
    delivers through. `None` when it delivered with green checks; `CheckedRed` when the last
    gate run left a red row and `CheckedTimeout` when it left only a timed-out one (which
    checks, from `presubmit.red_checks`)."""
    ports, cfg = context.ports, context.cfg
    base = task_base(state, ports)
    checks = fast_tier(ports.stack.checks(base), ports.stack.delivery_checks(base))
    gate = _gate(context, state, path, mechanical)

    def committed(_: dict) -> None:
        moved = ports.workspace.head(path) != mechanical
        if reason := presubmit_refusal(moved, ports.workspace.is_clean(path), gate):
            raise ValueError(reason)

    raw = _document(context)
    decision = AUTO_DECISION if automatic(raw, context.head) else decision_text(raw)
    text = brief(decision, found.renaming.moves, found.spots, found.bound)
    # Over every declared check, not the gate's tier: a listed suite outside it must not be
    # started by hand either.
    declared = ports.stack.checks(base)
    plan = listed_plan(ports, base, list(declared))
    on_ci: list[str] = []
    refuse: Callable[[str], str | None] | None = None
    if plan is not None:
        listed, affected = plan.full_on_ci, plan.commands
        on_ci = [n for n in declared if run_check.left_to_ci_listed(n, listed, affected)]
        verifications = ports.stack.verifications(base)

        def refuse_hand_run(command: str) -> str | None:
            return hand_run_refusal(
                command,
                checks=declared,
                delivery=tuple(checks),
                affected=affected,
                verifications=verifications,
                red=(),
                base=base,
                full_on_ci=listed,
                has_tool=False,
            )

        refuse = refuse_hand_run
    span = context.role_span(DEVELOPER) if context.role_span else nullcontext(None)
    with span as run:
        output, patch = asyncio.run(
            run_role(
                state,
                DEVELOPER,
                cfg,
                ports,
                check=committed,
                section="Developer",
                cwd=path,
                presubmit=gate,
                extra_input=text,
                subtask="the ADR decision of the landing",
                invariants="(none: apply the owner's decision to the lines listed below)",
                checks=describe_checks(checks, on_ci=on_ci),
                refuse=refuse,
            )
        )
        _log_left_to_ci(context, gate)
        _record_forms(gate, patch)
        if run is not None:
            run.finish({**patch, "landing": state.get("landing", [])})
    # Paid whatever came of it: the cost and the run, never a section or a failure.
    ports.documents.save(apply(state_from(_document(context)), state_from(_accounting(patch))))
    if output is None:
        return _refused(context, "role_failed", "the Developer pass delivered nothing")[0]
    return _judged(gate.results or [])


def _record_forms(gate: CheckoutPresubmit, patch: TaskState) -> None:
    """Writes what each check ran and why on the pass's last run, as a delivery does, when
    the gate had a plan, recorded forms and the role left a run."""
    if gate.affected is None or not gate.last_forms or not patch.get("runs"):
        return
    kept, dropped = cap_forms([], gate.last_forms)
    recorded: RoleRun = {**patch["runs"][-1], "forms": kept}
    if dropped:
        recorded["forms_dropped"] = dropped
    patch["runs"] = [*patch["runs"][:-1], recorded]


def presubmit_refusal(moved: bool, clean: bool, gate: CheckoutPresubmit) -> str | None:
    """Why a delivery is not one yet: nothing committed, or a dirty tree."""
    if not moved:
        return "Nothing was committed: edit the listed lines and commit them."
    if not clean:
        return "The checkout has uncommitted changes: commit them."
    return None


def _finish(
    context: LandingContext,
    state: TaskState,
    unit: str,
    outcome: AdrDecisionOutcome,
    head_after: str | None,
    carried: bool,
    red: RedDetail | None = None,
    out: OutOfBounds | None = None,
    tier: GateTier | None = None,
) -> None:
    """Resolves the entry with its closed `outcome`; `applied` carries the verdict as the
    domain said and logs it, any other outcome asks the owner again. `red` (`checks_red` and
    `checks_timeout`) is written next to the outcome: `red_checks` when not empty, `red_more` when
    above 0 (GH-570). Every apply entry records `bounds`, the `ADR_EDIT_BOUNDS` it ran under;
    `out` (`out_of_bounds` only) is written as `out_of_bounds_lines` when not empty and
    `out_of_bounds_more` when above 0 (GH-576), cleaned by `landing.out_of_bounds_detail`."""
    raw = _document(context)
    entries = [dict(entry) for entry in all_entries(raw)]
    mine = [
        entry
        for entry in entries
        if entry.get("step") == "apply_adr_decision"
        and entry.get("head") == context.head
        and not entry.get("resolved_at")
    ]
    if mine:
        mine[-1]["outcome"] = outcome
        mine[-1]["bounds"] = landing.ADR_EDIT_BOUNDS
        if tier is not None:  # GH-585: the tier of the gate the run built; the slot count's key
            mine[-1]["gate_tier"] = tier
        if out is not None:
            lines, left = landing.out_of_bounds_detail(out.pairs)
            if lines:
                mine[-1]["out_of_bounds_lines"] = lines
            if left > 0:
                mine[-1]["out_of_bounds_more"] = left
        if red is not None:
            shown, more = red
            if shown:
                mine[-1]["red_checks"] = [dict(check) for check in shown]
            if more > 0:
                mine[-1]["red_more"] = more
        if head_after is not None:
            mine[-1]["head_after"] = head_after
    cost = raw.get("cost_usd", 0.0)
    resolved = landing.resolve_open(
        entries, (context.clock or _now)(), cost if isinstance(cost, int | float) else 0.0
    )
    current = state_from(raw)
    if outcome == "applied" and head_after is not None:
        reviewed = current["subtasks"][unit].get("reviewed_head")
        result = _carries(
            current,
            unit,
            reviewed,
            head_after,
            holds=carried,
            cause="renumber",
            ports=context.ports,
            master=None,
            at=(context.clock or _now)(),
        )
        noted = result.noting(resolved)
        context.ports.documents.save(
            {
                **current,
                "subtasks": result.subtasks,
                "review_scopes": result.scopes,
                "landing": noted,
            }
        )
        record_landing(context, noted)
        context.log(
            f"agentic: land: {context.task_id}: apply_adr_decision applied, pushed {head_after}"
            + ("" if result.carried else result.note())
        )
        return
    context.ports.documents.save({**current, "landing": resolved})
    record_landing(context, resolved)
    if outcome == "no_collision" or context.facts.adr_collision is None:
        context.log(
            f"agentic: land: {context.task_id}: apply_adr_decision {outcome}, not asking again"
        )
        return
    context.log(f"agentic: land: {context.task_id}: apply_adr_decision {outcome}, asking again")
    asked = [
        *resolved,
        landing.entry_of(
            {
                "head": context.head,
                "step": "escalate_adr",
                "refusal": "adr_number_taken",
                "at": (context.clock or _now)(),
            }
        ),
    ]
    record_landing(context, asked)
    escalate_adr(
        dataclasses.replace(
            context, step=landing_rules.LandingStep("escalate_adr", "adr_number_taken")
        )
    )
