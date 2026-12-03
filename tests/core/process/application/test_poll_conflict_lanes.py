"""GH-1335: the poller's member construction feeds the conflict lane's own facts to
`landing_order`, so a member that already spent its lane session on this upstream sha is not
chosen again. Real task documents, no `landing_step` mock."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime

from agentic.core.process.application import conflict_lane_round, poll
from agentic.core.process.application.stack_facts import StackMemo
from agentic.core.process.domain import conflict_lane, landing_order, rules
from agentic.core.process.domain import landing as landing_rules
from agentic.core.process.domain.conflict_lane import conflict_lane_entry
from agentic.core.process.domain.task import UPSTREAM_KEY
from agentic.shared.configuration import Configuration
from tests.core.process.application.test_poll import _Locks, _no_sleep
from tests.core.process.application.test_poll_landing_order import (
    HEAD_SEEN,
    _distinct,
    _head_of,
    _three,
)
from tests.core.process.application.test_poll_merge import MASTER, _ports
from tests.fakes import FakeLauncher, MemoryRunRegistry

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
HEAD_ISSUE, SPENT, FRESH = 7, 5, 6


def _lane_session(upstream: str) -> dict[str, object]:
    return conflict_lane.conflict_lane_entry(
        {
            "step": "sync_master",
            "head": "a" * 40,
            UPSTREAM_KEY: upstream,
            "at": "2026-12-03T10:00:00+00:00",
            "closed_at": "2026-12-03T10:30:00+00:00",
            "resolved_at": "2026-12-03T10:30:00+00:00",
        }
    )


def _members(ports) -> list[landing_order.Member]:
    """The round's members built by the poller's own `_member`, then given the facts of a
    conflict that the probe would read: the head with its paths, the others in conflict."""
    out: list[landing_order.Member] = []
    for number in (HEAD_ISSUE, SPENT, FRESH):
        task_id = f"GH-{number}"
        raw = ports.documents.load(task_id)
        assessed = poll.assess_merge(
            ports, task_id, raw, number, frozenset(), MASTER, cfg=None, memo=StackMemo()
        )
        assert not isinstance(assessed, poll.Abandoned)
        member = poll._member(ports, None, _Locks(), task_id, number, raw, assessed, now=NOW)
        if number == HEAD_ISSUE:
            out.append(
                dataclasses.replace(member, paths=frozenset({"head.py"}), head_merging=False)
            )
        else:
            out.append(
                dataclasses.replace(
                    member, conflicts=True, conflict_refusal=True, paths=frozenset({f"{number}.py"})
                )
            )
    return out


def _conflicting_ports(*, spent_on: str | None):
    ports = _ports(HEAD_ISSUE, SPENT, FRESH)
    for number, at in (
        (HEAD_ISSUE, "2026-11-10T08:00:00+00:00"),
        (SPENT, "2026-11-10T09:00:00+00:00"),
        (FRESH, "2026-11-10T10:00:00+00:00"),
    ):
        ports.documents.record_closure(f"GH-{number}", {"landing_queued_at": at})
    if spent_on is not None:
        ports.documents.record_closure(f"GH-{SPENT}", {"landing": [_lane_session(spent_on)]})
    return ports


def test_a_member_that_spent_its_lane_session_on_this_sha_is_not_chosen_again():
    ports = _conflicting_ports(spent_on=MASTER)

    order, _ = landing_order.advance(_members(ports), NOW, free_slots=2, cap=1)

    assert order.head == HEAD_ISSUE
    assert order.conflict_lanes == (FRESH,)


def test_the_same_member_is_chosen_first_when_its_session_was_spent_on_another_sha():
    ports = _conflicting_ports(spent_on="c" * 40)

    order, _ = landing_order.advance(_members(ports), NOW, free_slots=2, cap=1)

    assert order.conflict_lanes == (SPENT,)


ROUND_NOW = datetime(2026, 11, 11, 12, 0, tzinfo=UTC)
WAITING = "agentic: poll: auto-merge #{} -> waiting (conflicts) behind #7"
LANE = "agentic: poll: auto-merge #{} -> conflict lane beside #7 (sync_master)"


def _scene(*, conflicting=(5, 6)):
    """#7 is the head, in conflict and not merging; #5 and #6 wait, each with a path of its own."""
    ports = _three()
    _distinct(ports, 5, 6, 7)
    ports.documents.record_closure("GH-7", {"head_seen_at": HEAD_SEEN, "head_turn_at": HEAD_SEEN})
    for number in (7, *conflicting):
        ports.workspace.conflict_answers[(_head_of(number), MASTER)] = True
    for number in (7, 5, 6):
        ports.workspace.touched_by[(MASTER, _head_of(number))] = (f"f{number}.py",)
    return ports


def _cfg(tmp_path, cap=None):
    return Configuration(product_dir=tmp_path, max_conflict_lanes=cap, max_concurrent_runs=4)


def _gather(ports, tmp_path, available, cap=None, *, lanes=True, busy=frozenset()):
    sink = poll.ConflictLanes(available)
    lines: list[str] = []
    lands: list[rules.LandCandidate] = []
    found = poll.gather_merges(
        ports,
        frozenset(),
        MASTER,
        _Locks(),
        lines,
        lands,
        now=ROUND_NOW,
        busy=busy,
        cfg=_cfg(tmp_path, cap),
        dry_run=False,
        memo=StackMemo(),
        conflict_lanes=sink if lanes else None,
    )
    return found, lands, lines, sink


def _plan(found, lands, sink, available):
    return rules.poll_plan(
        closes=[],
        resumes=[],
        launches=[],
        available_slots=available,
        now=ROUND_NOW,
        merges=found,
        lands=lands,
        land_slots=available + rules.LAND_HEADROOM,
        conflict_lanes=conflict_lane_round.issues(
            [c for c in sink.candidates if c.retake], [c for c in sink.candidates if not c.retake]
        ),
    )


def _after(plan, sink):
    return conflict_lane_round.lines(
        sink.candidates,
        {a.issue for a in plan.actions if a.kind == "land" and a.lane},
        plan.conflict_lane_slots,
        sink.head or 0,
    )


def _open_lane(ports, number: int) -> None:
    """The lane entry of `number` as a retake finds it: live, of step `sync_master`, its unit
    reopened for it."""
    document = ports.documents.load(f"GH-{number}")
    document["landing"] = [conflict_lane_entry({"step": "sync_master", "head": _head_of(number)})]
    document["subtasks"]["only"]["status"] = "returned"
    ports.documents.save(document)
    assert rules.lane_open(ports.documents.load(f"GH-{number}"))


def _sessions(ports, number: int):
    return landing_rules.conflict_lane_sessions(
        ports.documents.load(f"GH-{number}").get("landing", []), MASTER
    )


def _spawned_lands(ports, tmp_path, plan):
    launcher = FakeLauncher()
    poll.execute(
        plan.actions,
        _cfg(tmp_path),
        ports,
        MemoryRunRegistry(),
        launcher,
        ROUND_NOW,
        "agentic",
        0.0,
        _no_sleep,
    )
    return {argv[argv.index("--issue") + 1]: argv for argv in launcher.spawned if argv[1] == "land"}


def test_one_free_slot_beside_the_head_land_opens_exactly_one_lane_line(tmp_path):
    ports = _scene()

    found, lands, lines, sink = _gather(ports, tmp_path, available=2)
    plan = _plan(found, lands, sink, 2)

    assert [c.number for c in sink.candidates] == [5, 6]
    assert [a.issue for a in plan.actions if a.lane] == [5]
    assert plan.conflict_lane_slots == 1
    assert _after(plan, sink) == [
        LANE.format(5),
        WAITING.format(6),
        "agentic: poll: conflict lanes: 1 started, 1 unslotted",
    ]
    assert not [line for line in lines if "#5" in line or "#6" in line]  # said after the plan


def test_choosing_lanes_writes_nothing_to_the_documents_or_the_tracker(tmp_path):
    ports = _scene()
    before = {task: dict(ports.documents.load(task)) for task in ports.documents.ids()}
    comments = dict(ports.tracker.__dict__)

    _gather(ports, tmp_path, available=2)

    after = {task: dict(ports.documents.load(task)) for task in ports.documents.ids()}
    assert {task for task in before if before[task] != after[task]} <= {"GH-7"}  # the head's turn
    assert ports.tracker.__dict__ == comments


def test_a_zero_cap_or_no_conflict_gives_the_same_lines_and_the_same_plan(tmp_path):
    for conflicting, cap in (((5, 6), 0), ((), None)):
        found, lands, lines, sink = _gather(_scene(conflicting=conflicting), tmp_path, 2, cap)
        plain = _gather(_scene(conflicting=conflicting), tmp_path, 2, cap, lanes=False)

        assert (found, lands, lines) == plain[:3]
        assert sink.candidates == []
        assert _plan(found, lands, sink, 2) == _plan(*plain[:2], plain[3], 2)
        assert _after(_plan(found, lands, sink, 2), sink) == []


def test_a_retake_and_a_new_lane_beside_the_head_land_and_slots_equal_the_lanes_emitted(tmp_path):
    ports = _scene(conflicting=(6,))
    _open_lane(ports, 5)

    found, lands, _, sink = _gather(ports, tmp_path, available=3)
    plan = _plan(found, lands, sink, 3)

    assert [(c.number, c.retake) for c in sink.candidates] == [(5, True), (6, False)]
    emitted = [a for a in plan.actions if a.kind == "land" and a.lane]
    assert [a.issue for a in emitted] == [5, 6]
    assert plan.conflict_lane_slots == len(emitted) == 2
    assert _after(plan, sink)[-1] == "agentic: poll: conflict lanes: 2 started, 0 unslotted"


def test_a_lane_retake_gives_a_land_and_spends_no_session(tmp_path):
    ports = _scene(conflicting=())
    _open_lane(ports, 5)
    before = _sessions(ports, 5)

    found, lands, _, sink = _gather(ports, tmp_path, available=2)
    plan = _plan(found, lands, sink, 2)

    assert [a.issue for a in plan.actions if a.lane] == [5]
    assert sink.candidates[0].retake is True
    assert _sessions(ports, 5) == before


def test_a_member_whose_sha_spent_its_lane_sessions_gets_no_second_sync_master(tmp_path):
    ports = _scene(conflicting=(5,))
    document = ports.documents.load("GH-5")
    document["landing"] = [
        conflict_lane_entry(
            {
                "step": "sync_master",
                "upstream": MASTER,
                "head": _head_of(5),
                "resolved_at": ROUND_NOW.isoformat(),
            }
        )
    ]
    ports.documents.save(document)
    assert _sessions(ports, 5).on_sha >= 1

    _, _, lines, sink = _gather(ports, tmp_path, available=2)

    assert sink.candidates == []
    assert WAITING.format(5) in lines


def test_a_busy_lane_member_that_becomes_head_gets_no_land_candidate(tmp_path):
    ports = _scene(conflicting=())
    ports.documents.record_closure("GH-7", {"closed_at": "2026-11-11T00:00:00+00:00"})
    _open_lane(ports, 5)

    _, lands, _, sink = _gather(ports, tmp_path, 2, busy=frozenset({"GH-5"}))

    assert lands == []
    assert sink.candidates == []


def test_a_reopened_lane_as_head_lands_once_on_the_same_entry_with_the_lane_turn(tmp_path):
    ports = _scene(conflicting=())
    ports.documents.record_closure("GH-7", {"closed_at": "2026-11-11T00:00:00+00:00"})
    _open_lane(ports, 5)
    ports.workspace.conflict_answers[(_head_of(5), MASTER)] = True
    found, lands, _, sink = _gather(ports, tmp_path, available=2)

    spawned = _spawned_lands(ports, tmp_path, _plan(found, lands, sink, 2))

    assert list(spawned) == ["5"]
    assert spawned["5"][spawned["5"].index("--turn") + 1] == "conflict_lane"
    assert len(ports.documents.load("GH-5")["landing"]) == 1  # the same entry


def test_the_argv_has_the_lane_turn_exactly_for_lanes(tmp_path):
    ports = _scene(conflicting=(5, 6))
    found, lands, _, sink = _gather(ports, tmp_path, available=3)

    spawned = _spawned_lands(ports, tmp_path, _plan(found, lands, sink, 3))

    assert {issue: "--turn" in argv for issue, argv in spawned.items()} == {
        "7": False,
        "5": True,
        "6": True,
    }
    assert spawned["5"][spawned["5"].index("--turn") + 1] == "conflict_lane"


def test_two_lanes_and_a_head_land_stay_within_the_cap(tmp_path):
    ports = _scene(conflicting=(5, 6))

    found, lands, _, sink = _gather(ports, tmp_path, available=3)
    plan = _plan(found, lands, sink, 3)

    counting = [a for a in plan.actions if a.kind == "land" and a.lane]
    assert [a.issue for a in plan.actions if a.kind == "land" and not a.lane] == [7]
    assert len(counting) == plan.conflict_lane_slots == 2
