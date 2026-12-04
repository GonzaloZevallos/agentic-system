"""The owner's design direction as the design roles read it (GH-1356): the one reader of the
direction for the roles. `direction_text` reads it at the commit the bootstrap gate recorded
in `state["design_direction"]` -- never the upstream tip, `task_base` or the task branch --
and `direction_facts` shapes it as the section a role's `extra_input` carries. Without a
`ready` record both are empty, so a role's message stays what it was."""

from __future__ import annotations

from typing import Any

from ..domain import design_answer
from ..domain.schemas import UiDesignItem
from ..domain.task import TaskState
from .ports import DesignDirectionUnreadable, Ports
from .run_role import Check

DIRECTION_HEADING = (
    "The owner's design direction follows. It takes precedence over the system's design "
    "standards wherever they conflict."
)


def direction_read(state: TaskState, ports: Ports) -> tuple[str, tuple[str, ...]]:
    """The direction text and the files of its moodboard at the recorded commit, in one read;
    `("", ())` when no record says `ready`.

    Raises `DesignDirectionUnreadable` for a ready record whose direction cannot be read: no
    reader wired, a reader that raises it (its own cause passes through) or one that returns
    no text. It never answers a default text and never logs."""
    record = state.get("design_direction")
    if record is None or record["state"] != "ready":
        return "", ()
    source, commit = ports.design_direction_reader, record["commit"]
    if source is None:
        raise DesignDirectionUnreadable("git")
    if commit is None:
        raise DesignDirectionUnreadable("commit")
    text, moodboard = source.read(commit)
    if not text:
        raise DesignDirectionUnreadable("commit")
    return text, moodboard


def direction_text(state: TaskState, ports: Ports) -> str:
    """The direction text at the recorded commit; `""` when no record says `ready`. Raises what
    `direction_read` raises."""
    return direction_read(state, ports)[0]


def direction_facts(text: str) -> str:
    """The section a design role's `extra_input` gets: `""` for no text."""
    return f"{DIRECTION_HEADING}\n\n{text}" if text else ""


def cite_items_check(state: TaskState, ports: Ports, text: str) -> Check:
    """The in-turn check of UI Lead's items against the direction `text` and the owner's picks
    (`design_answer.cite_check`): the refusal it returns is raised, since `run_role` only sees a
    raised one. `text` is `""` with no ready direction, and then nothing can be cited but a pick."""
    judged = design_answer.cite_check(state, ports.design_direction_judge, text or None)

    def check(data: dict[str, Any]) -> None:
        refusal = judged([UiDesignItem.model_validate(item) for item in data["items"]])
        if refusal is not None:
            raise refusal

    return check
