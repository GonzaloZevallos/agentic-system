"""The presubmit of one Developer run, over the ports (glossary: Puerta de entrega).

The harness asks it each time the model hands back its delivery (`RoleRunner`,
`presubmit`). It looks at the checkout: a commit, a clean tree, and the product's checks as
the task's base declares them, run in that checkout. It keeps what the checks said the
last time, so the use case can write it into the document: the system's record, not the
Developer's word."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from agentic.shared.stage0 import CHECKOUT

from ..domain import check_results as reuse_rules
from ..domain import forward_base, presubmit, rules, run_check
from ..domain.check_schedule import WAIT_MAX_S, CheckPriority, split
from ..domain.ci_rerun import CiRerunPlan, GateVerdict
from ..domain.docs import Docs
from ..domain.presubmit import (
    AffectedPlan,
    CheckResult,
    FlakeGate,
    GateForm,
    Mode,
    PlannedForm,
    RerunForm,
    Via,
    WitnessResult,
)
from ..domain.task import FlakeRecord, GateRecord, TaskState, TimeoutFact
from . import ci_rerun, docs_settlement
from .checkouts import task_base
from .ports import CheckAbandoned, CheckRequest, CommandResult, GitError, Grant, LoadReader, Ports
from .preflight import criteria_regressed, product_name

# The delivery hook's own guard budget (`hooks.GUARD_TIMEOUT_S`, pinned equal by a test): a
# share is held that much past the checks' timeout, so the ledger never drops it before the
# hook gives up.
HOLD_MARGIN_S = 30.0


def stop_if_abandoned(abandoned: Callable[[], bool] | None) -> None:
    """Raise `CheckAbandoned` when the attempt that asked has been abandoned (GH-1169). With no
    flag, nothing: the gate of before. The flag is the caller's own, per attempt: it is passed
    down the calls and never kept on the presubmit."""
    if abandoned is not None and abandoned():
        raise CheckAbandoned


def declared_checks(state: TaskState, ports: Ports) -> dict[str, str]:
    """The checks the product's stack declares for this task: the ones at the commit its
    branch started from, never the branch's own (issue #22, 7)."""
    return ports.stack.checks(task_base(state, ports))


def delivery_checks(state: TaskState, ports: Ports) -> dict[str, str]:
    """The checks a delivery gate runs (GH-358): `declared_checks` narrowed to the product's
    `delivery_checks` at the task's base, or all of them for a product that declares no
    tiers. The merge gate and the `full_checks` node never ask: they read `declared_checks`
    whole."""
    return fast_tier(
        declared_checks(state, ports), ports.stack.delivery_checks(task_base(state, ports))
    )


def fast_tier(declared: dict[str, str], fast: tuple[str, ...]) -> dict[str, str]:
    """`declared` kept to the names in `fast`, in the order `declared` has them; all of it
    when `fast` is empty, which is a product with no tiers. For a caller that already holds
    the declared checks and must not read the stack for them twice."""
    if not fast:
        return declared
    return {name: command for name, command in declared.items() if name in fast}


def affected_plan(
    ports: Ports, base: str, names: Sequence[str], full_on_ci: Sequence[str] = ()
) -> AffectedPlan | None:
    """The `AffectedPlan` of the checks in `names` as the stack declares it at `base`, or None
    when none of them has an affected form. `full_on_ci` names the checks whose full form CI
    runs; the caller says which, this reads no key for it."""
    declared = ports.stack.affected_checks(base)
    commands = {name: command for name, command in declared.items() if name in names}
    if not commands:
        return None
    return AffectedPlan(base, commands, ports.stack.affected_fallback(base), frozenset(full_on_ci))


def listed_plan(ports: Ports, base: str, names: Sequence[str]) -> AffectedPlan | None:
    """The `affected_plan` of the checks of the tier `names` that the stack's `full_on_ci`
    lists at `base`, their full form left to CI, or None when none is listed with an affected
    form. The landing gates and the ADR decision pass ask here (ADR-0125)."""
    listed = [name for name in ports.stack.full_on_ci(base) if name in names]
    return affected_plan(ports, base, listed, full_on_ci=listed)


def left_to_ci_lines(rows: Sequence[CheckResult]) -> list[str]:
    """One log line per check of `rows` whose full form was left to CI: its name, what the
    affected form gave and the cause the row carries. A row that decided nothing is never
    called failed. A check whose affected form passed with nothing forcing the full one carries
    no cause and gets no line. It returns text and logs nothing: the landing gates' steps, the
    ADR Developer pass included, send each line to the landing's log."""
    lines: list[str] = []
    for row in presubmit.final_results(rows):
        if "left_to_ci" not in row:
            continue
        if presubmit.decided_nothing(row):
            outcome = "decided nothing"
        else:
            outcome = "passed" if row["passed"] else "failed"
        lines.append(
            f"check {row['name']}: affected form {outcome}, "
            f"full form left to CI ({row['left_to_ci']})"
        )
    return lines


def _marked(planned: PlannedForm, rows: list[CheckResult]) -> list[CheckResult]:
    """`rows` of one check, each carrying why its full form was left to CI when one was
    dropped. Marking the same rows again changes nothing."""
    cause = presubmit.left_to_ci_cause(planned, rows)
    if cause is not None:
        for row in rows:
            row["left_to_ci"] = cause
    return rows


@dataclass(frozen=True)
class Reuse:
    """What a presubmit needs to key a stored pass (ADR-0065) besides the checkout's own
    tree: the product, the setup commands the checkout was prepared with, in the order the
    base declares them, and the version of the system doing the checking. A version that
    ends `+dirty` names no code, so it neither reads nor writes."""

    product: str
    setup: tuple[str, ...]
    stage0_version: str


def reuse_of(ports: Ports, base: str) -> Reuse | None:
    """The `Reuse` for a gate over a checkout of `base`: None for ports with no store, which
    is the gate of before. The stage0 version is the full sha of the checkout the system
    runs from, `+dirty` when it has uncommitted changes or git cannot name it."""
    if ports.check_results is None:
        return None
    return Reuse(
        product_name(ports),
        tuple(ports.stack.setup(base).values()),
        _stage0_version(ports),
    )


def _stage0_version(ports: Ports) -> str:
    try:
        sha = ports.workspace.full_head(CHECKOUT)
        committed = ports.workspace.is_committed(CHECKOUT)
    except (GitError, OSError):
        return reuse_rules.DIRTY
    return sha if committed else f"{sha}{reuse_rules.DIRTY}"


@dataclass(frozen=True)
class Readiness:
    """What classifies a `not_ready` (ADR-0065 addendum, GH-451): the exit each declared command
    gives for "the environment was not ready", the reader of the machine's load, and its cores
    (the Cupo de chequeo's own, `Configuration.check_cores`)."""

    exits: Mapping[str, int]
    load: LoadReader
    cores: int


def readiness_of(ports: Ports, base: str, cores: int) -> Readiness | None:
    """The readiness of the product at `base`, or None when it declares no `not_ready_exit` or
    the system composed no reader: the gate of before, byte for byte."""
    exits = ports.stack.not_ready_exit(base)
    if not exits or ports.load_reader is None:
        return None
    return Readiness(exits, ports.load_reader, cores)


@dataclass(frozen=True)
class ForwardForm:
    """What one check's affected form is planned against in one gate call (GH-1125): the form
    `plan_form` chose, the base it is measured against and the paths of that base. Built once
    per check by `CheckoutPresubmit._planned` from a single `forward_base.base_for`; nothing
    after it recomputes the base or reads the workspace for it."""

    form: PlannedForm
    base: str
    paths: tuple[str, ...] | None


@dataclass(frozen=True)
class SingleRun:
    """One check run on its own under the gate's plan (`CheckoutPresubmit.run_single`): the form
    planned, the rows it ran, and the command and mode a retry of it runs."""

    planned: PlannedForm
    rows: list[CheckResult]
    retry_command: str
    retry_mode: Mode | None


def _rerun_of(name: str, command: str, forward: ForwardForm, plan: AffectedPlan) -> str:
    """The command a retry or rerun of a check runs, the one place that chooses it for the gate
    and `run_check`: the affected form when the full one is left to CI, `command` otherwise."""
    if forward.form.left_to_ci:
        return presubmit.affected_command(plan.commands[name], forward.base)
    return command


class CheckoutPresubmit:
    """The `Presubmit` over one Developer's checkout. One per Developer run: the
    refusals it has left carry over to the retry."""

    def __init__(
        self,
        ports: Ports,
        path: Path,
        before: str,
        checks: dict[str, str],
        check_timeout_s: float,
        *,
        priority: CheckPriority,
        wait_max_s: float = WAIT_MAX_S,
        witness: str | None = None,
        parallel: bool = False,
        affected: AffectedPlan | None = None,
        criteria_base: str | None = None,
        reuse: Reuse | None = None,
        rerun_forms: Mapping[str, RerunForm] | None = None,
        flake_gate: FlakeGate = "delivery",
        timeouts: Mapping[str, float] | None = None,
        readiness: Readiness | None = None,
        docs: Docs | None = None,
        via: Via = "gate",
        advance_base: bool = False,
        green_heads: Mapping[str, str] | None = None,
        ci_plan: CiRerunPlan | None = None,
    ):
        self.ports = ports
        # Who asked for the forms this instance records (`form_of`): the delivery gate, or the
        # Developer's `run_check` tool. Keyword-only with the gate as default.
        self.via: Via = via
        self.path = path
        self.before = before
        self.checks = checks
        self.check_timeout_s = check_timeout_s
        # The checkout witness the product declared, or None: a product that declares
        # none gets the presubmit of today, byte for byte (glossary: Testigo del
        # checkout). Keyword-only with this default so every existing construction
        # site compiles untouched.
        self.witness = witness
        # How close to done this gate is (GH-361): required, so no construction site can
        # forget to say, and with no default so none can fall back to a wrong one.
        self.priority = priority
        # The most the gate waits for a share over its whole life, `check_wait_max_s`.
        self._wait_max_s = wait_max_s
        # What the scheduler gave the last time the gate ran: `None` until one did. The
        # first `enqueued_at` and the token stay with the instance, so a gate refused and
        # retried keeps one place in the queue (ADR-0070); `waited_s` is the total wait.
        self.grant: Grant | None = None
        self.waited_s = 0.0
        # The product's `parallel_checks`: run the declared checks concurrently. False
        # (the default) is the serial gate of before, byte for byte; keyword-only so
        # every existing construction site compiles untouched.
        self.parallel = parallel
        # The product's affected-only forms, with the base they are measured against
        # (ADR-0046), or None: the gate of before, byte for byte. Keyword-only with this
        # default so every existing construction site, `merge.py`'s included, compiles
        # and behaves untouched.
        self.affected = affected
        # The commit the delivery is measured against for the criteria line caps (GH-334),
        # the task's base like the affected plan's, or None: no document is read and the
        # gate is the one of before. Keyword-only, so the merge gate's own construction
        # (which judges regressions in its decision, not here) is untouched.
        self.criteria_base = criteria_base
        # What keys a stored pass (ADR-0065), or None: every check runs, as before.
        # Keyword-only with this default so every construction site compiles untouched.
        self.reuse = reuse
        # The product's failed-tests-only forms (ADR-0066), by check, and which gate this
        # presubmit is: the form is used only at the delivery gate. None and "delivery" are
        # the gate of before, plus the one full rerun of a red check. Keyword-only with
        # these defaults so every construction site compiles untouched.
        self.rerun_forms: Mapping[str, RerunForm] = rerun_forms or {}
        self.flake_gate: FlakeGate = flake_gate
        # The wall of the checks and verifications whose product declared one, by name, already
        # resolved by `run_check.resolve_wall` (ADR-0065 addendum, GH-451); every other command
        # gets `check_timeout_s`. Empty is the presubmit of before, byte for byte.
        self.walls: Mapping[str, float] = timeouts or {}
        # The exit that means "not ready" and the load that excuses it, or None: no command is
        # classified and none reads the load (GH-451). Keyword-only, so every site compiles.
        self.readiness = readiness
        # The product's `docs` block when it is in `validate` mode, else None (GH-603): a
        # delivery then has what the branch changed under `docs.paths` restored to master's
        # side before the witness and the checks. None is the gate of before, byte for byte.
        self.docs = docs_settlement.validating(docs)
        # The one line the restore leaves in the Developer's section (what it did, or why it
        # did not), None when it had nothing to say.
        self.docs_note: str | None = None
        # The Developer's delivery gate only (GH-1125): a check's affected form is measured
        # against `green_heads[check]`, the head it was last green on, instead of the task's
        # base, and an empty selection keeps that verdict. `green_heads` is the starting G per
        # check, filled by part 2 of GH-1069 from `RoleRun`; this instance moves it after each
        # call (`forward_base.advance_greens`). Off, and empty, is the gate of before, byte for
        # byte; `RunCheck` never reads or writes it.
        self.advance_base = advance_base
        self.green_heads: dict[str, str] = dict(green_heads or {})
        # Set once per call on a clean, moved tree (`_prepare_reuse`): the tree, the
        # environment fingerprint, and whether this checkout may store what it runs.
        self._tree: str | None = None
        self._fingerprint: str | None = None
        self._may_write = False
        # The checks that failed in their full form on this instance: they never run
        # their affected form again, even after they later pass in full. A new Developer
        # run builds a new instance and starts on affected-only again.
        self.stuck_full: set[str] = set()
        self.refusals = 0
        # The failed ids each refusal named, in order (None when the product declares no
        # `rerun_checks`): `presubmit.refusal_allowed` reads the last two.
        self._refused_ids: list[tuple[str, ...] | None] = []
        # The witness's own budget, separate from `refusals`/`REFUSALS`: a misdeclared
        # witness must never spend the budget the checks need.
        self.witness_refusals = 0
        # What the last look saw: the head and the checks, None until a check ran.
        self.head: str | None = None
        self.results: list[CheckResult] | None = None
        # The criteria documents the last look found pushed past their cap by this head.
        self.regressions: list[str] = []
        # What the witness said the last time it ran, for `markdown()`; None when no
        # witness is declared, or none has run yet.
        self.witness_result: WitnessResult | None = None
        # What the last call's unstageable-paths look wrote for the gate result (GH-420): a
        # line when it let paths through for want of refusals, or could not read them; None
        # when it saw nothing to say.
        self.unstageable_note: str | None = None
        # Every invocation that actually ran the checks, in order: what
        # `agentic.presubmit.checks` and `.duration` read, one set of samples per
        # invocation with only the last one `final` (a Developer run may deliver,
        # get refused, and try again more than once).
        self.invocations: list[list[CheckResult]] = []
        # The wait and the run of each of those invocations, apart (GH-361): one record per
        # entry of `invocations`, in the same order.
        self.gates: list[GateRecord] = []
        # The form each check of every such invocation ran and why, one list per invocation in
        # the same order (`settle_form`): what the Developer's `RoleRun.forms` records.
        self.forms: list[list[GateForm]] = []
        # The declared command behind each command a row ran, `{workers}` still in it: what
        # a stored pass is keyed by, so the share never splits the store.
        self._declared: dict[tuple[str, str], str] = {}
        # The tests CI failed that this gate runs, or None, and what it concluded of them on the
        # last head it ran them on.
        self.ci_plan = ci_plan
        self.ci_verdict: GateVerdict | None = None
        # The head the last call checked, set only on a moved, clean tree (GH-1075): a timeout
        # fact is recorded for a delivery only when `head` is that very commit.
        self._checked_head: str | None = None

    @property
    def timeout_s(self) -> float:
        """The longest a call may hold its share. Ids CI failed add two `check_timeout_s`: none
        starts after one has passed since the first, and each runs under its own wall. A caller
        passing both a plan and declared walls must revisit this bound."""
        # A declared wall longer than the default keeps the share held while its command may
        # still be running, and its one `not_ready` retry; nothing declared leaves this as is.
        witness = self.check_timeout_s if self.witness else 0
        declared = max(
            (
                wall * presubmit.check_runs(name in self.rerun_forms)
                for name, wall in self.walls.items()
            ),
            default=0.0,
        )
        bound = max(self._timeout_s(), declared + witness)
        if self.ci_plan is not None and self.ci_plan.runnable:
            bound += 2 * self.check_timeout_s
        return bound

    def _timeout_s(self) -> float:
        witness = self.check_timeout_s if self.witness else 0
        per_check = [presubmit.check_runs(name in self.rerun_forms) for name in self.checks]
        if self.parallel:
            # Every check runs at once, each under its own `check_timeout_s`: the
            # slowest one bounds the call, and the witness runs before them, alone. With
            # an affected plan that one worker may run its affected form first. The
            # worker's last row may be red and rerun (ADR-0066): `check_runs` says how often.
            runs = max(per_check, default=presubmit.check_runs(False))
            return self.check_timeout_s * (runs + (1 if self.affected is not None else 0)) + witness
        # Serial: one first run per check, the affected forms, and every rerun a check may
        # take (`check_runs` less its first run).
        reruns = self.check_timeout_s * sum(runs - 1 for runs in per_check)
        first_runs = len(self.checks)
        if self.affected is not None:
            first_runs += len(self.affected.commands)
        return self.check_timeout_s * max(first_runs, 1) + reruns + witness

    @property
    def wait_max_s(self) -> float:
        """The configured wait for a share. Not part of `timeout_s`: the checks' clock
        starts after the grant, and the delivery hook adds this on its own."""
        return self._wait_max_s

    @property
    def gate(self) -> GateRecord | None:
        """The record of the last invocation that ran the checks, or None when none did."""
        return self.gates[-1] if self.gates else None

    @property
    def last_forms(self) -> list[GateForm]:
        """The forms of the last invocation that ran the checks, `[]` when none did."""
        return self.forms[-1] if self.forms else []

    def __call__(self, *, abandoned: Callable[[], bool] | None = None) -> str | None:
        stop_if_abandoned(abandoned)  # before the first write: a note, a refusal, a commit
        workspace = self.ports.workspace
        head = workspace.head(self.path)
        moved, clean = head != self.before, workspace.is_clean(self.path)
        # Nothing to check before there is a commit on a clean tree: a delivery without
        # one fails the backstop anyway, and the record must hold what the head holds.
        # The witness sits inside this same branch, first, so no command is ever
        # spawned on a call that refuses for a missing commit or an unclean tree.
        self.unstageable_note = None
        if moved and clean and self.docs is not None:
            head = self._restore_owned_docs(head)
            moved, clean = head != self.before, workspace.is_clean(self.path)
        self._checked_head = head if moved and clean else None
        if moved and clean and self.before:
            # Before the witness and the checks: a delivery that is not one yet costs no run.
            if (refused := self._refuse_unstageable(head)) is not None:
                return refused
        witness_reason = None
        if moved and clean:
            witness_reason = self._run_holding_a_share(head, abandoned)
        stop_if_abandoned(abandoned)  # an abandoned call never reaches the refusal budget
        # A witness disagreement leads, on its own capped budget: `refusals`/`REFUSALS`
        # stay for the checks alone, so a bad witness declaration cannot spend the
        # budget the working gate needs. The checks below still ran either way.
        if witness_reason is not None and self.witness_refusals < presubmit.WITNESS_REFUSALS:
            self.witness_refusals += 1
            return presubmit.witness_refused(witness_reason)
        # A timeout with no failing test is no refusal and spends none (GH-1075): the delivery
        # passes unverified, and `timeouts()` says so.
        if (
            moved
            and clean
            and not self.regressions
            and presubmit.check_timeout(presubmit.final_results(self.results or []))
        ):
            return None
        # A check that ran twice is decided by its last row, never by the affected one
        # the full rerun superseded.
        reason = presubmit.refusal(
            moved, clean, presubmit.final_results(self.results or []), self.regressions
        )
        if reason is None:
            return None
        # A third refusal asks whether the failure moved between the last two refusals.
        previous, current = ([None, None, *self._refused_ids])[-2:]
        if not presubmit.refusal_allowed(self.refusals, previous, current):
            return None
        self.refusals += 1
        self._refused_ids.append(self._failed_ids())
        return presubmit.refused(reason, self.refusals)

    def _restore_owned_docs(self, head: str) -> str:
        """The head after what the branch changed under `docs.paths` since it left master was
        put back as that merge-base has it (GH-603, `validate` mode), committed with a fixed
        message; `head` itself when there was nothing to restore. Never aborts the delivery:
        a master that cannot be read, or any `GitError`, leaves the tree as it was with one line
        in the Developer's section (`restore_owned` undoes its own partial work)."""
        docs, workspace = self.docs, self.ports.workspace
        if docs is None:
            return head
        self.docs_note = None
        try:
            tip = workspace.remote_tip(self.path, docs_settlement.MASTER)
            if tip is None:
                self.docs_note = "Generated docs were not restored: master has no remote tip."
                return head
            drift = workspace.owned_drift(
                self.path, head, tip, self.ports.stack.docs_pathspecs(docs)
            )
            if not drift:
                return head
            listed = ", ".join(drift)
            workspace.restore_owned(
                self.path,
                workspace.merge_base(head, tip),
                drift,
                f"Restore the generated docs to master's side, they are not committed in a "
                f"feature branch: {listed}",
            )
        except GitError as error:
            self.docs_note = f"Generated docs were not restored: {error}"
            return head
        self.docs_note = f"Generated docs restored to master's side: {listed}"
        return workspace.head(self.path)

    def _refuse_unstageable(self, head: str) -> str | None:
        """The refusal for the system's own paths this delivery introduces (GH-420), on the
        same budget as the checks' own, or None. A git failure is no refusal; it is written
        in the gate result. A spent budget lets the delivery through, with a line saying so."""
        workspace = self.ports.workspace
        try:
            introduced = workspace.introduced_paths(
                self.path, self.before, head, workspace.fetched_upstream()
            )
        except GitError as exc:
            self.unstageable_note = (
                f"The system's paths in this delivery could not be read, so none was checked: {exc}"
            )
            return None
        reason = presubmit.unstageable_refusal(introduced)
        if reason is None:
            return None
        if not presubmit.refusal_allowed(self.refusals, None, None):
            self.unstageable_note = f"Unstageable paths, let through (refusals spent): {reason}"
            return None
        self.refusals += 1
        self._refused_ids.append(None)
        return presubmit.refused(reason, self.refusals)

    def _run_holding_a_share(
        self, head: str, abandoned: Callable[[], bool] | None = None
    ) -> str | None:
        """The witness and the checks, under a share of the machine's cores. `__call__` is
        its only caller; the acquire itself is `_share`, the one place that asks the
        scheduler (ADR-0070). The time spent waiting for the share is over before any
        command starts, so it is never part of a check's timeout."""
        asked_at = datetime.now(UTC).isoformat(timespec="milliseconds")
        stop_if_abandoned(abandoned)
        with self._share(abandoned=abandoned) as grant:
            stop_if_abandoned(abandoned)
            granted = time.monotonic()
            self._prepare_reuse()
            witness_reason = None
            if self.witness is not None:
                witness_reason = self._run_witness(self.witness, abandoned)
            plan = self.affected
            if plan is None:
                forms = dict.fromkeys(self.checks, presubmit.UNPLANNED)
                results = self._run_unplanned(abandoned)
            else:
                planned = self._planned(plan, head)
                results = self._run_under_plan(plan, planned, abandoned)
                forms = {name: forward.form for name, forward in planned.items()}
            settled = self._settled(forms, results)
            regressions = self._criteria_regressions(head)
            ci_verdict = self._ci_verdict(head, witness_reason, abandoned)
            # A check already launched ran to its own wall: its mark is CHECK_TASK, the system
            # pid and its own token, so the attempt's reap never reached it. This look is what
            # keeps its row, its flake and its pass from being kept for a call nobody awaits.
            stop_if_abandoned(abandoned)
            self.head, self.results = head, results
            self.ci_verdict = ci_verdict
            self.forms.append(settled)
            self.regressions = regressions
            self.invocations.append(self.results)
            self.gates.append(
                {
                    "started_at": asked_at,
                    "wait_s": round(grant.wait_s, 3),
                    "run_s": round(time.monotonic() - granted, 3),
                    "share": grant.share,
                    "peers": grant.peers,
                    "priority": self.priority.value,
                    "overdue": grant.overdue,
                }
            )
            # A pass is stored only after the witness had its say in this same call: a
            # checkout the witness doubts proves nothing about the tree.
            if self.witness is None or witness_reason is None:
                self._store_passes(results)
                if self.advance_base:
                    self.green_heads = forward_base.advance_greens(
                        self.green_heads, results, head, frozenset(self.stuck_full)
                    )
            return witness_reason

    def _ci_verdict(
        self, head: str, witness_reason: str | None, abandoned: Callable[[], bool] | None
    ) -> GateVerdict | None:
        """The verdict to keep after this call: the ids of the plan run now, unless there are
        none, the witness disagreed, or `head` already has a verdict, a partial one included.
        Their rows go nowhere but into it."""
        plan, kept = self.ci_plan, self.ci_verdict
        if plan is None or not plan.runnable or witness_reason is not None:
            return kept
        if kept is not None and kept.head == head:
            return kept

        def launch(name: str, command: str) -> CheckResult:
            return self._execute(name, command, self.whole_share(), None, abandoned)

        return ci_rerun.run_ids(
            plan, self.rerun_forms, head, launch, self.check_timeout_s, time.monotonic
        )

    @contextmanager
    def _share(
        self, *, fresh: bool = False, abandoned: Callable[[], bool] | None = None
    ) -> Iterator[Grant]:
        """Hold a share of the machine's cores, given back whatever happens inside. The only
        method that calls the `CheckScheduler` port. A gate keeps its first `enqueued_at`
        and token across the calls it is refused and retried in, and the seconds it already
        waited count against its ceiling. `fresh` is for a one-off check the Developer asked
        for through `run_check`: a new place in the queue (an old `enqueued_at` would age it
        into `land`), its own full wait, and the gate's grant is back as it was afterwards.

        `abandoned` is the flag of the attempt that asks (GH-1169): the request then carries it
        and a token of its own on every call, never the previous grant's, because the previous
        call may belong to an abandoned attempt whose thread is still leaving the ledger by that
        token; the place in the queue (`enqueued_at`) is still the gate's. A grant that comes
        back after the flag was set is released before it is kept."""
        previous = self.grant
        keep = previous is not None and not fresh
        request = CheckRequest(
            self.priority,
            wait_max_s=max(self._wait_max_s - (0.0 if fresh else self.waited_s), 0.0),
            expires_after_s=self.timeout_s + HOLD_MARGIN_S,
            enqueued_at=previous.enqueued_at if keep and previous else None,
            token=(
                uuid4().hex
                if abandoned is not None
                else previous.token
                if keep and previous
                else None
            ),
            cancelled=abandoned,
        )
        scheduler = self.ports.check_scheduler
        grant = scheduler.acquire(request)
        if abandoned is not None and abandoned():
            scheduler.release(grant)
            raise CheckAbandoned
        self.grant = grant
        if not fresh:
            self.waited_s += grant.wait_s
        try:
            yield grant
        finally:
            scheduler.release(grant)
            # With a flag, undo only our own assignment: the retry of the next attempt may have
            # set its own grant since, and that one is not ours to put back.
            if fresh and (abandoned is None or self.grant is grant):
                self.grant = previous

    def _failed_ids(self) -> tuple[str, ...] | None:
        """The test ids the failing checks of this look name, or None when the product declares
        no failed-tests form (the gate then keeps its budget of before). Read from each failing
        check's first run, the one that saw the whole failure, never from its rerun."""
        if not self.rerun_forms:
            return None
        ids: list[str] = []
        for final in presubmit.final_results(self.results or []):
            form = self.rerun_forms.get(final["name"])
            if final["passed"] or form is None or presubmit.decided_nothing(final):
                continue
            first = [
                r for r in self.results or [] if r["name"] == final["name"] and not r.get("rerun")
            ]
            ids.extend(presubmit.failed_ids(first[-1]["output"], form.test_id))
        return tuple(ids)

    def _paths(
        self, plan: AffectedPlan, head: str, pending: Sequence[str] | None = ()
    ) -> tuple[str, ...] | None:
        """The paths the branch changed against the plan's base plus the `pending` ones the tree
        still holds uncommitted, sorted and unique: the one source every plan reads. A lookup
        that fails, `pending` included, is `None` for the domain, which runs everything full.
        The gate asks with the default `()`: it demands a clean tree, so nothing is pending."""
        if pending is None:
            return None
        try:
            changed = self.ports.workspace.changed_paths(plan.base, head)
        except (GitError, OSError):
            return None
        return tuple(sorted({*changed, *pending}))

    def form_of(self, planned: PlannedForm, rows: Sequence[CheckResult]) -> GateForm:
        """The form one check ran, recorded with this instance's `via`: the only place a
        recorded form gets one."""
        return presubmit.settle_form(planned, list(rows), self.via)

    def _declared_of(self, row: CheckResult) -> str:
        """The declared command behind a row, `{workers}` still in it; the row's own command
        for one that never ran here. What a stored pass is keyed by."""
        return self._declared.get((row["name"], row["command"]), row["command"])

    def _since(self, green: str, head: str) -> tuple[bool | None, tuple[str, ...] | None]:
        """Whether `green` is an ancestor of `head` and what changed from it to `head`: one
        look of each, `None` when git cannot say (unreadable), and no diff for a `green` that is
        not an ancestor, since the task's base stands for it."""
        workspace = self.ports.workspace
        try:
            ancestor = workspace.is_ancestor(self.path, green, head)
        except (GitError, OSError):
            return None, None
        if not ancestor:
            return ancestor, None
        try:
            return ancestor, workspace.changed_paths(green, head)
        except (GitError, OSError):
            return ancestor, None

    def _slices(self) -> dict[str, int | None]:
        """The worker count of each check for this gate, decided once before any starts: the
        share split over the checks that run at once (all of them under `parallel_checks`),
        or the whole share for each when they run one at a time. `None` without a grant."""
        names = list(self.checks)
        grant = self.grant
        if grant is None:
            return dict.fromkeys(names)
        if self.parallel:
            return dict(zip(names, split(grant.share, len(names)), strict=True))
        return dict.fromkeys(names, self.whole_share())

    def _planned(self, plan: AffectedPlan, head: str) -> dict[str, ForwardForm]:
        """The form each check is planned to run, with the checks that already failed in full
        on this instance taken before anything runs. Under `advance_base` each check's base is
        its G when `forward_base.base_for` says so (the only place that decides), and the paths
        `plan_form` reads are those of that base; each distinct G is looked at once per call.
        Otherwise the base is the plan's and the paths are the task base's, as before."""
        task_paths, stuck = self._paths(plan, head), frozenset(self.stuck_full)
        sources: dict[str, tuple[bool | None, tuple[str, ...] | None]] = {}
        planned: dict[str, ForwardForm] = {}
        for name in self.checks:
            base, paths = plan.base, task_paths
            if self.advance_base:
                green = self.green_heads.get(name)
                ancestor, since = (None, None)
                if green is not None:
                    if green not in sources:
                        sources[green] = self._since(green, head)
                    ancestor, since = sources[green]
                base = forward_base.base_for(green, ancestor, since, plan.base)
                paths = since if green is not None and base == green else task_paths
            form = presubmit.plan_form(
                name, paths, plan.fallback, plan.commands, stuck, plan.full_on_ci
            )
            planned[name] = ForwardForm(form, base, paths)
        return planned

    def _settled(
        self, planned: Mapping[str, PlannedForm], results: list[CheckResult]
    ) -> list[GateForm]:
        """What each check ran, read from its rows and its plan, in declared order."""
        return [
            self.form_of(form, [r for r in results if r["name"] == name])
            for name, form in planned.items()
        ]

    def _run_unplanned(self, abandoned: Callable[[], bool] | None = None) -> list[CheckResult]:
        slices = self._slices()
        if not self.parallel:
            return [
                row
                for n, c in self.checks.items()
                for row in self._run_once(n, c, slices[n], abandoned)
            ]
        # `map` keeps declared order. If a `_run` raises, leaving the `with` waits for
        # the other started checks before the error propagates, so no check outlives
        # the call; nothing is recorded for it, the same as serial.
        with ThreadPoolExecutor(max_workers=max(len(self.checks), 1)) as pool:
            per_check = pool.map(
                lambda item: self._run_once(item[0], item[1], slices[item[0]], abandoned),
                self.checks.items(),
            )
            return [row for rows in per_check for row in rows]

    def _run_under_plan(
        self,
        plan: AffectedPlan,
        planned: Mapping[str, ForwardForm],
        abandoned: Callable[[], bool] | None = None,
    ) -> list[CheckResult]:
        slices = self._slices()

        def run(name: str, command: str) -> list[CheckResult]:
            workers, forward = slices[name], planned[name]
            rows = self._planned_rows(name, command, forward, plan, workers, abandoned)
            # A kept verdict ran nothing: no rerun of it (GH-1125).
            if "reused_from" in rows[-1]:
                return rows
            command = _rerun_of(name, command, forward, plan)
            return _marked(forward.form, self._with_rerun(name, command, rows, workers, abandoned))

        if not self.parallel:
            return [row for name, command in self.checks.items() for row in run(name, command)]
        with ThreadPoolExecutor(max_workers=max(len(self.checks), 1)) as pool:
            per_check = pool.map(lambda item: run(*item), self.checks.items())
            return [row for rows in per_check for row in rows]

    def run_single(
        self,
        name: str,
        command: str,
        head: str,
        pending: Sequence[str] | None,
        workers: int | None,
        abandoned: Callable[[], bool] | None = None,
    ) -> SingleRun:
        """One check on its own, for `run_check`: planned against the plan's own base (only the
        delivery gate advances it) and run as the gate runs it, without the rerun of a red.
        Without a plan, the full command once."""
        plan = self.affected
        if plan is None:
            row = self._run(name, command, workers, None, abandoned)
            return SingleRun(presubmit.UNPLANNED, [row], command, None)
        paths = self._paths(plan, head, pending)
        planned = presubmit.plan_form(
            name,
            paths,
            plan.fallback,
            plan.commands,
            frozenset(self.stuck_full),
            plan.full_on_ci,
        )
        forward = ForwardForm(planned, plan.base, paths)
        rows = self._planned_rows(name, command, forward, plan, workers, abandoned)
        mode: Mode | None = "affected-only" if planned.left_to_ci else None
        return SingleRun(planned, rows, _rerun_of(name, command, forward, plan), mode)

    def retry_single(
        self,
        name: str,
        run: SingleRun,
        workers: int | None,
        abandoned: Callable[[], bool] | None = None,
    ) -> CheckResult:
        """`run` once more, never from the store; its row is marked as the first one was."""
        row = self._execute(name, run.retry_command, workers, run.retry_mode, abandoned)
        return _marked(run.planned, [row])[0]

    def _planned_rows(
        self,
        name: str,
        command: str,
        planned: ForwardForm,
        plan: AffectedPlan,
        workers: int | None,
        abandoned: Callable[[], bool] | None = None,
    ) -> list[CheckResult]:
        """One check under a plan: its affected form when it is planned, then the full one
        when the affected one did not pass; the full form alone otherwise. A full red makes
        the check stuck on this instance. The affected form is measured against the base the
        `ForwardForm` carries and, when that is not the plan's, the row says so
        (`affected_base`); an empty selection against it (`forward_base.kept_row`) is the whole
        answer: the one kept row, with no full form after it. A check whose full form is left
        to CI stops at the affected form, whatever it gave. Reads no workspace."""
        rows: list[CheckResult] = []
        if planned.form.mode == "affected-only":
            # `{base}` first, then `{workers}`: the order the substitution is defined in.
            form = presubmit.affected_command(plan.commands[name], planned.base)
            first = self._run(name, form, workers, "affected-only", abandoned)
            if planned.base != plan.base:
                first["affected_base"] = planned.base
            rows.append(first)
            if (answer := self._affected_answer(first, planned)) is not None:
                return answer
        full = self._run(name, command, workers, "full", abandoned)
        rows.append(full)
        stop_if_abandoned(abandoned)  # before `stuck_full`, which the retry reads
        if not full["passed"]:
            self.stuck_full.add(name)
        return rows

    @staticmethod
    def _affected_answer(first: CheckResult, planned: ForwardForm) -> list[CheckResult] | None:
        """The rows that answer a check after its affected run, or None when the full form
        follows."""
        if first["passed"]:
            return _marked(planned.form, [first])
        if presubmit.may_keep(planned.form, first):
            kept = forward_base.kept_row(first, planned.base, planned.paths)
            if kept is not None:
                return [kept]
        return _marked(planned.form, [first]) if planned.form.left_to_ci else None

    def _run_once(
        self,
        name: str,
        command: str,
        workers: int | None,
        abandoned: Callable[[], bool] | None = None,
    ) -> list[CheckResult]:
        """One check without a plan: its row, and its one rerun when it went red."""
        return self._with_rerun(
            name, command, [self._run(name, command, workers, None, abandoned)], workers, abandoned
        )

    def _with_rerun(
        self,
        name: str,
        command: str,
        rows: list[CheckResult],
        workers: int | None,
        abandoned: Callable[[], bool] | None = None,
    ) -> list[CheckResult]:
        """`rows` and, right after them, the one rerun of the check's last row when the
        domain says it reruns (ADR-0066): a red row that did not time out. Never the stored
        pass: a rerun is a run, and the row says so."""
        last = rows[-1]
        form = self.rerun_forms.get(name)
        rerun_as = presubmit.rerun_command(command, last, form, self.flake_gate)
        if rerun_as is None:
            return rows
        if form is None or rerun_as != form.command:
            again = self._execute(name, rerun_as, workers, last.get("mode"), abandoned)
            again["rerun"] = True
            return [*rows, again]
        # The form branch compares the unexpanded text above. The ids are read once and serve
        # both the expansion and the verdict. Substitution order: `{failed_ids}` here, then
        # `{workers}` in `_execute` (via `_sized`); `{base}` never applies to a form.
        ids = presubmit.failed_ids(last["output"], form.test_id)
        again = self._execute(
            name, presubmit.rerun_form_command(form, ids), workers, last.get("mode"), abandoned
        )
        again["rerun"] = True
        if presubmit.rerun_resolved(again, ids, form):
            return [*rows, again]
        # The form went red without rerunning what it was asked to: once more, the whole
        # command, and its row stands for the rerun. The form row is dropped (invariant).
        whole = self._execute(name, command, workers, last.get("mode"), abandoned)
        whole["rerun"] = True
        return [*rows, whole]

    def flakes(self) -> list[FlakeRecord]:
        """The flakes of the last call: one record per check the domain judges a `flake`,
        with the test ids its first failure named when the product declares a form."""
        rows = self.results or []
        head = self.head
        if head is None:
            return []
        records: list[FlakeRecord] = []
        for name, verdict in presubmit.outcomes(rows).items():
            if verdict != "flake":
                continue
            first = [r for r in rows if r["name"] == name and not r.get("rerun")][-1]
            form = self.rerun_forms.get(name)
            ids = presubmit.failed_ids(first["output"], form.test_id) if form else ()
            records.append(
                {"check": name, "head": head, "gate": self.flake_gate, "tests": list(ids)}
            )
        return records

    def timeouts(self) -> list[TimeoutFact]:
        """The checks of the last call that timed out with no failing test (GH-1075), `[]` unless
        that call checked the commit `head` holds. Derived from `results` on each call."""
        checked, head = self._checked_head, self.head
        if checked is None or head is None or not rules.same_commit(checked, head):
            return []
        results = self.results or []
        return presubmit.timeout_facts(results, head) if presubmit.check_timeout(results) else []

    def markdown(self) -> str | None:
        """The checks as the Developer's section opens with them; None if none ran. The
        witness's own line, when one ran, is in this same block whether it agreed or
        not -- including on the delivery the gate let through after its refusals (or
        the checks') were spent."""
        if self.results is None or self.head is None:
            return None
        base = self.affected.base if self.affected is not None else None
        text = presubmit.checks_markdown(
            self.head,
            self.results,
            self.witness_result,
            base=base,
            regressions=self.regressions,
            forms=self.last_forms,
        )
        lines = [presubmit.timeout_line(fact) for fact in self.timeouts()]
        notes = [note for note in (self.unstageable_note, self.docs_note) if note]
        return "\n\n".join([text, *lines, *notes])

    def _criteria_regressions(self, head: str) -> list[str]:
        """What this head adds past the criteria caps, against the base this gate was given.
        An unreadable document reports nothing: the merge decision is the guarantee, and an
        early warning that cannot read must not block a delivery."""
        if self.criteria_base is None:
            return []
        try:
            return criteria_regressed(self.ports, self.criteria_base, head)
        except GitError:
            return []

    def _run_witness(self, command: str, abandoned: Callable[[], bool] | None = None) -> str | None:
        stop_if_abandoned(abandoned)
        checkout = self.path.resolve()
        # The witness gets the grant's environment but its command is never substituted.
        result = self.ports.commands.run(
            self.path, command, self.check_timeout_s, env=self._grant_env(self.whole_share())
        )
        stop_if_abandoned(abandoned)  # before `witness_result`, which the retry's call writes
        reason = presubmit.witness_refusal(
            command, result.output, result.exit_code, result.timed_out, checkout
        )
        self.witness_result = {
            "command": command,
            "output": presubmit.said(result.output, result.timed_out, self.check_timeout_s),
            "passed": reason is None,
        }
        return reason

    def whole_share(self) -> int | None:
        """The count of a command that runs alone (the witness, `run_check`): the whole
        share, through `split` like every other count. `None` without a grant."""
        return None if self.grant is None else split(self.grant.share, 1)[0]

    @staticmethod
    def _grant_env(workers: int | None) -> dict[str, str] | None:
        """The check's worker count as the environment of its commands; None without a
        grant, which is the call of before."""
        return None if workers is None else presubmit.workers_env(workers)

    @staticmethod
    def _sized(command: str, workers: int | None) -> str:
        """`{workers}` in a declared command, sized to the check's count; the command as it
        is without the placeholder. Without a grant a command that still holds the placeholder
        raises `UngrantedWorkers`: the shell would take the token as text (GH-979)."""
        if workers is None:
            if presubmit.WORKERS_TOKEN in command:
                raise presubmit.UngrantedWorkers(command)
            return command
        return presubmit.workers_command(command, workers)

    def _prepare_reuse(self, eligible: bool = True) -> None:
        """Decide, once per call, what this clean tree may read from and write to the store.
        Reading needs the tree and a fingerprint; writing also needs a record that setup
        ran on a tree whose environment inputs this one did not change. `eligible` is false
        for a tree that is dirty or has no commit: it only clears what an earlier call set."""
        self._tree = self._fingerprint = None
        self._may_write = False
        reuse = self.reuse
        if not eligible or reuse is None or self.ports.check_results is None:
            return
        fingerprint = reuse_rules.fingerprint(
            reuse.setup, reuse.stage0_version, self.check_timeout_s
        )
        if fingerprint is None:
            return
        workspace = self.ports.workspace
        try:
            tree = workspace.tree(self.path)
        except (GitError, OSError):
            return
        self._tree, self._fingerprint = tree, fingerprint
        try:
            recorded = workspace.setup_tree(self.path)
            self._may_write = recorded is not None and not reuse_rules.env_drifted(
                workspace.tree_changes(self.path, recorded, tree), reuse.setup
            )
        except (GitError, OSError):
            self._may_write = False

    def _key(self, name: str, command: str) -> str | None:
        reuse = self.reuse
        if reuse is None or self._tree is None or self._fingerprint is None:
            return None
        return reuse_rules.check_key(reuse.product, name, command, self._tree, self._fingerprint)

    def _stored(self, name: str, command: str, mode: Mode | None) -> CheckResult | None:
        """The pass stored for this exact check on this tree, as a row marked reused."""
        key = self._key(name, command)
        store = self.ports.check_results if key is not None else None
        if key is None or store is None:
            return None
        row = store.get(key, time.time())
        if row is None or row["passed"] is not True:
            return None
        row.pop("mode", None)
        # Why a full form was dropped is this run's plan to say, never a stored one.
        row.pop("left_to_ci", None)
        # A reused row did not run: the share it was stored under is not this run's (GH-1075).
        row.pop("workers", None)
        if mode is not None:
            row["mode"] = mode
        row["reused"] = True
        return row

    def _store_passes(self, results: list[CheckResult]) -> None:
        store = self.ports.check_results if self._may_write else None
        if store is None:
            return
        for row in results:
            # Keyed by the command as declared, `{workers}` and all, the same as the lookup in
            # `_stored`: a pass at a share of 6 is the pass of the check at a share of 12.
            key = self._key(row["name"], self._declared_of(row))
            if key is None or not presubmit.storable(row) or not presubmit.ran(row):
                continue
            try:
                store.put(key, row, time.time())
            except OSError:
                # A store that cannot be written is only a miss the next time.
                return

    def _run(
        self,
        name: str,
        command: str,
        workers: int | None,
        mode: Mode | None = None,
        abandoned: Callable[[], bool] | None = None,
    ) -> CheckResult:
        stop_if_abandoned(abandoned)
        if (stored := self._stored(name, command, mode)) is not None:
            return stored
        return self._execute(name, command, workers, mode, abandoned)

    def _execute(
        self,
        name: str,
        command: str,
        workers: int | None,
        mode: Mode | None = None,
        abandoned: Callable[[], bool] | None = None,
    ) -> CheckResult:
        stop_if_abandoned(abandoned)  # the one place a command is launched: none after the flag
        started = time.monotonic()
        declared, command = command, self._sized(command, workers)
        self._declared[(name, command)] = declared
        wall = self.walls.get(name, self.check_timeout_s)
        code = self.readiness.exits.get(name) if self.readiness is not None else None
        before = self.readiness.load.one_minute() if self.readiness and code is not None else None
        result = self.ports.commands.run(self.path, command, wall, env=self._grant_env(workers))
        duration_s = time.monotonic() - started
        output = presubmit.said(result.output, result.timed_out, wall)
        row: CheckResult = {
            "name": name,
            "command": command,
            "passed": result.passed,
            "output": output,
            "duration_s": duration_s,
        }
        if self.grant is not None:
            row["workers"] = self.grant.share
        if result.timed_out:
            row["timed_out"] = True
        # A timed-out command with nothing captured gives no proof of any test: the note
        # `said()` adds is not its output, so it counts as lost (GH-453).
        if result.truncated or (result.timed_out and not result.output.strip()):
            row["truncated"] = True
        if mode is not None:
            row["mode"] = mode
        if mode == "affected-only":
            # The affected form's exit, for the cause of the full form that follows a red one.
            row["exit_code"] = result.exit_code
        if self.readiness is not None and code is not None:
            self._classify(row, result, code, before, self.readiness)
        return row

    @staticmethod
    def _classify(
        row: CheckResult, result: CommandResult, code: int, before: float | None, ready: Readiness
    ) -> None:
        """What a command with a declared `not_ready_exit` measured: its exit, the load either
        side of it, and `not_ready` when it gave that exit on a saturated machine. A timed-out
        command is never `not_ready`: its exit is the kill's."""
        after = ready.load.one_minute()
        row["exit_code"], row["load_before"], row["load_after"] = result.exit_code, before, after
        if (
            not result.timed_out
            and result.exit_code == code
            and run_check.saturated(before, after, ready.cores)
        ):
            row["not_ready"] = True
