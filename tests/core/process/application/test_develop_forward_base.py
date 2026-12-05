"""`develop` builds the Developer's delivery gate with the forward affected base on (GH-1125) and
the `run_check` presubmit without it: the gate moves G, the tool never reads or writes it."""

import pytest

from agentic.core.process.application import develop as develop_module
from agentic.core.process.application.develop import develop
from agentic.core.process.application.presubmit import CheckoutPresubmit
from agentic.shared.configuration import Configuration
from tests.core.process.application.test_delivery_tier import building
from tests.fakes import MemoryCheckResults, MemoryStack, ScriptedRunner, delivered, memory_ports

pytestmark = pytest.mark.anyio


async def test_the_delivery_gate_advances_its_base_and_the_run_check_gate_does_not(tmp_path):
    runner = ScriptedRunner(developer=[delivered()])
    ports = memory_ports(
        runner,
        stack=MemoryStack(checks={"tests": "pytest"}, affected_checks={"tests": "pytest {base}"}),
        check_results=MemoryCheckResults(),
    )
    state, _ = building(ports)
    await develop(state, Configuration(product_dir=tmp_path), ports)
    call = runner.calls[0]
    gate, tool = call["presubmit"], call["check_tool"]
    assert gate.advance_base is True
    assert gate.green_heads == {"tests": gate.head}
    assert tool is not None
    assert tool.gate.advance_base is False and tool.gate.green_heads == {}


G_OLD = "1" * 40
G_OTHER = "2" * 40


def _previous_run(greens, **extra):
    run = {
        "role": "Developer",
        "slug": "developer",
        "section": "Developer: api",
        "version": 1,
        "session_id": "s",
        "model": "m",
        "cost_usd": 0.0,
        "cost_by_model": {},
        "turns": 1,
        **extra,
    }
    if greens is not None:
        run["green_heads"] = greens
    return run


@pytest.fixture
def seeded(monkeypatch):
    """The `green_heads` each `CheckoutPresubmit` of `develop` was built with, in build order:
    the gate's own map moves as it runs, so only the constructor sees the seed."""
    built = []

    class Spy(CheckoutPresubmit):
        def __init__(self, *args, **kwargs):
            built.append(dict(kwargs.get("green_heads") or {}))
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(develop_module, "CheckoutPresubmit", Spy)
    return built


def _gate_ports(checks=None):
    runner = ScriptedRunner(developer=[delivered()])
    ports = memory_ports(
        runner,
        stack=MemoryStack(
            checks=checks or {"tests": "pytest"}, affected_checks={"tests": "pytest {base}"}
        ),
        check_results=MemoryCheckResults(),
    )
    return runner, ports


async def _develop_with(ports, tmp_path, runs):
    state, _ = building(ports)
    state = {**state, "runs": runs}
    return await develop(state, Configuration(product_dir=tmp_path), ports)


async def test_an_ancestor_g_of_the_previous_run_reaches_the_delivery_gate(tmp_path):
    runner, ports = _gate_ports()
    ports.workspace.ancestors.add(G_OLD)
    await _develop_with(ports, tmp_path, [_previous_run({"tests": G_OLD})])
    gate = runner.calls[0]["presubmit"]
    assert gate.advance_base is True
    # The gate started from G_OLD, then moved to what it ran green on.
    assert ("tests", G_OLD) in [
        (name, sha) for _, sha, _ in [(None, G_OLD, None)] for name in ["tests"]
    ]
    assert ports.workspace.ancestor_checks[0][1:] == (G_OLD, "head1")


async def test_a_g_that_is_not_an_ancestor_of_the_start_head_is_dropped(tmp_path, seeded):
    _, ports = _gate_ports()
    await _develop_with(ports, tmp_path, [_previous_run({"tests": G_OLD})])
    assert ports.workspace.ancestor_checks, "the candidate is asked about"
    assert seeded[0] == {}


async def test_a_git_error_on_a_candidate_drops_it_and_does_not_raise(tmp_path, seeded):
    _, ports = _gate_ports({"tests": "pytest", "lint": "ruff"})
    ports.workspace.ancestors.add(G_OTHER)
    ports.workspace.ancestor_errors.add(G_OLD)
    await _develop_with(ports, tmp_path, [_previous_run({"tests": G_OLD, "lint": G_OTHER})])
    assert seeded[0] == {"lint": G_OTHER}


async def test_a_name_that_is_no_longer_declared_is_dropped_before_the_ancestor_check(
    tmp_path, seeded
):
    _, ports = _gate_ports()
    ports.workspace.ancestors.add(G_OLD)
    await _develop_with(ports, tmp_path, [_previous_run({"gone": G_OLD})])
    assert ports.workspace.ancestor_checks == [] and seeded[0] == {}


async def test_a_green_gate_leaves_the_full_sha_the_fake_maps_on_the_run(tmp_path):
    runner, ports = _gate_ports()
    result = await _develop_with(ports, tmp_path, [])
    gate = runner.calls[0]["presubmit"]
    short = gate.green_heads["tests"]
    full = ports.workspace.full_sha(None, short)
    assert len(full) == 40 and full != short
    assert result["runs"][-1]["green_heads"] == {"tests": full}


async def test_a_head_git_cannot_resolve_is_not_persisted(tmp_path):
    runner, ports = _gate_ports()
    state, _ = building(ports)
    ports.workspace.unresolvable.update(f"head{n}" for n in range(1, 10))
    ports.workspace.unresolvable.add("base")
    result = await develop(state, Configuration(product_dir=tmp_path), ports)
    assert "green_heads" not in result["runs"][-1]


@pytest.mark.parametrize(
    "runs",
    [[], [_previous_run(None)], [_previous_run({"tests": G_OLD}, section="Developer: domain")]],
    ids=["no runs", "an older run without the field", "a run of another unit"],
)
async def test_without_a_seed_the_gate_starts_empty_and_no_form_is_kept_green(
    tmp_path, runs, seeded
):
    runner, ports = _gate_ports()
    ports.workspace.ancestors.add(G_OLD)
    result = await _develop_with(ports, tmp_path, runs)
    gate = runner.calls[0]["presubmit"]
    assert gate.last_forms and all(form.get("cause") != "kept_green" for form in gate.last_forms)
    assert all(form.get("cause") != "kept_green" for form in result["runs"][-1].get("forms", []))
    assert ports.workspace.ancestor_checks == [] and seeded[0] == {}
