"""The review stores on the unit which security areas its whole branch touches (GH-1579). The
value is only stored: the reviewer's call and the verdict do not depend on it."""

import pytest

from agentic.core.process.application.review import review
from agentic.core.process.domain.security_surface import SECURITY_AREAS
from agentic.core.process.domain.task import apply
from agentic.shared.configuration import Configuration
from tests.fakes import MemoryWorkspace, ScriptedRunner, memory_ports, reviewed

pytestmark = pytest.mark.anyio

FIRST_HEAD = "a" * 40
SECOND_HEAD = "b" * 40
# The base `MemoryWorkspace` gives the unit's checkout: the start of the whole branch.
BASE = "base0"


class Workspace(MemoryWorkspace):
    """A workspace whose head is whatever the test says the Developer delivered."""

    delivered = FIRST_HEAD

    def full_head(self, path):
        return self.delivered


def unit(name, **extra):
    return {
        "id": name,
        "title": name,
        "brief": "b",
        "seams": ["s"],
        "depends_on": [],
        "status": "delivered",
        "branch": f"agentic/GH-1579.{name}",
        "base": "base1",
        **extra,
    }


def state(*, web=None, **plan):
    return {
        "id": "GH-1579",
        "title": "Surface",
        "description": "Derive it.",
        "type": "feature",
        "sections": {"PM": "### Consolidated definition\n\nx"},
        "subtask_id": "web",
        "subtasks": {"web": web or unit("web"), "integration": unit("integration")},
        **plan,
    }


async def run(task, workspace, verdict="approved"):
    runner = ScriptedRunner(tech_lead_review=[reviewed(verdict)])
    ports = memory_ports(runner, workspace=workspace)
    patch = await review(task, Configuration(product_dir=MemoryWorkspace.ROOT), ports)
    return patch, runner


def surface(patch):
    return patch["subtasks"]["web"].get("security_surface")


async def test_a_second_review_still_sees_what_the_first_delivery_touched():
    workspace = Workspace()
    workspace.touched_by[(BASE, FIRST_HEAD)] = ("package.json",)
    workspace.touched_by[(BASE, SECOND_HEAD)] = ("package.json", "README.md")
    workspace.touched_by[(FIRST_HEAD, SECOND_HEAD)] = ("README.md",)
    first, _ = await run(state(), workspace, verdict="returned")
    task = apply(state(), first)
    task["subtasks"]["web"] = {**task["subtasks"]["web"], "status": "delivered"}
    workspace.delivered = SECOND_HEAD
    workspace.touched_reads.clear()

    second, _ = await run(task, workspace)

    assert surface(second) == ["dependencies"]
    assert {base for base, _ in workspace.touched_reads} == {BASE}


def touching(*paths):
    workspace = Workspace()
    workspace.touched = paths
    return workspace


@pytest.mark.parametrize(("verdict", "status"), [("approved", "approved"), ("returned",) * 2])
async def test_the_declared_and_the_derived_areas_are_stored_together_whatever_the_verdict(
    verdict, status
):
    task = state(security_surfaces=["ci-permissions", "sign-in"])

    patch, _ = await run(task, touching("package.json"), verdict=verdict)

    assert patch["subtasks"]["web"]["status"] == status
    assert surface(patch) == ["sign-in", "dependencies", "ci-permissions"]


async def test_a_unit_with_nothing_declared_and_nothing_hit_carries_no_surface():
    task = state(web=unit("web", security_surface=["secrets"]))

    patch, _ = await run(task, touching("README.md"))

    assert "security_surface" not in patch["subtasks"]["web"]


async def test_a_diff_git_cannot_read_stores_every_area_and_leaves_the_verdict():
    workspace = Workspace()
    workspace.touched_error = "git diff failed"

    patch, _ = await run(state(), workspace)

    assert patch["subtasks"]["web"]["status"] == "approved"
    assert surface(patch) == list(SECURITY_AREAS)


def reviewer_call(patch, runner):
    """What reaches the reviewer: the two prompts, the output schema and the recorded hash."""
    [call] = runner.calls
    return call["system_prompt"], call["prompt"], call["json_schema"], patch["prompts"]


@pytest.mark.parametrize(
    ("plain", "wide"),
    [
        ((state(), "README.md"), (state(security_surfaces=list(SECURITY_AREAS)), "README.md")),
        ((state(), "README.md"), (state(), "package.json")),
    ],
    ids=["declared", "derived"],
)
async def test_the_reviewer_is_called_the_same_whatever_the_surface_is(plain, wide):
    (plain_task, plain_path), (wide_task, wide_path) = plain, wide

    without = await run(plain_task, touching(plain_path))
    with_surface = await run(wide_task, touching(wide_path))

    assert surface(without[0]) is None and surface(with_surface[0])
    assert reviewer_call(*with_surface) == reviewer_call(*without)
