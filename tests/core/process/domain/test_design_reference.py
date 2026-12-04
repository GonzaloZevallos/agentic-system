"""A design option may cite only what the direction's Referencias holds (GH-1357 part 1)."""

import ast
from pathlib import Path

import pytest

from agentic.core.process.domain import design_reference
from agentic.core.process.domain.schemas import DesignQuestion

ROOT = Path(__file__).resolve().parents[4]
PACKAGE = ROOT / "agentic"
KNOWN = frozenset({"https://example.com/a", "a.png"})
KEYS = {"https://example.com/a/": "https://example.com/a", "./a.png": "a.png"}


def _question(*refs: list[str]) -> DesignQuestion:
    return DesignQuestion.model_validate(
        {
            "choice": "Which?",
            "options": [
                {"letter": "ABC"[i], "text": "t", "references": r, "bans_checked": True}
                for i, r in enumerate(refs)
            ],
            "recommended": "A",
        }
    )


def test_a_reference_outside_referencias_is_returned():
    question = _question(["./a.png", "ghost.png"], ["https://example.com/a/"])
    found = design_reference.unknown_references(question, KNOWN, lambda ref: KEYS.get(ref, ref))
    assert found == ["ghost.png"]


def test_a_reference_with_no_key_is_returned_once_in_order_of_appearance():
    question = _question(["bad one", "./a.png"], ["bad two", "bad one"])
    found = design_reference.unknown_references(question, KNOWN, lambda ref: KEYS.get(ref))
    assert found == ["bad one", "bad two"]


def test_known_references_are_not_returned():
    question = _question(["./a.png"], ["https://example.com/a/"])
    assert design_reference.unknown_references(question, KNOWN, KEYS.get) == []


def test_the_refusal_names_the_rule_the_field_and_the_bad_references():
    exc = design_reference.refusal(["ghost.png", "bad\none"])
    assert (exc.rule, exc.field) == ("design_reference_unknown", "design_question")
    assert "ghost.png" in exc.detail
    assert "bad one" in exc.detail
    assert "\n" not in exc.detail


def _used_names(source: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update(alias.name.split(".")[-1] for alias in node.names)
    return names


@pytest.mark.parametrize(
    ("source", "symbol"),
    [
        ("from x import UiDesignDraft", "UiDesignDraft"),
        ("from x import UiDesignDraft as Other", "UiDesignDraft"),
        ("import a.b.unknown_references", "unknown_references"),
        ("schema = schemas.UiDesignDraft", "UiDesignDraft"),
        ("found = design_reference.unknown_references(q, k, f)", "unknown_references"),
        ("unknown_references(question, keys, key_of)", "unknown_references"),
        ("class Mine(UiDesignDraft): ...", "UiDesignDraft"),
    ],
)
def test_the_guard_detects_a_use_through_a_name_an_attribute_or_an_import(source, symbol):
    assert symbol in _used_names(source)


def test_the_guard_ignores_strings_and_comments():
    source = '# UiDesignDraft\nx = "unknown_references"\n"""UiDesignDraft"""\n'
    assert not {"UiDesignDraft", "unknown_references"} & _used_names(source)


def test_only_the_activation_uses_the_check_and_the_schema():
    """Only the activation uses them: `ui_screens` calls `unknown_references` and UI Designer's
    role schema is `UiDesignDraft`; any other user is a change to make on purpose here."""
    users: dict[str, set[str]] = {"unknown_references": set(), "UiDesignDraft": set()}
    for path in PACKAGE.rglob("*.py"):
        names = _used_names(path.read_text())
        for symbol, files in users.items():
            if symbol in names:
                files.add(path.name)
    assert users == {
        "unknown_references": {"design_reference.py", "design.py"},
        "UiDesignDraft": {"schemas.py", "roles.py"},
    }
