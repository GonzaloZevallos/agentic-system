"""GH-1347: `lanes_seen` and `stamp_head_turn` over pure `landing` lists, the keys `entry_of`
keeps, the writers that rewrite by index, and the lane session counters feeding `conflict_lanes`.
The `lane_last` table is in `test_conflict_lane_rules.py`; a member with a live child or a lock
gets no lane in `test_landing_order.py::test_a_member_with_any_of_these_facts_gets_no_conflict_lane`
(the `busy` case)."""

from datetime import UTC, datetime

import pytest

from agentic.core.process.domain import landing
from agentic.core.process.domain.conflict_lane import (
    CONFLICT_LANE_SESSIONS_PER_SHA,
    conflict_lane_entry,
    is_conflict_lane,
)
from agentic.core.process.domain.landing_order import Member, conflict_lanes

SHA = "a" * 40
HEAD = {"head": "h" * 40, "step": "sync_master", "at": "2026-12-02T10:00:00+00:00"}
LANE = conflict_lane_entry({**HEAD, "head": "l" * 40})


# --- stamp_head_turn ----------------------------------------------------------------------------


def test_the_stamp_goes_on_the_last_head_entry_with_the_raw_lane_count():
    first, second = dict(HEAD), {**HEAD, "head": "k" * 40}
    out = landing.stamp_head_turn([first, LANE, second, LANE, LANE])
    assert [e.get("lanes_seen") for e in out] == [None, None, 3, None, None]
    assert [is_conflict_lane(e) for e in out] == [False, True, False, True, True]


def test_the_stamp_counts_the_whole_list_even_when_the_last_head_is_before_the_end():
    out = landing.stamp_head_turn([LANE, HEAD, LANE])
    assert out[1].get("lanes_seen") == 2
    assert "lanes_seen" not in out[0] and "lanes_seen" not in out[2]


@pytest.mark.parametrize("rows", [[], [LANE, LANE], [HEAD], [HEAD, HEAD]])
def test_the_stamp_changes_nothing_without_a_head_entry_or_without_a_lane_entry(rows):
    assert landing.stamp_head_turn(rows) == [landing.entry_of(row) for row in rows]


def test_the_stamp_never_writes_to_a_lane_entry_nor_to_its_input():
    rows = [dict(HEAD), dict(LANE)]
    out = landing.stamp_head_turn(rows)
    assert out[1] == landing.entry_of(LANE)
    assert rows == [HEAD, LANE]


# --- entry_of -----------------------------------------------------------------------------------


@pytest.mark.parametrize("mark", [True, "yes", 1, False, None, "missing"])
def test_entry_of_keeps_the_mark_only_when_it_is_the_boolean_true(mark):
    raw = {"head": "h", "conflict_lane": mark} if mark != "missing" else {"head": "h"}
    assert is_conflict_lane(landing.entry_of(raw)) is (mark is True)
    assert landing.entry_of(raw).get("head") == "h"


@pytest.mark.parametrize(
    ("raw", "kept"),
    [({"lanes_seen": 3}, 3), ({"lanes_seen": True}, None), ({"lanes_seen": "3"}, None), ({}, None)],
)
def test_entry_of_keeps_lanes_seen_only_when_it_is_an_int(raw, kept):
    assert landing.entry_of(raw).get("lanes_seen") == kept


# --- the writers by index -----------------------------------------------------------------------

STAMPED = {**HEAD, "lanes_seen": 1}
AT = "2026-12-02T11:00:00+00:00"


def _pipeline(rows: list[dict[str, object]], lane: bool) -> list[landing.LandingEntry]:
    """The rows through each writer that rewrites by index, one after the other."""
    out = [landing.entry_of(r) for r in rows]
    out = landing.with_cost_base(out, str(LANE["head"]), "sync_master", 2.0, 1, lane=lane)
    out = landing.with_cost_base(out, str(HEAD["head"]), "sync_master", 2.0, 1, lane=lane)
    out = landing.resolve_open(out, AT, 3.0, lane=lane)
    out = landing.close_unsynced(out, AT, 3.0, "x", lane=lane)
    return landing.close_failed(out, AT, 3.0, lane=lane)


@pytest.mark.parametrize("lane", [False, True])
def test_lanes_seen_and_the_mark_survive_every_index_writer(lane):
    head_entry, lane_entry = _pipeline([STAMPED, LANE], lane)
    assert head_entry.get("lanes_seen") == 1 and not is_conflict_lane(head_entry)
    assert is_conflict_lane(lane_entry) and "lanes_seen" not in lane_entry
    touched, untouched = (lane_entry, head_entry) if lane else (head_entry, lane_entry)
    assert touched.get("resolved_at") == AT
    assert "resolved_at" not in untouched and "cost_base" not in untouched


def test_close_failed_with_lane_closes_the_lane_entry_only():
    out = landing.close_failed([landing.entry_of(HEAD), landing.entry_of(LANE)], AT, 1.0, lane=True)
    assert out[1].get("closed_at") == AT and is_conflict_lane(out[1])
    assert "closed_at" not in out[0] and not is_conflict_lane(out[0])


# --- the lane session counters and the lanes ----------------------------------------------------


def test_two_lane_syncs_on_one_sha_reach_the_cap_and_the_member_gets_no_lane():
    session = {**LANE, "upstream": SHA}
    sessions = landing.conflict_lane_sessions([session, session, HEAD], SHA)
    assert sessions.on_sha == 2 >= CONFLICT_LANE_SESSIONS_PER_SHA
    queued = datetime(2026, 12, 2, tzinfo=UTC)
    head = Member(1, queued, False, False, paths=frozenset({"a.py"}))
    facts = {"conflicts": True, "conflict_refusal": True, "paths": frozenset({"b.py"})}
    free = Member(2, queued, False, False, **facts)
    spent = Member(2, queued, False, False, lane_sessions_on_sha=sessions.on_sha, **facts)
    assert conflict_lanes([head, free], head, 3) == (2,)
    assert conflict_lanes([head, spent], head, 3) == ()
