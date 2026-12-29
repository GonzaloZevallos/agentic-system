"""A Developer a red CI `full_checks` reopened gets a counts-only record of the tests CI failed
on its run, from the one log read its excerpt comes from. The delivery gate runs the ids that can
be run, and the Developer's section opens with what became of them. Seam: the `develop` node
with fake ports."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agentic.core.process.application.develop import develop
from agentic.core.process.application.ports import CommandResult
from agentic.core.process.application.presubmit import HOLD_MARGIN_S
from agentic.core.process.domain import landing
from agentic.core.process.domain.ci import JobLog
from agentic.core.process.domain.ci_rerun import BETWEEN_HEADS, PASSED_MEANS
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
    FakeCheckScheduler,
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
AGAIN = f"pytest {' '.join(IDS)}"
PASSED = [
    "2 test(s) failed on GitHub, passed here: flaky test or environment difference.",
    PASSED_MEANS,
    BETWEEN_HEADS.format(ran=HEAD, here=MOVED),
]
NO_LOG = ["1 CI log(s) were not read: the tests they name could not run here."]
NO_FORM = ["No rerun form takes test ids, so the tests that failed on GitHub could not run here."]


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
        self.scheduler = FakeCheckScheduler()
        stack = MemoryStack(
            checks={"tests": "pytest"},
            rerun_checks={"tests": FORM} if forms is None else forms,
        )
        self.ports = memory_ports(
            self.runner,
            stack=stack,
            commands=self.commands,
            ci_logs=self.logs,
            check_scheduler=self.scheduler,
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

    @property
    def held_s(self) -> float:
        (request,) = self.scheduler.requests
        return request.expires_after_s

    @property
    def status(self) -> str:
        return self.patch["subtasks"]["api"]["status"]


def record_of(outcomes: dict[str, int], reasons: dict[str, int] | None = None) -> dict[str, Any]:
    return {
        "head": MOVED,
        "source": "ci",
        "outcomes": outcomes,
        "reasons": reasons or {},
        "incomplete": False,
    }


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


@pytest.mark.parametrize(
    ("log", "again", "record", "lines"),
    [
        (LOG, [], record_of({"passed": 2}), PASSED),
        (
            LOG,
            [CommandResult(1, f"FAILED {IDS[0]}")],
            record_of({"failed": 1, "not_run": 1}, {"no_result": 1}),
            [
                "1 test(s) failed on GitHub and still fail here; the delivery is still pushed.",
                "1 test(s) failed on GitHub and could not run here: the command failed without "
                "naming the test.",
            ],
        ),
        (
            "FAILED tests/test_a.py::test_one[{base}]\n1 failed in 1.00s",
            [],
            record_of({"not_run": 1}, {"unusable_id": 1}),
            [
                "1 test(s) failed on GitHub and could not run here: the id cannot be written "
                "into a rerun command."
            ],
        ),
    ],
    ids=["passing", "failing", "cannot-run"],
)
async def test_each_id_is_recorded_and_said_first_and_delivers_as_today(
    cfg, monkeypatch, log, again, record, lines
):
    run = Run(monkeypatch, FakeCiLogs([red_log(log)]))
    run.commands.queues[AGAIN] = list(again)
    await run.develop(state_of(), cfg)
    assert run.record == record
    assert run.logs.asked == [("agentic-ci/GH-12", HEAD)] and NOTICE in run.prompt
    control = await today(monkeypatch, cfg)
    assert run.section == "\n\n".join([*lines, control.section])
    assert run.status == control.status == "delivered"
    assert run.ran == ["pytest", *([] if "unusable_id" in record["reasons"] else [AGAIN])]


async def test_with_no_ci_return_the_commands_the_hold_and_the_section_are_todays(cfg, monkeypatch):
    control = await today(monkeypatch, cfg)
    assert control.ran == ["pytest"] and "GitHub" not in control.section
    # The run, the form rerun and the whole rerun of the one check, and the hold's margin.
    assert control.held_s == 3 * cfg.check_timeout_s + HOLD_MARGIN_S
    run = await Run(monkeypatch).develop(state_of(), cfg)
    assert run.held_s == control.held_s + 2 * cfg.check_timeout_s


async def test_a_checkout_past_the_record_reads_once_for_the_ids_and_has_no_excerpt(
    cfg, monkeypatch
):
    run = await Run(monkeypatch).develop(state_of(record_head=BEFORE_THE_RECORD), cfg)
    assert run.logs.asked == [("agentic-ci/GH-12", BEFORE_THE_RECORD)]
    assert NOTICE not in run.prompt and IDS[0] not in run.prompt
    assert run.record == record_of({"passed": 2})
    assert BETWEEN_HEADS.format(ran=BEFORE_THE_RECORD, here=MOVED) in run.section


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
    assert run.section == "\n\n".join([*NO_FORM, control.section]) and run.ran == control.ran


@pytest.mark.parametrize("record_head", [HEAD, BEFORE_THE_RECORD], ids=["excerpt-due", "ids-only"])
async def test_a_log_read_that_raises_records_no_log_and_is_not_tried_again(
    cfg, monkeypatch, record_head
):
    logs = FakeCiLogs(raises=RuntimeError("secret token xyz"))
    run = await Run(monkeypatch, logs).develop(state_of(record_head=record_head), cfg)
    assert run.record == not_run("no_log", 1)
    assert run.logs.asked == [("agentic-ci/GH-12", record_head)]
    control = await today(monkeypatch, cfg)
    assert run.section == "\n\n".join([*NO_LOG, control.section]) and run.ran == control.ran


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
    assert run.section == "\n\n".join([*NO_LOG, control.section]) and run.ran == control.ran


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
    assert run.record == record_of({"passed": 2})
    assert len(run.logs.asked) == 1 and NOTICE not in run.prompt


@pytest.mark.parametrize("state", [state_of(ran_on="local"), state_of(returned_by="review")])
async def test_with_no_ci_return_the_run_has_no_ci_rerun_field(cfg, monkeypatch, state):
    run = await Run(monkeypatch).develop(state, cfg)
    assert "ci_rerun" not in run.patch["runs"][-1]


async def test_no_test_id_or_log_text_reaches_the_patch(cfg, monkeypatch):
    log = JobLog("shard 3", "https://x/s3", LOG, len(LOG), "read", 0)
    run = Run(monkeypatch, FakeCiLogs([log]))
    run.commands.queues[AGAIN] = [CommandResult(1, LOG)]
    await run.develop(state_of(), cfg)
    saved = json.dumps([run.patch, run.ports.documents.last], default=str)
    assert run.record == record_of({"failed": 2})
    for text in (*IDS, "test_one", "2 failed in", NOTICE):
        assert text not in saved
