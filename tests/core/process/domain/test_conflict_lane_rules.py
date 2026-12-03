"""The pure half of conflict lanes (GH-1303): `lane_last` and `lane_open` over the `landing` list,
and the lane actions `poll_plan(conflict_lanes=...)` orders."""

from datetime import UTC, datetime, timedelta

import pytest

from agentic.core.process.domain import rules
from agentic.core.process.domain.conflict_lane import conflict_lane_entry
from agentic.core.process.domain.rules import (
    LandCandidate,
    LaunchCandidate,
    PollAction,
    ResumeCandidate,
    SpendPace,
)

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
OPEN = {"step": "sync_master", "head": "h" * 40}
DONE = {**OPEN, "resolved_at": "2026-12-02T11:00:00+00:00"}
H, H_DONE = OPEN, DONE
L, L_DONE = conflict_lane_entry(OPEN), conflict_lane_entry(DONE)
CUT = "cut"


def state(*rows: object, units: tuple[str, ...] = ("approved",)) -> dict[str, object]:
    """A task whose `landing` is `rows`; the marker `CUT` stands for a restoration cut at that
    position (and is not a row)."""
    landing = [r for r in rows if r != CUT]
    out: dict[str, object] = {
        "landing": landing,
        "subtasks": {f"s{n}": {"status": s} for n, s in enumerate(units)},
    }
    if CUT in rows:
        out["restorations"] = [{"landing_cut": rows.index(CUT)}]
    return out


# --- lane_last --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ((), False),
        ((H,), False),
        ((L,), True),
        ((L_DONE, H), False),
        ((H, L_DONE), True),
        ((H, L), True),
        ((L, CUT, H), False),
        ((H, CUT, L), True),
        ((L, H, CUT), False),
        ((H, L, "stray"), True),
        ((L, H, "stray"), False),
    ],
)
def test_lane_last_reads_the_last_entry_after_the_cut_whatever_its_closure(rows, expected):
    assert rules.lane_last(state(*rows)) is expected


def test_lane_last_is_not_true_for_ever_once_a_lane_entry_exists():
    s = state(L, H)
    assert rules.live_lane_landing(s) and not rules.lane_last(s)


# --- lane_open --------------------------------------------------------------------------


@pytest.mark.parametrize("rows", [(L,), (H, L), (L, CUT, L)])
def test_a_live_lane_session_is_an_open_lane(rows):
    s = state(*rows)
    assert rules.conflict_lane_live(s) and rules.lane_open(s)


@pytest.mark.parametrize(
    ("rows", "units", "expected"),
    [
        ((L_DONE,), ("returned",), True),
        ((L_DONE,), ("pending", "approved"), True),
        ((L_DONE,), ("delivered",), True),
        ((L_DONE,), ("approved", "approved"), False),
        ((H, L_DONE), ("approved",), False),
        ((L_DONE, H), ("returned",), False),
        ((H,), ("returned",), False),
        ((L, CUT, H), ("returned",), False),
        ((), ("returned",), False),
    ],
)
def test_a_resolved_lane_entry_is_open_only_while_a_unit_is_reopened(rows, units, expected):
    assert rules.lane_open(state(*rows, units=units)) is expected


def test_an_open_lane_entry_with_reopened_units_is_no_head_pass():
    s = state(L, units=("returned",))
    assert rules.lane_open(s)
    assert rules.landing_pass(s) is None and rules.landing_open(s) is False


def test_landing_open_still_reads_a_head_entry_with_reopened_units():
    assert rules.landing_open(state(H, units=("pending",)))
    assert not rules.landing_open(state(H_DONE, units=("pending",)))
    assert not rules.landing_open(state(H, units=("approved",)))


# --- poll_plan(conflict_lanes=...) ------------------------------------------------------


def launch(issue: int) -> LaunchCandidate:
    return LaunchCandidate(issue, False, None, 0, 1)


def waiting_resume(issue: int) -> ResumeCandidate:
    return ResumeCandidate(issue, "account_limit", NOW, 0, 6)


def due_resume(issue: int) -> ResumeCandidate:
    return ResumeCandidate(issue, "account_limit", NOW - timedelta(days=2), 0, 6)


def plan(lanes=None, slots: int = 3, launches=(7, 8), **kw) -> rules.PollPlan:
    extra = {} if lanes is None else {"conflict_lanes": lanes}
    return rules.poll_plan(
        closes=[],
        resumes=kw.pop("resumes", []),
        launches=[launch(i) for i in launches],
        available_slots=slots,
        now=NOW,
        **extra,
        **kw,
    )


def lane_issues(p: rules.PollPlan) -> list[int]:
    return [a.issue for a in p.actions if a.lane]


def spent_pace(live: int = 0) -> SpendPace:
    return SpendPace(spent_usd=100.0, covered_s=3600.0, live_runs=live, pace_usd_per_h=35.0)


@pytest.mark.parametrize("slots", [0, 1, 3])
def test_no_lanes_is_the_plan_of_today(slots):
    base = plan(slots=slots, retakes=[5], resumes=[due_resume(6)])
    again = plan(lanes=(), slots=slots, retakes=[5], resumes=[due_resume(6)])
    assert again == base and base.conflict_lane_slots == 0
    assert not any(a.lane for a in base.actions)


def test_no_slot_gives_no_lane_and_no_land_deferral():
    p = plan(lanes=(5,), slots=0)
    assert lane_issues(p) == [] and p.conflict_lane_slots == 0
    assert not [d for d in p.deferred if d.kind == "land"]


def test_lanes_come_in_the_given_order_and_stop_when_slots_run_out():
    p = plan(lanes=(9, 3, 5), slots=2)
    assert p.actions == [PollAction("land", 9, lane=True), PollAction("land", 3, lane=True)]
    assert p.conflict_lane_slots == 2
    assert [(d.kind, d.issue, d.reason) for d in p.deferred] == [
        ("launch", 7, "no_slot"),
        ("launch", 8, "no_slot"),
    ]
    assert not [d for d in p.deferred if d.kind == "land"]


def test_a_lane_takes_the_slot_a_launch_would_have_had():
    p = plan(lanes=(5,), slots=2)
    assert [(a.kind, a.issue, a.lane) for a in p.actions] == [
        ("land", 5, True),
        ("launch", 7, False),
    ]
    assert [(d.kind, d.issue, d.reason) for d in p.deferred] == [("launch", 8, "no_slot")]


def test_lanes_go_after_retakes_and_resumes_and_before_launches():
    p = plan(lanes=(5,), slots=3, retakes=[4], resumes=[due_resume(6)], launches=(7,))
    assert [(a.kind, a.issue) for a in p.actions] == [("retake", 4), ("resume", 6), ("land", 5)]
    assert lane_issues(p) == [5]
    assert p.deferred == [rules.Deferred("launch", 7, "no_slot")]


def test_the_pace_stops_the_lanes_and_later_launches_see_the_lane_as_live():
    assert [a.kind for a in plan(slots=2, pace=spent_pace()).actions] == ["launch"]
    p = plan(lanes=(5, 6), slots=3, pace=spent_pace())
    assert lane_issues(p) == [5] and p.conflict_lane_slots == 1
    assert [(d.kind, d.issue, d.reason) for d in p.deferred] == [
        ("launch", 7, "pacing"),
        ("launch", 8, "pacing"),
    ]
    assert not [d for d in p.deferred if d.kind == "land"]


def test_the_pace_counts_retakes_before_the_first_lane():
    assert lane_issues(plan(lanes=(5,), slots=3, retakes=[4], pace=spent_pace())) == []


@pytest.mark.parametrize(
    "extra",
    [{"others_landing": True}, {"resumes": [waiting_resume(4)]}],
    ids=["others_landing", "paused"],
)
def test_others_landing_or_a_paused_account_gives_no_lane(extra):
    p = plan(lanes=(5, 6), slots=3, **extra)
    assert lane_issues(p) == [] and p.conflict_lane_slots == 0
    assert not [d for d in p.deferred if d.kind == "land"]


def test_conflict_lane_actions_never_returns_a_deferral():
    out = rules.conflict_lane_actions((5, 6, 7), 2, 0, 2, False, False, None)
    assert out == [PollAction("land", 5, lane=True), PollAction("land", 6, lane=True)]
    assert rules.conflict_lane_actions((5,), 0, 0, 2, False, False, None) == []
    assert rules.conflict_lane_actions((5,), 2, 0, 2, True, False, None) == []
    assert rules.conflict_lane_actions((5,), 2, 0, 2, False, True, None) == []


@pytest.mark.parametrize(
    ("slots", "land_slots", "retakes"),
    [(3, None, []), (3, 4, [4]), (1, 2, [4]), (1, 2, []), (2, 3, [])],
)
def test_a_lane_never_counts_as_a_model_land_or_uses_the_headroom(slots, land_slots, retakes):
    lands = [LandCandidate(3, "land_model"), LandCandidate(9, "land_model")]
    kw = {"lands": lands, "land_slots": land_slots, "retakes": retakes, "launches": ()}
    without = plan(slots=slots, **kw)
    with_lanes = plan(lanes=(5, 6), slots=slots, **kw)
    assert [a for a in with_lanes.actions if not a.lane] == without.actions
    assert with_lanes.deferred == without.deferred
    assert [a for a in with_lanes.actions if a.kind == "land" and not a.lane] == [
        a for a in without.actions if a.kind == "land"
    ]
    free = slots - len(retakes) - sum(a.kind == "land" and not a.lane for a in without.actions)
    assert with_lanes.conflict_lane_slots == len(lane_issues(with_lanes)) <= max(free, 0)


def test_the_headroom_slot_is_never_given_to_a_lane():
    p = plan(lanes=(5,), slots=1, lands=[LandCandidate(3, "land_model")], land_slots=2, retakes=[4])
    assert lane_issues(p) == []
    assert [(a.kind, a.issue) for a in p.actions] == [("land", 3), ("retake", 4)]


# --- GH-1347: lane_last against the stamp (ADR-0118, adenda GH-1347) ------------------------------


def stamped(n: object, row: dict[str, object] = H) -> dict[str, object]:
    return {**row, "lanes_seen": n}


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        # a lane written after a stamp is last; the stamp itself is not
        ((L, stamped(1), L), True),
        ((L, stamped(1)), False),
        ((H, L, stamped(1)), False),
        # an old document: no stamp anywhere
        ((H, L), True),
        ((H, H_DONE), False),
        # restoration: a lane before the cut, a head after it, a lane after that
        ((L, CUT, H, L), True),
        ((L, CUT, H, L, stamped(2)), False),
        ((L, CUT, stamped(2), L), False),
        ((L, CUT, stamped(2), L, L), True),
        ((L, CUT, H), False),
        # a lane before the cut and a head after it, nothing after
        ((L, CUT, stamped(1)), False),
        # the last head is before the cut, no live head: true until a live head exists
        ((stamped(1), L, CUT, L), True),
        ((stamped(1), L, CUT, L, stamped(2)), False),
        # a stray row is no lane; lanes_seen above the raw count is false, never an error
        ((L, "stray", L, stamped(1)), False),
        ((L, "stray", stamped(1), L), True),
        ((stamped(9), L), False),
        # the highest stamp among live heads is the threshold
        ((stamped(2), L, stamped(1), L, L), True),
        ((stamped(2), L, stamped(1), L), False),
        # bool, non-int and missing stamps count as 0
        ((stamped(True), L), True),
        ((stamped("5"), L), True),
        ((stamped(None), L), True),
        ((stamped(1.0), L), True),
    ],
)
def test_lane_last_compares_the_raw_lane_count_with_the_highest_live_stamp(rows, expected):
    assert rules.lane_last(state(*rows)) is expected


def test_lane_last_survives_a_malformed_landing():
    assert rules.lane_last({"landing": "x"}) is False
    assert rules.lane_last({"landing": None}) is False
    assert rules.lane_last({}) is False
