"""The references of a design question against the product's design direction (GH-1357).

Pure: it takes the keys of the direction's Referencias and the function that gives a bare
reference its key as plain arguments, so Process never reads Knowledge. A reference is known
when it is one entry of Referencias; anything else is refused, and the structured-output retry
tells the model which ones to correct.
"""

from __future__ import annotations

from collections.abc import Callable

from .refusal import OutputRefusal
from .refusal_retry import clean_detail, clean_value
from .schemas import DesignQuestion


def unknown_references(
    question: DesignQuestion,
    known_keys: frozenset[str],
    key_of: Callable[[str], str | None],
) -> list[str]:
    """The references of the question's options that are not an entry of Referencias: those
    whose key is None (not one clean entry) or not in `known_keys`. In order of appearance
    across the options, each once."""
    bad: list[str] = []
    for option in question.options:
        for reference in option.references:
            key = key_of(reference)
            if (key is None or key not in known_keys) and reference not in bad:
                bad.append(reference)
    return bad


def refusal(references: list[str]) -> OutputRefusal:
    """The refusal of a design question that cites `references` outside Referencias: the rule
    `design_reference_unknown`, on the field `design_question`, naming each reference on one
    bounded line."""
    named = ", ".join(clean_value(reference) for reference in references)
    detail = clean_detail(
        f"these references are not entries of the direction's Referencias: {named}"
    )
    return OutputRefusal("design_reference_unknown", "design_question", detail)
