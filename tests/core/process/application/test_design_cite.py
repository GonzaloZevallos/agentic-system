"""UI Lead cites the line of the direction it returns on (GH-1354 part 5): the `direction_cite`
check wired into `design_review` and `ui_lead_final`, with the real `DomainDesignDirectionJudge`,
on the in-memory ports."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agentic.core.knowledge.adapters.design_direction_judge import DomainDesignDirectionJudge
from agentic.core.process.application import final_validation as node
from agentic.core.process.application.design import design_review, ux_walk
from agentic.core.process.application.ports import Ports
from agentic.core.process.domain.design import Capture, Design
from agentic.core.process.domain.task import DesignQuestionRecord, TaskState
from agentic.shared.configuration import Configuration
from tests.fakes import (
    FakeDesignDirectionReader,
    MemoryWorkspace,
    RawResult,
    ScriptedRunner,
    design_findings,
    memory_ports,
)
from tests.fakes import final_validation as final_verdict

pytestmark = pytest.mark.anyio

COMMIT = "a" * 40
FULL = "b" * 40
BAN = "- No gradients on any surface"
TEXT = (
    "## Concepto\nwarm paper\n\n## Referencias\n- https://ref/a\n\n"
    f"## Tokens\n- radius: 4px\n\n## Prohibidos\n{BAN}\n"
)
IMAGE = "docs/design/home.png"


def state(**more: Any) -> TaskState:
    base: dict[str, Any] = {
        "id": "GH-12",
        "title": "Home",
        "description": "d",
        "type": "feature",
        "sections": {"PM": "### Consolidated definition\n\nOk.", "UX Designer": "flow"},
        "design_direction": {"commit": COMMIT, "state": "ready"},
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
    return {**base, **more}  # type: ignore[return-value]


def closed_radius() -> DesignQuestionRecord:
    return {  # type: ignore[typeddict-item]
        "number": 1,
        "choice": "Radius of the cards",
        "options": [
            {"letter": "A", "text": "4px", "references": ["https://ref/a"]},
            {"letter": "B", "text": "12px", "references": ["https://ref/a"]},
        ],
        "recommended": "A",
        "asked_commit": "c" * 40,
        "answer": {"letter": "B", "text": "12px", "closed_by": "letter", "runs": 1},
    }


def item(cites: str = BAN, criterion: str = "direction", **over: Any) -> dict[str, Any]:
    return {
        "kind": "blocking",
        "step": "Home",
        "text": "the card is drawn with a gradient",
        "criterion": criterion,
        "cites": cites,
        **over,
    }


def returned(*items: dict[str, Any]) -> RawResult:
    return design_findings("returned", items=list(items))


def wired(runner: ScriptedRunner, text: str | None = TEXT) -> Ports:
    reader = None if text is None else FakeDesignDirectionReader({COMMIT: (text, ())})
    return replace(
        memory_ports(runner),
        design_direction_reader=reader,
        design_direction_judge=DomainDesignDirectionJudge(),
    )


async def review(held: TaskState, runner: ScriptedRunner, tmp_path: Path, text: str | None = TEXT):
    patch = await design_review(held, Configuration(product_dir=tmp_path), wired(runner, text))
    return patch


async def test_a_banned_pattern_is_returned_with_the_ban_line_and_the_item_keeps_it(tmp_path):
    runner = ScriptedRunner(ui_lead=[returned(item())])
    patch = await review(state(), runner, tmp_path)
    assert runner.slugs == ["ui_lead"]
    assert patch["design_items"] == [
        {
            "role_slug": "ui_lead",
            "kind": "blocking",
            "step": "Home",
            "text": "the card is drawn with a gradient",
            "criterion": "direction",
            "cites": BAN,
        }
    ]


async def test_a_cite_that_is_not_in_the_direction_is_refused_and_the_retry_is_recorded(tmp_path):
    runner = ScriptedRunner(ui_lead=[returned(item("- No shadows")), returned(item())])
    patch = await review(state(), runner, tmp_path)
    assert runner.slugs == ["ui_lead", "ui_lead"]
    assert "direction_cite" in runner.prompts("ui_lead")[1]
    assert [i["cites"] for i in patch["design_items"]] == [BAN]


async def test_the_owners_new_radius_is_cited_by_its_token_on_the_first_attempt(tmp_path):
    held = state(design_questions=[closed_radius()])
    runner = ScriptedRunner(ui_lead=[returned(item("Design 1", text="radius is 4px"))])
    patch = await review(held, runner, tmp_path)
    assert runner.slugs == ["ui_lead"]
    assert patch["design_items"][0]["cites"] == "Design 1"


async def test_with_no_direction_a_direction_item_is_refused_and_other_passes(tmp_path):
    runner = ScriptedRunner(ui_lead=[returned(item()), returned(item("", criterion="other"))])
    held = state()
    del held["design_direction"]
    patch = await review(held, runner, tmp_path, text=None)
    assert "criterion: other" in runner.prompts("ui_lead")[1]
    assert runner.slugs == ["ui_lead", "ui_lead"]
    assert patch["design_items"] == [
        {
            "role_slug": "ui_lead",
            "kind": "blocking",
            "step": "Home",
            "text": "the card is drawn with a gradient",
        }
    ]


async def test_ux_lead_is_not_checked_and_records_its_items_as_before(tmp_path):
    runner = ScriptedRunner(
        ux_lead=[
            design_findings(
                "returned", items=[{"kind": "blocking", "step": "Pay", "text": "no button"}]
            )
        ]
    )
    patch = await ux_walk(state(), Configuration(product_dir=tmp_path), wired(runner))
    assert runner.slugs == ["ux_lead"]
    assert patch["design_items"] == [
        {"role_slug": "ux_lead", "kind": "blocking", "step": "Pay", "text": "no button"}
    ]


# -- ui_lead_final ---------------------------------------------------------------------------


class Workspace(MemoryWorkspace):
    def __init__(self) -> None:
        super().__init__()
        self.touched = ("web/home.tsx",)

    def full_head(self, path: Path) -> str:
        return FULL


def design() -> Design:
    return Design(
        prototype="docs/design",
        entry="home.png",
        sample_app="run app",
        compare="uv run compare",
        captures=(Capture(image=IMAGE, screen="Home", paths=("web/home*",)),),
    )


def final_lead(
    items: list[dict[str, Any]],
    checks: list[dict[str, Any]] | None = None,
) -> RawResult:
    raw = design_findings("approved", items=items)
    data = {**raw.structured_output, "drawing_checks": checks or [], "departures": []}
    return replace(raw, structured_output=data)


MATCHES = {
    "subject": "screen",
    "ref": IMAGE,
    "verdict": "matches",
    "drawing": IMAGE,
    "element": "x",
}
DEPARTS = {**MATCHES, "verdict": "departs"}


async def final(
    held: TaskState,
    ui: list[RawResult],
    tmp_path: Path,
    block: Design | None,
    text: str | None = None,
):
    runner = ScriptedRunner(
        ux_lead_final=[final_lead([])], ui_lead_final=ui, pm_final=[final_verdict("approved")]
    )
    ports = replace(wired(runner, text), workspace=Workspace())
    ports.stack.declared_design = block  # type: ignore[attr-defined]
    patch = await node.final_validation(
        held,
        Configuration(product_dir=tmp_path),
        ports,
        checkout=ports.workspace.task_checkout(held["id"]),
    )
    return patch, runner


def bare() -> TaskState:
    held = state()
    del held["design_direction"]
    return held


@pytest.mark.parametrize("block", [design(), None], ids=["captures", "no design block"])
async def test_final_with_no_direction_and_no_picks_refuses_a_direction_item(tmp_path, block):
    checks = [MATCHES] if block is not None else []
    ui = [final_lead([item()], checks), final_lead([item("", criterion="other")], checks)]
    patch, runner = await final(bare(), ui, tmp_path, block)
    assert runner.slugs.count("ui_lead_final") == 2
    assert "direction_cite" in runner.prompts("ui_lead_final")[1]
    assert "criterion: other" in runner.prompts("ui_lead_final")[1]
    assert "pm_final" in runner.slugs
    assert [r["role_slug"] for r in patch["design_items"]] == ["ui_lead_final"]
    assert "cites" not in patch["design_items"][0]


async def test_final_records_the_cited_item_with_its_criterion_and_cites(tmp_path):
    ui = [final_lead([item()], [MATCHES])]
    patch, runner = await final(state(), ui, tmp_path, design(), text=TEXT)
    assert runner.slugs.count("ui_lead_final") == 1
    [record] = patch["design_items"]
    assert (record["step"], record["criterion"], record["cites"]) == ("final", "direction", BAN)
    assert "cite as:" not in runner.prompts("ui_lead_final")[0]


async def test_final_receives_the_closed_picks_after_the_direction(tmp_path):
    held = state(design_questions=[closed_radius()])
    ui = [final_lead([item("Design 1")], [MATCHES])]
    _, runner = await final(held, ui, tmp_path, design(), text=TEXT)
    prompt = runner.prompts("ui_lead_final")[0]
    assert runner.slugs.count("ui_lead_final") == 1
    assert prompt.index("## Prohibidos") < prompt.index("Design 1 - Radius of the cards")
    assert "(cite as: Design 1)" in prompt
    assert "Closed design questions" not in runner.prompts("ux_lead_final")[0]


async def test_final_drawing_check_refuses_first_then_the_cite_then_it_approves(tmp_path):
    ui = [
        final_lead([item("- No shadows")], [DEPARTS]),  # a departure nobody raised
        final_lead([item("- No shadows")], [MATCHES]),
        final_lead([item()], [MATCHES]),
    ]
    patch, runner = await final(state(), ui, tmp_path, design(), text=TEXT)
    prompts = runner.prompts("ui_lead_final")
    assert runner.slugs.count("ui_lead_final") == 3
    assert "direction_cite" not in prompts[1] and "direction_cite" in prompts[2]
    assert [r["cites"] for r in patch["design_items"]] == [BAN]


async def test_final_with_a_single_block_keeps_its_input_bytes(tmp_path):
    ui = [final_lead([], [MATCHES])]
    _, runner = await final(state(), ui, tmp_path, design(), text=TEXT)
    prompt = runner.prompts("ui_lead_final")[0]
    assert prompt.endswith(
        f"\n\nThe owner's design direction follows. It takes precedence over "
        f"the system's design standards wherever they conflict.\n\n{TEXT}"
    )


# -- the prompts -----------------------------------------------------------------------------

PROMPT_HASHES = {
    "ux_lead": "92993775",  # untouched by GH-1354 part 5
    "ux_lead_final": "31df710f",  # untouched by GH-1354 part 5
    "ui_lead": "9a36591c",
    "ui_lead_final": "ccbf81c4",
}


@pytest.mark.parametrize("slug", PROMPT_HASHES)
def test_the_prompt_bytes_are_pinned(slug):
    from agentic.core.process.domain.roles import PROMPTS_DIR, prompt_hash

    raw = (PROMPTS_DIR / f"{slug}.md").read_text(encoding="utf-8")
    assert prompt_hash(raw) == PROMPT_HASHES[slug]


@pytest.mark.parametrize("slug", ["ui_lead", "ui_lead_final"])
def test_the_ui_prompts_hold_the_precedence_in_order_and_never_an_adr_number(slug):
    from agentic.core.process.domain.roles import PROMPTS_DIR

    raw = (PROMPTS_DIR / f"{slug}.md").read_text(encoding="utf-8")
    flat = " ".join(raw.split())
    order = [
        "a live `D-` rule",
        "the approved drawing",
        "this task's picks",
        "`DESIGN_STANDARDS.md`",
    ]
    assert [flat.index(tier) for tier in order] == sorted(flat.index(tier) for tier in order)
    assert "`criterion`" in raw and "cite as:" in raw and "Prohibidos" in raw and "Tokens" in raw
    assert "ADR-" not in raw
