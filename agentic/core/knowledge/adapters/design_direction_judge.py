"""`DesignDirectionJudge` over `knowledge.domain.design_direction.state`: the one translation of
Knowledge's reading into the verdict Process's gate acts on.

No I/O. The mapping is exhaustive over `DirectionState`, so a state added there is a type error
here, not a silent default.
"""

from __future__ import annotations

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
