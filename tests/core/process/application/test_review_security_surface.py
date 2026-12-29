"""The review stores on the unit which security areas its whole branch touches (GH-1579). What
a non-empty surface changes in the call and the verdict is `test_review_security_axis.py`'s."""

import pytest

from agentic.core.knowledge.domain import stack
from agentic.core.process.application.review import review
from agentic.core.process.domain import rules
from agentic.core.process.domain.security_surface import SECURITY_AREAS
from agentic.core.process.domain.task import apply
from agentic.shared.configuration import Configuration
from tests.fakes import MemoryStack, MemoryWorkspace, ScriptedRunner, memory_ports, reviewed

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


async def run(task, workspace, verdict="approved", stack_=None):
    runner = ScriptedRunner(tech_lead_review=[reviewed(verdict, security_findings=[])])
    ports = memory_ports(runner, workspace=workspace, stack=stack_)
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
    """What reaches the reviewer: the message, and apart, what the security axis changes (the
    system prompt, the output schema and the recorded hash)."""
    [call] = runner.calls
    return call["prompt"], (call["system_prompt"], call["json_schema"], patch["prompts"])


@pytest.mark.parametrize(
    ("plain", "wide"),
    [
        ((state(), "README.md"), (state(security_surfaces=list(SECURITY_AREAS)), "README.md")),
        ((state(), "README.md"), (state(), "package.json")),
    ],
    ids=["declared", "derived"],
)
async def test_a_surface_changes_the_reviewers_instructions_and_not_its_message(plain, wide):
    (plain_task, plain_path), (wide_task, wide_path) = plain, wide

    without = await run(plain_task, touching(plain_path))
    with_surface = await run(wide_task, touching(wide_path))

    assert surface(without[0]) is None and surface(with_surface[0])
    (message, axis), (plain_message, plain_axis) = (
        reviewer_call(*with_surface),
        reviewer_call(*without),
    )
    assert message == plain_message
    assert all(changed != same for changed, same in zip(axis, plain_axis, strict=True))


# No built-in glob hits this path.
OWN_PATH = "src/billing/invoice.py"
OWN_GLOBS = {"tenant-data": ("src/billing/*",)}
TASK_BASE = "taskbase"


@pytest.mark.parametrize(("declared", "areas"), [({}, None), (OWN_GLOBS, ["tenant-data"])])
async def test_the_products_globs_only_add_their_area(declared, areas):
    stack_ = MemoryStack()
    stack_.declared_security_paths = declared

    patch, _ = await run(state(), touching(OWN_PATH), stack_=stack_)

    assert surface(patch) == areas


@pytest.mark.parametrize(
    "raw",
    [{"billing": ["src/*"]}, {"secrets": ["a[b"]}],
    ids=["unknown-area", "invalid-glob"],
)
async def test_a_broken_security_paths_stores_every_area_and_leaves_the_verdict(raw):
    with pytest.raises(ValueError) as broken:
        stack.security_paths({"security_paths": raw}, "stack.yaml")
    stack_ = MemoryStack()
    stack_.security_paths_error = broken.value

    patch, _ = await run(state(), touching("README.md"), stack_=stack_)

    assert patch["subtasks"]["web"]["status"] == "approved"
    assert surface(patch) == list(SECURITY_AREAS)


async def test_a_branch_that_edits_the_key_does_not_change_its_own_review():
    workspace = touching(".agentic/stack.yaml", OWN_PATH)
    workspace.existing_branches[rules.task_branch("GH-1579")] = (FIRST_HEAD, TASK_BASE)
    stack_ = MemoryStack()
    # Only the task's base declares the glob: the checkout's base and the head drop it.
    stack_.security_paths_at = {TASK_BASE: OWN_GLOBS, BASE: {}, FIRST_HEAD: {}}

    patch, _ = await run(state(), workspace, stack_=stack_)

    assert "tenant-data" in surface(patch)
