"""A Developer a red CI `full_checks` reopened gets a counts-only record of the tests CI failed
on its run, from the one log read its excerpt comes from. Seam: the `develop` node with fake
ports. Nothing is run for the ids and no prompt or section text changes."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agentic.core.process.application.develop import develop
from agentic.core.process.domain import landing
from agentic.core.process.domain.ci import JobLog
from agentic.core.process.domain.presubmit import RerunForm
from agentic.shared.configuration import Configuration
from tests.core.process.application.test_develop_ci_excerpt import (
    HEAD,
    MOVED,
    NOTICE,
    red_log,
    state_of,
)
from tests.fakes import (
    FakeCiLogs,
    MemoryCommands,
    MemoryStack,
    ScriptedRunner,
    delivered,
    memory_ports,
)

pytestmark = pytest.mark.anyio

BEFORE_THE_RECORD = "e" * 40
FORM = RerunForm(command="pytest {failed_ids}", test_id=r"FAILED (\S+)")
IDS = ("tests/test_a.py::test_one", "tests/test_a.py::test_two")
LOG = "\n".join([*(f"FAILED {item}" for item in IDS), "2 failed in 1.00s"])


@pytest.fixture
def cfg(tmp_path):
    return Configuration(product_dir=tmp_path)


class Run:
    """One `develop` of `state`, with the checkout at `HEAD` until the Developer is called and at
    `MOVED`, its delivery, after."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        logs: FakeCiLogs | None = None,
        *,
        forms: dict[str, RerunForm] | None = None,
    ) -> None:
        self.logs = logs if logs is not None else FakeCiLogs([red_log(LOG)])
        self.runner = ScriptedRunner(developer=[delivered()])
        self.commands = MemoryCommands()
        stack = MemoryStack(
            checks={"tests": "pytest"},
            rerun_checks={"tests": FORM} if forms is None else forms,
        )
        self.ports = memory_ports(
            self.runner, stack=stack, commands=self.commands, ci_logs=self.logs
        )

        def head(path: Path) -> str:
            return MOVED if self.runner.calls else HEAD

        monkeypatch.setattr(self.ports.workspace, "head", head)
        self.patch: dict[str, Any] = {}

    async def develop(self, state: dict[str, Any], cfg: Configuration) -> Run:
        self.patch = await develop(state, cfg, self.ports)
        return self

    @property
    def prompt(self) -> str:
        (call,) = self.runner.calls
        return call["prompt"]

    @property
    def record(self) -> Any:
        return self.patch["runs"][-1].get("ci_rerun")

    @property
    def section(self) -> str:
        return self.patch["sections"]["Developer: api"]

    @property
    def ran(self) -> list[str]:
        return [command for _, command in self.commands.ran]


def not_run(reason: str, count: int, *, ids: int = 0, source: str = "ci") -> dict[str, Any]:
    return {
        "head": MOVED,
        "source": source,
        "outcomes": {"not_run": ids} if ids else {},
        "reasons": {reason: count},
        "incomplete": False,
    }


async def today(monkeypatch: pytest.MonkeyPatch, cfg: Configuration) -> Run:
    """What a delivery with no plan looks like: a `local` record is never due."""
    return await Run(monkeypatch).develop(state_of(ran_on="local"), cfg)


async def test_runnable_ids_are_recorded_as_not_run_by_the_gate_from_one_read(cfg, monkeypatch):
    run = await Run(monkeypatch).develop(state_of(), cfg)
    assert run.record == not_run("gate_not_run", 2, ids=2)
    assert run.logs.asked == [("agentic-ci/GH-12", HEAD)]
    assert NOTICE in run.prompt and IDS[0] in run.prompt
    control = await today(monkeypatch, cfg)
    assert run.section == control.section and run.ran == control.ran == ["pytest"]


async def test_a_checkout_past_the_record_reads_once_for_the_ids_and_has_no_excerpt(
    cfg, monkeypatch
):
    run = await Run(monkeypatch).develop(state_of(record_head=BEFORE_THE_RECORD), cfg)
    assert run.logs.asked == [("agentic-ci/GH-12", BEFORE_THE_RECORD)]
    assert NOTICE not in run.prompt and IDS[0] not in run.prompt
    assert run.record == not_run("gate_not_run", 2, ids=2)


@pytest.mark.parametrize(
    ("record_head", "reads"),
    [(HEAD, [("agentic-ci/GH-12", HEAD)]), (BEFORE_THE_RECORD, [])],
    ids=["excerpt-due", "excerpt-not-due"],
)
async def test_no_form_taking_ids_records_no_form_and_reads_nothing_for_them(
    cfg, monkeypatch, record_head, reads
):
    form = RerunForm(command="pytest --lf", test_id=FORM.test_id)
    run = await Run(monkeypatch, forms={"tests": form}).develop(
        state_of(record_head=record_head), cfg
    )
    assert run.record == not_run("no_form", 1)
    assert run.logs.asked == reads
    control = await today(monkeypatch, cfg)
    assert run.section == control.section and run.ran == control.ran


@pytest.mark.parametrize("record_head", [HEAD, BEFORE_THE_RECORD], ids=["excerpt-due", "ids-only"])
async def test_a_log_read_that_raises_records_no_log_and_is_not_tried_again(
    cfg, monkeypatch, record_head
):
    logs = FakeCiLogs(raises=RuntimeError("secret token xyz"))
    run = await Run(monkeypatch, logs).develop(state_of(record_head=record_head), cfg)
    assert run.record == not_run("no_log", 1)
    assert run.logs.asked == [("agentic-ci/GH-12", record_head)]
    control = await today(monkeypatch, cfg)
    assert run.section == control.section and run.ran == control.ran


async def test_a_product_with_no_log_port_records_no_log(cfg, monkeypatch):
    run = Run(monkeypatch)
    run.ports = replace(run.ports, ci_logs=None)
    await run.develop(state_of(), cfg)
    assert run.record == not_run("no_log", 1)


async def test_a_dispatched_run_records_no_log_and_reads_nothing(cfg, monkeypatch):
    run = await Run(monkeypatch).develop(state_of(ran_on="ci_dispatch"), cfg)
    assert run.record == not_run("no_log", 1, source="ci_dispatch")
    assert run.logs.asked == []
    control = await today(monkeypatch, cfg)
    assert run.section == control.section and run.ran == control.ran


@pytest.mark.parametrize("broken", ["build_plan", "due"])
async def test_a_failure_while_planning_never_changes_the_excerpt(cfg, monkeypatch, broken):
    healthy = await Run(monkeypatch).develop(state_of(), cfg)

    def raising(*args: Any) -> Any:
        raise RuntimeError("malformed")

    monkeypatch.setattr(f"agentic.core.process.domain.ci_rerun.{broken}", raising)
    run = await Run(monkeypatch).develop(state_of(), cfg)
    assert run.prompt == healthy.prompt
    assert run.record == (not_run("no_log", 1) if broken == "build_plan" else None)


async def test_an_excerpt_that_cannot_be_composed_still_leaves_the_ids_of_its_one_read(
    cfg, monkeypatch
):
    def raising(logs: Any) -> str:
        raise RuntimeError("malformed")

    monkeypatch.setattr(landing, "test_failure_excerpt", raising)
    run = await Run(monkeypatch).develop(state_of(), cfg)
    assert run.record == not_run("gate_not_run", 2, ids=2)
    assert len(run.logs.asked) == 1 and NOTICE not in run.prompt


@pytest.mark.parametrize("state", [state_of(ran_on="local"), state_of(returned_by="review")])
async def test_with_no_ci_return_the_run_has_no_ci_rerun_field(cfg, monkeypatch, state):
    run = await Run(monkeypatch).develop(state, cfg)
    assert "ci_rerun" not in run.patch["runs"][-1]


async def test_no_test_id_or_log_text_reaches_the_patch(cfg, monkeypatch):
    log = JobLog("shard 3", "https://x/s3", LOG, len(LOG), "read", 0)
    run = await Run(monkeypatch, FakeCiLogs([log])).develop(state_of(), cfg)
    saved = json.dumps([run.patch, run.ports.documents.last], default=str)
    assert run.record == not_run("gate_not_run", 2, ids=2)
    for text in (*IDS, "test_one", "2 failed in", NOTICE):
        assert text not in saved
