"""GH-1348: the priority the delivery gate (`develop`), the local full-checks gate and the
mechanical-regeneration gate (`landing_regenerate`) ask the check scheduler for, read from the
`landing` document as `landing_sync` leaves it (ADR-0070, ADR-0118). A lane entry is built with
`conflict_lane_entry` and a head turn stamped with `landing.stamp_head_turn`; `rules.lane_last`
is the real one, never replaced."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentic.core.process.application import develop as develop_module
from agentic.core.process.application import full_checks as full_checks_module
from agentic.core.process.application import landing_regenerate as regenerate_module
from agentic.core.process.application.develop import develop
from agentic.core.process.application.ports import Ports
from agentic.core.process.domain import landing, rules
from agentic.core.process.domain.check_schedule import CheckPriority
from agentic.core.process.domain.conflict_lane import conflict_lane_entry
from agentic.core.process.domain.task import INTEGRATION
from agentic.shared.configuration import Configuration
from tests.core.process.application.test_delivery_tier import building, sub
from tests.core.process.application.test_full_checks import state_of as integration_state
from tests.core.process.application.test_landing_regenerate import World
from tests.fakes import (
    MemoryStack,
    ScriptedRunner,
    delivered,
    full_checks_in_task_checkout,
    memory_ports,
)

pytestmark = pytest.mark.anyio

CHECKS = {"tests": "pytest"}
AT = "2026-12-03T10:00:00+00:00"
DONE = "2026-12-03T10:05:00+00:00"
HEAD_OPEN = {"head": "h" * 40, "step": "fix", "at": AT, "cost_base": 0.0}
HEAD_DONE = {**HEAD_OPEN, "resolved_at": DONE}
LANE_OPEN = conflict_lane_entry({"head": "l" * 40, "step": "sync_master", "at": AT})
LANE_DONE = conflict_lane_entry({**LANE_OPEN, "resolved_at": DONE})

# The documents, as `landing_sync` leaves them.
CLEAN_LANE = [LANE_DONE]  # a lane sync that resolved, with no head entry anywhere
AFTER_HEAD = [LANE_DONE, HEAD_OPEN]  # the head's entry came last
LANE_AFTER_REUSED_HEAD_STAMPED = landing.stamp_head_turn([HEAD_OPEN, LANE_DONE])
LANE_AFTER_REUSED_HEAD_UNSTAMPED = [HEAD_OPEN, LANE_DONE]


def _asked(ports: Ports) -> set[CheckPriority]:
    asked = {request.priority for request in ports.check_scheduler.requests}
    assert asked, "the gate must have asked the scheduler for a share"
    return asked


async def _develop(landing_entries: list[dict], subtask_id: str = "api") -> set[CheckPriority]:
    ports = memory_ports(
        ScriptedRunner(developer=[delivered()], developer_integrator=[delivered()]),
        stack=MemoryStack(checks=CHECKS, delivery_checks=("tests",)),
    )
    state, _ = building(ports)
    if subtask_id == INTEGRATION:
        state["subtasks"][INTEGRATION] = {**sub(INTEGRATION, "pending"), "branch": "", "base": ""}
        ports.workspace.moved.add(ports.workspace.task_checkout("GH-12").path)
    state = {**state, "subtask_id": subtask_id, "landing": landing_entries}
    await develop(state, Configuration(product_dir=Path("/x")), ports)
    return _asked(ports)


async def _full_checks(landing_entries: list[dict]) -> set[CheckPriority]:
    ports = memory_ports(stack=MemoryStack(checks=CHECKS, delivery_checks=("tests",)))
    state = integration_state(landing=landing_entries)
    await full_checks_in_task_checkout(
        state, Configuration(product_dir=ports.workspace.ROOT), ports
    )
    return _asked(ports)


def _regenerate(tmp_path: Path, landing_entries: list[dict]) -> set[CheckPriority]:
    world = World(tmp_path)
    world.state["landing"] = landing_entries
    assert world.run() == "regenerated"
    return _asked(world.ports)


# --- a lane is never the head ------------------------------------------------------------------


async def test_after_a_clean_lane_sync_develop_asks_the_subtask_priority():
    assert await _develop(CLEAN_LANE) == {CheckPriority.SUBTASK}


async def test_after_a_clean_lane_sync_the_integrator_gate_asks_the_subtask_priority_too():
    assert await _develop(CLEAN_LANE, INTEGRATION) == {CheckPriority.SUBTASK}


async def test_after_a_clean_lane_sync_full_checks_asks_the_subtask_priority():
    assert await _full_checks(CLEAN_LANE) == {CheckPriority.SUBTASK}


def test_after_a_clean_lane_sync_regenerate_asks_the_subtask_priority(tmp_path):
    assert _regenerate(tmp_path, CLEAN_LANE) == {CheckPriority.SUBTASK}


async def test_an_open_lane_entry_is_no_live_landing_pass_either():
    state = {**integration_state(), "landing": [LANE_OPEN]}
    assert rules.lane_last(state) and not rules.landing_pass_live(state)
    assert await _full_checks([LANE_OPEN]) == {CheckPriority.SUBTASK}


# --- after a head entry, today's values hold ----------------------------------------------------


async def test_after_a_head_entry_develop_asks_land_in_a_live_landing_pass():
    assert await _develop(AFTER_HEAD) == {CheckPriority.LAND}


async def test_after_a_resolved_head_entry_develop_asks_what_it_asked_before():
    assert await _develop([LANE_DONE, HEAD_DONE]) == {CheckPriority.SUBTASK}
    assert await _develop([LANE_DONE, HEAD_DONE], INTEGRATION) == {CheckPriority.INTEGRATION}


async def test_after_a_head_entry_full_checks_asks_the_integration_priority():
    assert await _full_checks(AFTER_HEAD) == {CheckPriority.INTEGRATION}


def test_after_a_head_entry_regenerate_asks_land(tmp_path):
    assert _regenerate(tmp_path, AFTER_HEAD) == {CheckPriority.LAND}


async def test_a_document_with_no_landing_asks_what_it_asked_before(tmp_path):
    assert await _develop([]) == {CheckPriority.SUBTASK}
    assert await _full_checks([]) == {CheckPriority.INTEGRATION}
    assert _regenerate(tmp_path, []) == {CheckPriority.LAND}


# --- a head turn that reused its entry after a lane entry ---------------------------------------


async def test_a_stamped_head_turn_asks_land_in_develop():
    assert await _develop(LANE_AFTER_REUSED_HEAD_STAMPED) == {CheckPriority.LAND}


async def test_a_stamped_head_turn_asks_integration_in_full_checks():
    assert await _full_checks(LANE_AFTER_REUSED_HEAD_STAMPED) == {CheckPriority.INTEGRATION}


def test_a_stamped_head_turn_asks_land_in_regenerate(tmp_path):
    assert _regenerate(tmp_path, LANE_AFTER_REUSED_HEAD_STAMPED) == {CheckPriority.LAND}


async def test_the_same_document_without_the_stamp_is_a_lane_for_every_gate(tmp_path):
    """The case the stamp exists for: the lane entry is last and no head turn has seen it."""
    document = LANE_AFTER_REUSED_HEAD_UNSTAMPED
    assert rules.lane_last({"landing": document})
    assert await _develop(document) == {CheckPriority.SUBTASK}
    assert await _full_checks(document) == {CheckPriority.SUBTASK}
    assert _regenerate(tmp_path, document) == {CheckPriority.SUBTASK}


# --- the three modules name no fixed priority ----------------------------------------------------


FIXED = ("CheckPriority.INTEGRATION", "CheckPriority.LAND", "landing_step_priority")


def _fixed_priorities(source: str) -> list[str]:
    """The fixed priorities a source names: none, for a gate that asks `gate_priority`."""
    return [name for name in FIXED if name in source]


@pytest.mark.parametrize("module", [develop_module, full_checks_module, regenerate_module])
def test_the_gates_name_no_fixed_priority(module):
    assert _fixed_priorities(Path(module.__file__).read_text()) == []


@pytest.mark.parametrize("name", FIXED)
def test_the_text_check_rejects_a_source_that_names_a_fixed_priority(name):
    assert _fixed_priorities(f"priority = {name}\n") == [name]
