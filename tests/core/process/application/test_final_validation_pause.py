"""A final lead that returns no output (cap, usage limit, failure) ends `final_validation` with
its real pause reason, through `verifiers.verify` and the real verifiers (GH-1638)."""

from __future__ import annotations

from typing import Any

import pytest

from agentic.core.process.application.copy import copy_review
from agentic.core.process.application.final_validation import final_validation
from agentic.core.process.application.ports import AttemptFailed, Ports
from agentic.core.process.application.verifiers import verify
from agentic.core.process.domain import rules
from agentic.core.process.domain.design import Design
from agentic.core.process.domain.roles import (
    PM_FINAL,
    TECH_WRITER_REVIEW,
    UI_LEAD_FINAL,
    UX_LEAD_FINAL,
)
from agentic.core.process.domain.task import WAITING_ON_HUMAN, TaskState, apply
from agentic.shared.configuration import Configuration
from tests.fakes import (
    MemorySampleApp,
    MemoryStack,
    MemoryWorkspace,
    ScriptedRunner,
    design_findings,
    memory_ports,
)

pytestmark = pytest.mark.anyio

HEAD = "a" * 40
CFG = Configuration(product_dir=MemoryWorkspace.ROOT)
ESTIMATE_USD = 5.0
APP = Design(prototype="docs/design", entry="home.png", sample_app="run app", compare=None)
NO_APP = Design(prototype="docs/design", entry="home.png", sample_app=None, compare=None)


class Workspace(MemoryWorkspace):
    def full_head(self, path):
        return HEAD


def state_of(**more: Any) -> TaskState:
    """A UI feature with its one subtask approved and `final_validation` due."""
    state: Any = {
        "id": "GH-1",
        "title": "Home",
        "description": "d",
        "type": "feature",
        "task_head": HEAD,
        "flags": {"touches_ui": True},
        "full_checks": {"head": HEAD, "passed": True, "version": 1},
        "sections": {"PM": "### Consolidated definition\n\nOk."},
        "runs": [
            {
                "role": "Tech Lead",
                "section": rules.review_section("s0"),
                "version": 1,
                "cost_usd": 1,
            }
        ],
        "subtasks": {
            "s0": {
                "id": "s0",
                "title": "s0",
                "brief": "b",
                "seams": [],
                "depends_on": [],
                "status": "approved",
                "reviewed_head": HEAD,
                "reason": "",
            }
        },
    }
    return {**state, **more}


def at_estimate_cap() -> dict[str, Any]:
    return {
        "estimate": {"cost_usd": ESTIMATE_USD, "files": 2},
        "cost_usd": rules.estimate_cap(ESTIMATE_USD),
    }


def ports_of(runner: ScriptedRunner, design: Design | None = None, app: str | None = None) -> Ports:
    return memory_ports(
        runner,
        workspace=Workspace(),
        stack=MemoryStack(design=design),
        sample_app=MemorySampleApp(app),
    )


async def run_verifiers(state: TaskState, ports: Ports, cfg: Configuration = CFG) -> TaskState:
    return await verify(
        state,
        cfg,
        ports,
        {
            "final_validation": lambda s, c: final_validation(s, cfg, ports, checkout=c),
            "copy_review": lambda s, c: copy_review(s, cfg, ports, checkout=c),
        },
    )


def kinds(patch: TaskState) -> list[str]:
    return [entry["kind"] for entry in patch["pause_log"]]


# reason -> (what the state holds, the flat cap, the runner's attempts, the escalation class)
PAUSES: dict[str, tuple[dict[str, Any], float, list[Exception], str]] = {
    "estimate_cap": (at_estimate_cap(), 250.0, [], "estimate"),
    "flat_task_cap": ({"cost_usd": 5.0}, 5.0, [], "cap"),
    "usage_limit": (
        {},
        250.0,
        [AttemptFailed("usage limit reached", reason="account_limit")],
        "failure",
    ),
    "failure": ({}, 250.0, [AttemptFailed("the harness broke")] * 2, "failure"),
}
# condition -> (the product's design block, what the sample app answers on start)
CONDITIONS: dict[str, tuple[Design | None, str | None]] = {
    "no_design_block": (None, None),
    "no_sample_app": (NO_APP, None),
    "app_refused": (APP, "port already in use"),
}


@pytest.mark.parametrize("condition", CONDITIONS)
@pytest.mark.parametrize("pause", PAUSES)
async def test_a_ux_lead_that_pauses_ends_the_pass_with_its_reason(pause, condition):
    over, cap, attempts, cls = PAUSES[pause]
    design, app = CONDITIONS[condition]
    runner = ScriptedRunner(ux_lead_final=list(attempts))
    cfg = Configuration(product_dir=MemoryWorkspace.ROOT, task_max_budget_usd=cap)
    state = state_of(**over)

    patch = await run_verifiers(state, ports_of(runner, design, app), cfg)

    after = apply(state, patch)
    assert after["status"] == WAITING_ON_HUMAN
    assert patch["escalation_class"] == cls
    assert UX_LEAD_FINAL.name in patch["escalated"]
    assert ("proposed_estimate" in patch) == (cls == "estimate")
    assert runner.slugs == [UX_LEAD_FINAL.slug] * len(attempts)
    assert sorted(kinds(patch)) == ["escalation"] + ["failure"] * len(attempts)
    if pause == "usage_limit":
        assert "account_limit" in [entry.get("value") for entry in patch["pause_log"]]
    assert UX_LEAD_FINAL.name not in after["sections"]
    assert PM_FINAL.name not in after["sections"]
    assert not patch.get("pending_close_docs")
    assert rules.final_validation_due(after)


async def test_a_ui_lead_that_pauses_keeps_the_ux_lead_delivery_and_skips_pm():
    item = {"kind": "observation", "step": "Home", "text": "tight spacing"}
    runner = ScriptedRunner(
        ux_lead_final=[design_findings("approved", items=[item], cost=0.3)],
        ui_lead_final=[AttemptFailed("the harness broke")] * 2,
    )
    state = state_of()

    patch = await run_verifiers(state, ports_of(runner))

    after = apply(state, patch)
    assert runner.slugs == [UX_LEAD_FINAL.slug] + [UI_LEAD_FINAL.slug] * 2
    assert after["status"] == WAITING_ON_HUMAN
    assert patch["escalation_class"] == "failure"
    assert UI_LEAD_FINAL.name in patch["escalated"]
    assert UX_LEAD_FINAL.name in after["sections"]
    assert [run["role"] for run in patch["runs"]] == [UX_LEAD_FINAL.name]
    assert patch["cost_usd"] == pytest.approx(0.3)
    assert patch["design_items"] == [{"role_slug": UX_LEAD_FINAL.slug, **item, "step": "final"}]
    assert PM_FINAL.name not in after["sections"]
    assert patch["close_docs"] is None
    assert not patch.get("pending_close_docs")
    assert rules.final_validation_due(after)


async def test_a_ux_lead_pause_with_the_app_up_stops_it_and_runs_nobody_else():
    runner = ScriptedRunner(ux_lead_final=[AttemptFailed("the harness broke")] * 2)
    app = MemorySampleApp()
    ports = memory_ports(
        runner, workspace=Workspace(), stack=MemoryStack(design=APP), sample_app=app
    )

    patch = await run_verifiers(state_of(), ports)

    assert patch["escalation_class"] == "failure"
    assert len(app.started) == 1
    assert app.stopped == [app.result]
    assert runner.slugs == [UX_LEAD_FINAL.slug] * 2


async def test_two_verifiers_at_the_estimate_cap_show_the_tech_writer_text_first_in_order():
    """The GH-2140 incident: `copy_review` and `final_validation` are both due at the cap."""
    runner = ScriptedRunner()
    state = state_of(flags={"touches_ui": True, "touches_copy": True}, **at_estimate_cap())

    patch = await run_verifiers(state, ports_of(runner))

    after = apply(state, patch)
    assert after["status"] == WAITING_ON_HUMAN
    assert patch["escalation_class"] == "estimate"
    # `rules.combined_return` takes the first escalation in `VERIFIER_ORDER`.
    assert TECH_WRITER_REVIEW.name in patch["escalated"]
    assert kinds(patch) == ["escalation", "escalation"]
    assert runner.slugs == []
    assert rules.copy_review_due(after)
    assert rules.final_validation_due(after)
