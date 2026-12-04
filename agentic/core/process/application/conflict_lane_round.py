"""The conflict lanes of one poll round (GH-1335), pure: no port, clock or disk.

A conflict lane is a landing-order member that is not the head and resolves its own conflict with
master beside it (GH-1303). Once its entry is open, `retakes` is its only owner whether the member
is still waiting or has since become the head: the head's own turn never relaunches a lane entry.
The poller evaluates the facts (the members, their documents, the
step each would take) and this module arranges them: the lane retakes first, then the new lanes
`landing_order.advance` chose; the slots the retakes leave; the run kind each registers under; the
one decider of `--turn conflict_lane`; and the lines printed once the plan is known. It never
receives the fast lanes (`LandingRound.lanes`): those are another membership.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from typing import get_args

from ..domain import landing, landing_order, rules
from ..domain.landing import LandingStep, LandingStepKind
from ..domain.landing_order import Turn
from ..domain.task import TaskState

LANE_STEP: LandingStepKind = "sync_master"
"""The only step a conflict lane takes (`landing.step_for` with the `conflict_lane` turn)."""


_PROBE = 0
"""An issue number that stands for the lane member in `land_turn`'s question to `turn_of`."""


@dataclass(frozen=True)
class LaneMember:
    """One member of the round as the poller evaluated it: its `raw` document, whether a child
    works on it (`busy`), whether it is the head, and the `waiting_line` it prints when no lane
    starts for it."""

    number: int
    raw: TaskState
    busy: bool
    head: bool
    waiting_line: str


@dataclass(frozen=True)
class ConflictLaneCandidate:
    """A member that may get a conflict lane this round: `retake` when its lane entry is open
    (the same entry, no new session), else a new lane. `kind` is the run kind its `land` child
    registers under, the one that counts against the cap."""

    number: int
    step: LandingStepKind
    kind: rules.RunKind
    retake: bool
    waiting_line: str


def _lane_step(raw: TaskState) -> LandingStepKind | None:
    """The step of the live lane entry of `raw`, `None` when it is missing or not a known step."""
    entries = rules.live_lane_landing(raw)
    value = entries[-1].get("step") if entries else None
    return next((step for step in get_args(LandingStepKind) if step == value), None)


def retakes(members: Sequence[LaneMember]) -> tuple[ConflictLaneCandidate, ...]:
    """The lanes to retake, in the order of `members`: not busy and with `rules.lane_open`, the
    head or not. This is the single owner of an open lane entry: the head's own turn answers
    `not_live` for it (`rules.live_landing` leaves lane entries out) and never spawns a resume for
    it. A retake with no readable step registers like any step-less recovery."""
    out: list[ConflictLaneCandidate] = []
    for member in members:
        if member.busy or not rules.lane_open(member.raw):
            continue
        step = _lane_step(member.raw)
        out.append(
            ConflictLaneCandidate(
                member.number,
                step or LANE_STEP,
                landing.run_kind_of(step, None),
                True,
                member.waiting_line,
            )
        )
    return tuple(out)


def free_slots(available: int, retaken: Collection[ConflictLaneCandidate]) -> int:
    """The slots `landing_order.advance` may give new lanes: what the retakes leave, never below
    zero. `poll_plan` still receives `available` as it is."""
    return max(available - len(retaken), 0)


def new_lanes(
    members: Sequence[LaneMember],
    chosen: Sequence[int],
    step_of: Callable[[int], LandingStep | None],
    retaken: Collection[ConflictLaneCandidate],
) -> tuple[ConflictLaneCandidate, ...]:
    """The new lanes among `chosen` (`Order.conflict_lanes`, in its order): each asks `step_of`
    for its step and a member with none gets no candidate, as does one already retaken or not in
    `members`."""
    by_number = {member.number: member for member in members}
    taken = {candidate.number for candidate in retaken}
    out: list[ConflictLaneCandidate] = []
    for number in chosen:
        member = by_number.get(number)
        if member is None or number in taken:
            continue
        step = step_of(number)
        if step is None:
            continue
        out.append(
            ConflictLaneCandidate(
                number,
                step.kind,
                landing.run_kind_of(step.kind, step.refusal),
                False,
                member.waiting_line,
            )
        )
    return tuple(out)


def issues(
    retaken: Sequence[ConflictLaneCandidate], new: Sequence[ConflictLaneCandidate]
) -> list[int]:
    """The issues to hand `poll_plan` as `conflict_lanes`: the retakes first, then the new."""
    return [candidate.number for candidate in (*retaken, *new)]


def land_turn(lane_action: bool, lane_open: bool) -> Turn | None:
    """The `--turn` of a `land`: the conflict lane's for a lane action or a member whose lane entry
    is open, nothing otherwise. The only place that decides it; the value is `landing_order`'s
    own (`turn_of` for a member that is in `conflict_lanes` and not the head), never respelled."""
    if not (lane_action or lane_open):
        return None
    return landing_order.turn_of(_PROBE, None, (_PROBE,))


def lines(
    candidates: Sequence[ConflictLaneCandidate],
    plan_lane_issues: Collection[int],
    conflict_lane_slots: int,
    head: int,
) -> list[str]:
    """What the round prints after the plan: for each candidate, the lane line when the plan
    slotted it (`plan_lane_issues`) and its stored waiting line otherwise, then one line of
    counts. Nothing at all without candidates. The head's own retake says so (it is beside no one)
    and, unslotted, prints nothing of its own: the round already said why it is not merged."""
    if not candidates:
        return []
    out: list[str] = []
    for c in candidates:
        if c.number not in plan_lane_issues:
            if c.waiting_line:
                out.append(c.waiting_line)
        elif c.number == head:
            out.append(f"agentic: poll: auto-merge #{c.number} -> conflict lane retake ({c.step})")
        else:
            out.append(
                f"agentic: poll: auto-merge #{c.number} -> conflict lane beside #{head} ({c.step})"
            )
    out.append(
        f"agentic: poll: conflict lanes: {conflict_lane_slots} started, "
        f"{len(candidates) - conflict_lane_slots} unslotted"
    )
    return out
