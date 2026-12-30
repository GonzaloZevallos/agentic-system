"""`landing_batch_round.read`: what the round reads before the registry lock (GH-1690)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from agentic.core.process.application import landing_batch_round
from agentic.core.process.application.ports import Ports, Upstream
from agentic.core.process.domain.ci import CiUnreadable
from tests.core.process.application.landing_batch_doubles import (
    BATCH_ID,
    CFG,
    DISPATCH,
    MASTER,
    MASTER_TREE,
    FakeBatchGit,
    a_record,
    a_round,
    a_stack,
    make_ports,
    run,
    sha,
    snapshot,
    store,
)
from tests.fakes import MemoryTracker


def _read(ports: Ports, git=None, *, on=True, dry=False, ended=(1,), listed=None):
    return landing_batch_round.read(
        ports=ports,
        git=git or FakeBatchGit(),
        cfg=CFG,
        snapshot=listed or snapshot(ports),
        key=on,
        dry=dry,
        ended_owners=ended,
    )


def _with_record(*, listing=(), record=None, **ports_args) -> Ports:
    tracker = MemoryTracker()
    tracker.dispatched = [listing]
    ports = make_ports(tracker=tracker, **ports_args)
    store(ports, record or a_record(), 1, 2)
    return ports


_RUNNING = run("", status="in_progress")


@pytest.mark.parametrize(
    ("listing", "age_s", "verdict"),
    [
        pytest.param((_RUNNING,), 60, "pending", id="waiting"),
        pytest.param((run(),), 600, "green", id="green"),
        pytest.param((run("FAILURE"),), 600, "red", id="red"),
        pytest.param((run("CANCELLED"),), 600, "cancelled", id="cancelled"),
        pytest.param((_RUNNING,), 10**6, "cancelled", id="timed_out"),
        pytest.param((), 3000, "cancelled", id="no_run"),
        pytest.param((run("SKIPPED"),), 600, "cancelled", id="jobs_skipped"),
        pytest.param((run(job="other"),), 600, "cancelled", id="jobs_missing"),
        pytest.param((run("STARTUP_FAILURE"),), 600, "cancelled", id="not_started"),
        pytest.param(
            (run("FAILURE", step="Run actions/checkout@v4"),),
            600,
            "cancelled",
            id="checkout_failed",
        ),
        pytest.param(CiUnreadable("gh_unreadable"), 10**6, "pending", id="unreadable"),
    ],
)
def test_each_row_of_the_verdict_table(listing, age_s, verdict):
    ports = _with_record(listing=listing, record=a_record(age_s=age_s))

    seen = _read(ports)

    judged = (seen.verdict, seen.owner, seen.record_id, seen.merge_ended)
    assert judged == (verdict, 1, BATCH_ID, True)
    assert [workflow for workflow, _ in ports.tracker.dispatched_reads] == [DISPATCH.workflow]


@pytest.mark.parametrize(
    ("green", "dry"), [(True, False), (False, True)], ids=["after_green_at", "dry_round"]
)
def test_no_ci_read_after_green_at_nor_in_a_dry_round(green, dry):
    ports = _with_record(listing=(run("FAILURE"),), record=a_record(green=green))

    assert _read(ports, dry=dry).verdict == "pending"
    assert ports.tracker.dispatched_reads == []


@pytest.mark.parametrize(
    ("names", "dispatch", "broken"),
    [
        pytest.param((), DISPATCH, False, id="no_names"),
        pytest.param(("test",), None, False, id="no_dispatch"),
        pytest.param(("test",), DISPATCH, True, id="unreadable_stack"),
    ],
)
def test_without_ci_names_or_dispatch_the_verdict_is_pending_and_nothing_is_read(
    names, dispatch, broken
):
    declared = a_stack(names, dispatch)
    if broken:
        declared.stack_error_at = {MASTER: "broken"}
    # A completed run that no name declares: `ci.dispatch_verdict` would call it green.
    ports = _with_record(listing=(run("FAILURE"),), stack=declared)

    seen = _read(ports)

    assert seen.verdict == "pending"
    assert seen.ci_names == () or seen.dispatch is None
    assert ports.tracker.dispatched_reads == []


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(Upstream("origin/master", None, "x"), id="no_sha"),
        pytest.param(Upstream("origin/master", MASTER, "x", fetch_failed=True), id="failed"),
        pytest.param(Upstream("HEAD", MASTER, "x"), id="head"),
    ],
)
@pytest.mark.parametrize("stored", [True, False], ids=["record", "no_record"])
def test_an_unread_master_has_no_tree_and_reads_no_ci(answer, stored):
    ports = make_ports()
    store(ports, a_record(green=True) if stored else None, 1, 2)
    ports.workspace.upstream_answer = answer

    seen = _read(ports)

    assert (seen.master_sha, seen.master_tree, seen.verdict) == (None, None, "pending")
    assert (seen.ci_names, seen.dispatch) == ((), None)
    assert ports.stack.ci_revisions == []
    assert ports.tracker.dispatched_reads == []
    record = ports.documents.load("GH-1")

    decided = a_round(ports, FakeBatchGit(), seen=seen)

    assert (decided.holds, decided.launch) == ((1, 2) if stored else (), None)
    assert ports.documents.load("GH-1") == record


def test_with_two_records_the_first_is_judged_and_nothing_is_composed():
    ports = make_ports()
    store(ports, a_record(), 1, 2)
    store(ports, replace(a_record(), members=a_record().members[::-1]))

    seen = _read(ports)

    assert seen.owner == 1
    assert a_round(ports, FakeBatchGit(), seen=seen).launch is None


def test_local_commits_left_out_of_a_good_fetch_are_normal():
    ports = make_ports()
    ports.workspace.upstream_answer = Upstream("origin/master", MASTER, "left", ("abc",))

    seen = _read(ports)

    assert (seen.master_sha, seen.master_tree) == (MASTER, MASTER_TREE)
    assert (seen.ci_names, seen.dispatch) == (("test",), DISPATCH)


def test_a_missing_master_commit_is_fetched_once_and_else_master_is_unread():
    ports, git = make_ports(), FakeBatchGit()
    git.absent, git.fetchable = {MASTER}, {MASTER}
    assert _read(ports, git).master_tree == MASTER_TREE

    git.absent, git.fetchable = {MASTER}, set()
    seen = _read(ports, git)

    assert (seen.master_sha, seen.master_tree) == (None, None)
    assert git.fetched == [MASTER, MASTER]


def test_with_the_key_off_and_no_record_upstream_is_never_called():
    calls: list[str] = []
    ports = make_ports(calls)
    store(ports, None, 1)

    seen = _read(ports, on=False)

    assert calls == []
    assert (seen.key, seen.owner, seen.master_tree) == (False, None, None)


def test_master_is_what_this_read_fetched_and_the_tree_is_read_after():
    calls: list[str] = []
    ports = make_ports(calls)
    ports.workspace.upstream_answer = Upstream("origin/master", sha("newer"), None)

    seen = _read(ports, FakeBatchGit(calls))

    assert seen.master_sha == sha("newer")
    assert calls == ["upstream", "tree_of"]


def test_a_rejected_record_is_absent_and_an_unloadable_one_is_marked():
    ports = make_ports()
    store(ports, None, 1, 2)
    ports.documents.record_closure("GH-1", {"merge_batch": {"id": "x"}})
    seen = _read(ports)
    assert (seen.owner, seen.unreadable_owner) == (None, False)

    listed = snapshot(ports)
    ports.documents.load = _unloadable
    seen = _read(ports, listed=listed)

    assert (seen.owner, seen.unreadable_owner) == (None, True)


def _unloadable(task_id):
    raise ValueError(task_id)
