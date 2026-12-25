"""`review()` and `run_reviewer` under the `single` arm (GH-473): `full` passes `run_role`
exactly what it always passed, `single` approves a branch with no role, leaves the Developer's
section out of the integration review, and returns the integration twice before it escalates
with `returns` on the third blocking verdict. The pair counter is the existing one."""

import pytest

from agentic.core.process.application import review as review_module
from agentic.core.process.application.ports import Checkout, GitError
from agentic.core.process.application.review import review
from agentic.core.process.domain import ambient_reads as ar
from agentic.core.process.domain import design_size as ds
from agentic.core.process.domain import restart, rules
from agentic.core.process.domain.roles import pair_for
from agentic.core.process.domain.task import INTEGRATION, WAITING_ON_HUMAN, apply
from agentic.shared.configuration import Configuration
from tests.fakes import MemoryWorkspace, ScriptedRunner, finding, memory_ports, reviewed

pytestmark = pytest.mark.anyio

TASK = {
    "id": "GH-28",
    "title": "Dashboard",
    "description": "How is my gym doing.",
    "type": "feature",
    "sections": {"PM": "### Consolidated definition\n\nSix numbers."},
}


def sub(id_, status="delivered", **more):
    return {
        "id": id_,
        "title": id_,
        "brief": "b",
        "seams": ["s"],
        "depends_on": [],
        "status": status,
        "branch": f"agentic/GH-28.{id_}",
        "base": "base1",
        **more,
    }


def two_delivered(subtask_id="api") -> dict:
    return {
        **TASK,
        "subtask_id": subtask_id,
        "subtasks": {"api": sub("api"), "domain": sub("domain")},
        "sections": {**TASK["sections"], "Developer: api": "x", "Developer: domain": "y"},
    }


def integration_state(**more) -> dict:
    return {
        **TASK,
        "subtask_id": INTEGRATION,
        "subtasks": {INTEGRATION: sub(INTEGRATION, branch="agentic/GH-28", base="b")},
        "sections": {**TASK["sections"], "Developer: integration": "z"},
        **more,
    }


def cfg(**fields) -> Configuration:
    return Configuration(product_dir=MemoryWorkspace.ROOT, **fields)


def spy(monkeypatch) -> list[dict]:
    calls: list[dict] = []

    async def fake_run_role(state, role, config, ports, **kwargs):
        calls.append({"role": role, **kwargs})
        return None, {"current_role": role.name}

    monkeypatch.setattr(review_module, "run_role", fake_run_role)
    return calls


async def test_review_under_full_passes_run_role_exactly_what_it_always_did(monkeypatch):
    calls = spy(monkeypatch)
    await review(two_delivered(), cfg(), memory_ports(ScriptedRunner()))
    [call] = calls
    assert call.pop("role").slug == "tech_lead_review"
    assert call.pop("cwd") is not None
    assert call == {
        "section": "Tech Lead: review api",
        "extra_sections": ("Developer: api", "Tech Lead: review api"),
        "subtask": "api",
        "base": "base1",
        "review": "a first review",
        "remaining_changes": 2,
        "invariants": rules.invariants_markdown(two_delivered()),
        "required_paths": "",
        "design_sizes": call["design_sizes"],
        "checks": call["checks"],
        "docs_review": call["docs_review"],
        "landing_gate": rules.NO_LANDING_GATE,
        "extra_input": restart.citable_block(restart.citable(two_delivered())),
        "tiers": "",
    }


def big(lines: int) -> str:
    return "X = 1\n" * lines


BASE_REF = "base1"


async def test_the_design_sizes_placeholder_is_filled_from_the_workspace(monkeypatch):
    calls = spy(monkeypatch)
    workspace = MemoryWorkspace()
    path = "agentic/core/process/domain/sample_mod.py"
    workspace.touched = (path, "tests/test_rules.py", "README.md", "agentic/shared/new_mod.py")
    workspace.files[(BASE_REF, path)] = big(ds.MODULE_LINES_MAX)
    head = workspace.full_head(MemoryWorkspace.ROOT)
    workspace.files[(head, path)] = big(ds.MODULE_LINES_MAX + 2) + "import os\nB = os.getenv('A')\n"
    workspace.files[(head, "agentic/shared/new_mod.py")] = "A = 1\n"
    workspace.files[(head, "tests/test_rules.py")] = big(ds.MODULE_LINES_MAX + 50)
    await review(two_delivered(), cfg(), memory_ports(ScriptedRunner(), workspace=workspace))
    [call] = calls
    text = call["design_sizes"]
    assert f"## {ds.HEADING}" in text and f"### {ar.HEADING}" in text
    assert f"`{path}` module crosses the cap" in text
    assert f"{ds.MODULE_LINES_MAX} -> {ds.MODULE_LINES_MAX + 4}" in text
    assert f"- `{path}:{ds.MODULE_LINES_MAX + 4}` reads `os.getenv`" in text
    assert "tests/test_rules.py" not in text and "README.md" not in text


async def test_what_the_reviewed_head_already_showed_is_marked_in_the_block(monkeypatch):
    calls = spy(monkeypatch)
    workspace = MemoryWorkspace()
    path = "agentic/core/process/domain/sample_mod.py"
    workspace.touched = (path,)
    head = workspace.full_head(MemoryWorkspace.ROOT)
    workspace.files[(BASE_REF, path)] = big(ds.MODULE_LINES_MAX)
    workspace.files[(head, path)] = big(ds.MODULE_LINES_MAX + 3)
    workspace.files[("rev1", path)] = big(ds.MODULE_LINES_MAX + 1)
    state = two_delivered()
    state["subtasks"]["api"]["reviewed_head"] = "rev1"
    await review(state, cfg(), memory_ports(ScriptedRunner(), workspace=workspace))
    [call] = calls
    assert (
        f"{ds.MODULE_LINES_MAX} -> {ds.MODULE_LINES_MAX + 3} ({ds.REVIEWED_MARK})"
        in (call["design_sizes"])
    )


async def test_a_branch_past_the_file_limit_names_the_rest_as_not_read(monkeypatch):
    calls = spy(monkeypatch)
    workspace = MemoryWorkspace()
    paths = tuple(f"agentic/m{n}.py" for n in range(review_module.DESIGN_FILES_MAX + 2))
    workspace.touched = paths
    await review(two_delivered(), cfg(), memory_ports(ScriptedRunner(), workspace=workspace))
    [call] = calls
    assert "`agentic/m41.py` (past the file limit, not read)" in call["design_sizes"]
    assert "`agentic/m39.py` (past" not in call["design_sizes"]


async def test_a_review_whose_touched_files_cannot_be_listed_claims_nothing(monkeypatch):
    calls = spy(monkeypatch)
    workspace = MemoryWorkspace()
    workspace.touched_error = "boom"
    await review(two_delivered(), cfg(), memory_ports(ScriptedRunner(), workspace=workspace))
    [call] = calls
    assert call["design_sizes"] == ds.unavailable()


def test_a_head_that_cannot_be_read_claims_nothing_instead_of_aborting():
    class NoHead(MemoryWorkspace):
        def full_head(self, path):
            raise GitError("rev-parse failed")

    ports = memory_ports(ScriptedRunner(), workspace=NoHead())
    checkout = Checkout(branch="b", path=MemoryWorkspace.ROOT, base=BASE_REF)
    assert review_module._design_sizes(ports, checkout, None, None) == ds.unavailable()


async def test_the_integration_review_under_single_leaves_the_developer_section_out(monkeypatch):
    calls = spy(monkeypatch)
    await review(integration_state(), cfg(review_mode="single"), memory_ports(ScriptedRunner()))
    [call] = calls
    assert call["extra_sections"] == ("Tech Lead: review integration",)
    assert call["role"].slug == "tech_lead_review"


async def test_a_branch_under_single_is_approved_by_the_system_with_no_role(monkeypatch):
    calls = spy(monkeypatch)
    runner = ScriptedRunner()
    patch = await review(two_delivered(), cfg(review_mode="single"), memory_ports(runner))
    assert calls == [] and runner.slugs == []
    assert patch["subtasks"]["api"]["status"] == "approved"
    assert patch["subtasks"]["api"]["reviewed_head"]
    assert patch["sections"] == {
        "Tech Lead: review api": "approved by the system: review_mode single"
    }
    assert patch["experiment"]["review_mode"] == "single"
    assert "findings" not in patch and "ci_speculation" not in patch and "runs" not in patch


async def test_a_lone_subtask_under_single_is_still_reviewed(monkeypatch):
    calls = spy(monkeypatch)
    lone = {**two_delivered(), "subtasks": {"api": sub("api")}}
    await review(lone, cfg(review_mode="single"), memory_ports(ScriptedRunner()))
    assert len(calls) == 1


def returned_in(round_):
    """A return on a file of its own, so no pass repeats the one before (GH-1489)."""
    return reviewed("returned", findings=[{**finding(), "location": f"x{round_}.py:1"}])


async def test_blocking_verdicts_under_single_use_the_integrations_pair_and_the_third_escalates():
    config = cfg(review_mode="single")
    pair = pair_for(INTEGRATION)
    state = integration_state()
    for round_ in (1, 2):
        runner = ScriptedRunner(tech_lead_review=[returned_in(round_)])
        patch = await review(state, config, memory_ports(runner))
        assert patch["subtasks"][INTEGRATION]["status"] == "returned"
        assert "escalated" not in patch
        state = apply(state, patch)
        assert state["changes_requested"] == {pair.key: round_}
    runner = ScriptedRunner(tech_lead_review=[returned_in(3)])
    patch = await review(state, config, memory_ports(runner))
    assert patch["escalation_class"] == "returns"
    assert patch["status"] == WAITING_ON_HUMAN
    assert patch["escalated"].startswith(f"{pair.key} hit 2 returns: ")


async def test_the_reviewer_is_shown_the_invariants_system_paths_and_spec_it_may_cite(monkeypatch):
    calls = spy(monkeypatch)
    state = {**two_delivered(), "invariants": ["one"], "spec": {"path": "docs/specs/s.md"}}
    checkout = Checkout(branch="b", path=MemoryWorkspace.ROOT, base=BASE_REF)
    await review_module.run_reviewer(
        state,
        "api",
        cfg(),
        memory_ports(ScriptedRunner()),
        checkout,
        base=BASE_REF,
        mode="full",
        with_developer=True,
        ci_names=(),
    )
    [call] = calls
    lines = call["extra_input"].splitlines()
    assert lines[0] == "Owner-citable (cite exactly one of these in needs_owner.cites):"
    assert {"invariant:1", "forbidden:.agentic/tasks/", "spec:docs/specs/s.md"} <= set(lines[1:])


def marked(*cites: str) -> dict:
    marker = {"question": "Which?", "options": ["this", "that"], "cites": list(cites)}
    return {**finding(category="plan-invariant"), "needs_owner": marker}


async def returned_with(item: dict) -> dict:
    state = {**two_delivered(), "invariants": ["one"]}
    runner = ScriptedRunner(tech_lead_review=[reviewed("returned", findings=[item])])
    return await review(state, cfg(), memory_ports(runner))


async def test_a_cite_off_the_list_leaves_an_ordinary_blocker_and_the_system_line():
    patch = await returned_with(marked("invariant:2"))
    [row] = patch["findings"]
    assert (row["severity"], row["status"]) == ("blocking", "open")
    assert "needs_owner" not in row
    assert patch["subtasks"]["api"]["status"] == "returned"
    assert (
        "System: 1 needs_owner cite(s) dropped (not in the owner-citable list)"
        in patch["sections"]["Tech Lead: review api"]
    )


async def test_a_verified_marker_reaches_the_row_with_no_system_line():
    patch = await returned_with(marked("invariant:1"))
    [row] = patch["findings"]
    assert row["needs_owner"] is True
    assert patch["subtasks"]["api"]["status"] == "returned"
    assert "needs_owner" not in patch["sections"]["Tech Lead: review api"]


async def test_a_review_with_no_marker_says_nothing_about_dropped_markers():
    patch = await returned_with(finding())
    assert "needs_owner" not in patch["findings"][0]
    assert "needs_owner" not in patch["sections"]["Tech Lead: review api"]
