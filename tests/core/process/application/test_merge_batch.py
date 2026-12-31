"""GH-1481: `merge_task` lands a member a green landing batch covers on the batch's one CI run,
and takes today's fresh run for everything else (ADR-0121). Each case fabricates the
`merge_batch` record and the two trees git would answer."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from agentic.core.process.application import merge
from agentic.core.process.application.ports import GitError, IssueState, MergeStepClean, Upstream
from agentic.core.process.domain import landing_batch
from tests.core.process.application.test_batch_cover import Git, Live
from tests.core.process.application.test_merge_ci_run import (
    REF,
    _call,
    _check,
    _Clock,
    _report,
    _world,
)
from tests.core.process.application.test_merge_trust_verb import NEW, OLD, _pair
from tests.core.process.application.test_merge_trust_verb import World as TrustWorld
from tests.core.process.application.test_poll import _cfg
from tests.core.process.application.test_poll_merge import HEAD, MASTER, _pr, _ready
from tests.fakes import MemoryStack

HEAD_2, OTHER = "2" * 40, "3" * 40
NEXT_MASTER = "4" * 40
BASE_TREE, TREE_1, TREE_2, ELSEWHERE = "b" * 40, "c" * 40, "d" * 40, "e" * 40
URL = "https://github.com/o/r/pull/{}"
ROW = {"name": "landing batch batch-1", "link": "77"}


def _batch(*members: tuple[int, str], **over: Any) -> dict[str, object]:
    """A stored green `merge_batch`, built on the tree of `MASTER`."""
    record = landing_batch.MergeBatch(
        "batch-1",
        landing_batch.Base(MASTER, BASE_TREE),
        tuple(landing_batch.BatchMember(issue, head) for issue, head in members),
        (TREE_1, TREE_2),
        "refs/agentic/batch",
        "77",
        1,
        _Clock().now,
        _Clock().now,
    )
    return landing_batch.serialize_merge_batch(dataclasses.replace(record, **over))


def _git(master: str = MASTER, master_tree: str = BASE_TREE, merged: str = TREE_1) -> Git:
    git = Git()
    git.trees = {master: master_tree}
    git.step = MergeStepClean(merged, "f" * 40)
    return git


def _batched(*, key: bool = True, batch: dict[str, object] | None = None):
    """Issue 5 and, behind it, issue 6 in a green batch: without the cover, 5 needs a fresh run."""
    record = batch or _batch((5, HEAD), (6, HEAD_2))
    ports = _world(merge_batch=record)
    _ready(ports, 6, checks=False)
    ports.tracker.prs[URL.format(6)] = dataclasses.replace(_pr(), head_oid=HEAD_2)
    second = ports.documents.load("GH-6") or {}
    second["subtasks"]["only"]["reviewed_head"] = HEAD_2
    ports.documents.save(second)
    for issue in (5, 6):
        ports.tracker.states[issue] = IssueState("OPEN", "", None, None, ())
    stack = MemoryStack(checks={"tests": "x"}, ci=("web",), merge_batch=key)
    return dataclasses.replace(ports, stack=stack, live=Live("GH-5"), batch_git=_git())


def _document(ports, task_id: str = "GH-5") -> dict[str, Any]:
    return ports.documents.load(task_id) or {}


def _auto_merged(ports) -> str:
    [text] = [text for _, text in ports.tracker.comments if text.startswith("Auto-merged")]
    return text


def _no_run(ports) -> None:
    assert ports.workspace.ci_ref_calls == [] and ports.tracker.dispatch_calls == []
    assert ports.workspace.detached == [] and ports.commands.ran == []
    assert "merge_ci" not in _document(ports)


@pytest.mark.parametrize(("run_id", "link"), [("77", "77"), (None, "refs/agentic/batch")])
def test_a_covered_member_merges_on_the_batch_run(tmp_path, run_id, link):
    batch = _batch((5, HEAD), (6, HEAD_2), run_id=run_id)
    ports = _batched(batch=batch)

    result = _call(ports, tmp_path, _Clock())

    assert result.kind == "merged"
    _no_run(ports)
    assert ports.tracker.merge_calls == [(URL.format(5), HEAD)]
    document = _document(ports)
    assert document["auto_merged_at"] and document["auto_merge_head"] == HEAD
    assert document["auto_merge_via"] == "ci"
    assert document["auto_merge_ci"] == [{"name": "landing batch batch-1", "link": link}]
    assert f"CI relied on:\n- landing batch batch-1: {link}" in _auto_merged(ports)
    assert document["merge_batch"] == batch
    assert "batch_spent" not in document and "batch_green" not in document


def master_moved(ports) -> None:
    ports.batch_git.trees[MASTER] = ELSEWHERE


def other_head(ports) -> None:
    stored = _batch((5, OTHER), (6, HEAD_2))
    ports.documents.save({**_document(ports), "merge_batch": stored})


def git_unread(ports) -> None:
    ports.batch_git.error = GitError("boom")


def _todays_run(ports, result) -> None:
    assert (result.kind, result.reason) == ("stopped", "ci_wait")
    assert ports.workspace.ci_ref_calls == [("publish", REF)]
    assert ports.tracker.merge_calls == []


@pytest.mark.parametrize("change", [master_moved, other_head])
def test_a_batch_that_does_not_cover_leaves_the_fresh_run(tmp_path, change):
    ports, lines = _batched(), []
    change(ports)

    result = _call(ports, tmp_path, _Clock(), lines)

    _todays_run(ports, result)


def test_with_the_key_off_the_fresh_run_is_asked_and_nothing_else_of_the_batch_is_read(tmp_path):
    ports = _batched(key=False)

    result = _call(ports, tmp_path, _Clock())

    _todays_run(ports, result)
    assert ports.live.scans == 0 and ports.batch_git.calls == []
    assert not ports.tracker.issue_state_calls


def test_a_batch_fact_that_cannot_be_read_takes_todays_path_with_one_line(tmp_path):
    ports, lines = _batched(), []
    git_unread(ports)

    result = _call(ports, tmp_path, _Clock(), lines)

    _todays_run(ports, result)
    assert len([line for line in lines if "batch cover" in line]) == 1


def test_the_batch_is_not_asked_when_the_decision_needs_no_run(tmp_path):
    ports = _batched()
    ports.documents.save({**_document(ports), "status": "in_progress"})

    assert _call(ports, tmp_path, _Clock()).kind == "refused"
    assert ports.live.scans == 0 and ports.batch_git.calls == []


def test_the_batch_is_asked_once_and_never_again_after_the_fresh_run(tmp_path):
    ports = _batched()
    master_moved(ports)

    _call(ports, tmp_path, _Clock())

    assert ports.live.scans == 1


def test_the_second_member_is_covered_after_the_owner_merged_and_closed(tmp_path):
    ports = _batched()
    assert _call(ports, tmp_path, _Clock()).kind == "merged"
    ports.documents.save({**_document(ports), "closed_at": _Clock()()})
    ports.tracker.states[5] = IssueState("CLOSED", "", None, None, ())
    ports.workspace.upstream_answer = Upstream("origin/master", NEXT_MASTER, None)
    ports.workspace.conflict_answers[(HEAD_2, NEXT_MASTER)] = False
    ports = dataclasses.replace(ports, batch_git=_git(NEXT_MASTER, TREE_1, TREE_2))
    ports.tracker.ci_answers = [_report(_check(), head=HEAD_2)]

    result = merge.merge_task(
        "GH-6",
        6,
        _cfg(tmp_path),
        ports,
        Upstream("origin/master", NEXT_MASTER, None),
        frozenset(),
        [].append,
        _Clock(),
    )

    assert result.kind == "merged"
    _no_run(ports)
    assert ports.tracker.merge_calls[-1] == (URL.format(6), HEAD_2)
    second = _document(ports, "GH-6")
    assert second["auto_merged_at"] and second["auto_merge_ci"] == [ROW]
    assert "merge_batch" not in second


def test_a_covered_member_never_records_that_it_merged_on_trust():
    """Trust flips the old pair's gain to inert, yet its red run covers nothing: the batch is
    what merges, so the record must not say that trust did."""
    world = TrustWorld(ci=True, merge_ci=[{**_pair(OLD), "outcome": "red"}])
    world.ports.stack.declared_merge_batch = True
    stored = _batch((7, "a" * 40), (8, HEAD_2), base=landing_batch.Base(NEW, BASE_TREE))
    world.ports.documents.save({**world.doc(), "merge_batch": stored})
    world.ports.documents.save({"id": "GH-8", "pull_request": URL.format(8)})
    world.ports.tracker.prs[URL.format(8)] = dataclasses.replace(_pr(), head_oid=HEAD_2)
    for issue in (7, 8):
        world.ports.tracker.states[issue] = IssueState("OPEN", "", None, None, ())
    world.ports = dataclasses.replace(world.ports, live=Live("GH-7"), batch_git=_git(master=NEW))

    assert world.merge().kind == "merged"

    assert world.ports.workspace.ci_ref_calls == []
    assert world.doc()["auto_merge_ci"] == [ROW]
    record = world.record()
    assert record is not None and record.mode == "full"


# GH-1482: `batch_only`, the mode the batch merge child lands each member with.


def _batch_call(ports, tmp_path, lines=None, number: int = 5):
    return merge.merge_task(
        f"GH-{number}",
        number,
        _cfg(tmp_path),
        ports,
        Upstream("origin/master", MASTER, None),
        frozenset(),
        (lines if lines is not None else []).append,
        _Clock(),
        batch_only=True,
    )


def _uncovered(ports, result, lines) -> None:
    """Nothing ran, no run was asked, no attempt was counted and nothing was said but a log."""
    assert (result.kind, result.reason) == ("stopped", "batch_uncovered")
    _no_run(ports)
    assert ports.tracker.merge_calls == [] and ports.tracker.comments == []
    assert "merge_attempts" not in _document(ports)
    assert "merge_refusal" not in _document(ports)
    assert [line for line in lines if "batch_uncovered" in line]


def test_batch_mode_runs_no_local_check_for_a_member_that_needs_one(tmp_path):
    ports, lines = _batched(), []
    ports = dataclasses.replace(ports, stack=MemoryStack(checks={"tests": "x"}, merge_batch=True))

    result = _batch_call(ports, tmp_path, lines)

    _uncovered(ports, result, lines)


def test_batch_mode_refuses_as_today_and_asks_nothing_of_the_batch(tmp_path):
    ports = _batched()
    ports.documents.save({**_document(ports), "status": "in_progress"})

    result = _batch_call(ports, tmp_path)

    assert (result.kind, result.reason) == ("refused", "not_ready")
    assert ports.live.scans == 0 and ports.tracker.merge_calls == []


def test_batch_mode_stops_on_todays_wait(tmp_path):
    ports = _batched()
    recorded = {"head": HEAD, "transient": 1, "transient_at": _Clock()()}
    ports.documents.save({**_document(ports), "merge_failures": recorded})

    result = _batch_call(ports, tmp_path)

    assert (result.kind, result.reason) == ("stopped", "transient_wait")
    _no_run(ports)
    assert ports.live.scans == 0 and ports.tracker.merge_calls == []


def test_batch_mode_merges_a_covered_member_that_would_need_a_fresh_run(tmp_path):
    ports = _batched()

    result = _batch_call(ports, tmp_path)

    assert result.kind == "merged"
    _no_run(ports)
    assert _document(ports)["auto_merge_ci"] == [ROW]
    assert ports.live.scans == 1


def _green_own_ci(ports) -> None:
    """The member's own run is green and fresh: its first decision is `merge`."""
    ports.tracker.ci_answers = [_report(_check(), _check("docs"), base=MASTER)]


def test_batch_mode_keeps_the_members_own_links_when_its_own_run_carries_the_merge(tmp_path):
    ports = _batched()
    _green_own_ci(ports)

    result = _batch_call(ports, tmp_path)

    assert result.kind == "merged"
    assert [row["name"] for row in _document(ports)["auto_merge_ci"]] == ["web"]
    assert ports.live.scans == 1


def test_batch_mode_writes_the_batch_row_for_a_covered_merge_with_no_ci_links_of_its_own(
    tmp_path,
):
    """No `ci:`, so the first decision is `merge` on the recorded checks: the batch run is the
    only CI there is to name."""
    ports = _batched()
    ports = dataclasses.replace(ports, stack=MemoryStack(checks={"tests": "x"}, merge_batch=True))
    recorded = {"head": HEAD, "master": MASTER, "passed": True}
    ports.documents.save({**_document(ports), "merge_checks": recorded})

    result = _batch_call(ports, tmp_path)

    assert result.kind == "merged"
    _no_run(ports)
    assert _document(ports)["auto_merge_ci"] == [ROW]
    assert "CI relied on:\n- landing batch batch-1: 77" in _auto_merged(ports)


def plan_names(ports) -> None:
    ports.documents.save({**_document(ports), "ci_required": ["docs"]})


@pytest.mark.parametrize("change", [master_moved, other_head, git_unread, plan_names])
def test_batch_mode_does_not_merge_an_uncovered_member_whose_first_decision_is_merge(
    tmp_path, change
):
    ports, lines = _batched(), []
    _green_own_ci(ports)
    change(ports)

    result = _batch_call(ports, tmp_path, lines)

    _uncovered(ports, result, lines)


@pytest.mark.parametrize("change", [master_moved, other_head, plan_names])
def test_batch_mode_requests_no_run_for_an_uncovered_member_that_needs_one(tmp_path, change):
    ports, lines = _batched(), []
    ports.tracker.ci_answers = [_report(_check(), _check("docs"))]  # stale: needs a run
    change(ports)

    result = _batch_call(ports, tmp_path, lines)

    _uncovered(ports, result, lines)


def test_batch_mode_with_the_key_off_merges_nothing(tmp_path):
    ports, lines = _batched(key=False), []

    result = _batch_call(ports, tmp_path, lines)

    _uncovered(ports, result, lines)


def test_a_member_that_trust_would_merge_is_merged_on_the_batch_and_not_recorded_as_trust():
    """Trust flips the old pair's gain to inert, so the first decision is already `merge`."""
    world = TrustWorld(ci=True)
    world.ports.stack.declared_merge_batch = True
    stored = _batch((7, "a" * 40), (8, HEAD_2), base=landing_batch.Base(NEW, BASE_TREE))
    world.ports.documents.save({**world.doc(), "merge_batch": stored})
    world.ports.documents.save({"id": "GH-8", "pull_request": URL.format(8)})
    world.ports.tracker.prs[URL.format(8)] = dataclasses.replace(_pr(), head_oid=HEAD_2)
    for issue in (7, 8):
        world.ports.tracker.states[issue] = IssueState("OPEN", "", None, None, ())
    world.ports = dataclasses.replace(world.ports, live=Live("GH-7"), batch_git=_git(master=NEW))

    result = merge.merge_task(
        "GH-7",
        7,
        _cfg(world.ports.workspace.ROOT),
        world.ports,
        Upstream("origin/master", NEW, None),
        frozenset(),
        [].append,
        batch_only=True,
    )

    assert result.kind == "merged"
    assert world.doc()["auto_merge_ci"] == [ROW]
    record = world.record()
    assert record is not None and record.mode == "full"


def test_batch_mode_lands_member_two_after_member_one_merged_and_closed(tmp_path):
    ports = _batched()
    assert _batch_call(ports, tmp_path).kind == "merged"
    ports.documents.save({**_document(ports), "closed_at": _Clock()()})
    ports.tracker.states[5] = IssueState("CLOSED", "", None, None, ())
    ports.workspace.upstream_answer = Upstream("origin/master", NEXT_MASTER, None)
    ports.workspace.conflict_answers[(HEAD_2, NEXT_MASTER)] = False
    ports = dataclasses.replace(ports, batch_git=_git(NEXT_MASTER, TREE_1, TREE_2))
    ports.tracker.ci_answers = [_report(_check(), head=HEAD_2)]

    result = merge.merge_task(
        "GH-6",
        6,
        _cfg(tmp_path),
        ports,
        Upstream("origin/master", NEXT_MASTER, None),
        frozenset(),
        [].append,
        _Clock(),
        batch_only=True,
    )

    assert result.kind == "merged"
    _no_run(ports)
    assert _document(ports, "GH-6")["auto_merge_ci"] == [ROW]
    for task_id in ("GH-5", "GH-6"):
        written = set(_document(ports, task_id))
        assert not written & {"batch_spent", "batch_green"}
