"""`landing_batch_round.decide`: what the round does inside the registry lock (GH-1690)."""

from __future__ import annotations

import dataclasses

import pytest

from agentic.core.process.application import landing_batch_round
from agentic.core.process.application.ports import (
    MergeStepConflict,
    MergeStepUnread,
    Upstream,
)
from agentic.core.process.domain.landing_batch import (
    MemberNow,
    parse_batch_green,
    parse_batch_spent,
    parse_merge_batch,
)
from agentic.core.process.domain.merge_trust import MasterHealth
from tests.core.process.application.landing_batch_doubles import (
    BATCH_ID,
    CFG,
    MASTER,
    NOW,
    CallWorkspace,
    FakeBatchGit,
    FakeLock,
    a_record,
    a_round,
    a_stack,
    compose_facts,
    make_ports,
    members_now,
    run,
    sha,
    snapshot,
    store,
    stored,
)
from tests.fakes import MemoryTracker


def _ports(record=None, *, listing=(), issues=(1, 2), **ports_args):
    tracker = MemoryTracker()
    tracker.dispatched = [listing]
    ports = make_ports(tracker=tracker, **ports_args)
    store(ports, record, *issues)
    return ports


def _documents(ports, size=2):
    return [ports.documents.load(f"GH-{i}") for i in range(1, size + 1)]


def test_a_composed_batch_is_saved_once_held_and_returned_to_launch():
    ports, git, lock = _ports(), FakeBatchGit(), FakeLock()

    decided = a_round(ports, git, lock)

    record = parse_merge_batch(stored(ports, 1))
    first = sha(("commit", MASTER, sha("head 1")))
    assert record is not None
    assert record.id == sha(("commit", first, sha("head 2")))
    assert (record.runs, record.run_id, record.green_at, record.at) == (1, None, None, NOW)
    assert record.ci_ref.endswith("batch-GH-1")
    assert [m.issue for m in record.members] == [1, 2]
    assert decided.holds == (1, 2)
    assert decided.launch is not None
    assert (decided.launch.owner_task_id, decided.launch.record) == ("GH-1", record)
    assert decided.missing == ()
    assert stored(ports, 2) is None
    assert lock.taken == []


def test_the_master_that_read_fetched_wins_over_the_callers_older_tip():
    ports, newer = _ports(), sha("newer")
    ports.workspace.upstream_answer = Upstream("origin/master", newer, None)
    older = compose_facts()  # its health still speaks for `MASTER`

    assert a_round(ports, FakeBatchGit(), compose=older).launch is None
    health = MasterHealth(newer, NOW, "green", None)
    decided = a_round(ports, FakeBatchGit(), compose=dataclasses.replace(older, health=health))

    assert decided.launch is not None and decided.launch.record.base.sha == newer


def _red_master(facts):
    return dataclasses.replace(facts, health=MasterHealth(None, NOW, "red", MASTER))


@pytest.mark.parametrize(
    "blocked",
    ["not_allowed", "master_red", "key_off", "no_dispatch", "unreadable_owner"],
)
def test_nothing_is_composed_when_it_is_not_allowed(blocked):
    ports = _ports(stack=a_stack(dispatch=None) if blocked == "no_dispatch" else None)
    git = FakeBatchGit()
    facts = compose_facts(allowed=blocked != "not_allowed")
    if blocked == "master_red":
        facts = _red_master(facts)
    if blocked == "unreadable_owner":
        ports.documents.record_closure("GH-2", {"merge_batch": {"x": 1}})
        ports.documents.load = _but_gh_2(ports.documents.load)

    decided = a_round(ports, git, compose=facts, on=blocked != "key_off")

    assert (decided.holds, decided.launch) == ((), None)
    assert stored(ports, 1) is None
    assert git.merges == []


def _but_gh_2(load):
    """Documents where GH-2 does not load."""

    def failing(task_id):
        if task_id == "GH-2":
            raise ValueError(task_id)
        return load(task_id)

    return failing


@pytest.mark.parametrize("green", [False, True], ids=["red_verdict", "merge_ended"])
def test_a_record_saved_after_the_read_is_judged_as_pending(green):
    ports, git = _ports(a_record(), listing=(run("FAILURE"),)), FakeBatchGit()
    seen = _seen(ports, git, ended=(1,))
    assert (seen.verdict, seen.merge_ended) == ("red", True)
    store(ports, a_record(green=green, batch_id=sha("another")))
    before = _documents(ports)

    decided = a_round(ports, git, seen=seen)

    assert decided.holds == (1, 2)
    assert _documents(ports) == before


def _seen(ports, git, *, ended=()):
    return landing_batch_round.read(
        ports=ports,
        git=git,
        cfg=CFG,
        snapshot=snapshot(ports),
        key=True,
        dry=False,
        ended_owners=ended,
    )


def test_a_member_merged_after_the_tree_was_read_waits_and_keeps_the_holds():
    record = a_record(green=True)
    ports, git = _ports(record), FakeBatchGit()
    before = _documents(ports)

    decided = a_round(ports, git, members=members_now(1))

    assert (decided.holds, decided.launch) == ((1, 2), None)
    assert _documents(ports) == before


def test_a_child_that_ends_after_the_read_is_merged_the_next_round():
    record = a_record(green=True)
    ports, git = _ports(record), FakeBatchGit()

    assert a_round(ports, git, members=members_now(1, 2), ended=()).holds == (1, 2)

    git.trees[MASTER] = record.prefix_trees[-1]
    decided = a_round(ports, git, members=members_now(1, 2), ended=(1,))

    assert decided.holds == ()
    assert stored(ports, 1) is None
    green = parse_batch_green(stored(ports, 1, "batch_green"))
    assert green is not None and green.tree == record.prefix_trees[-1]


def test_a_child_that_ended_before_the_read_with_members_pending_stops_the_merge():
    ports, git = _ports(a_record(green=True)), FakeBatchGit()

    decided = a_round(ports, git, ended=(1,))

    assert (decided.holds, decided.launch) == ((), None)
    assert stored(ports, 1) is None
    for issue in (1, 2):
        used = parse_batch_spent(stored(ports, issue, "batch_spent"))
        assert used is not None and used.cause == "merge_stopped"


@pytest.mark.parametrize("fails", ["member_write", "member_lock"])
def test_a_member_that_cannot_be_written_leaves_the_owners_record(fails):
    issues = (1,) if fails == "member_write" else (1, 2)
    ports = _ports(a_record(), listing=(run("FAILURE"),), issues=issues)
    lock = FakeLock(("GH-2",) if fails == "member_lock" else ())

    decided = a_round(ports, FakeBatchGit(), lock)

    assert (decided.holds, decided.launch) == ((), None)
    assert parse_merge_batch(stored(ports, 1)) is not None
    assert stored(ports, 1, "batch_spent") is None
    assert lock.taken == []


def test_a_green_that_cannot_be_written_still_holds_the_members():
    ports = _ports(a_record(), listing=(run(),))

    decided = a_round(ports, FakeBatchGit(), FakeLock(("GH-1",)))

    assert decided.holds == (1, 2)
    record = parse_merge_batch(stored(ports, 1))
    assert record is not None and record.green_at is None


def test_an_initial_record_that_cannot_be_saved_holds_and_launches_nothing():
    ports = _ports()

    decided = a_round(ports, FakeBatchGit(), FakeLock(("GH-1",)))

    assert (decided.holds, decided.launch) == ((), None)
    assert stored(ports, 1) is None


def _composed(decided):
    assert decided.launch is not None
    return [m.issue for m in decided.launch.record.members]


def test_at_the_ninth_merge_the_row_is_cut_and_the_rest_composes():
    ports, git = _ports(issues=range(1, 13)), FakeBatchGit()
    git.scripted = {sha(f"head {i}"): MergeStepConflict() for i in range(3, 11)}
    git.scripted[sha("head 3")] = MergeStepUnread()

    decided = a_round(ports, git, compose=compose_facts(12))

    assert len(git.merges) == 8
    assert _composed(decided) == [1, 2]
    assert git.fetched == [] and decided.missing == ()


def test_a_missing_head_spends_none_of_the_merges_nor_any_batch_spent():
    ports, git = _ports(issues=range(1, 10)), FakeBatchGit()
    git.absent = {sha("head 2")}
    git.scripted = {sha(f"head {i}"): MergeStepConflict() for i in range(3, 9)}

    decided = a_round(ports, git, compose=compose_facts(9))

    assert _composed(decided) == [1, 9]
    assert len(git.merges) == 8
    assert decided.missing == (sha("head 2"),)
    assert stored(ports, 2, "batch_spent") is None


def test_a_missing_cabeza_composes_nothing_and_is_returned():
    ports, git = _ports(), FakeBatchGit()
    git.absent = {sha("head 1")}

    decided = a_round(ports, git)

    assert (decided.holds, decided.launch, decided.missing) == ((), None, (sha("head 1"),))


class _Forbidden:
    def __getattr__(self, name):
        raise AssertionError(f"network: {name}")


class _NoUpstream(CallWorkspace):
    def upstream(self):
        raise AssertionError("network: upstream")


@pytest.mark.parametrize("record", [None, a_record()], ids=["composing", "dissolving"])
def test_decide_calls_nothing_that_can_use_the_network(record):
    ports, git = _ports(record, listing=(run("FAILURE"),)), FakeBatchGit()
    git.absent = {sha("head 2")} if record is None else set()
    seen = _seen(ports, git)
    offline = dataclasses.replace(ports, tracker=_Forbidden(), workspace=_NoUpstream([]))
    git.fetch_commit = git.publish_batch = _Forbidden().__getattr__

    a_round(offline, git, seen=seen)

    assert git.fetched == [] and git.published == []


@pytest.mark.parametrize("mode", ["dry", "starts_nothing"])
@pytest.mark.parametrize(
    "record",
    [None, a_record(), a_record(green=True)],
    ids=["composing", "green_at_due", "unchanged_green"],
)
def test_a_dry_or_idle_round_writes_nothing_and_still_holds(mode, record):
    ports, git = _ports(record, listing=(run(),)), FakeBatchGit()
    git.absent = {sha("head 3")}
    before = _documents(ports)

    decided = a_round(ports, git, compose=compose_facts(3), **{mode: True})

    assert (decided.holds, decided.launch, decided.missing) == ((1, 2), None, ())
    assert _documents(ports) == before
    assert git.published == [] and ports.tracker.dispatch_calls == []


@pytest.mark.parametrize("mode", ["dry", "starts_nothing"])
def test_a_dry_or_idle_round_dissolves_without_writing_and_holds_nobody(mode):
    ports = _ports(a_record(green=True))
    before = _documents(ports)

    decided = a_round(ports, FakeBatchGit(), ended=(1,), **{mode: True})

    assert decided.holds == ()
    assert _documents(ports) == before


def test_members_outside_the_facts_make_the_record_stale():
    ports = _ports(a_record())
    now = {1: MemberNow(sha("head 1"), False)}

    assert a_round(ports, FakeBatchGit(), members=now).holds == ()
    used = parse_batch_spent(stored(ports, 2, "batch_spent"))
    assert used is not None and (used.batch_id, used.cause) == (BATCH_ID, "stale_record")


def test_a_written_dissolution_says_its_batch_and_cause():
    ports = _ports(a_record(), listing=(run("FAILURE"),))

    decided = a_round(ports, FakeBatchGit())

    assert decided.dissolved == landing_batch_round.DissolvedBatch(1, "red")


@pytest.mark.parametrize("unwritten", ["dry", "starts_nothing", "held"])
def test_an_unwritten_dissolution_says_no_cause(unwritten):
    ports = _ports(a_record())
    stale = {1: MemberNow(sha("head 1"), False)}
    lock = FakeLock(("GH-2",) if unwritten == "held" else ())

    decided = a_round(
        ports,
        FakeBatchGit(),
        lock,
        members=stale,
        dry=unwritten == "dry",
        starts_nothing=unwritten == "starts_nothing",
    )

    assert (decided.holds, decided.dissolved) == ((), None)
