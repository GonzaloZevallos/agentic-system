"""`landing_order.head` (GH-588): which delivered pull request of a product leads its landing
order. Pure: members in, the head's issue out."""

from __future__ import annotations

import random
from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import get_args

import pytest

from agentic.core.process.domain import rules
from agentic.core.process.domain.conflict_lane import (
    CONFLICT_LANE_SESSIONS_MAX,
    CONFLICT_LANE_SESSIONS_PER_SHA,
    conflict_lane_entry,
)
from agentic.core.process.domain.landing import LANDING_SYNCS_MAX
from agentic.core.process.domain.landing_order import (
    GAP_MAX,
    HEAD_BUDGET,
    HEAD_SEEN_EVERY,
    LANE_DECISIONS,
    LANE_MERGES_MAX,
    LANE_RECORD_WINDOW,
    LANE_SYNCS_MIN,
    LANES_MAX,
    YIELD_MARK,
    LaneReason,
    Member,
    advance,
    conflict_lanes,
    head,
    head_time,
    holds_turn,
    in_queue_order,
    instant,
    integrates,
    lane_decision_of,
    lane_merge_verdict,
    lane_ready,
    lane_reason,
    lanes,
    lanes_open,
    left_head,
    observed,
    order,
    over_budget,
    queues_before,
    resumed,
    turn_of,
    turn_patch,
    unproductive_steps,
    yielded,
)

T0 = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)


def _member(
    issue: int,
    at: int | None,
    *,
    live_pass: bool = False,
    human: bool = False,
) -> Member:
    """`at` is minutes after `T0`; `None` is an unstamped member."""
    queued = None if at is None else T0 + timedelta(minutes=at)
    return Member(issue, queued, live_pass, human)


def test_the_oldest_stamp_leads():
    assert head([_member(5, 30), _member(9, 10), _member(2, 20)]) == 9


def test_equal_stamps_are_broken_by_issue():
    assert head([_member(7, 10), _member(3, 10), _member(5, 10)]) == 3


def test_unstamped_members_go_after_every_stamped_one_by_issue():
    members = [_member(1, None), _member(8, 500), _member(2, None)]
    assert head(members) == 8
    assert head([_member(4, None), _member(2, None)]) == 2


def test_a_live_pass_beats_an_older_stamp():
    assert head([_member(1, 0), _member(2, 60, live_pass=True)]) == 2


def test_the_earliest_of_several_live_passes_leads():
    members = [_member(1, 0), _member(3, 40, live_pass=True), _member(2, 20, live_pass=True)]
    assert head(members) == 2


def test_a_member_waiting_on_a_human_is_skipped_even_with_a_live_pass_and_the_oldest_stamp():
    members = [
        _member(1, 0, live_pass=True, human=True),
        _member(2, 10, human=True),
        _member(3, 20),
        _member(4, 30),
    ]
    assert head(members) == 3


def test_nobody_eligible_has_no_head():
    assert head([]) is None
    assert head([_member(1, 0, human=True), _member(2, None, live_pass=True, human=True)]) is None


def test_the_input_order_does_not_matter():
    members = [_member(3, 20), _member(1, None), _member(2, 5, live_pass=True), _member(4, 1)]
    assert head(members) == head(list(reversed(members))) == 2


def test_turn_of_names_the_head_and_everybody_else_waits():
    assert turn_of(4, 4) == "head"
    assert turn_of(5, 4) == "waiting"
    assert turn_of(5, None) == "waiting"


# --- GH-621: the head budget -------------------------------------------------------------------

NOW = T0 + timedelta(hours=5)
SEC = timedelta(seconds=1)


def _m(issue: int, **kw) -> Member:
    """A member queued `issue` minutes after `T0`, with the facts in `kw`."""
    base = {"queued_at": T0 + timedelta(minutes=issue), "live_pass": False, "waits_on_human": False}
    return Member(issue, **{**base, **kw})


def _head_before(members: list[Member]) -> int | None:
    """A literal copy of `head` as GH-588 left it, to prove the default path did not move."""

    def first(ms):
        ordered = sorted(
            ms, key=lambda m: (m.queued_at is None, m.queued_at or datetime.min, m.issue)
        )
        return ordered[0] if ordered else None

    eligible = [m for m in members if not m.waits_on_human]
    chosen = first(m for m in eligible if m.live_pass) or first(eligible)
    return chosen.issue if chosen is not None else None


@pytest.mark.parametrize(
    "members",
    [
        [_member(5, 30), _member(9, 10), _member(2, 20)],
        [_member(7, 10), _member(3, 10)],
        [_member(1, None), _member(8, 500), _member(2, None)],
        [_member(1, 0), _member(3, 40, live_pass=True), _member(2, 20, live_pass=True)],
        [_member(1, 0, live_pass=True, human=True), _member(4, 30)],
        [],
    ],
)
def test_default_facts_give_the_head_of_before(members):
    assert head(members) == _head_before(members) == head(members, NOW) == order(members, NOW).head


def test_a_stuck_head_yields_at_the_budget_and_not_before():
    a = _m(1, seen_at=NOW - GAP_MAX, charged_s=(HEAD_BUDGET - GAP_MAX).total_seconds())
    before = order([a, _m(2)], NOW - SEC)
    assert before.head == 1 and before.yielded == ()
    result = order([a, _m(2)], NOW)
    assert result.head == 2
    assert result.yielded[0].reason == "budget_time"
    assert result.yielded[0].member == yielded(a, "budget_time", NOW)
    assert result.yielded[0].member.charged_s == 0.0 and result.yielded[0].member.seen_at is None


def test_time_skipped_is_not_charged_and_a_gap_is_capped():
    m = _m(1)
    for minute in (0, 5, 10, 15, 20):
        m = observed(m, T0 + timedelta(minutes=minute))
    m = left_head(m, T0 + timedelta(minutes=20))
    assert m.charged_s == 1200 and m.seen_at is None
    back = T0 + timedelta(minutes=50)
    m = observed(m, back)
    assert head_time(m, back) == timedelta(minutes=20)
    for minute in (5, 10, 15, 20, 25, 30):
        m = observed(m, back + timedelta(minutes=minute))
    end = back + timedelta(minutes=30)
    assert head_time(m, end) == timedelta(minutes=50)
    assert order([m, _m(2)], end).yielded[0].reason == "budget_time"
    assert head_time(_m(3, seen_at=T0), T0 + timedelta(hours=3)) == GAP_MAX


def test_turn_at_is_anchored_once_kept_on_leaving_and_reset_by_a_yield():
    first = observed(_m(1), T0)
    assert first.turn_at == T0
    assert observed(first, T0 + timedelta(minutes=5)).turn_at == T0
    assert observed(left_head(first, T0 + timedelta(minutes=5)), NOW).turn_at == T0
    again = observed(yielded(first, "budget_time", NOW), NOW)
    assert again.turn_at == NOW
    entries = [
        {
            "head": "s",
            "at": (NOW - timedelta(minutes=9)).isoformat(),
            "step": "x",
            "closed_at": "c",
        },
        {
            "head": "s",
            "at": (NOW + timedelta(minutes=1)).isoformat(),
            "step": "a",
            "closed_at": "c",
        },
        {
            "head": "s",
            "at": (NOW + timedelta(minutes=2)).isoformat(),
            "step": "b",
            "closed_at": "c",
        },
    ]
    assert unproductive_steps(entries, "s", again.turn_at) == 2


def test_a_lone_member_never_yields():
    lone = _m(1, charged_s=HEAD_BUDGET.total_seconds() * 2, steps_on_head=5)
    result = order([lone], NOW)
    assert result.head == 1 and result.yielded == ()
    assert order([lone, _m(2, waits_on_human=True)], NOW).yielded == ()


def test_after_a_yield_the_member_is_not_over_budget_as_head_again_and_holds_until_the_budget():
    a = yielded(_m(1, busy=False, charged_s=HEAD_BUDGET.total_seconds()), "budget_time", NOW)
    assert over_budget(a, NOW) is None
    only = [a]
    assert order(only, NOW).head == 1
    steps = yielded(_m(1, steps_on_head=2), "budget_steps", NOW)
    assert over_budget(steps, NOW) is None
    # as head again, observed every five minutes until one second short of the budget
    seen = observed(a, NOW)
    for minute in range(5, 45, 5):
        seen = observed(seen, NOW + timedelta(minutes=minute))
    end = NOW + HEAD_BUDGET - SEC
    assert over_budget(seen, end) is None
    assert over_budget(seen, NOW + HEAD_BUDGET) == "budget_time"
    busy = replace(seen, busy=True)
    assert holds_turn(busy, NOW + timedelta(minutes=40)) and not holds_turn(
        busy, NOW + timedelta(hours=2)
    )


def test_a_second_time_yield_goes_behind_a_first_time_yield():
    first = yielded(_m(1), "budget_time", NOW)
    second = yielded(yielded(_m(2), "budget_time", NOW - timedelta(hours=1)), "budget_time", NOW)
    assert order([second, first], NOW).head == 1
    # same yields: the older yielded_at, then the issue
    old = replace(first, issue=5, yielded_at=NOW - timedelta(minutes=1))
    assert order([first, old], NOW).head == 5
    tie = replace(first, issue=0)
    assert order([first, tie], NOW).head == 0


def test_a_yielded_member_sits_behind_an_unyielded_one_even_with_a_fresher_stamp():
    gave_up = yielded(_m(1, live_pass=True), "budget_time", NOW)
    late = Member(9, None, False, False)
    assert order([gave_up, late], NOW).head == 9


def test_yielded_at_set_or_not_sorts_without_a_type_error():
    plain = _m(1, yields=1)
    gave_up = yielded(_m(2), "budget_time", NOW)
    assert order([gave_up, plain], NOW).head == 1
    assert order([plain, gave_up], NOW).head == 1


def test_two_fresh_busy_members_have_the_same_head_in_either_input_order():
    a, b = _m(1, busy=True, seen_at=NOW), _m(2, busy=True, seen_at=NOW)
    assert order([a, b], NOW).head == order([b, a], NOW).head == 1


@pytest.mark.parametrize(
    ("kw", "expected"),
    [
        ({"busy": True, "seen_at": NOW, "waits_on_ci": True}, 1),
        ({"waits_on_ci": True}, 2),
        ({"account_paused": True}, 2),
        ({"busy": True, "seen_at": NOW, "account_paused": True}, 1),
    ],
)
def test_busy_beats_the_drop_for_ci_and_the_paused_account(kw, expected):
    assert order([_m(1, **kw), _m(2)], NOW).head == expected


def test_an_old_anchor_does_not_beat_the_busy_member_seen_a_moment_ago():
    a = _m(1, busy=True, turn_at=T0, seen_at=None)
    b = _m(2, busy=True, seen_at=NOW - timedelta(minutes=3))
    assert order([a, b], NOW).head == 2


def test_a_stale_busy_member_stays_head_and_does_not_yield():
    stale = _m(1, busy=True, live_pass=True, seen_at=T0, charged_s=HEAD_BUDGET.total_seconds())
    result = order([stale, _m(2)], NOW)
    assert result.head == 1 and result.yielded == ()
    # a seen_at that could not be read is None: the same member, not holding the turn
    unread = replace(stale, seen_at=None)
    assert order([unread, _m(2)], NOW).head == 1
    over = replace(unread, busy=False)
    assert order([over, _m(2)], NOW).head == 2


def test_a_yielded_live_pass_that_is_not_busy_waits_behind_the_unyielded():
    a = _m(1, live_pass=True, charged_s=HEAD_BUDGET.total_seconds())
    result = order([a, _m(2)], NOW)
    assert result.head == 2 and result.yielded[0].member.live_pass


@pytest.mark.parametrize(
    ("kw", "reason"),
    [
        ({"charged_s": 2700.0}, "budget_time"),
        ({"charged_s": 2700.0, "merge_due": True}, None),
        ({"charged_s": 2700.0, "busy": True}, None),
        ({"steps_on_head": 2}, "budget_steps"),
        ({"steps_on_head": 1}, None),
        ({"charged_s": 2700.0, "steps_on_head": 2}, "budget_time"),
    ],
)
def test_over_budget_table(kw, reason):
    assert over_budget(_m(1, **kw), NOW) == reason


def test_a_future_seen_at_is_clamped_to_zero():
    assert head_time(_m(1, charged_s=30.0, seen_at=NOW + timedelta(hours=1)), NOW) == timedelta(
        seconds=30
    )


@pytest.mark.parametrize(
    "case",
    ["stays", "becomes", "loses", "skipped", "ineligible", "yields", "lone"],
)
def test_advance_folds_each_member_by_what_happened_to_it(case):
    seen = NOW - timedelta(minutes=5)
    a = _m(1, seen_at=seen, turn_at=seen, charged_s=60.0)
    b = _m(2)
    if case == "stays":
        result, folded = advance([a, b], NOW)
        assert result.head == 1 and folded == (observed(a, NOW), b)
        assert folded[0].charged_s == 360.0
    elif case == "becomes":
        result, folded = advance([b, _m(3)], NOW)
        assert result.head == 2 and folded == (observed(b, NOW), _m(3))
    elif case == "loses":
        older = _m(0, live_pass=False, queued_at=T0 - timedelta(days=1))
        result, folded = advance([a, older], NOW)
        assert result.head == 0 and folded == (left_head(a, NOW), observed(older, NOW))
        assert folded[0].seen_at is None and folded[0].turn_at == seen
    elif case == "skipped":
        result, folded = advance([replace(a, waits_on_ci=True), b], NOW)
        assert result.head == 2 and folded[0].seen_at is None and folded[0].charged_s == 360.0
    elif case == "ineligible":
        result, folded = advance([replace(a, waits_on_human=True), b], NOW)
        assert result.head == 2 and folded[0].seen_at is None
    elif case == "yields":
        over = replace(a, charged_s=HEAD_BUDGET.total_seconds())
        result, folded = advance([over, b], NOW)
        assert result.head == 2 and folded[0] == yielded(over, "budget_time", NOW)
        assert folded[1].turn_at == NOW and folded[1].seen_at == NOW
    else:
        result, folded = advance([a], NOW)
        assert result.head == 1 and folded == (observed(a, NOW),)


def test_a_chain_of_over_budget_heads_yields_in_one_call_and_is_idempotent():
    spent = HEAD_BUDGET.total_seconds()
    members = [_m(1, charged_s=spent), _m(2, charged_s=spent)]
    result, folded = advance(members, NOW)
    assert [y.member.issue for y in result.yielded] == [1, 2]
    assert result.head == 1
    assert folded[0].turn_at == NOW and folded[0].seen_at == NOW and folded[0].yields == 1
    assert folded[1].seen_at is None and folded[1].yields == 1
    again = order(folded, NOW)
    assert again.head == 1 and again.yielded == ()
    assert advance(folded, NOW)[1] == folded


def test_head_wrapper_refuses_facts_it_cannot_read():
    with pytest.raises(ValueError, match="busy"):
        head([_m(1, busy=True)])
    with pytest.raises(ValueError, match=r"charged_s"):
        head([_m(1, charged_s=1.0)])
    with pytest.raises(ValueError, match="issue 7"):
        head([_m(1), _m(7, yields=1)])
    assert head([_m(1, busy=True), _m(2)], NOW) == 1


def _entry(
    step: str | None, at: object, *, sha: str = "s", closed: bool = False, resolved: bool = False
):
    entry: dict[str, object] = {"head": sha, "at": at}
    if step:
        entry["step"] = step
    if closed:
        entry["closed_at"] = "c"
    if resolved:
        entry["resolved_at"] = "r"
    return entry


def _at(minutes: int) -> str:
    return (T0 + timedelta(minutes=minutes)).isoformat()


@pytest.mark.parametrize(
    ("entries", "since", "expected"),
    [
        ([_entry("sync_master", _at(1), closed=True)], None, 0),
        (
            [
                _entry("sync_master", _at(1), closed=True, resolved=True),
                _entry("re_review", _at(2)),
            ],
            T0,
            0,
        ),
        (
            [
                _entry("sync_master", _at(1), closed=True),
                _entry("sync_master", _at(2), closed=True),
            ],
            T0,
            2,
        ),
        ([_entry("re_review", _at(1)), _entry("re_review", _at(2))], T0, 1),
        ([_entry("sync_master", _at(1), closed=True, sha="other")], T0, 0),
        ([_entry("sync_master", _at(1), closed=True)], T0 + timedelta(minutes=2), 0),
        (
            [
                _entry("sync_master", "2026-11-10T12:01:00", closed=True),
                _entry("x", "x", closed=True),
            ],
            T0,
            0,
        ),
        ([_entry("sync_master", None, closed=True), _entry(None, _at(1), closed=True)], T0, 0),
    ],
)
def test_unproductive_steps(entries, since, expected):
    assert unproductive_steps(entries, "s", since) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-11-10T12:00:00+00:00", T0),
        ("2026-11-10T12:00:00Z", T0),
        ("2026-11-10T12:00:00", None),
        ("garbage", None),
        (None, None),
        (12, None),
    ],
)
def test_instant_is_aware_or_nothing(value, expected):
    assert instant(value) == expected


def _ago(minutes: float) -> datetime:
    return T0 - timedelta(minutes=minutes)


def test_resumed_refreshes_a_busy_head_left_unobserved_without_charging_the_gap():
    stale = Member(5, T0, False, False, busy=True, seen_at=_ago(40), charged_s=600.0)
    other = Member(6, T0, False, False)

    kept = resumed([stale, other], T0)

    assert kept == (replace(stale, seen_at=T0), other)
    assert head_time(kept[0], T0) == timedelta(seconds=600)


def test_resumed_refreshes_only_the_most_recent_of_two_busy_members():
    older = Member(5, T0, False, False, busy=True, seen_at=_ago(90))
    newer = Member(6, T0, False, False, busy=True, seen_at=_ago(40))

    kept = resumed([older, newer], T0)

    assert kept == (older, replace(newer, seen_at=T0))


@pytest.mark.parametrize(
    "member",
    [
        Member(5, T0, False, False, busy=False, seen_at=_ago(40)),
        Member(5, T0, False, False, busy=True, seen_at=_ago(5)),
        Member(5, T0, False, False, busy=True, seen_at=None),
    ],
    ids=["not busy", "seen within the gap", "never seen"],
)
def test_resumed_leaves_every_other_member_as_it_is(member):
    assert resumed([member], T0) == (member,)


def test_resumed_leaves_a_busy_head_alone_when_another_member_was_seen_within_the_gap():
    busy = Member(5, T0, False, False, busy=True, seen_at=_ago(40))
    fresh = Member(6, T0, False, False, seen_at=_ago(10))
    assert resumed([busy, fresh], T0) == (busy, fresh)


def test_a_resumed_busy_head_is_the_head_even_behind_an_older_stamp():
    busy = Member(
        9, T0 + timedelta(minutes=10), False, False, busy=True, seen_at=_ago(40), turn_at=_ago(60)
    )
    older = Member(1, T0 - timedelta(days=1), False, False)
    assert order([busy, older], T0).head == 1
    assert order(resumed([busy, older], T0), T0).head == 9


def _patch(before: Member, minutes: float = 0.0, **after) -> dict[str, object]:
    now = T0 + timedelta(minutes=minutes)
    return turn_patch(before, replace(before, **after), now)


def test_a_new_head_records_that_it_was_seen_and_its_turn():
    before = Member(5, T0, False, False)
    assert _patch(before, seen_at=T0, turn_at=T0) == {
        "head_seen_at": T0.isoformat(),
        "head_turn_at": T0.isoformat(),
    }


def test_a_new_head_that_has_a_turn_keeps_it():
    before = Member(5, T0, False, False, turn_at=_ago(30), charged_s=60.0)
    assert _patch(before, seen_at=T0) == {"head_seen_at": T0.isoformat()}


@pytest.mark.parametrize(
    ("minutes_ago", "written"),
    [(0.0, False), (HEAD_SEEN_EVERY.total_seconds() / 60 - 0.1, False), (5.0, True), (14.0, True)],
)
def test_a_head_seen_again_writes_only_every_head_seen_every(minutes_ago, written):
    before = Member(5, T0, False, False, turn_at=_ago(60), seen_at=_ago(minutes_ago))
    after = replace(before, seen_at=T0, charged_s=minutes_ago * 60)

    patch = turn_patch(before, after, T0)

    assert patch == (
        {"head_charged_s": round(minutes_ago * 60), "head_seen_at": T0.isoformat()}
        if written
        else {}
    )


def test_a_member_that_stops_being_head_folds_its_charge_and_clears_the_sighting():
    before = Member(5, T0, False, False, turn_at=_ago(60), seen_at=_ago(3), charged_s=100.0)
    patch = _patch(before, charged_s=280.0, seen_at=None)
    assert patch == {"head_charged_s": 280.0, "head_seen_at": None}


def test_a_member_that_was_never_head_has_nothing_to_write():
    before = Member(5, T0, False, False, charged_s=100.0)
    assert _patch(before) == {}


def test_a_yield_clears_the_turn_the_charge_and_the_sighting_and_marks_the_record():
    before = Member(5, T0, False, False, turn_at=_ago(60), seen_at=_ago(1), charged_s=2700.0)
    after = yielded(before, "budget_time", T0)

    assert turn_patch(before, after, T0) == {
        "head_turn_at": None,
        "head_charged_s": None,
        "head_seen_at": None,
        "head_yielded_at": T0.isoformat(),
        YIELD_MARK: 1,
    }


def test_a_yield_that_ends_the_call_as_head_again_writes_its_new_turn():
    before = Member(5, T0, False, False, turn_at=_ago(60), seen_at=_ago(1), charged_s=2700.0)
    after = observed(yielded(before, "budget_time", T0), T0)

    patch = turn_patch(before, after, T0)

    assert patch["head_turn_at"] == T0.isoformat()
    assert patch["head_seen_at"] == T0.isoformat()
    assert patch[YIELD_MARK] == 1


def test_a_member_that_yielded_long_ago_is_not_a_yield_again():
    before = Member(5, T0, False, False, yielded_at=_ago(30), yields=1)
    assert _patch(before) == {}


# --- GH-681: the fast lane facts ---------------------------------------------------------------


def _lane_head(**kw) -> Member:
    """A head that opens a lane: busy, seen a second ago, integrating, paths known, syncs left."""
    facts = {
        "busy": True,
        "seen_at": NOW - SEC,
        "integrating": True,
        "paths": frozenset({"a.py"}),
        "head_syncs_left": LANE_SYNCS_MIN,
    }
    return _m(1, **{**facts, **kw})


def _cand(issue: int = 2, **kw) -> Member:
    """A member that qualifies for the lane next to `_lane_head`."""
    facts = {
        "lane_decision": "merge",
        "clean": True,
        "holds_master": True,
        "paths": frozenset({"b.py"}),
    }
    return _m(issue, **{**facts, **kw})


LANE_NOT_READY = {
    "not_admitted": {"lane_decision": None},
    "unread_clean": {"clean": None},
    "dirty": {"clean": False},
    "paths_unknown": {"paths": None},
    "waits_on_human": {"waits_on_human": True},
    "busy": {"busy": True},
    "live_pass": {"live_pass": True},
    "waits_on_ci": {"waits_on_ci": True},
    "account_paused": {"account_paused": True},
    "stack_held": {"stack_held": True},
}


def test_lane_ready_holds_for_a_member_with_every_condition():
    assert lane_ready(_cand())
    assert lane_ready(_cand(paths=frozenset()))


@pytest.mark.parametrize("decision", ["merge", "ci_run", "run_checks"])
@pytest.mark.parametrize("holds", [True, False, None])
def test_lane_ready_does_not_ask_for_master_only_for_clean_and_an_admitted_decision(
    decision, holds
):
    member = _cand(lane_decision=decision, holds_master=holds)
    assert lane_ready(member)
    assert _lane([_lane_head(), member]) == (2,)
    assert not lane_ready(replace(member, clean=None))
    assert not lane_ready(replace(member, clean=False))


@pytest.mark.parametrize("facts", list(LANE_NOT_READY.values()), ids=list(LANE_NOT_READY))
def test_lane_ready_fails_on_each_condition_alone(facts):
    assert not lane_ready(_cand(**facts))


def _lane(members: list[Member]) -> tuple[int, ...]:
    return order(members, NOW).lanes


def test_the_lane_goes_to_a_clean_member_beside_a_busy_integrating_head():
    assert _lane([_lane_head(), _cand()]) == (2,)


@pytest.mark.parametrize(
    "facts",
    [
        {"head_merging": True},
        {"head_syncs_left": None},
        {"head_syncs_left": LANE_SYNCS_MIN - 1},
        {"paths": None},
    ],
    ids=["head_merging", "syncs_none", "syncs_low", "paths_none"],
)
@pytest.mark.parametrize("child", [{}, {"busy": False}, {"integrating": False}])
def test_a_head_missing_a_condition_opens_no_lane_with_or_without_a_child(facts, child):
    assert _lane([_lane_head(**facts, **child), _cand()]) == ()


def test_a_yielded_head_is_not_the_head_and_opens_no_lane():
    old = _lane_head(busy=False, seen_at=None, yielded_at=T0, yields=1)
    result = order([old, _cand()], NOW)
    assert result.head == 2
    assert result.lanes == ()


def test_a_head_that_waits_on_ci_with_no_child_is_not_the_head():
    waiting = _lane_head(busy=False, waits_on_ci=True)
    assert order([waiting, _cand()], NOW).head == 2


def test_an_idle_head_that_waits_with_no_running_run_opens_three_lanes():
    members = [_lane_head(busy=False, head_merging=False, waits_on_ci=False)]
    members += [_disjoint(n) for n in (2, 3, 4)]
    assert order(members, NOW).lanes == (2, 3, 4)


def test_a_head_seen_exactly_gap_max_ago_still_opens_a_lane():
    assert _lane([_lane_head(seen_at=NOW - GAP_MAX), _cand()]) == (2,)


def test_more_syncs_than_the_minimum_open_a_lane():
    assert _lane([_lane_head(head_syncs_left=LANE_SYNCS_MIN + 3), _cand()]) == (2,)


@pytest.mark.parametrize(
    ("head_paths", "member_paths"),
    [
        (frozenset({"a.py"}), frozenset({"a.py", "b.py"})),
        (frozenset({"old.py", "new.py"}), frozenset({"old.py"})),
        (frozenset({"a.py"}), None),
    ],
    ids=["overlap", "rename", "member_unknown"],
)
def test_overlapping_or_unknown_paths_open_no_lane(head_paths, member_paths):
    assert _lane([_lane_head(paths=head_paths), _cand(paths=member_paths)]) == ()


def test_an_empty_head_diff_opens_a_lane_and_an_empty_member_diff_gets_it():
    assert _lane([_lane_head(paths=frozenset()), _cand()]) == (2,)
    assert _lane([_lane_head(), _cand(paths=frozenset())]) == (2,)


def test_only_the_oldest_ready_member_gets_the_lane():
    members = [_lane_head(), _cand(5), _cand(3), _cand(4)]
    assert _lane(members) == (3,)
    assert _lane(list(reversed(members))) == (3,)
    stamp = T0 + timedelta(minutes=2)
    tie = [_lane_head(), _cand(8, queued_at=stamp), _cand(6, queued_at=stamp)]
    assert _lane(tie) == (6,)


def test_an_older_member_that_overlaps_does_not_block_a_younger_disjoint_one():
    overlapping = _cand(2, paths=frozenset({"a.py"}))
    assert _lane([_lane_head(), overlapping, _cand(3)]) == (3,)


def test_a_head_that_yielded_in_this_call_opens_no_lane():
    stuck = _lane_head(busy=False, seen_at=None, charged_s=HEAD_BUDGET.total_seconds())
    result = order([stuck, _cand()], NOW)
    assert result.yielded and result.head == 2
    assert result.lanes == ()


def test_a_lone_eligible_member_gets_no_lane():
    assert _lane([_lane_head()]) == ()
    assert _lane([_lane_head(), _cand(waits_on_human=True)]) == ()


@pytest.mark.parametrize("facts", [{"waits_on_ci": True}, {"account_paused": True}])
def test_a_member_that_cannot_advance_never_gets_the_lane(facts):
    assert _lane([_lane_head(), _cand(**facts)]) == ()


def test_a_busy_member_is_not_lane_ready_so_it_never_gets_the_lane():
    assert _lane([_lane_head(), _cand(busy=True)]) == ()


def test_advance_passes_the_lane_through_and_leaves_the_head_and_yields_alone():
    members = [_lane_head(), _cand()]
    with_lane = advance(members, NOW)
    bare = advance([replace(m, lane_decision=None, clean=None) for m in members], NOW)
    assert with_lane[0].lanes == (2,) and bare[0].lanes == ()
    assert (with_lane[0].head, with_lane[0].yielded) == (bare[0].head, bare[0].yielded)


# --- lane_reason ---------------------------------------------------------------------------------

LANE_REASONS: dict[LaneReason, tuple[Member | None, Member]] = {
    "no_head": (None, _cand()),
    "head_merging": (_lane_head(head_merging=True), _cand()),
    "head_paths_unknown": (_lane_head(paths=None), _cand()),
    "head_sync_budget": (_lane_head(head_syncs_left=None), _cand()),
    "member_paths_unknown": (_lane_head(), _cand(paths=None)),
    "paths_overlap": (_lane_head(), _cand(paths=frozenset({"a.py"}))),
    "stack_parent_unmerged": (_lane_head(), _cand(stack_held=True)),
    "not_merge_ready": (
        _lane_head(),
        _cand(lane_decision=None, not_candidate="not_merge_ready"),
    ),
    "backed_off": (_lane_head(), _cand(lane_decision=None, not_candidate="backed_off")),
}
LEGACY_REASONS = {"holds_master_unknown", "lacks_master"}
GREEDY_REASONS = {"lane_overlap", "lanes_full"}
"""Reasons that need several members: `test_lanes_*` below produce them."""
HEAD_STATE_REASONS: set[str] = set()
LEGACY_REASONS |= {"head_not_integrating"}
"""Kept in the type so a value already written still reads; no member has them as an obstacle."""


def test_lane_reason_covers_every_reason_of_the_type_but_the_legacy_ones():
    covered = set(LANE_REASONS) | LEGACY_REASONS | GREEDY_REASONS | HEAD_STATE_REASONS
    assert covered == set(get_args(LaneReason))
    assert not set(LANE_REASONS) & (LEGACY_REASONS | GREEDY_REASONS | HEAD_STATE_REASONS)


@pytest.mark.parametrize("holds", [True, False, None])
def test_holding_master_is_never_an_obstacle_of_a_member(holds):
    assert lane_reason(_cand(holds_master=holds), _lane_head(), NOW) is None


@pytest.mark.parametrize("why", ["not_merge_ready", "backed_off"])
def test_a_clean_member_that_is_not_a_candidate_gets_its_not_candidate_before_the_head(why):
    member = _cand(lane_decision=None, not_candidate=why)
    for head_ in (None, _lane_head(paths=None), _lane_head()):
        assert lane_reason(member, head_, NOW) == why
    assert _lane([_lane_head(), member]) == ()
    assert lane_reason(replace(member, clean=None), _lane_head(), NOW) is None
    assert lane_reason(replace(member, clean=False), _lane_head(), NOW) is None


@pytest.mark.parametrize("reason", list(LANE_REASONS))
def test_lane_reason_names_each_obstacle(reason):
    head_, member = LANE_REASONS[reason]
    assert lane_reason(member, head_, NOW) == reason


@pytest.mark.parametrize(
    "head_",
    [
        _lane_head(busy=False),
        _lane_head(seen_at=None),
        _lane_head(seen_at=NOW - GAP_MAX - SEC),
        _lane_head(integrating=False),
        _lane_head(busy=False, seen_at=None, integrating=False),
    ],
    ids=["idle", "never_seen", "seen_too_long_ago", "not_integrating", "idle_unseen"],
)
def test_a_head_that_is_neither_busy_nor_integrating_still_opens_a_lane(head_):
    # GH-1213: only what the head can still do to master matters, not what it is doing.
    assert lane_reason(_cand(), head_, NOW) is None
    assert _lane([head_, _cand()]) == (2,)


def test_the_head_is_checked_before_the_member():
    member = _cand(paths=None)
    assert lane_reason(member, _lane_head(head_merging=True), NOW) == "head_merging"
    assert lane_reason(member, _lane_head(paths=None), NOW) == "head_paths_unknown"
    assert lane_reason(member, _lane_head(head_syncs_left=1), NOW) == "head_sync_budget"
    assert lane_reason(member, _lane_head(), NOW) == "member_paths_unknown"


def test_the_syncs_are_compared_to_the_minimum():
    low = _lane_head(head_syncs_left=LANE_SYNCS_MIN - 1)
    assert lane_reason(_cand(), low, NOW) == "head_sync_budget"
    assert lane_reason(_cand(), _lane_head(head_syncs_left=LANE_SYNCS_MIN), NOW) is None


@pytest.mark.parametrize(
    "member",
    [_cand(lane_decision=None), _cand(clean=False), _cand(clean=None)],
    ids=["not_admitted_no_reason", "dirty", "unread"],
)
def test_a_member_that_is_not_clean_or_has_no_not_candidate_gets_no_reason(member):
    assert lane_reason(member, None, NOW) is None
    assert lane_reason(member, _lane_head(integrating=False), NOW) is None


def test_the_lane_member_has_no_reason():
    assert lane_reason(_cand(), _lane_head(), NOW) is None


def test_no_reason_does_not_mean_the_lane():
    younger = _cand(3)
    assert _lane([_lane_head(), younger, _cand(2)]) == (2,)
    assert lane_reason(younger, _lane_head(), NOW) is None
    live = _cand(2, live_pass=True)
    assert lane_reason(live, _lane_head(), NOW) is None
    assert _lane([_lane_head(), live]) == ()


# --- GH-1213: up to LANES_MAX lanes, chosen greedily -----------------------------------------


def _disjoint(issue: int, **kw) -> Member:
    """A candidate whose only path is its own, so it overlaps no other member."""
    return _cand(issue, paths=frozenset({f"{issue}.py"}), **kw)


def test_the_lane_cap_is_three():
    assert LANES_MAX == 3


def test_three_disjoint_members_beside_an_integrating_head_get_three_lanes_oldest_first():
    older = T0 - timedelta(minutes=5)
    members = [
        _lane_head(),
        _disjoint(7),
        _disjoint(5, queued_at=older),
        _disjoint(6, queued_at=older),
    ]
    result = order(members, NOW)
    assert result.lanes == (5, 6, 7)
    assert lanes(members, members[0], NOW) == ((5, 6, 7), {})


def test_a_member_overlapping_a_chosen_lane_gets_lane_overlap_and_a_younger_one_still_opens():
    older = T0 - timedelta(minutes=5)
    first = _disjoint(5, queued_at=older)
    clash = _cand(6, paths=frozenset({"5.py", "x.py"}), queued_at=older)
    later = _disjoint(7)
    picked, reasons = lanes([_lane_head(), first, clash, later], _lane_head(), NOW)
    assert picked == (5, 7)
    assert reasons == {6: "lane_overlap"}


def test_a_fourth_disjoint_member_gets_lanes_full():
    members = [_lane_head(), *(_disjoint(n) for n in (2, 3, 4, 5))]
    picked, reasons = lanes(members, members[0], NOW)
    assert picked == (2, 3, 4)
    assert reasons == {5: "lanes_full"}


def test_lane_overlap_wins_over_lanes_full_for_a_member_that_overlaps_a_chosen_lane():
    members = [
        _lane_head(),
        *(_disjoint(n) for n in (2, 3, 4)),
        _cand(5, paths=frozenset({"2.py"})),
    ]
    assert lanes(members, members[0], NOW)[1] == {5: "lane_overlap"}


def test_a_member_with_unknown_paths_never_gets_a_lane_and_does_not_fill_one():
    members = [_lane_head(), _cand(2, paths=None), _disjoint(3)]
    assert lanes(members, members[0], NOW) == ((3,), {2: "member_paths_unknown"})


def test_unknown_head_paths_are_never_disjoint_whatever_the_member():
    head_ = _lane_head(paths=None)
    picked, reasons = lanes([head_, _disjoint(2), _cand(3, paths=frozenset())], head_, NOW)
    assert picked == ()
    assert reasons == {2: "head_paths_unknown", 3: "head_paths_unknown"}


def test_a_member_overlapping_the_head_gets_paths_overlap_not_a_lane_reason():
    members = [_lane_head(), _cand(2, paths=frozenset({"a.py"})), _disjoint(3)]
    assert lanes(members, members[0], NOW) == ((3,), {2: "paths_overlap"})


def test_lane_overlap_and_lanes_full_go_only_to_a_member_that_would_have_opened():
    busy = _cand(3, paths=frozenset({"2.py"}), busy=True)
    waiting = _cand(4, paths=frozenset({"2.py"}), waits_on_ci=True)
    members = [_lane_head(), _disjoint(2), busy, waiting]
    assert lanes(members, members[0], NOW) == ((2,), {})


def test_an_idle_head_opens_the_lanes_and_a_merging_head_none():
    idle = _lane_head(busy=False)
    members = [idle, _disjoint(2), _disjoint(3)]
    assert order(members, NOW).lanes == (2, 3)
    merging = replace(idle, head_merging=True)
    assert lanes(members, merging, NOW) == ((), {2: "head_merging", 3: "head_merging"})


def test_no_head_gives_no_lanes():
    assert lanes([_disjoint(2)], None, NOW) == ((), {2: "no_head"})


def test_a_member_that_is_not_clean_gets_neither_a_lane_nor_a_reason():
    members = [_lane_head(), _disjoint(2, clean=None), _disjoint(3, clean=False)]
    assert lanes(members, members[0], NOW) == ((), {})


def test_the_head_is_never_its_own_lane():
    head_ = _lane_head()
    assert lanes([head_, _disjoint(2)], head_, NOW)[0] == (2,)
    assert 1 not in lanes([head_, replace(head_, lane_decision="merge", clean=True)], head_, NOW)[0]


@pytest.mark.parametrize(
    ("lane_issues", "head_exempt", "expected"),
    [
        ((5, 6, 7), False, (5, 6, 7)),
        ((5,), False, (5,)),
        ((), False, ()),
        ((5, 6, 7), True, ()),
        ((), True, ()),
    ],
)
def test_lanes_open_is_empty_for_an_exempt_head_and_the_lanes_otherwise(
    lane_issues, head_exempt, expected
):
    assert lanes_open(lane_issues, head_exempt) == expected


LANE_SCENARIOS = [
    [_lane_head(), _cand()],
    [_lane_head(), _cand(5), _cand(3)],
    [_lane_head(), _cand(2, paths=frozenset({"a.py"})), _cand(3)],
    [_lane_head(paths=frozenset()), _cand(2, paths=frozenset())],
    [_lane_head(integrating=False), _cand()],
    [_lane_head(), _cand(live_pass=True)],
    [_lane_head(), _cand(waits_on_ci=True)],
    [_lane_head(), _cand(lane_decision=None), _cand(3)],
    [_lane_head(busy=False), _cand(), _cand(3)],
]


@pytest.mark.parametrize("members", LANE_SCENARIOS)
def test_the_lane_member_has_no_reason_and_is_ready(members):
    result = order(members, NOW)
    by_issue = {m.issue: m for m in members}
    for issue in result.lanes:
        member = by_issue[issue]
        assert lane_reason(member, by_issue[result.head], NOW) is None
        assert lane_ready(member)


def test_the_consistency_table_has_scenarios_with_and_without_a_lane():
    picked = [order(members, NOW).lanes for members in LANE_SCENARIOS]
    assert any(picked) and not all(picked)


# --- integrates ----------------------------------------------------------------------------------

INTEGRATES = {"role": True, "land_model": True, "merge": False, "land_checks": False}


def test_integrates_is_decided_for_every_run_kind():
    assert set(get_args(rules.RunKind)) == set(INTEGRATES)
    for kind, expected in INTEGRATES.items():
        assert integrates(kind) is expected


def test_an_unknown_kind_does_not_integrate():
    assert integrates("something_else") is False


# --- defaults ------------------------------------------------------------------------------------

DEFAULT_SCENARIOS = [
    [_m(1), _m(2), _m(3)],
    [_m(1, live_pass=True), _m(2)],
    [_m(1, waits_on_human=True), _m(2)],
    [_m(1, busy=True, seen_at=NOW - SEC), _m(2)],
    [_m(1, charged_s=HEAD_BUDGET.total_seconds()), _m(2)],
    [_m(1)],
    [],
]


@pytest.mark.parametrize("members", DEFAULT_SCENARIOS)
def test_default_lane_facts_change_nothing_and_leave_the_lane_unset(members):
    result = order(members, NOW)
    assert result.lanes == ()
    assert result.head == head(members, NOW)
    assert advance(members, NOW)[0] == result
    assert all(not lane_ready(m) for m in members)


def test_lane_facts_alone_do_not_move_the_head_or_the_yields():
    plain = [_m(1, busy=True, seen_at=NOW - SEC), _m(2), _m(3)]
    rich = [
        replace(
            m,
            lane_decision="merge",
            clean=True,
            holds_master=True,
            paths=frozenset({str(m.issue)}),
            integrating=True,
        )
        for m in plain
    ]
    rich[0] = replace(rich[0], head_syncs_left=LANE_SYNCS_MIN)
    assert order(rich, NOW).lanes == (2, 3)  # disjoint paths: both open
    assert (order(rich, NOW).head, order(rich, NOW).yielded) == (
        order(plain, NOW).head,
        order(plain, NOW).yielded,
    )
    assert advance(rich, NOW)[0].head == advance(plain, NOW)[0].head


LANE_FIELD_VALUES = {
    "lane_decision": "merge",
    "not_candidate": "backed_off",
    "clean": True,
    "holds_master": False,
    "integrating": True,
    "paths": frozenset(),
    "head_syncs_left": 0,
    "stack_held": True,
    "conflicts": True,
    "conflict_refusal": True,
    "lane_sessions_on_sha": 1,
    "lane_sessions": 1,
    "backed_off": True,
    "lane_open": True,
    "not_ready": True,
}


@pytest.mark.parametrize("name", list(LANE_FIELD_VALUES))
def test_head_without_now_rejects_each_lane_fact_off_its_default(name):
    assert name in {f.name for f in fields(Member)}
    with pytest.raises(ValueError, match=name):
        head([_m(1, **{name: LANE_FIELD_VALUES[name]})])
    assert head([_m(1)]) == 1


# --- GH-681 part 2: the verdict on a member's fast-lane merge ------------------------------

SHA, SHA_MASTER = "a" * 40, "b" * 40
ADMITTED_AT = "2026-11-12T10:00:00+00:00"


def _lane_doc(**over):
    raw = {
        "lane_admitted": {"head_issue": 7, "pr_head": SHA, "master": SHA_MASTER, "at": ADMITTED_AT},
        "auto_merged_at": "2026-11-12T10:05:00+00:00",
        "auto_merge_head": SHA,
        "auto_merge_master": SHA_MASTER,
    }
    raw.update(over)
    return raw


def test_the_verdict_records_a_merge_on_the_admitted_head_and_master_after_the_admission():
    assert lane_merge_verdict(_lane_doc()) == "record"


def test_the_verdict_compares_instants_not_strings():
    # "Z" and "+00:00" are one instant; a string compare would call the merge earlier.
    assert lane_merge_verdict(_lane_doc(auto_merged_at="2026-11-12T10:00:01Z")) == "record"
    assert lane_merge_verdict(_lane_doc(auto_merged_at="2026-11-12T10:00:00Z")) is None
    earlier = _lane_doc(auto_merged_at="2026-11-12T09:59:59Z")
    assert lane_merge_verdict(earlier) is None


def test_the_verdict_accepts_the_shas_at_any_recorded_length():
    assert lane_merge_verdict(_lane_doc(auto_merge_head=SHA[:12])) == "record"


@pytest.mark.parametrize("field", ["auto_merge_head", "auto_merge_master"])
def test_the_verdict_marks_a_merge_on_another_sha_or_master_not_lane(field):
    assert lane_merge_verdict(_lane_doc(**{field: "c" * 40})) == "not_lane"
    assert lane_merge_verdict(_lane_doc(**{field: None})) == "not_lane"


@pytest.mark.parametrize(
    "over",
    [
        {"lane_admitted": None},
        {"lane_admitted": "x"},
        {"lane_recorded": "2026-11-12T11:00:00+00:00"},
        {"lane_recorded": "not_lane"},
        {"auto_merged_at": None},
        {"auto_merged_at": "not a time"},
        {"auto_merged_at": "2026-11-12T10:05:00"},
        {"auto_merged_at": 5},
    ],
)
def test_the_verdict_is_none_unless_an_admission_is_open_and_the_merge_reads(over):
    assert lane_merge_verdict(_lane_doc(**over)) is None


def test_the_verdict_is_none_when_the_admission_instant_does_not_parse():
    raw = _lane_doc()
    raw["lane_admitted"] = {**raw["lane_admitted"], "at": "yesterday"}
    assert lane_merge_verdict(raw) is None


def test_the_verdict_is_none_without_any_lane_key():
    assert lane_merge_verdict({"auto_merged_at": "2026-11-12T10:05:00+00:00"}) is None


def test_the_record_limits():
    assert LANE_MERGES_MAX == 20
    assert LANE_RECORD_WINDOW == timedelta(days=7)


# --- GH-838 part 2: a stacked child whose parent has not reached upstream ----------------------


def test_a_held_child_is_never_cabeza_beside_an_escalated_parent():
    parent = _m(5, waits_on_human=True)
    child = _m(1, stack_held=True)  # approved earlier than its parent
    assert order([parent, child], NOW).head is None
    assert head([_m(7), child], NOW) == 7


def test_once_the_parent_merged_the_child_is_cabeza_again():
    parent = _m(5, waits_on_human=True)
    child = _m(1, stack_held=False)
    assert order([parent, child], NOW).head == 1


def test_a_held_member_is_dropped_even_when_busy_or_with_a_live_pass():
    held = _m(1, stack_held=True, busy=True, live_pass=True, seen_at=NOW - SEC)
    assert order([held, _m(2)], NOW).head == 2


def test_a_held_child_beside_a_head_that_is_not_its_parent_gets_the_stacking_reason():
    head_, child = _lane_head(), _cand(stack_held=True)
    assert lane_reason(child, head_, NOW) == "stack_parent_unmerged"
    assert order([head_, child], NOW).lanes == ()
    assert order([head_, _cand(stack_held=False)], NOW).lanes == (2,)


def test_the_stacking_reason_wins_over_the_head_obstacles_and_the_members_own():
    child = _cand(stack_held=True, paths=None)
    for head_ in (None, _lane_head(paths=None), _lane_head(integrating=False)):
        assert lane_reason(child, head_, NOW) == "stack_parent_unmerged"


def test_a_held_member_that_is_not_clean_gets_no_reason():
    assert lane_reason(_cand(stack_held=True, clean=None), _lane_head(), NOW) is None
    assert lane_reason(_cand(stack_held=True, clean=False), _lane_head(), NOW) is None


@pytest.mark.parametrize("decision", ["merge", "ci_run", "run_checks"])
def test_a_clean_stacked_child_with_a_decision_never_gets_the_lane(decision):
    child = _cand(2, stack_held=True, lane_decision=decision)
    assert not lane_ready(child)
    assert order([_lane_head(), child], NOW).lanes == ()
    # Older than its parent or not, a held child never takes the lane from a free member.
    assert order([_lane_head(), child, _cand(3)], NOW).lanes == (3,)
    assert lane_reason(child, _lane_head(), NOW) == "stack_parent_unmerged"


def test_a_held_member_is_not_charged_or_yielded_by_advance():
    held = _m(1, stack_held=True)
    result, folded = advance([held, _m(2)], NOW)
    assert result.yielded == () and result.head == 2
    assert folded[0] == held


def test_a_member_without_stack_held_orders_as_before():
    assert Member(1, T0, False, False).stack_held is False
    members = [_m(5), _m(2, waits_on_human=True), _m(9, live_pass=True)]
    assert order(members, NOW) == order([replace(m, stack_held=False) for m in members], NOW)


# --- GH-975: the decisions that may merge beside the head --------------------------------------


def test_the_lane_admits_exactly_merge_ci_run_and_run_checks_with_no_reason():
    assert LANE_DECISIONS == {("merge", None), ("ci_run", None), ("run_checks", None)}
    for kind in ("merge", "ci_run", "run_checks"):
        assert lane_decision_of(kind, None) == kind


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        ("wait", None),
        ("refuse", None),
        ("refuse", "ci_untrusted_no_dispatch"),
        ("refuse", "ci_stale_exhausted"),
        ("refuse", "ci_no_verdict"),
        ("merge", "merge_failed"),
        ("ci_run", "ci_failed"),
        ("run_checks", "checks_failed"),
        ("something_else", None),
    ],
)
def test_the_lane_admits_no_refusal_no_wait_and_no_decision_with_a_reason(kind, reason):
    assert lane_decision_of(kind, reason) is None


def _chain_lane(syncs_left: int) -> tuple[int, ...]:
    return _lane([_lane_head(head_syncs_left=syncs_left), _cand()])


def test_a_chain_of_lane_openings_stops_by_the_head_budget():
    """Each lane merge costs the head a sync; from `LANDING_SYNCS_MAX` the lane opens while the
    head has `LANE_SYNCS_MIN` left or more and then closes with `head_sync_budget`: the last
    opening leaves the head one sync for its own move."""
    opened = []
    for spent in range(LANDING_SYNCS_MAX + 1):
        left = LANDING_SYNCS_MAX - spent
        lane = _chain_lane(left)
        opened.append(bool(lane))
        if not lane:
            assert lane_reason(_cand(), _lane_head(head_syncs_left=left), NOW) == "head_sync_budget"
    assert opened == [True] * (LANDING_SYNCS_MAX - LANE_SYNCS_MIN + 1) + [False] * LANE_SYNCS_MIN


def test_a_busy_head_with_lane_merges_never_yields_whatever_it_spent():
    head_ = _lane_head(charged_s=HEAD_BUDGET.total_seconds() * 3, steps_on_head=5)
    result = order([head_, _cand(), _cand(3, lane_decision="ci_run")], NOW)
    assert result.yielded == ()
    assert (result.head, result.lanes) == (1, (2,))


def test_when_the_heads_child_ends_the_lane_stays_open_and_the_head_stays_first():
    working = _lane_head()
    done = replace(working, busy=False, integrating=False)
    assert order([working, _cand()], NOW).lanes == (2,)
    after = order([done, _cand()], NOW)
    assert (after.head, after.lanes, after.yielded) == (1, (2,), ())
    assert lane_reason(_cand(), done, NOW) is None


# --- GH-1304: conflict lanes beside the head ---------------------------------------------------


def _chead(**kw) -> Member:
    """A head with known paths; its sync budget is not set, and a conflict lane does not care."""
    return _m(1, **{"paths": frozenset({"a.py"}), **kw})


def _clane(issue: int = 2, **kw) -> Member:
    """A member that qualifies for a conflict lane beside `_chead`."""
    facts = {"conflicts": True, "conflict_refusal": True, "paths": frozenset({f"{issue}.py"})}
    return _m(issue, **{**facts, **kw})


def _cl(members, free_slots=3, cap=None, fast=(), head_=None):
    return conflict_lanes(members, head_ or _chead(), free_slots, cap, fast)


def test_free_slots_give_that_many_lanes_oldest_first_and_the_head_is_never_counted():
    members = [_chead(), _clane(4), _clane(2), _clane(3)]
    assert _cl(members, 3) == (2, 3, 4)
    assert _cl(members, 1) == (2,)
    assert _cl(members, 0) == ()
    assert _cl(members, -1) == ()


def test_the_cap_cuts_the_slots_and_none_means_the_free_slots():
    members = [_chead(), _clane(2), _clane(3)]
    assert _cl(members, 2, cap=0) == ()
    assert _cl(members, 2, cap=1) == (2,)
    assert _cl(members, 1, cap=5) == (2,)
    assert _cl(members, 2, cap=None) == (2, 3)


def test_the_older_member_takes_the_only_slot_and_ties_go_by_issue():
    assert _cl([_chead(), _clane(5, queued_at=T0), _clane(3, queued_at=T0)], 1) == (3,)
    assert _cl([_chead(), _clane(5, queued_at=None), _clane(9)], 1) == (9,)


def test_a_conflict_lane_opens_beside_a_full_set_of_fast_lanes():
    fast = tuple(range(10, 10 + LANES_MAX))
    assert _cl([_chead(), _clane(2)], 1, fast=fast) == (2,)


@pytest.mark.parametrize(
    "facts",
    [
        {"paths": frozenset({"a.py", "z.py"})},
        {"paths": None},
        {"conflicts": None},
        {"conflicts": False},
        {"conflict_refusal": False},
        {"clean": True},
        {"waits_on_human": True},
        {"stack_held": True},
        {"backed_off": True},
        {"not_candidate": "backed_off"},
        {"busy": True},
        {"lane_open": True},
        {"lane_sessions_on_sha": CONFLICT_LANE_SESSIONS_PER_SHA},
        {"lane_sessions": CONFLICT_LANE_SESSIONS_MAX},
    ],
)
def test_a_member_with_any_of_these_facts_gets_no_conflict_lane(facts):
    assert _cl([_chead(), _clane(2, **facts)]) == ()


@pytest.mark.parametrize(
    "facts",
    [
        {"clean": None},
        {"clean": False},
        {"not_candidate": "not_merge_ready"},
        {"lane_sessions_on_sha": CONFLICT_LANE_SESSIONS_PER_SHA - 1},
        {"lane_sessions": CONFLICT_LANE_SESSIONS_MAX - 1},
        {"yielded_at": NOW, "yields": 1},
    ],
)
def test_these_facts_leave_a_member_eligible(facts):
    assert _cl([_chead(), _clane(2, **facts)]) == (2,)


def test_a_member_in_fast_is_excluded_and_the_next_takes_its_slot():
    assert _cl([_chead(), _clane(2), _clane(3)], 1, fast=(2,)) == (3,)


def test_a_lane_open_member_takes_no_slot_and_the_next_one_gets_it():
    assert _cl([_chead(), _clane(2, lane_open=True), _clane(3)], 1) == (3,)


@pytest.mark.parametrize(
    "head_",
    [None, _chead(head_merging=True), _chead(paths=None)],
    ids=["no_head", "head_merging", "head_paths_unknown"],
)
def test_a_head_that_cannot_be_read_opens_no_conflict_lane(head_):
    assert conflict_lanes([_clane(2)], head_, 3) == ()


def test_the_heads_sync_budget_does_not_block_a_conflict_lane():
    assert _cl([_chead(head_syncs_left=0), _clane(2)], head_=_chead(head_syncs_left=0)) == (2,)


def test_order_fills_the_conflict_lanes_from_the_eligible_members():
    members = [_chead(), _clane(2), _clane(3, account_paused=True), _clane(4)]
    assert order(members, NOW, free_slots=3).conflict_lanes == (2, 4)
    assert order(members, NOW, free_slots=1, cap=5).conflict_lanes == (2,)
    assert order(members, NOW).conflict_lanes == ()


def test_order_keeps_a_member_that_yielded_the_head_eligible_for_a_lane():
    over = HEAD_BUDGET.total_seconds()
    result = order([_clane(1, charged_s=over), _m(2, paths=frozenset({"h.py"}))], NOW, free_slots=1)
    assert [y.member.issue for y in result.yielded] == [1] and result.head == 2
    assert result.conflict_lanes == (1,)


def test_order_never_counts_a_fast_lane_in_the_conflict_slots():
    members = [_lane_head(), _cand(2), _clane(3, paths=frozenset({"c.py"}))]
    result = order(members, NOW, free_slots=1)
    assert result.lanes == (2,) and result.conflict_lanes == (3,)


def test_the_unchosen_fast_lane_member_is_excluded_from_the_conflict_lane():
    members = [_lane_head(), _cand(2, conflicts=True, conflict_refusal=True)]
    result = order(members, NOW, free_slots=1)
    assert result.lanes == (2,) and result.conflict_lanes == ()


# --- GH-1304: a running lane is not a head candidate ----------------------------------------


def _running(issue: int, **kw) -> Member:
    return _m(issue, lane_open=True, busy=True, **kw)


def test_the_oldest_member_with_a_running_lane_leaves_the_head_to_the_next():
    assert order([_running(1), _m(2)], NOW).head == 2


def test_a_live_lane_does_not_win_tier_2():
    assert order([_running(1, live_pass=True), _m(2), _m(3, live_pass=True)], NOW).head == 3
    assert order([_running(1, live_pass=True), _m(2)], NOW).head == 2


def test_a_lone_member_with_a_running_lane_is_still_head():
    assert order([_running(1)], NOW).head == 1


def test_a_lane_open_member_that_is_not_busy_can_still_be_head():
    assert order([_m(1, lane_open=True), _m(2)], NOW).head == 1


def test_a_head_that_holds_its_turn_keeps_it_with_a_running_lane_beside_an_older_member():
    members = [_m(1), _running(2, seen_at=NOW - SEC)]
    assert order(members, NOW).head == 2


def test_a_member_that_left_the_head_and_is_busy_with_a_lane_does_not_win_tier_1():
    left = left_head(_running(1, seen_at=NOW - SEC), NOW)
    assert order([left, _m(2)], NOW).head == 2


def test_a_yielded_member_that_is_busy_with_a_lane_does_not_win_tier_1():
    gave_up = yielded(_running(1, seen_at=NOW - SEC), "budget_time", NOW)
    assert order([gave_up, _m(2)], NOW).head == 2


def test_a_yielded_head_stays_head_and_does_not_yield_again_while_the_other_runs_a_lane():
    yielded_a = yielded(_m(1), "budget_time", NOW)
    result = order([yielded_a, _running(2)], NOW)
    assert (result.head, result.yielded) == (1, ())


def test_an_over_budget_head_does_not_yield_to_a_member_running_a_lane():
    over = HEAD_BUDGET.total_seconds()
    result = order([_m(1, charged_s=over), _running(2)], NOW)
    assert (result.head, result.yielded) == (1, ())


def test_when_every_member_runs_a_lane_the_usual_tiers_apply_over_all_of_them():
    assert order([_running(2, live_pass=True), _running(1)], NOW).head == 2
    result = order([_running(2), _running(1)], NOW)
    assert (result.head, result.yielded) == (1, ())  # a busy head never yields


# --- GH-1304: lane entries, the turn and the defaults ----------------------------------------


def test_unproductive_steps_ignores_lane_entries():
    entry = {"head": "abc", "step": "sync_master", "at": NOW.isoformat(), "closed_at": "x"}
    assert unproductive_steps([entry], "abc", T0) == 1
    assert unproductive_steps([entry, conflict_lane_entry(entry)], "abc", T0) == 1
    assert unproductive_steps([conflict_lane_entry(entry)] * 3, "abc", T0) == 0


def test_the_turn_has_precedence_head_then_conflict_lane_then_waiting():
    assert turn_of(1, 1, (1, 2)) == "head"
    assert turn_of(2, 1, (1, 2)) == "conflict_lane"
    assert turn_of(3, 1, (1, 2)) == "waiting"
    assert turn_of(2, None, [2]) == "conflict_lane"
    assert turn_of(1, 1) == "head" and turn_of(2, 1) == "waiting" and turn_of(1, None) == "waiting"


@pytest.mark.parametrize("members", DEFAULT_SCENARIOS)
def test_with_defaults_order_has_no_conflict_lane(members):
    result = order(members, NOW)
    assert result.conflict_lanes == ()
    assert result == order(members, NOW, 0, None)
    assert (result.head, result.yielded, result.lanes) == (
        head(members, NOW),
        result.yielded,
        lanes(members, _first_head(members, result.head), NOW)[0],
    )


def _first_head(members, issue):
    return next((m for m in members if m.issue == issue), None)


def test_advance_defaults_give_no_conflict_lane_and_forward_free_slots_and_cap():
    members = [_chead(), _clane(2), _clane(3), _clane(4)]
    assert advance(members, NOW)[0].conflict_lanes == ()
    assert advance(members, NOW, free_slots=3)[0].conflict_lanes == (2, 3, 4)
    assert advance(members, NOW, free_slots=3, cap=2)[0].conflict_lanes == (2, 3)
    assert advance(members, NOW, free_slots=1, cap=2)[0].conflict_lanes == (2,)
    assert advance(members, NOW, free_slots=2)[1] == advance(members, NOW)[1]


def test_a_member_with_a_live_pass_gets_no_conflict_lane():
    members = [_chead(), _clane(2, live_pass=True), _clane(3)]
    assert _cl(members) == (3,)
    assert _cl([_chead(), _clane(2)]) == (2,)


# --- GH-1404: a not_ready member never heads the order ---------------------------------------


def test_a_not_ready_member_queued_first_does_not_head_and_the_ready_one_behind_it_does():
    members = [_m(1, not_ready=True), _m(2)]
    assert order(members, NOW).head == 2
    assert order(list(reversed(members)), NOW).head == 2


def test_a_lone_not_ready_member_is_nobodys_head():
    assert order([_m(1, not_ready=True)], NOW).head is None


@pytest.mark.parametrize("exception", [{"busy": True}, {"live_pass": True}])
def test_a_not_ready_member_that_is_busy_or_has_a_live_pass_stays_head(exception):
    assert order([_m(1, not_ready=True, **exception), _m(2)], NOW).head == 1


def test_a_not_ready_member_with_an_open_lane_keeps_its_place():
    assert order([_m(1, not_ready=True, lane_open=True), _m(2)], NOW).head == 1


def test_a_not_ready_member_with_an_open_lane_still_yields_when_the_budget_runs_out():
    over = HEAD_BUDGET.total_seconds()
    result = order([_m(1, not_ready=True, lane_open=True, charged_s=over), _m(2)], NOW)
    assert (result.head, [y.member.issue for y in result.yielded]) == (2, [1])


def test_a_not_ready_member_gets_no_lane_beside_the_head():
    members = [_lane_head(), _cand(2, not_ready=True)]
    assert order(members, NOW, free_slots=1).lanes == ()


def test_a_member_built_without_the_field_is_not_not_ready():
    assert Member(1, T0, False, False).not_ready is False
    assert order([_m(1), _m(2)], NOW).head == 1


def test_queues_before_follows_the_head_election_order_and_rejects_a_later_or_unstamped_member():
    assert queues_before(_m(1), _m(2)) and queues_before(_m(1), None)
    assert not queues_before(_m(2), _m(1))
    assert not queues_before(_m(1), _m(1))
    assert not queues_before(_m(1, queued_at=None), _m(2))
    assert queues_before(_m(2), _m(1, queued_at=None))


def test_in_queue_order_is_the_order_the_head_is_taken_in() -> None:
    rng = random.Random(1476)
    for _ in range(50):
        members = [_member(issue, rng.choice([None, 0, 10, 20])) for issue in range(1, 6)]
        rng.shuffle(members)
        ordered = in_queue_order(iter(members))
        assert ordered[0].issue == head(members)
        assert all(queues_before(a, b) for a, b in pairwise(ordered))
