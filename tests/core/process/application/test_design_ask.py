"""UI Designer asks the owner (GH-1357): the `ui_screens` check, `ask_patch` and the closed block
of UI Designer's and UI Lead's input, through the real nodes on the in-memory ports."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, get_args

import pytest
from pydantic import TypeAdapter, ValidationError

from agentic.core.process.application.design import design_review, ui_screens, ux_flow, ux_walk
from agentic.core.process.application.ports import Ports
from agentic.core.process.domain import rules
from agentic.core.process.domain.roles import PROMPTS_DIR, prompt_hash
from agentic.core.process.domain.task import (
    DesignQuestionRecord,
    MechanicalCause,
    TaskState,
    apply,
)
from agentic.shared.configuration import Configuration
from tests.fakes import (
    FakeDesignDirectionJudge,
    FakeDesignDirectionReader,
    RawResult,
    ScriptedRunner,
    design_draft,
    design_findings,
    memory_ports,
)

pytestmark = pytest.mark.anyio

COMMIT = "a" * 40
TEXT = "## Referencias\n- https://ref/a\n- https://ref/b"
CHOICE = "Layout of the list"


def option(letter: str, ref: str = "https://ref/a") -> dict[str, Any]:
    return {"letter": letter, "text": f"Option {letter}", "references": [ref], "bans_checked": True}


def asking(choice: str = CHOICE, ref: str = "https://ref/a") -> RawResult:
    return RawResult(
        {
            "markdown": "### Screens\n\nDrawn.",
            "design_question": {
                "choice": choice,
                "options": [option("A", ref), option("B", "https://ref/b")],
                "recommended": "A",
            },
        },
        0.1,
    )


def state(**more: Any) -> TaskState:
    base: dict[str, Any] = {
        "id": "GH-12",
        "title": "Home",
        "description": "d",
        "type": "feature",
        "sections": {"PM": "### Consolidated definition\n\nOk.", "UX Designer": "flow"},
        "design_direction": {"commit": COMMIT, "state": "ready"},
    }
    return {**base, **more}  # type: ignore[return-value]


def closed(number: int = 1, choice: str = CHOICE, **answer: Any) -> DesignQuestionRecord:
    return {  # type: ignore[typeddict-item]
        "number": number,
        "choice": choice,
        "options": [
            {"letter": "A", "text": "Dense", "references": ["https://ref/a"]},
            {"letter": "B", "text": "Cards", "references": ["https://ref/b"]},
        ],
        "recommended": "A",
        "asked_commit": "c" * 40,
        "answer": {
            "letter": "B",
            "text": "Cards",
            "closed_by": "letter",
            "runs": 1,
            **answer,
        },
    }


def open_question() -> DesignQuestionRecord:
    held = closed()
    del held["answer"]
    return held


def wired(
    judge: FakeDesignDirectionJudge | None = None, queue: list[RawResult] | None = None
) -> tuple[Ports, ScriptedRunner]:
    runner = ScriptedRunner()
    runner.queues = {"ui_designer": queue if queue is not None else [asking()]}
    judge = judge or FakeDesignDirectionJudge(
        keys={TEXT: frozenset({"a", "b"})}, key_map={"https://ref/a": "a", "https://ref/b": "b"}
    )
    ports = replace(
        memory_ports(runner),
        design_direction_reader=FakeDesignDirectionReader({COMMIT: (TEXT, ("m.png",))}),
        design_direction_judge=judge,
    )
    return ports, runner


async def test_a_question_with_known_references_is_recorded_at_the_direction_commit(tmp_path):
    ports, runner = wired()
    patch = await ui_screens(state(), Configuration(product_dir=tmp_path), ports)
    [question] = patch["design_questions"]
    assert question["number"] == 1 and question["choice"] == CHOICE
    assert question["asked_commit"] == COMMIT and question["recommended"] == "A"
    assert question["options"][0] == {
        "letter": "A",
        "text": "Option A",
        "references": ["https://ref/a"],
    }
    assert "bans_checked" not in question["options"][0]


async def test_a_draft_without_a_question_runs_as_it_did(tmp_path):
    ports, runner = wired(queue=[design_draft()])
    patch = await ui_screens(state(), Configuration(product_dir=tmp_path), ports)
    assert "design_questions" not in patch


async def test_the_direction_is_read_once_with_its_moodboard_for_the_check(tmp_path):
    judge = FakeDesignDirectionJudge(
        keys={TEXT: frozenset({"a", "b"})}, key_map={"https://ref/a": "a", "https://ref/b": "b"}
    )
    ports, _ = wired(judge)
    await ui_screens(state(), Configuration(product_dir=tmp_path), ports)
    assert ports.design_direction_reader.calls == [COMMIT]  # type: ignore[union-attr]
    assert judge.reference_keys_calls == [(TEXT, ("m.png",))]


async def test_a_reference_outside_referencias_is_refused_and_nothing_is_stored(tmp_path):
    ports, runner = wired(queue=[asking(ref="https://other")] * 3)
    patch = await ui_screens(state(), Configuration(product_dir=tmp_path), ports)
    assert "design_questions" not in patch
    assert patch["escalation_class"] == "failure"
    assert any("design_reference_unknown" in str(f) for f in patch["failures"])


async def test_a_refused_draft_is_retried_and_the_corrected_one_is_recorded(tmp_path):
    ports, runner = wired(queue=[asking(ref="https://other"), asking()])
    patch = await ui_screens(state(), Configuration(product_dir=tmp_path), ports)
    assert patch["design_questions"][0]["choice"] == CHOICE
    assert "design_reference_unknown" in runner.prompts("ui_designer")[1]


@pytest.mark.parametrize("record", [None, {"commit": COMMIT, "state": "incomplete"}])
async def test_no_ready_recorded_direction_refuses_and_stores_no_question(tmp_path, record):
    ports, _ = wired(queue=[asking()] * 3)
    base = state()
    if record is None:
        del base["design_direction"]
    else:
        base["design_direction"] = record  # type: ignore[typeddict-item]
    patch = await ui_screens(base, Configuration(product_dir=tmp_path), ports)
    assert "design_questions" not in patch and patch["escalation_class"] == "failure"
    assert any("no ready design direction recorded" in str(f) for f in patch["failures"])


async def test_no_judge_refuses_and_stores_no_question(tmp_path):
    ports, _ = wired(queue=[asking()] * 3)
    ports = replace(ports, design_direction_judge=None)
    patch = await ui_screens(state(), Configuration(product_dir=tmp_path), ports)
    assert "design_questions" not in patch and patch["escalation_class"] == "failure"
    assert any("cannot be read" in str(f) for f in patch["failures"])


@pytest.mark.parametrize(
    "answer",
    [{}, {"letter": None, "text": None, "closed_by": "owner_rule"}],
    ids=["letter", "rule"],
)
async def test_a_closed_choice_re_asked_is_refused_whatever_the_commit(tmp_path, answer):
    """Three refused drafts end as a `failure` pause carrying the rule, with no `design_cause`."""
    ports, _ = wired(queue=[asking(choice="  LAYOUT of the   list")] * 3)
    held = state(design_questions=[closed(**answer)])
    patch = await ui_screens(held, Configuration(product_dir=tmp_path), ports)
    assert patch["escalation_class"] == "failure"
    assert "design_cause" not in patch and "design_questions" not in patch
    assert patch["failures"][-1]["rule"] == "design_question_closed"
    assert "Design 1" in str(patch["failures"][-1])
    # A format failure the poller retakes by rule, never a mechanical cause of its own.
    after = apply(held, patch)
    assert rules.auto_resumable(after) == "check"
    assert "check" not in get_args(MechanicalCause)
    assert not any("cause" in entry for entry in patch["pause_log"])


async def test_a_paraphrase_of_a_closed_choice_is_not_caught(tmp_path):
    """Known risk: only the closed block and the prompt guard against a reworded choice."""
    ports, _ = wired(queue=[asking(choice="How should the list be laid out")])
    patch = await ui_screens(
        state(design_questions=[closed()]), Configuration(product_dir=tmp_path), ports
    )
    assert [q["number"] for q in patch["design_questions"]] == [1, 2]


# -- the closed-questions block --------------------------------------------------------------

BLOCK = (
    "Closed design questions (do not ask them again):\n"
    "Design 1 - Layout of the list: B, Cards (cite as: Design 1)"
)


async def test_the_closed_block_reaches_ui_designer_and_ui_lead_only(tmp_path):
    cfg = Configuration(product_dir=tmp_path)
    held = state(design_questions=[closed()])
    seen: dict[str, str] = {}
    for slug, node, queue in [
        ("ux_designer", ux_flow, [design_draft()]),
        ("ux_lead", ux_walk, [design_findings("approved")]),
        ("ui_designer", ui_screens, [design_draft()]),
        ("ui_lead", design_review, [design_findings("approved")]),
    ]:
        ports, runner = wired()
        runner.queues = {slug: queue}
        await node(held, cfg, ports)
        seen[slug] = runner.prompts(slug)[0]
    assert BLOCK in seen["ui_designer"] and BLOCK in seen["ui_lead"]
    assert "Closed design questions" not in seen["ux_designer"] + seen["ux_lead"]


async def test_with_no_closed_question_every_design_prompt_is_what_it_was(tmp_path):
    cfg = Configuration(product_dir=tmp_path)
    for slug, node, queue in [
        ("ux_designer", ux_flow, [design_draft()]),
        ("ux_lead", ux_walk, [design_findings("approved")]),
        ("ui_designer", ui_screens, [design_draft()]),
        ("ui_lead", design_review, [design_findings("approved")]),
    ]:
        prompts = []
        for held in (state(), state(design_questions=[open_question()])):
            ports, runner = wired()
            runner.queues = {slug: list(queue)}
            await node(held, cfg, ports)
            prompts.append(runner.prompts(slug)[0])
        assert prompts[0] == prompts[1]
        assert "Closed design questions" not in prompts[0] and "cite as:" not in prompts[0]


_BASE = (
    "## Original request\n\nHome\n\nd\n\n## PM\n\n### Consolidated definition\n\nOk."
    "\n\n## UX Designer\n\nflow"
)
_DIRECTION = (
    "\n\nThe owner's design direction follows. It takes precedence over the system's design "
    "standards wherever they conflict.\n\n## Referencias\n- https://ref/a\n- https://ref/b"
)


@pytest.mark.parametrize(
    ("with_direction", "expected"),
    [(False, _BASE), (True, _BASE + _DIRECTION)],
    ids=["no direction recorded", "ui task with no closed question"],
)
@pytest.mark.parametrize(
    ("slug", "node", "queue"),
    [
        ("ui_designer", ui_screens, [design_draft()]),
        ("ui_lead", design_review, [design_findings("approved")]),
    ],
)
async def test_the_prompt_of_ui_designer_and_ui_lead_is_the_bytes_it_was_before_cite_as(
    tmp_path, slug, node, queue, with_direction, expected
):
    """The expected strings were captured by running the same scenario at `481208a0`, before
    the closed block took its `cite as:` suffix; with nothing closed no byte of them may change."""
    held = state()
    if not with_direction:
        del held["design_direction"]
    ports, runner = wired()
    runner.queues = {slug: list(queue)}
    await node(held, Configuration(product_dir=tmp_path), ports)
    assert runner.prompts(slug)[0] == expected


async def test_the_recorded_question_validates_as_the_task_record_with_its_values(tmp_path):
    ports, _ = wired()
    patch = await ui_screens(state(), Configuration(product_dir=tmp_path), ports)
    [question] = patch["design_questions"]
    record = TypeAdapter(DesignQuestionRecord).validate_python(question, strict=True)
    assert record["number"] == 1 and record["asked_commit"] == COMMIT
    assert [o["letter"] for o in record["options"]] == ["A", "B"]
    assert record["recommended"] in {"A", "B"}
    with pytest.raises(ValidationError):  # the record's literals are checked, not only its keys
        TypeAdapter(DesignQuestionRecord).validate_python({**question, "recommended": "D"})
    assert set(question) == {"number", "choice", "options", "recommended", "asked_commit"}
    assert set(question["options"][0]) == {"letter", "text", "references"}


def test_ux_designer_keeps_its_plain_schema_and_ui_designer_has_the_question_field():
    from agentic.core.process.domain.roles import UI_DESIGNER, UX_DESIGNER
    from agentic.core.process.domain.schemas import DesignDraft

    assert UX_DESIGNER.schema is DesignDraft
    assert "design_question" not in UX_DESIGNER.schema.model_fields
    assert "design_question" in UI_DESIGNER.schema.model_fields


def test_ux_designer_prompt_is_byte_for_byte_what_it_was():
    """The hash of `ux_designer.md` as GH-1357 found it: changing the prompt is a deliberate act."""
    raw = (PROMPTS_DIR / "ux_designer.md").read_text(encoding="utf-8")
    assert prompt_hash(raw) == "49c262a4"
