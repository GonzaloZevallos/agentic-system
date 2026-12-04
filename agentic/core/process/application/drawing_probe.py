"""The screens-due read of a pull request head (GH-1400): the one fact `drawing_unsettled`
needs to let an empty `drawing_checks` record cover a moved head.

`screens_due_since` counts the screens the head's own change owes
(`drawing.screens_due(design@task_base, touched_paths(master, head))`): the same port, the
same `--no-renames` three-dot diff and the same design revision as the final validation, so a
rename out of a captured file or its deletion still counts. Any failed read gives `None`,
never 0: the decision refuses on an unread fact. `DrawingCarry` is the poll loop's memory of
the answers per `(pr_head, master)` (in process only, never a document key). Nothing here
writes the record; `final_validation` stays its only writer."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..domain import drawing, rules
from ..domain.drawing_probe import DrawingMemo
from ..domain.task import TaskState
from .checkouts import task_base
from .ports import GitError, Ports


@dataclass
class DrawingCarry:
    """What the poll loop keeps between rounds: the memo of screens-due reads."""

    memo: DrawingMemo = field(default_factory=DrawingMemo)


def screens_due_since(ports: Ports, raw: TaskState, head: str, master: str) -> int | None:
    """How many screens `head` owes against `master`, or `None` when it could not be read: a
    failed diff, an unreadable stack, an absent design. Never raises for those."""
    try:
        design = ports.stack.design(task_base(raw, ports))
        if design is None:
            return None
        return len(drawing.screens_due(design, ports.workspace.touched_paths(master, head)))
    except (GitError, ValueError):
        return None


def carry_settles(ports: Ports, state: TaskState, head: str, master: str | None) -> bool:
    """Whether the `drawing_checks` record of `state` settles `head` for a landing carry
    (GH-1401), through `rules.drawing_settles`: the only reader of the screens a carry
    consults. No record, nothing to settle (`True`). `master` is the upstream sha the landing
    merged, or `None` for a landing step with no upstream move (its own commit is ADR text only
    and owes no screen): then the recorded facts decide with `screens_due=0` and nothing is
    read. Otherwise the count is read only when `rules.drawing_carry_probe_wanted` says it could
    matter, and an unread one (`None`) never settles."""
    record = rules.drawing_merge_facts(state)
    if not record.checked:
        return True
    close_docs = state.get("close_docs")
    if master is None:
        return rules.drawing_settles(record, close_docs, head, 0)
    if not rules.drawing_carry_probe_wanted(record, close_docs, head):
        return rules.drawing_settles(record, close_docs, head, 0)
    return rules.drawing_settles(
        record, close_docs, head, screens_due_since(ports, state, head, master)
    )
