"""The fast-tier gate of the landing steps (`landing_gate`), on the memory ports."""

from __future__ import annotations

from pathlib import Path

from agentic.core.process.application.landing_gate import LandingGateRun, run_landing_gate
from agentic.core.process.application.ports import CommandResult
from agentic.core.process.domain.check_schedule import CheckPriority
from agentic.shared.configuration import Configuration
from tests.fakes import (
    FakeCheckScheduler,
    MemoryCommands,
    MemoryStack,
    MemoryWorkspace,
    memory_ports,
)

CHECKS = {"tests": "pytest", "e2e": "playwright"}
CFG = Configuration(product_dir=Path("/x"))


class World:
    def __init__(self, commands: MemoryCommands | None = None, **stack: object) -> None:
        self.commands = commands or MemoryCommands()
        self.workspace = MemoryWorkspace()
        self.path = self.workspace.task_checkout("GH-5").path
        self.scheduler = FakeCheckScheduler()
        self.ports = memory_ports(
            workspace=self.workspace,
            check_scheduler=self.scheduler,
            commands=self.commands,
            stack=MemoryStack(**({"checks": CHECKS, "delivery_checks": ("tests",)} | stack)),
        )

    def run(self, priority: CheckPriority = CheckPriority.LAND) -> LandingGateRun:
        return run_landing_gate(
            self.ports, CFG, self.path, "previous", "main-sha", priority=priority
        )

    def scheduled(self) -> list:
        return self.scheduler.requests

    def ran(self) -> list[str]:
        return [command for _, command in self.commands.ran]


def test_a_green_run_is_green_and_runs_the_delivery_tier_only() -> None:
    world = World()

    run = world.run()

    assert run.green
    assert run.verdict == "green"
    assert run.refusal is None
    assert [(row["name"], row["passed"]) for row in run.results or []] == [("tests", True)]
    assert world.ran() == ["pytest"]


def test_a_red_check_is_red_and_the_gate_is_not_run_again() -> None:
    # The first red plus the gate's own one rerun; a second gate run would find the queue
    # empty and go green.
    world = World(MemoryCommands(pytest=[CommandResult(1, "boom")] * 2))

    run = world.run()

    assert run.verdict == "red"
    assert not run.green
    assert run.refusal is not None
    assert world.ran() == ["pytest", "pytest"]
    assert len(world.scheduled()) == 1


def test_a_timed_out_check_is_timed_out_and_never_green() -> None:
    world = World(MemoryCommands(pytest=[CommandResult(124, "", timed_out=True)] * 2))

    run = world.run()

    assert run.verdict == "timed_out"
    assert run.refusal is None
    assert not run.green


def test_a_refusal_with_no_red_row_is_not_green() -> None:
    world = World(
        MemoryCommands(witness=[CommandResult(1, "not this checkout")]), witness="witness"
    )

    run = world.run()

    assert run.verdict == "green"
    assert run.refusal is not None
    assert not run.green


def test_a_gate_that_left_no_results_has_no_verdict_and_is_not_green() -> None:
    world = World()
    world.workspace.dirty.add(world.path)

    run = world.run()

    assert run.results is None
    assert run.verdict is None
    assert run.refusal is not None
    assert not run.green
    assert world.ran() == []


def test_the_share_is_asked_at_the_priority_of_the_caller() -> None:
    world = World()

    world.run(CheckPriority.SUBTASK)

    assert [request.priority for request in world.scheduled()] == [CheckPriority.SUBTASK]
