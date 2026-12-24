"""The plan node keeps every security area any of the task's plans declared (GH-1579): it writes
`security_surfaces` as the union of what the task already held and what this plan declares."""

from typing import Any

import pytest

from agentic.core.process.application.plan import plan
from agentic.core.process.application.ports import RawResult
from agentic.core.process.domain.security_surface import SECURITY_AREAS
from agentic.shared.configuration import Configuration
from tests.fakes import ScriptedRunner, memory_ports, planned, questions

pytestmark = pytest.mark.anyio

TASK: Any = {
    "id": "GH-12",
    "title": "Dashboard",
    "description": "How is my gym doing.",
    "type": "feature",
    "sections": {"PM": "### Consolidated definition\n\nSix numbers."},
}


async def _plan(tmp_path, declared, **state):
    result = planned()
    result.structured_output["security_surfaces"] = declared
    cfg = Configuration(product_dir=tmp_path, skip_ephemeral=True)
    ports = memory_ports(ScriptedRunner(tech_lead=[result]))
    return await plan({**TASK, **state}, cfg, ports)


async def test_a_first_plan_stores_the_areas_it_declares(tmp_path):
    patch = await _plan(tmp_path, ["secrets"])
    assert patch["security_surfaces"] == ["secrets"]


def _replanned_state(**extra):
    """A promoted task with one approved subtask, so the plan node revises the plan it has."""
    approved = {
        "id": "api",
        "title": "API",
        "brief": "Build it.",
        "seams": ["GET /x"],
        "depends_on": [],
        "status": "approved",
        "branch": "agentic/GH-12.api",
        "base": "b0",
        "reviewed_head": "h1",
    }
    return {
        **TASK,
        "path": "full",
        "initial_path": "light",
        "promotion": {"from_role": "system", "kind": "risk_area", "text": "x", "at": "t"},
        "subtasks": {"api": approved},
        **extra,
    }


async def test_a_replan_that_declares_nothing_keeps_the_stored_area(tmp_path):
    critique = RawResult(
        {"markdown": "### Findings\n\nNone.", "findings": [], "invariants_proposed": []},
        0.1,
        3,
        "cr",
    )
    runner = ScriptedRunner(tech_lead=[planned()] * 2, tech_lead_critic=[critique])
    state = _replanned_state(security_surfaces=["secrets"])
    patch = await plan(state, Configuration(product_dir=tmp_path), memory_ports(runner))
    assert patch["security_surfaces"] == ["secrets"]


async def test_a_stored_malformed_declaration_becomes_every_area(tmp_path):
    """The interview arm: the default configuration, with no sizing."""
    runner = ScriptedRunner(
        tech_lead_ephemeral=[questions(done=True, session="e1")], tech_lead=[planned()]
    )
    state = {**TASK, "security_surfaces": "secrets"}
    patch = await plan(state, Configuration(product_dir=tmp_path), memory_ports(runner))
    assert patch["security_surfaces"] == list(SECURITY_AREAS)


def _carve_out_pending(plan_declares, **extra):
    """A task whose earlier run cut a carve-out after the tracker work: the resume lands the
    remainder of the saved plan record with no role call."""
    record = planned({"id": "web", "title": "Web", "brief": "Show it.", "seams": ["page"]})
    saved = dict(record.structured_output)
    saved["subtasks"] = [{**s, "depends_on": []} for s in saved["subtasks"]]
    del saved["security_surfaces"]
    saved.update(plan_declares)
    carve = {
        "steps": ["web"],
        "title": "Carved steps",
        "body": "Does the rest.",
        "kind": "change",
        "moved_criteria": ["it works"],
        "estimated_cost_usd": 10.0,
        "estimated_files": 3,
        "hand_files": 1,
        "hand_lines": 10,
        "test_lines": 10,
        "required_paths": [],
        "ci_required": [],
        "integration": "wire api",
        "remainder_green": "the app builds",
        "guard": "nothing calls it",
    }
    return {
        **TASK,
        "carve_out": {
            "data": {"carve": carve, "plan_output": saved},
            "fit": {"fits": False, "cost_usd": 90.0, "files": 8, "reference_usd": 120.0},
            "at": "2026-11-14T10:00:00+00:00",
            "issue_url": "https://github.com/o/r/issues/800",
            "repointed_at": "2026-11-14T10:00:00+00:00",
            "commented_at": "2026-11-14T10:00:00+00:00",
        },
        **extra,
    }


async def _resume(tmp_path, state):
    runner = ScriptedRunner()
    patch = await plan(state, Configuration(product_dir=tmp_path), memory_ports(runner))
    assert runner.calls == [] and patch["carve_out"]["outcome"] == "applied"
    return patch


async def test_a_carve_out_resume_joins_the_stored_area_with_the_remainders(tmp_path):
    state = _carve_out_pending(
        {"security_surfaces": ["dependencies"]}, security_surfaces=["sign-in"]
    )
    patch = await _resume(tmp_path, state)
    assert patch["security_surfaces"] == ["sign-in", "dependencies"]


async def test_a_carve_out_resume_from_a_record_without_the_field_stores_no_area(tmp_path):
    patch = await _resume(tmp_path, _carve_out_pending({}))
    assert patch["security_surfaces"] == []
