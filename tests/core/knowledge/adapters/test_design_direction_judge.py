"""`DomainDesignDirectionJudge` maps `design_direction.state` to the verdict Process acts on."""

from __future__ import annotations

import pytest

from agentic.core.knowledge.adapters.design_direction_judge import DomainDesignDirectionJudge
from agentic.core.knowledge.domain import design_direction
from agentic.core.process.domain.task import DirectionVerdict

READY = (
    "## Concepto\nQuiet and warm.\n"
    "## Referencias\n- https://example.com/a — the palette\n"
    "## Tokens\nradius 4\n"
    "## Prohibidos\nNo pills.\n"
)
PARTIAL = "## Concepto\nQuiet and warm.\n## Tokens\nradius 4\n## Prohibidos\n<!-- later -->\n"
UNFILLED = ("Referencias", "Prohibidos")


@pytest.mark.parametrize(
    ("text", "verdict"),
    [
        (None, DirectionVerdict("absent", design_direction.REQUIRED)),
        ("", DirectionVerdict("incomplete", design_direction.REQUIRED)),
        (PARTIAL, DirectionVerdict("incomplete", UNFILLED)),
        (READY, DirectionVerdict("ready", ())),
    ],
    ids=["absent", "empty-file-is-incomplete", "incomplete-keeps-its-headings", "ready"],
)
def test_each_state_of_the_direction_is_one_verdict_with_its_unfilled_copied(text, verdict):
    assert DomainDesignDirectionJudge().judge(text, ()) == verdict


def test_a_moodboard_entry_fills_the_references_the_judge_is_given():
    text = READY.replace("https://example.com/a", "a.png")
    judge = DomainDesignDirectionJudge()
    assert judge.judge(text, ("a.png",)).state == "ready"
    assert judge.judge(text, ()).unfilled == ("Referencias",)
