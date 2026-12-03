"""The owner's design direction reaching the six design roles (GH-1356): the one helper and the
nodes that feed it to a role's `extra_input`. Observed through the fake runner's recorded
prompts, on the in-memory ports."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agentic.core.process.application.design import design_review, ui_screens, ux_flow, ux_walk
from agentic.core.process.application.design_direction import (
    DIRECTION_HEADING,
    direction_facts,
    direction_text,
)
from agentic.core.process.application.final_validation import final_validation
from agentic.core.process.application.ports import DesignDirectionUnreadable, Ports
from agentic.core.process.domain.task import GateState, TaskState
from agentic.shared.configuration import Configuration
from tests.fakes import (
    FakeDesignDirectionReader,
    ScriptedRunner,
    design_draft,
    design_findings,
    memory_ports,
)
from tests.fakes import final_validation as final_verdict

pytestmark = pytest.mark.anyio

COMMIT = "a" * 40
TEXT = "## Concepto\nwarm paper, no gradients"
FULL = "b" * 40

Node = Callable[[TaskState, Configuration, Ports], Coroutine[Any, Any, TaskState]]


def base() -> TaskState:
    return {
        "id": "GH-12",
        "title": "Home",
        "description": "d",
        "type": "feature",
        "sections": {
            "PM": "### Consolidated definition\n\nOk.",
            "Product Analyst": "x",
            "UX Designer": "flow",
            "UI Designer": "screens",
        },
        "subtasks": {
            "s0": {
                "id": "s0",
                "title": "s0",
                "brief": "b",
                "seams": ["s"],
                "depends_on": [],
                "status": "approved",
                "reviewed_head": FULL,
            }
        },
    }


def with_record(gate: GateState = "ready") -> TaskState:
    state = base()
    state["design_direction"] = {"commit": COMMIT, "state": gate}
    return state


class Role:
    """One of the six roles: the node that runs it and what the runner answers there."""

    def __init__(self, slug: str, node: Node | None, queues: dict[str, list[Any]]) -> None:
        self.slug, self.node, self.queues = slug, node, queues

    async def run(self, state: TaskState, ports: Ports, runner: ScriptedRunner, tmp: Path) -> None:
        runner.queues = {k: list(v) for k, v in self.queues.items()}
        cfg = Configuration(product_dir=tmp)
        if self.node is not None:
            await self.node(state, cfg, ports)
        else:
            await final_validation(
                state, cfg, ports, checkout=ports.workspace.task_checkout(state["id"])
            )


ROLES = [
    Role("ux_designer", ux_flow, {"ux_designer": [design_draft()]}),
    Role("ux_lead", ux_walk, {"ux_lead": [design_findings("approved")]}),
    Role("ui_designer", ui_screens, {"ui_designer": [design_draft()]}),
    Role("ui_lead", design_review, {"ui_lead": [design_findings("approved")]}),
    Role(
        "ux_lead_final",
        None,
        {
            "ux_lead_final": [design_findings("approved")],
            "ui_lead_final": [design_findings("approved")],
            "pm_final": [final_verdict("approved")],
        },
    ),
    Role(
        "ui_lead_final",
        None,
        {
            "ux_lead_final": [design_findings("approved")],
            "ui_lead_final": [design_findings("approved")],
            "pm_final": [final_verdict("approved")],
        },
    ),
]
IDS = [role.slug for role in ROLES]


def wired(reader: FakeDesignDirectionReader | None) -> tuple[Ports, ScriptedRunner]:
    runner = ScriptedRunner()
    return replace(memory_ports(runner), design_direction_reader=reader), runner


def ready_reader() -> FakeDesignDirectionReader:
    return FakeDesignDirectionReader({COMMIT: (TEXT, ())})


@pytest.mark.parametrize("role", ROLES, ids=IDS)
async def test_without_a_ready_record_the_prompt_is_what_it_was(role, tmp_path):
    ports, runner = wired(ready_reader())
    await role.run(base(), ports, runner, tmp_path)
    baseline = runner.prompts(role.slug)[0]
    for gate in ("absent", "incomplete", "unread"):
        reader = ready_reader()
        ports, runner = wired(reader)
        await role.run(with_record(gate), ports, runner, tmp_path)
        assert runner.prompts(role.slug)[0] == baseline
        assert reader.calls == []
    assert DIRECTION_HEADING not in baseline and TEXT not in baseline


@pytest.mark.parametrize("role", ROLES, ids=IDS)
async def test_a_ready_record_adds_the_text_read_at_its_commit(role, tmp_path):
    ports, runner = wired(ready_reader())
    await role.run(base(), ports, runner, tmp_path)
    baseline = runner.prompts(role.slug)[0]

    reader = ready_reader()
    ports, runner = wired(reader)
    await role.run(with_record(), ports, runner, tmp_path)

    assert runner.prompts(role.slug) == [f"{baseline}\n\n{direction_facts(TEXT)}"]
    assert reader.calls == [COMMIT]


@pytest.mark.parametrize(
    "reader",
    [FakeDesignDirectionReader({}), None, FakeDesignDirectionReader({COMMIT: (None, ())})],
    ids=["raises", "no-reader", "no-text"],
)
@pytest.mark.parametrize("role", ROLES, ids=IDS)
async def test_an_unreadable_direction_stops_the_node_before_any_role(role, reader, tmp_path):
    ports, runner = wired(reader)

    with pytest.raises(DesignDirectionUnreadable):
        await role.run(with_record(), ports, runner, tmp_path)

    assert runner.calls == []


def test_an_empty_text_is_unreadable_and_a_missing_record_is_empty():
    ports, _ = wired(FakeDesignDirectionReader({COMMIT: ("", ())}))
    with pytest.raises(DesignDirectionUnreadable):
        direction_text(with_record(), ports)
    assert direction_text(base(), ports) == ""


def test_the_facts_are_the_heading_then_the_text_or_nothing():
    assert direction_facts(TEXT) == f"{DIRECTION_HEADING}\n\n{TEXT}"
    assert direction_facts("") == ""
