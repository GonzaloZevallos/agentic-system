"""GH-1335: the pure conflict-lane round: the retakes before the new lanes, the slots they leave,
the run kind each registers under, the one `--turn` decider and the lines after the plan."""

from __future__ import annotations

import pytest

from agentic.core.process.application import conflict_lane_round as lane_round
from agentic.core.process.domain import conflict_lane, landing, rules
from agentic.core.process.domain.landing import LandingStep


def _open_lane_raw() -> dict[str, object]:
    return {
        "landing": [conflict_lane.conflict_lane_entry({"step": "sync_master", "head": "a" * 40})],
        "subtasks": {"only": {"id": "only", "status": "approved"}},
    }


def _member(number: int, raw=None, *, busy=False, head=False) -> lane_round.LaneMember:
    return lane_round.LaneMember(number, raw or {}, busy, head, f"waiting #{number}")


@pytest.mark.parametrize(
    ("lane_action", "lane_open", "turn"),
    [
        (False, False, None),
        (True, False, "conflict_lane"),
        (False, True, "conflict_lane"),
        (True, True, "conflict_lane"),
    ],
)
def test_land_turn_is_conflict_lane_when_either_says_so(lane_action, lane_open, turn):
    assert lane_round.land_turn(lane_action, lane_open) == turn


def test_a_non_busy_member_with_an_open_lane_is_a_retake_head_or_not():
    members = [
        _member(7, _open_lane_raw(), head=True),
        _member(5, _open_lane_raw(), busy=True),
        _member(6, _open_lane_raw()),
        _member(8),
    ]

    retaken = lane_round.retakes(members)

    assert [r.number for r in retaken] == [7, 6]
    assert all(r.retake for r in retaken)


def test_a_busy_head_with_an_open_lane_is_not_retaken_and_a_head_without_one_neither():
    members = [_member(7, _open_lane_raw(), head=True, busy=True), _member(8, head=True)]

    assert lane_round.retakes(members) == ()


def test_free_slots_are_the_available_ones_less_the_retakes_never_below_zero():
    one = lane_round.retakes([_member(6, _open_lane_raw())])

    assert lane_round.free_slots(2, one) == 1
    assert lane_round.free_slots(0, one) == 0
    assert lane_round.free_slots(3, ()) == 3


def test_a_new_lane_takes_its_step_from_the_callable_and_a_member_without_one_gets_none():
    members = [_member(5), _member(6)]
    asked: list[int] = []

    def step_of(number: int) -> LandingStep | None:
        asked.append(number)
        return LandingStep("sync_master", "merge_conflict") if number == 6 else None

    new = lane_round.new_lanes(members, (5, 6), step_of, ())

    assert asked == [5, 6]
    assert [(c.number, c.step, c.retake) for c in new] == [(6, "sync_master", False)]


def test_a_lane_that_is_already_a_retake_is_not_a_new_lane_too():
    retaken = lane_round.retakes([_member(6, _open_lane_raw())])

    new = lane_round.new_lanes(
        [_member(6, _open_lane_raw())],
        (6,),
        lambda _n: LandingStep("sync_master", "merge_conflict"),
        retaken,
    )

    assert new == ()


def test_a_retake_and_a_new_lane_both_register_under_a_kind_that_counts_against_the_cap():
    retaken = lane_round.retakes([_member(6, _open_lane_raw()), _member(9)])
    unreadable = lane_round.retakes([_member(4, {"landing": [], "subtasks": {}})])
    new = lane_round.new_lanes(
        [_member(5)], (5,), lambda _n: LandingStep("sync_master", "merge_conflict"), ()
    )

    assert unreadable == ()
    for candidate in (*retaken, *new):
        assert candidate.kind == landing.run_kind_of(candidate.step, None)
        assert rules.counts_against_cap(candidate.kind)


def test_a_retake_with_no_readable_step_registers_as_land_model():
    raw = {
        "landing": [conflict_lane.conflict_lane_entry({"step": "not-a-step"})],
        "subtasks": {"only": {"id": "only", "status": "approved"}},
    }

    (retaken,) = lane_round.retakes([_member(6, raw)])

    assert retaken.kind == landing.run_kind_of(None, None) == "land_model"
    assert rules.counts_against_cap(retaken.kind)


def test_the_retakes_come_before_the_new_lanes():
    retaken = lane_round.retakes([_member(6, _open_lane_raw())])
    new = lane_round.new_lanes(
        [_member(5)], (5,), lambda _n: LandingStep("sync_master", "merge_conflict"), retaken
    )

    assert lane_round.issues(retaken, new) == [6, 5]


def _two_candidates():
    return lane_round.new_lanes(
        [_member(5), _member(6)],
        (5, 6),
        lambda _n: LandingStep("sync_master", "merge_conflict"),
        (),
    )


def test_a_slotted_lane_gets_the_lane_line_and_the_other_its_stored_waiting_line():
    lines = lane_round.lines(_two_candidates(), {5}, 1, 7)

    assert lines == [
        "agentic: poll: auto-merge #5 -> conflict lane beside #7 (sync_master)",
        "waiting #6",
        "agentic: poll: conflict lanes: 1 started, 1 unslotted",
    ]


def test_the_head_retake_says_so_when_slotted_and_prints_nothing_of_its_own_when_not():
    head = lane_round.retakes([_member(7, _open_lane_raw(), head=True)])
    head = (lane_round.ConflictLaneCandidate(7, "sync_master", head[0].kind, True, ""),)

    slotted = lane_round.lines(head, {7}, 1, 7)
    unslotted = lane_round.lines(head, set(), 0, 7)

    assert slotted[0] == "agentic: poll: auto-merge #7 -> conflict lane retake (sync_master)"
    assert unslotted == ["agentic: poll: conflict lanes: 0 started, 1 unslotted"]


def test_no_candidates_give_no_lines():
    assert lane_round.lines((), set(), 0, 7) == []
