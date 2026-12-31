"""The review prompts name every category a reviewer may file, checked against the one list
(`schemas.CATEGORIES`, derived from `FindingCategory`), never against a copy of it."""

from pathlib import Path

import pytest

from agentic.core.process.domain import playbook, schemas

PROMPTS = Path(__file__).parents[4] / "agentic" / "core" / "process" / "domain" / "prompts"
REVIEW_PROMPTS = ["tech_lead_review", "tech_lead_review_light"]


def unnamed(text: str) -> list[str]:
    """The reviewer categories the prompt `text` does not name backticked."""
    return [category for category in schemas.CATEGORIES if f"`{category}`" not in text]


@pytest.mark.parametrize("prompt", REVIEW_PROMPTS)
def test_each_review_prompt_names_every_reviewer_category(prompt: str) -> None:
    assert unnamed((PROMPTS / f"{prompt}.md").read_text()) == []


@pytest.mark.parametrize("prompt", REVIEW_PROMPTS)
def test_a_prompt_that_drops_a_category_is_reported(prompt: str) -> None:
    text = (PROMPTS / f"{prompt}.md").read_text().replace("`standard-design`", "standard-design")
    assert unnamed(text) == ["standard-design"]


def test_a_design_finding_is_the_developers() -> None:
    assert playbook.attribute("review", "platform_enhancement", "standard-design") == "developer"


HUMAN_LINE = (
    "a Human decision that names an invariant or a forbidden path overrides it; "
    "a delivery that follows it does not breach it"
)


@pytest.mark.parametrize("prompt", REVIEW_PROMPTS)
@pytest.mark.parametrize(
    "pinned",
    [
        "`needs_owner`",
        "`Owner-citable`",
        "`invariant:<n>`",
        "`forbidden:<prefix>`",
        "`spec:<path>`",
        "A marked row never shares its `file:line` with another row.",
        HUMAN_LINE,
    ],
)
def test_each_review_prompt_explains_the_owner_marker(prompt: str, pinned: str) -> None:
    # Joined on whitespace: the prompts are wrapped at the column, and a wrap is not a change.
    assert pinned in " ".join((PROMPTS / f"{prompt}.md").read_text().split())
