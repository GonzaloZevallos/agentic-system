"""`DesignDirectionJudge` over `knowledge.domain.design_direction`: the one translation of
Knowledge's reading into the verdict Process's gate acts on, and of its reference keys into
what Process compares a design option's references with.

No I/O. The mapping is exhaustive over `DirectionState`, so a state added there is a type error
here, not a silent default.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import assert_never

from ...process.domain.task import DirectionVerdict
from ..domain import design_direction


class DomainDesignDirectionJudge:
    def judge(self, text: str | None, moodboard: tuple[str, ...]) -> DirectionVerdict:
        reading = design_direction.state(text, moodboard)
        match reading.state:
            case "absent":
                return DirectionVerdict("absent", reading.unfilled)
            case "incomplete":
                return DirectionVerdict("incomplete", reading.unfilled)
            case "ready":
                return DirectionVerdict("ready", reading.unfilled)
            case _ as unreachable:
                assert_never(unreachable)

    def reference_keys(self, text: str | None, moodboard: tuple[str, ...]) -> frozenset[str]:
        return design_direction.reference_keys(text, moodboard)

    def key_of(self, ref: str, moodboard: tuple[str, ...]) -> str | None:
        """The key of a bare reference: what its own `## Referencias` entry would give. A
        reference that is not one line, or that carries a note, is no entry: None. The only
        place a bare reference is written as the entry line `reference_key` reads."""
        if "\n" in ref or "\r" in ref or " — " in ref:
            return None
        return design_direction.reference_key(f"- {ref}", moodboard)

    def cited(self, text: str | None, line: str, tokens: Collection[str]) -> bool:
        """Whether `line` is a line of the direction `text` or one of the answer `tokens`:
        Knowledge's rule, `design_direction.cited`, with no text meaning no lines."""
        return design_direction.cited(text, line, tokens)
