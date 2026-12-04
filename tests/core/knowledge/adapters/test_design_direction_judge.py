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


BOARD = ("a.png", "dir/b.png")
REFS = (
    "- https://Example.com/a/#top\n- ./a.png\n- https://example.com/x/\n"
    "- https://example.com/y#frag\n- dir/b.png — note\n"
)


@pytest.mark.parametrize(
    "ref",
    [
        "https://Example.com/a/#top",
        "./a.png",
        "https://example.com/x/",
        "https://example.com/y#frag",
    ],
)
def test_key_of_a_bare_reference_is_the_key_its_referencias_line_gives(ref):
    line_key = design_direction.reference_key(f"- {ref}", BOARD)
    assert line_key is not None
    assert DomainDesignDirectionJudge().key_of(ref, BOARD) == line_key


@pytest.mark.parametrize(
    "ref",
    ["https://example.com/a\n- https://example.com/b", "a.png\r", "a.png — note", "ghost.png", ""],
    ids=["multi-line", "carriage-return", "with-note", "not-in-moodboard", "empty"],
)
def test_key_of_a_reference_that_is_not_one_line_entry_is_none(ref):
    assert DomainDesignDirectionJudge().key_of(ref, BOARD) is None


def test_reference_keys_are_the_domain_functions_on_the_same_text():
    text = f"## Referencias\n{REFS}## Tokens\nx\n"
    judge = DomainDesignDirectionJudge()
    assert judge.reference_keys(text, BOARD) == design_direction.reference_keys(text, BOARD)
    assert judge.reference_keys(text, BOARD) == {
        "https://example.com/a",
        "a.png",
        "https://example.com/x",
        "https://example.com/y",
        "dir/b.png",
    }
    assert judge.reference_keys(None, BOARD) == frozenset()


def test_cited_is_the_rule_of_knowledge_with_no_text_meaning_no_lines():
    judge = DomainDesignDirectionJudge()
    assert judge.cited(READY, "- No pills.", ())
    assert judge.cited(None, "Design 1 ", {"Design 1"})
    assert not judge.cited(None, "No pills.", ())
    assert not judge.cited(READY, "No squares.", {"Design 1"})
