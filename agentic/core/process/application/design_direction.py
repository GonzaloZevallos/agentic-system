"""The owner's design direction as the design roles read it (GH-1356): the one reader of the
direction for the roles. `direction_text` reads it at the commit the bootstrap gate recorded
in `state["design_direction"]` -- never the upstream tip, `task_base` or the task branch --
and `direction_facts` shapes it as the section a role's `extra_input` carries. Without a
`ready` record both are empty, so a role's message stays what it was."""

from __future__ import annotations

from ..domain.task import TaskState
from .ports import DesignDirectionUnreadable, Ports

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
