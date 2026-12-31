"""The wiring of the hand-run refusal in `develop` (ADR-0065 addendum 2026-11-25, GH-1070): the
red set the system holds, and the Bash closure built beside the `run_check` tool. These are not
at the three declared seams because the red set is built in `develop`, which is where only its
inputs (the gate's last rows, the open findings) can be given."""

from __future__ import annotations

from typing import Any

import pytest

from agentic.core.process.application.develop import develop
from agentic.shared.configuration import Configuration
from tests.core.process.application.test_delivery_tier import building
from tests.fakes import (
    CommandResult,
    MemoryCheckResults,
    MemoryCommands,
    MemoryStack,
    RawResult,
    ScriptedRunner,
    delivered,
    memory_ports,
)

pytestmark = pytest.mark.anyio

CHECKS = {"tests": "pytest", "lint": "ruff", "e2e": "playwright"}
AFFECTED = {"tests": "pytest --affected {base}"}


class Probe(ScriptedRunner):
    """A Developer that, before delivering, may hand the gate in once, then calls the tool and
    asks the Bash closure about the full command."""

    def __init__(self, gate_first: bool = False, **queues: list[RawResult | Exception]) -> None:
        super().__init__(**queues)
        self.gate_first = gate_first
        self.replies: dict[str, str] = {}
        self.bash: str | None = None

    async def run_once(self, role: Any, prompt: str, **kwargs: Any) -> RawResult:
        if self.gate_first and (presubmit := kwargs.get("presubmit")) is not None:
            presubmit()
        tool = kwargs["check_tool"]
        for name in ("tests", "lint", "e2e"):
            self.replies[name] = tool(name)
        self.bash = kwargs["refuse"]("pytest")
        return await super().run_once(role, prompt, **kwargs)


def finding(location: str, subtask: str = "other", status: str = "open") -> dict[str, Any]:
    row: dict[str, Any] = {
        "subtask": subtask,
        "version": 1,
        "location": location,
        "claim": "the full tier is red",
        "severity": "blocking",
        "scope": "subtask",
        "category": "correctness",
        "status": status,
    }
    return row


async def hand_runs(runner: Probe, *, findings=(), commands=None) -> tuple[Probe, MemoryCommands]:
    stack = MemoryStack(checks=CHECKS, delivery_checks=("tests", "lint"), affected_checks=AFFECTED)
    commands = commands or MemoryCommands()
    ports = memory_ports(runner, stack=stack, check_results=MemoryCheckResults(), commands=commands)
    state, _ = building(ports)
    await develop(
        {**state, "findings": list(findings)}, Configuration(product_dir=ports_dir()), ports
    )
    return runner, commands


def ports_dir():
    from pathlib import Path

    return Path("/memory/product")


def refused(reply: str) -> bool:
    return "run by the delivery gate" in reply


async def test_with_nothing_red_the_gate_suites_are_refused_in_the_tool_and_in_bash():
    runner, _ = await hand_runs(Probe(developer=[delivered()]))
    assert refused(runner.replies["tests"]) and "pytest --affected" in runner.replies["tests"]
    assert not refused(runner.replies["e2e"])
    assert runner.bash is not None and refused(runner.bash)


async def test_an_open_full_checks_row_of_another_subtask_or_of_none_opens_the_full_run():
    for owner in ("other", ""):
        row = finding("full_checks:tests", subtask=owner)
        runner, _ = await hand_runs(Probe(developer=[delivered()]), findings=[row])
        assert not refused(runner.replies["tests"]), owner
        assert runner.bash is None


async def test_a_dismissed_row_opens_nothing():
    row = finding("full_checks:tests", status="dismissed")
    runner, _ = await hand_runs(Probe(developer=[delivered()]), findings=[row])
    assert refused(runner.replies["tests"])


async def test_a_red_row_of_the_gates_last_look_opens_the_full_run_of_that_check_only():
    red = MemoryCommands(pytest=[CommandResult(1, "boom"), CommandResult(1, "boom")])
    runner, _ = await hand_runs(Probe(gate_first=True, developer=[delivered()]), commands=red)
    assert not refused(runner.replies["tests"])
    assert refused(runner.replies["lint"]) is False  # lint had no affected form and ran


async def test_a_timed_out_row_of_the_gates_last_look_opens_the_full_run_in_the_tool_and_in_bash():
    slow = MemoryCommands(pytest=[CommandResult(124, "slow", timed_out=True)] * 2)
    runner, _ = await hand_runs(Probe(gate_first=True, developer=[delivered()]), commands=slow)
    assert not refused(runner.replies["tests"])
    assert runner.bash is None


# A product that leaves the full form of `tests` (in the delivery tier) and of `e2e` (outside
# it) to CI. `docs` has an affected form, is outside the tier and is not listed.

LISTED_CHECKS = {**CHECKS, "docs": "mkdocs"}
LISTED_AFFECTED = {
    "tests": "pytest --affected {base}",
    "e2e": "playwright --affected {base}",
    "docs": "mkdocs --affected {base}",
}
TESTS_AFFECTED = "pytest --affected base0"
E2E_AFFECTED = "playwright --affected base0"
FULL = {"pytest", "playwright"}
CI_SENTENCE = "CI runs the full form of"


class Listed(ScriptedRunner):
    """A Developer that, before delivering, hands the gate in when `gate_first`, calls the tool
    on `names` and asks the Bash closure about `hand`."""

    def __init__(self, names=(), hand=(), *, gate_first=False, **queues):
        super().__init__(**queues)
        self.names, self.hand, self.gate_first = names, hand, gate_first
        self.tool: Any = None
        self.refuse: Any = None
        self.replies: dict[str, str] = {}
        self.bash: dict[str, str | None] = {}

    async def run_once(self, role: Any, prompt: str, **kwargs: Any) -> RawResult:
        self.tool, self.refuse = kwargs.get("check_tool"), kwargs.get("refuse")
        if self.gate_first and (presubmit := kwargs.get("presubmit")) is not None:
            presubmit()
        for name in self.names:
            self.replies[name] = self.tool(name)
        for command in self.hand:
            self.bash[command] = self.refuse(command)
        return await super().run_once(role, prompt, **kwargs)


class Stack(MemoryStack):
    """Records the revision each `full_on_ci` read asked for."""

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        self.full_on_ci_reads: list[str] = []

    def full_on_ci(self, revision: str) -> tuple[str, ...]:
        self.full_on_ci_reads.append(revision)
        return super().full_on_ci(revision)


def listed_product(
    runner: ScriptedRunner,
    *,
    listed=("tests", "e2e"),
    tiers=("tests", "lint"),
    commands: MemoryCommands | None = None,
    tool: bool = True,
    paths=("src/a.py",),
):
    stack = Stack(
        checks=LISTED_CHECKS,
        delivery_checks=tiers,
        affected_checks=LISTED_AFFECTED,
        affected_fallback=("*.lock",),
        full_on_ci=listed,
    )
    ports = memory_ports(
        runner,
        stack=stack,
        check_results=MemoryCheckResults() if tool else None,
        commands=commands or MemoryCommands(),
    )
    ports.workspace.diff_paths = paths
    state, checkout = building(ports)
    ports.workspace.record_setup_tree(checkout.path)
    return ports, state, stack


async def deliver(ports, state):
    return await develop(state, Configuration(product_dir=ports_dir()), ports)


def commands_ran(ports) -> list[str]:
    return [command for _, command in ports.commands.ran]


@pytest.mark.parametrize("paths", [("src/a.py",), ("uv.lock",)], ids=["code", "fallback-glob"])
async def test_no_delivery_runs_the_full_command_of_a_listed_check(paths):
    red = MemoryCommands(**{TESTS_AFFECTED: [CommandResult(1, "1 failed")] * 20})
    runner = ScriptedRunner(developer=[delivered(), delivered()])
    ports, state, _ = listed_product(runner, commands=red, paths=paths)
    await deliver(ports, state)
    assert len(runner.refused) == 2
    await deliver(ports, state)  # the delivery after the red one
    ran = commands_ran(ports)
    assert TESTS_AFFECTED in ran and not FULL & set(ran)
    assert not any("playwright" in command for command in ran)  # the gate never runs `e2e`


async def test_run_check_runs_only_the_affected_form_of_a_listed_check_in_or_out_of_the_tier():
    runner = Listed(("tests", "e2e"), developer=[delivered()])
    ports, state, _ = listed_product(runner)
    await deliver(ports, {**state, "findings": [finding("full_checks:tests")]})
    ran = commands_ran(ports)
    assert TESTS_AFFECTED in ran and E2E_AFFECTED in ran and not FULL & set(ran)
    assert list(runner.tool.gate.affected.commands) == ["tests", "e2e"]
    assert runner.tool.full_on_ci_names == ("e2e", "tests")


async def test_a_delivery_that_selected_nothing_is_not_refused_and_says_it_was_left_to_ci():
    empty = MemoryCommands(**{TESTS_AFFECTED: [CommandResult(8, "nothing selected")] * 3})
    runner = Listed(("tests",), gate_first=True, developer=[delivered()])
    ports, state, _ = listed_product(runner, commands=empty)
    patch = await deliver(ports, state)
    assert runner.refused == []
    (form,) = [f for f in patch["runs"][-1]["forms"] if f["check"] == "tests"]
    assert form["left_to_ci"] and form["cause"] == "script_empty"
    # An undecided row is not red: the tool stays closed for it.
    assert "The full form of `tests` is run by CI" in runner.replies["tests"]


@pytest.mark.parametrize("tool", [True, False], ids=["with-tool", "without-tool"])
async def test_the_full_command_of_a_listed_check_is_refused_by_hand_even_when_red(tool):
    red = MemoryCommands(**{TESTS_AFFECTED: [CommandResult(1, "1 failed")] * 20})
    runner = Listed(
        hand=("pytest", "playwright", "ruff", "mkdocs"), gate_first=True, developer=[delivered()]
    )
    ports, state, _ = listed_product(runner, commands=red, tool=tool)
    await deliver(ports, state)
    assert (runner.tool is not None) is tool
    for command in ("pytest", "playwright"):
        text = runner.bash[command]
        assert text is not None and "CI" in text and ("run_check" in text) is tool
    assert runner.bash["mkdocs"] is None
    assert runner.bash["ruff"] is None  # no affected form: the hook lets it run, as today


@pytest.mark.parametrize("listed", [(), ("lint",)], ids=["absent", "no-affected-form"])
async def test_without_a_tool_and_nothing_left_to_ci_bash_has_no_hook_and_no_message(listed):
    runner = Listed(developer=[delivered()])
    ports, state, _ = listed_product(runner, listed=listed, tool=False)
    await deliver(ports, state)
    assert runner.refuse is None
    assert CI_SENTENCE not in runner.calls[0]["system_prompt"]


@pytest.mark.parametrize("tiers", [("tests", "lint"), ()], ids=["tiers", "no-tiers"])
async def test_the_prompt_says_once_which_checks_ci_runs_in_full(tiers):
    runner = ScriptedRunner(developer=[delivered()])
    ports, state, _ = listed_product(runner, tiers=tiers)
    await deliver(ports, state)
    system = runner.calls[0]["system_prompt"]
    assert system.count(CI_SENTENCE) == 1
    assert f"{CI_SENTENCE} `tests`, `e2e`" in system


async def test_the_listed_names_are_read_at_the_tasks_base():
    runner = ScriptedRunner(developer=[delivered()])
    ports, state, stack = listed_product(runner)
    await deliver(ports, state)
    assert stack.full_on_ci_reads == ["base0"]
