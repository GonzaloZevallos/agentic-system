"""The design direction gate (GH-1356): before a UI task reaches UX Designer, the product's
design direction file, as the upstream commit holds it, is read and judged. Only a `ready`
direction lets the task go on; any other reading pauses it with the owner (`questions`, no
questions listed, so a bare `agentic resume` resumes it) and a resume reads again, against a
fresh upstream. Roles never invent a direction.

The node always records what it read, `{commit, state, runs}`, written whole (`runs` is
`design_answer.runs_mark`, the coordinate a design answer is compared on). It reads the upstream
only through `ports.workspace.upstream()`, the call `classify` makes for a spec: it builds no
other workspace and reads neither `task_base` nor the branch. No role runs here."""

from __future__ import annotations

from typing import Any

from agentic.shared.configuration import Configuration

from ..domain import design_answer, rules
from ..domain.task import DirectionVerdict, GateState, TaskState
from .ports import DesignDirectionUnreadable, Ports, Upstream

_UNREAD: DirectionVerdict = DirectionVerdict("unread", ())

_ABSENT_REASON = (
    "the product has no design direction yet: the owner must write "
    "`docs/product/design-direction.md` and commit it to the upstream"
)


async def design_gate(state: TaskState, cfg: Configuration, ports: Ports) -> dict[str, Any]:
    upstream = ports.workspace.upstream()
    verdict, why = _read(upstream, ports)
    patch: dict[str, Any] = {
        "design_direction": {
            "commit": upstream.sha,
            "state": verdict.state,
            "runs": design_answer.runs_mark(state),
        }
    }
    if verdict.state == "ready":
        return patch
    escalation = rules.escalation(
        "questions",
        _reason(verdict.state, verdict.unfilled, why),
        design_cause=rules.design_cause_for(state),
    )
    return {**patch, **rules.logged(dict(escalation), at=ports.now())}


def _read(upstream: Upstream, ports: Ports) -> tuple[DirectionVerdict, str]:
    """The verdict on the upstream's design direction and, for an unread one, the cause. The
    causes are closed, in this order: `Upstream.note` is only a flag, never parsed."""
    if upstream.sha is None:
        return _UNREAD, "no upstream commit could be read"
    if upstream.fetch_failed:
        return _UNREAD, "the fetch of the upstream failed"
    if upstream.left_out:
        return _UNREAD, (
            f"the product checkout has commits the upstream lacks ({len(upstream.left_out)} "
            "not pushed)"
        )
    if upstream.note is not None:
        return _UNREAD, "the upstream is not a fetched remote branch"
    source, judge = ports.design_direction_reader, ports.design_direction_judge
    if source is None or judge is None:
        return _UNREAD, "the design direction reader is not wired"
    try:
        text, moodboard = source.read(upstream.sha)
    except DesignDirectionUnreadable as exc:
        return _UNREAD, f"the design direction could not be read ({exc.cause})"
    return judge.judge(text, moodboard), ""


def _reason(state: GateState, unfilled: tuple[str, ...], why: str) -> str:
    if state == "absent":
        return _ABSENT_REASON
    if state == "incomplete":
        headings = ", ".join(f"`{heading}`" for heading in unfilled)
        return f"the design direction is incomplete: these headings are still unfilled: {headings}"
    return f"the design direction could not be read: {why}"
