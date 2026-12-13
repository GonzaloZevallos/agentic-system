"""GH-1335: the poller's member construction feeds the conflict lane's own facts to
`landing_order`, so a member that already spent its lane session on this upstream sha is not
chosen again. Real task documents, no `landing_step` mock."""

from __future__ import annotations

import copy
import dataclasses
from datetime import UTC, datetime

import pytest

from agentic.core.process.application import conflict_lane_round, poll
from agentic.core.process.application.ports import IssueComment, IssueState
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
from tests.core.process.application.test_poll_merge import MASTER, URL, _ports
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


_TRACKER_WRITES = (
    "comments",
    "labels",
    "unlabeled",
    "created_labels",
    "opened_issues",
    "commented_issues",
    "pull_requests",
    "closes_issue_calls",
    "opened_labels",
    "opened_label_sets",
)


def _writes(ports):
    """Counting fake: a deep copy of every write list of the tracker and of every document."""
    return (
        {name: copy.deepcopy(getattr(ports.tracker, name)) for name in _TRACKER_WRITES},
        {task: copy.deepcopy(ports.documents.load(task)) for task in ports.documents.ids()},
    )


def test_an_unslotted_candidate_writes_nothing_to_the_tracker_or_the_documents(tmp_path):
    ports = _scene()
    tracker_before, documents_before = _writes(ports)

    found, lands, _, sink = _gather(ports, tmp_path, available=2)
    plan = _plan(found, lands, sink, 2)
    _after(plan, sink)

    tracker_after, documents_after = _writes(ports)
    assert [c.number for c in sink.candidates] == [5, 6]
    assert [a.issue for a in plan.actions if a.lane] == [5]  # #6 is the unslotted one
    assert tracker_after == tracker_before
    changed = {t for t in documents_before if documents_before[t] != documents_after[t]}
    assert changed <= {"GH-7"}  # the head's own turn record, as before this change


def test_the_counting_has_teeth_a_write_to_the_tracker_shows(tmp_path):
    ports = _scene()
    tracker_before, _ = _writes(ports)

    ports.tracker.comments.append(("GH-6", "written"))

    assert _writes(ports)[0] != tracker_before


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


@pytest.mark.parametrize("live", [1, 4])
def test_the_counting_actions_stay_within_the_cap_plus_one_only_for_the_head_headroom(
    tmp_path, live
):
    ports = _scene(conflicting=(5, 6))
    cfg = _cfg(tmp_path)
    available = max(cfg.max_concurrent_runs - live, 0)

    found, lands, _, sink = _gather(ports, tmp_path, available=available)
    plan = rules.poll_plan(
        closes=[],
        resumes=[],
        launches=[],
        available_slots=available,
        now=NOW,
        merges=found,
        lands=lands,
        land_slots=max(cfg.max_concurrent_runs + rules.LAND_HEADROOM - live, 0),
        conflict_lanes=conflict_lane_round.issues([], list(sink.candidates)),
    )

    kinds = {c.issue: c.kind for c in lands} | {c.number: c.kind for c in sink.candidates}
    counting = [
        a for a in plan.actions if a.kind == "land" and rules.counts_against_cap(kinds[a.issue])
    ]
    lanes = [a for a in counting if a.lane]
    head_on_headroom = available == 0
    assert [a.issue for a in plan.actions if a.kind == "land" and not a.lane] == [7]
    assert len(lanes) == plan.conflict_lane_slots
    assert live + len(counting) <= cfg.max_concurrent_runs + (1 if head_on_headroom else 0)
    assert len(lanes) == (2 if live == 1 else 0)  # beside the head land, never over the cap


def test_run_once_slots_one_lane_prints_after_the_plan_and_spawns_it_with_the_lane_turn(tmp_path):
    ports = _scene()
    launcher = FakeLauncher()
    cfg = Configuration(product_dir=tmp_path, max_concurrent_runs=2)

    lines = poll.run_once(
        cfg,
        ports,
        MemoryRunRegistry(),
        launcher,
        NOW,
        sleep=_no_sleep,
        argv0="agentic",
        lock=_Locks(),
        current_boot="boot-now",
    )

    lands = {a[a.index("--issue") + 1]: a for a in launcher.spawned if a[1] == "land"}
    assert set(lands) == {"7", "5"}
    assert "--turn" not in lands["7"]
    assert lands["5"][lands["5"].index("--turn") + 1] == "conflict_lane"
    assert lands["5"][lands["5"].index("--run-kind") + 1] == "land_model"
    tail = lines[-3:]
    assert tail == [
        LANE.format(5),
        WAITING.format(6),
        "agentic: poll: conflict lanes: 1 started, 1 unslotted",
    ]


GH1029_HEAD = "f50b3c4f6f6249208d5d8cddc0729a7e3e66ac77"
LANE_PREFIX = "Retaken in the conflict lane: "
SPENT_PREFIX = "Retakes spent: "


def _gh1029(ports, number: int) -> None:
    """GH-1029's document as apostrophe holds it: `developing` with its only unit `returned`
    (reviewed 20fe441e, pushed f50b3c4f), four `landing` entries, the last an open conflict-lane
    `sync_master` with one resume spawn and no `resolved_at`."""
    document = ports.documents.load(f"GH-{number}")
    document["status"] = "developing"
    document["pushed_head"] = GH1029_HEAD
    document["subtasks"] = {
        "settings-search": {
            "id": "settings-search",
            "status": "returned",
            "reviewed_head": "20fe441eff88201e44df9802cdfce4ae4a7e8121",
        }
    }
    document["landing"] = [
        {
            "at": "2026-11-25T12:54:33+00:00",
            "head": "2ad445e93616e1cb08510d8341f9fd919f60b31c",
            "refusal": "merge_conflict",
            "resolved_at": "2026-11-25T13:53:33+00:00",
            "resume_spawned_at": "2026-11-25T12:54:34+00:00",
            "resume_spawns": 1,
            "runs_base": 33,
            "step": "sync_master",
            "upstream": "4f4312ccf5a791db20775249848b6ac41c0b019b",
        },
        {
            "at": "2026-11-29T10:52:47+00:00",
            "head": "296917c80fb862220a99f57de56868c06241e34d",
            "refusal": "open_findings",
            "resolved_at": "2026-11-30T15:06:39+00:00",
            "runs_base": 39,
            "step": "fix_important",
        },
        {
            "at": "2026-11-30T16:36:46+00:00",
            "head": "a00bcc579f63dcc0f3adab7c04d53add046fb945",
            "refusal": "merge_conflict",
            "resolved_at": "2026-11-30T17:49:38+00:00",
            "resume_spawned_at": "2026-11-30T16:36:49+00:00",
            "resume_spawns": 1,
            "runs_base": 45,
            "step": "sync_master",
            "upstream": "67e709401d0521c9cb23c8b71614a95f2bcb36f0",
        },
        {
            "at": "2026-12-03T17:34:59+00:00",
            "conflict_lane": True,
            "head": GH1029_HEAD,
            "refusal": "merge_conflict",
            "resume_spawned_at": "2026-12-03T17:35:03+00:00",
            "resume_spawns": 1,
            "runs_base": 51,
            "step": "sync_master",
            "upstream": "117e417b46aaec5fc91ac5374add3a8e42605f10",
        },
    ]
    ports.documents.save(document)
    ports.tracker.prs[URL.format(number)] = dataclasses.replace(
        ports.tracker.prs[URL.format(number)], head_oid=GH1029_HEAD
    )
    ports.workspace.conflict_answers[(GH1029_HEAD, MASTER)] = True
    assert rules.lane_open(ports.documents.load(f"GH-{number}"))


def _gh1029_head_scene():
    """#7 has landed, so #5, shaped as GH-1029, heads the order; #6 waits behind it."""
    ports = _scene(conflicting=())
    ports.documents.record_closure("GH-7", {"closed_at": "2026-11-11T00:00:00+00:00"})
    _gh1029(ports, 5)
    return ports


def _round(ports, tmp_path, launcher, *, alive=frozenset(), cap=None):
    return poll.run_once(
        Configuration(product_dir=tmp_path, max_concurrent_runs=2, max_conflict_lanes=cap),
        ports,
        MemoryRunRegistry(),
        launcher,
        NOW,
        sleep=_no_sleep,
        argv0="agentic",
        lock=_Locks(alive=set(alive)),
        current_boot="boot-now",
    )


def _comments(ports, prefix: str) -> list[str]:
    return [
        text for task, text in ports.tracker.comments if task == "GH-5" and text.startswith(prefix)
    ]


def _lands_of_5(launcher: FakeLauncher) -> list[list[str]]:
    return [a for a in launcher.spawned if a[1] == "land" and a[a.index("--issue") + 1] == "5"]


def test_run_once_relaunches_the_head_gh1029_lane_exactly_once_then_nothing_while_busy(tmp_path):
    ports = _gh1029_head_scene()
    launcher = FakeLauncher()

    _round(ports, tmp_path, launcher)

    (spawn,) = _lands_of_5(launcher)
    assert spawn[spawn.index("--turn") + 1] == "conflict_lane"
    assert len(_comments(ports, LANE_PREFIX)) == 1
    assert len(ports.documents.load("GH-5")["landing"]) == 4  # the same entry, no new session

    _round(ports, tmp_path, launcher, alive={"GH-5"})

    assert len(_lands_of_5(launcher)) == 1
    assert len(_comments(ports, LANE_PREFIX)) == 1


def test_run_once_spawns_nothing_for_a_head_lane_when_the_comment_that_charges_fails(tmp_path):
    ports = _gh1029_head_scene()
    ports.tracker.comment_failures = 1
    launcher = FakeLauncher()

    lines = _round(ports, tmp_path, launcher)

    assert _lands_of_5(launcher) == []
    assert any("retake not charged" in line for line in lines)


def test_run_once_still_retakes_the_head_lane_when_the_cap_for_new_lanes_is_zero(tmp_path):
    ports = _gh1029_head_scene()
    launcher = FakeLauncher()

    _round(ports, tmp_path, launcher, cap=0)

    (spawn,) = _lands_of_5(launcher)  # one owner: the cap limits new lanes, not an open one
    assert spawn[spawn.index("--turn") + 1] == "conflict_lane"
    assert len(_comments(ports, LANE_PREFIX)) == 1


def _persist_comments(ports) -> None:
    """The tracker keeps what was posted: the fake's `timestamped_comments` shows only some."""
    ports.tracker.timestamped["GH-5"] = [
        IssueComment(text, "2026-12-03T18:00:00Z")
        for task, text in ports.tracker.comments
        if task == "GH-5"
    ]


def test_run_once_with_the_budget_spent_announces_once_and_the_member_waits_on_a_human(tmp_path):
    ports = _gh1029_head_scene()
    ports.tracker.timestamped["GH-5"] = [
        IssueComment(f"{LANE_PREFIX}conflict lane resume", f"2026-12-03T1{hour}:00:00Z")
        for hour in (1, 2, 3)
    ]
    launcher = FakeLauncher()

    _round(ports, tmp_path, launcher)

    assert _lands_of_5(launcher) == []
    assert len(_comments(ports, SPENT_PREFIX)) == 1
    assert ("GH-5", "needs-human") in ports.tracker.labels

    _persist_comments(ports)
    ports.tracker.states[5] = IssueState("OPEN", "", (), None, ("needs-human",))
    judged: dict[int, bool] = {}
    lines: list[str] = []
    poll.gather_merges(
        ports,
        frozenset(),
        MASTER,
        _Locks(),
        lines,
        [],
        now=NOW,
        cfg=_cfg(tmp_path),
        dry_run=False,
        memo=StackMemo(),
        judged=judged,
    )
    _round(ports, tmp_path, launcher)

    assert judged[5] is True  # the member reads waits_on_human
    assert _lands_of_5(launcher) == []
    assert len(_comments(ports, SPENT_PREFIX)) == 1


def test_a_lane_retake_not_yet_due_on_the_calendar_is_left_for_a_later_round(tmp_path):
    ports = _gh1029_head_scene()
    ports.tracker.timestamped["GH-5"] = [IssueComment(f"{LANE_PREFIX}x", "2026-12-03T11:55:00Z")]
    launcher = FakeLauncher()

    _round(ports, tmp_path, launcher)

    assert _lands_of_5(launcher) == []
    assert _comments(ports, SPENT_PREFIX) == []


def test_the_spent_lane_comment_and_the_poll_line_name_the_command_that_resumes_it():
    notice = poll.RetakesSpent(
        5,
        "lane",
        3,
        datetime(2026, 12, 3, 11, tzinfo=UTC),
        datetime(2026, 12, 3, 13, tzinfo=UTC),
    )

    assert "`agentic resume --issue 5 --from-document`" in poll.spent_comment(notice)
    ports = _gh1029_head_scene()
    (line,) = [
        line
        for line in poll._announce_spent(ports, Configuration(product_dir="/tmp/p"), notice)
        if "retake budget spent" in line
    ]
    assert line.endswith("agentic resume --issue 5 --from-document")


def test_a_human_resumed_comment_starts_the_lane_budget_over(tmp_path):
    ports = _gh1029_head_scene()
    ports.tracker.timestamped["GH-5"] = [
        *(
            IssueComment(f"{LANE_PREFIX}conflict lane resume", f"2026-12-03T0{hour}:00:00Z")
            for hour in (1, 2, 3)
        ),
        IssueComment(f"{SPENT_PREFIX}stalled", "2026-12-03T04:00:00Z"),
        IssueComment("Resumed: go on", "2026-12-03T05:00:00Z"),
    ]
    launcher = FakeLauncher()

    _round(ports, tmp_path, launcher)

    assert len(_lands_of_5(launcher)) == 1  # 0 of 3 used: the lane retakes again
    assert _comments(ports, SPENT_PREFIX) == []
