"""The design question node (GH-1357): no role, no model; it pauses the owner on an open question
and does nothing without one."""

from typing import Any, cast

import pytest

from agentic.core.process.application import design_question
from agentic.core.process.domain import escalation_prompts, rules
from agentic.core.process.domain.task import TaskState
from agentic.shared.configuration import Configuration
from tests.fakes import memory_ports

pytestmark = pytest.mark.anyio

OPTIONS: Any = [
    {"letter": "A", "text": "Dense\ntable <!--x-->", "references": ["r1", "r2"]},
    {"letter": "B", "text": "Cards", "references": []},
]


def question(number: int = 1, **more: Any) -> Any:
    return {
        "number": number,
        "choice": "layout {{x",
        "options": OPTIONS,
        "recommended": "A",
        "asked_commit": None,
        **more,
    }


@pytest.fixture
def cfg(tmp_path):
    return Configuration(product_dir=tmp_path)


async def run(cfg, *questions: Any):
    state = cast(TaskState, {"id": "GH-12", "design_questions": list(questions)})
    return await design_question.design_question(state, cfg, memory_ports())


@pytest.mark.parametrize(
    "questions",
    [[], [question(answer={"letter": "A", "text": "x", "closed_by": "letter", "runs": 1})]],
    ids=["none", "only answered"],
)
async def test_without_an_open_question_the_node_returns_nothing(cfg, questions):
    assert await run(cfg, *questions) == {}


async def test_an_open_question_escalates_with_its_choice_letters_references_and_form(cfg):
    patch = await run(cfg, question(3))

    assert patch["escalation_class"] == "questions"
    assert patch["design_cause"] == "design_option"
    assert not patch.get("questions_for_human")
    reason = patch["escalated"]
    assert "Design question 3: layout x" in reason
    assert "A: Dense table x (references: r1, r2)" in reason
    assert "B: Cards" in reason and "Recommended: A" in reason and "`Design 3: <letter>`" in reason
    assert not any(marker in reason for marker in ("<!--", "-->", "{{"))
    assert escalation_prompts.DESIGN_OPTION_MALFORMED not in reason
    assert patch["pause_log"][-1]["design_cause"] == "design_option"
    assert rules.pause_kind(patch["pause_log"]) == "human"


async def test_a_malformed_question_appends_the_hint(cfg):
    patch = await run(cfg, question(malformed=True))

    assert patch["escalated"].endswith(escalation_prompts.DESIGN_OPTION_MALFORMED)


async def test_the_first_open_question_is_the_one_asked(cfg):
    answered = question(1, answer={"letter": "A", "text": "x", "closed_by": "letter", "runs": 1})

    patch = await run(cfg, answered, question(2))

    assert "Design question 2:" in patch["escalated"]
