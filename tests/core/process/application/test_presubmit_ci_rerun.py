"""`CheckoutPresubmit` runs the ids CI failed under the share it holds, over fake ports and a
fake clock. The rows of those commands stay out of the gate's own results."""

from __future__ import annotations

import time
from collections.abc import Mapping
from pathlib import Path

import pytest

from agentic.core.process.application.ports import CheckAbandoned, CommandResult
from agentic.core.process.application.presubmit import CheckoutPresubmit, Reuse
from agentic.core.process.domain.check_schedule import CheckPriority
from agentic.core.process.domain.ci_rerun import CiRerunPlan, GateVerdict
from agentic.core.process.domain.presubmit import RerunForm
from tests.fakes import (
    FakeCheckScheduler,
    MemoryCheckResults,
    MemoryCommands,
    MemoryWorkspace,
    memory_ports,
)

PATH = Path("/memory/worktrees/GH-1672.api")
IDS = ("tests/test_a.py::test_one", "tests/test_a.py::test_two")
FORM = RerunForm(command="pytest-again {failed_ids}", test_id=r"FAILED (\S+)")
AGAIN = f"pytest-again {' '.join(IDS)}"
PLAN = CiRerunPlan("ci", {"tests": IDS}, {}, False)


class Delivered(MemoryWorkspace):
    """A checkout whose head stays where the test puts it."""

    delivered = "h1"

    def head(self, path: Path) -> str:
        return self.delivered


class Ticking(MemoryCommands):
    """Every command takes `took` seconds of the clock in `now`, and runs `then` for itself."""

    def __init__(self, took: float = 0.0, **options) -> None:
        super().__init__(**options)
        self.took, self.now = took, 0.0
        self.then = lambda command: None

    def run(
        self,
        cwd: Path,
        command: str,
        timeout_s: float,
        *,
        env: Mapping[str, str] | None = None,
    ) -> CommandResult:
        self.now += self.took
        self.then(command)
        return super().run(cwd, command, timeout_s, env=env)


class Gate:
    def __init__(
        self,
        commands: MemoryCommands | None = None,
        *,
        checks: dict[str, str] | None = None,
        plan: CiRerunPlan | None = PLAN,
        forms: dict[str, RerunForm] | None = None,
        witness: str | None = None,
        timeouts: dict[str, float] | None = None,
        **options,
    ) -> None:
        self.commands = commands or MemoryCommands()
        self.workspace = Delivered()
        self.scheduler = FakeCheckScheduler()
        self.workspace.moved.add(PATH)
        self.workspace.record_setup_tree(PATH)
        self.store = MemoryCheckResults()
        ports = memory_ports(
            commands=self.commands,
            workspace=self.workspace,
            check_scheduler=self.scheduler,
            check_results=self.store,
        )
        self.presubmit = CheckoutPresubmit(
            ports,
            PATH,
            "base",
            checks or {"tests": "pytest"},
            30.0,
            priority=CheckPriority.SUBTASK,
            rerun_forms={"tests": FORM} if forms is None else forms,
            witness=witness,
            timeouts=timeouts,
            ci_plan=plan,
            **options,
        )

    @property
    def ran(self) -> list[str]:
        return [command for _, command in self.commands.ran]


def verdict(result: str, head: str = "h1") -> GateVerdict:
    return GateVerdict(head, {"tests": dict.fromkeys(IDS, result)})


def test_the_expanded_form_runs_under_the_share_also_when_a_declared_check_is_red():
    commands = Ticking(pytest=[CommandResult(1, "1 failed")] * 2)
    gate = Gate(commands)
    shares: list[tuple[str, int, int]] = []  # (command, asked, given back) as it ran
    commands.then = lambda command: shares.append(
        (command, len(gate.scheduler.requests), len(gate.scheduler.released))
    )
    assert gate.presubmit() is not None
    assert gate.ran == ["pytest", "pytest", AGAIN]
    assert shares[-1] == (AGAIN, 1, 0)  # the one share, still held
    assert gate.commands.envs[-1] is not None and len(gate.scheduler.released) == 1
    assert gate.presubmit.ci_verdict == verdict("passed")


WEB_IDS = ("web/a.spec.ts",)
TWO_CHECKS = {"tests": "pytest", "web": "vitest"}
TWO_FORMS = {"tests": FORM, "web": RerunForm(command="vitest-again {failed_ids}", test_id=r"(x)")}
TWO_PLAN = CiRerunPlan("ci", {"tests": IDS, "web": WEB_IDS}, {}, False)
WEB_AGAIN = "vitest-again web/a.spec.ts"


@pytest.mark.parametrize(
    ("took", "web"), [(29.0, "passed"), (30.0, "time_limit")], ids=["within", "past"]
)
def test_no_command_starts_once_one_check_timeout_passed_since_the_first(monkeypatch, took, web):
    commands = Ticking(took)
    monkeypatch.setattr(time, "monotonic", lambda: commands.now)
    gate = Gate(commands, checks=TWO_CHECKS, forms=TWO_FORMS, plan=TWO_PLAN)
    assert gate.presubmit() is None
    assert gate.ran == ["pytest", "vitest", AGAIN, *([WEB_AGAIN] if web == "passed" else [])]
    assert gate.presubmit.ci_verdict is not None
    assert gate.presubmit.ci_verdict.results["web"] == {WEB_IDS[0]: web}


def test_a_second_call_on_the_same_head_runs_no_id_again_and_a_new_head_does():
    gate = Gate()
    gate.presubmit()
    gate.presubmit()
    assert gate.ran.count(AGAIN) == 1 and gate.presubmit.ci_verdict == verdict("passed")
    gate.workspace.delivered = "h2"
    gate.presubmit()
    assert gate.ran.count(AGAIN) == 2 and gate.presubmit.ci_verdict == verdict("passed", "h2")


def test_a_disagreeing_witness_runs_no_id_and_a_later_agreeing_call_runs_them():
    commands = MemoryCommands()
    commands.queues["where"] = [CommandResult(0, "/elsewhere"), CommandResult(0, str(PATH))]
    gate = Gate(commands, witness="where")
    assert gate.presubmit() is not None
    assert AGAIN not in gate.ran and gate.presubmit.ci_verdict is None
    assert gate.presubmit() is None
    assert gate.ran[-1] == AGAIN and gate.presubmit.ci_verdict == verdict("passed")


def test_a_command_that_raises_stops_the_run_and_leaves_the_declared_results(monkeypatch):
    monkeypatch.setattr(time, "monotonic", lambda: 0.0)
    # `other` comes after the raising command and could run: it must not.
    forms = {**TWO_FORMS, "other": RerunForm(command="other-again {failed_ids}", test_id=r"(x)")}
    plan = CiRerunPlan("ci", {"web": WEB_IDS, "tests": IDS, "other": ("z",)}, {}, False)
    raising = MemoryCommands(raises={AGAIN})
    gate = Gate(raising, checks=TWO_CHECKS, forms=forms, plan=plan)
    control = Gate(checks=TWO_CHECKS, forms=forms, plan=None)
    assert gate.presubmit() == control.presubmit() is None
    assert gate.presubmit.results == control.presubmit.results
    assert gate.ran == [*control.ran, WEB_AGAIN, AGAIN]
    assert gate.presubmit.ci_verdict == GateVerdict("h1", {"web": {WEB_IDS[0]: "passed"}})


def test_an_abandonment_during_an_id_command_escapes_and_stores_no_verdict():
    commands = Ticking()
    gone: list[str] = []
    commands.then = lambda command: gone.append(command) if command == AGAIN else None
    gate = Gate(commands)
    with pytest.raises(CheckAbandoned):
        gate.presubmit(abandoned=lambda: bool(gone))
    assert gate.presubmit.ci_verdict is None and gate.presubmit.results is None


@pytest.mark.parametrize(
    "again",
    [
        CommandResult(0, "ok"),
        CommandResult(1, f"FAILED {IDS[0]}"),
        CommandResult(1, "", timed_out=True),
    ],
    ids=["green", "red", "timed-out"],
)
def test_the_rows_of_the_ids_appear_in_none_of_the_gates_own_results(again):
    commands = MemoryCommands()
    commands.queues[AGAIN] = [again]
    gate = Gate(commands, reuse=Reuse("p", (), "v1"), advance_base=True)
    assert gate.presubmit() is None
    own = gate.presubmit
    assert own.results is not None
    assert [row["command"] for row in own.results] == ["pytest"]
    assert own.invocations == [own.results]
    assert [form["check"] for form in own.last_forms] == ["tests"]
    assert own.flakes() == [] and own.timeouts() == []
    assert own.green_heads == {"tests": "h1"}
    assert [row["command"] for _, row, _ in gate.store.puts] == ["pytest"]
    assert AGAIN not in (own.markdown() or "")


def test_the_flake_rerun_of_a_run_with_no_ci_return_keeps_the_form_for_a_dashed_id():
    commands = MemoryCommands(pytest=[CommandResult(1, "FAILED -x")])
    gate = Gate(commands, plan=None)
    gate.presubmit()
    assert gate.ran == ["pytest", "pytest-again -x"]


@pytest.mark.parametrize(
    ("plan", "extra", "ran"),
    [
        (PLAN, 60.0, ["pytest", AGAIN]),
        (None, 0.0, ["pytest"]),
        (CiRerunPlan("ci", {}, {"no_ids": 1}, False), 0.0, ["pytest"]),
    ],
    ids=["ids", "no-plan", "nothing-to-run"],
)
def test_the_hold_grows_by_two_check_timeouts_only_with_ids_to_run(plan, extra, ran):
    gate = Gate(plan=plan, timeouts={"tests": 100.0})
    # A declared wall over the default, times the three runs of a check with a form.
    assert gate.presubmit.timeout_s == 300.0 + extra
    gate.presubmit()
    assert gate.ran == ran
