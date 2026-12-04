"""The design question node (GH-1357): UI Designer put a choice to the owner, and the task
pauses until the owner answers `Design <n>: <letter>` on the issue. No role and no model runs
here, and `questions_for_human` stays empty: the answer is a letter, not a `Decision:`.

The only module that builds a `design_option` or `design_cap` escalation
(`rules.design_option_cause` picks). It acts only on an open question
(`design_answer.open_question`); with none it returns `{}`, so a stray route here is harmless.
Every re-escalation spends a round, a bare resume and a malformed reply included: a bare resume
asks the same question again."""

from __future__ import annotations

from typing import Any

from agentic.shared.configuration import Configuration

from ..domain import design_answer, escalation_prompts, rules
from ..domain.task import DesignQuestionRecord, TaskState
from .ports import Ports

_DELIMITERS = ("<!--", "-->", "{{")


def _flat(text: str) -> str:
    """`text` on one line with no marker delimiters, so owner-facing text cannot forge one."""
    flat = " ".join(text.split())
    for delimiter in _DELIMITERS:
        flat = flat.replace(delimiter, "")
    return flat


def _reason(question: DesignQuestionRecord) -> str:
    n = question["number"]
    lines = [f"Design question {n}: {_flat(question['choice'])}"]
    for option in question["options"]:
        line = f"{option['letter']}: {_flat(option['text'])}"
        if references := [_flat(r) for r in option["references"]]:
            line += f" (references: {', '.join(references)})"
        lines.append(line)
    lines.append(f"Recommended: {question['recommended']}")
    lines.append(f"Answer with `{design_answer.token(n)}: <letter>`.")
    if question.get("malformed"):
        lines.append(escalation_prompts.DESIGN_OPTION_MALFORMED)
    return "\n".join(lines)


async def design_question(state: TaskState, cfg: Configuration, ports: Ports) -> dict[str, Any]:
    question = design_answer.open_question(state)
    if question is None:
        return {}
    escalation = rules.escalation(
        "questions", _reason(question), design_cause=rules.design_option_cause(state)
    )
    return rules.logged(dict(escalation), at=ports.now())
