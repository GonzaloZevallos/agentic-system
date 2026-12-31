"""The full pass of the worktree sweep, at `application.worktree_sweep.sweep_all`, over fakes."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from agentic.core.process.application.ports import LockRecord, Ports, TrackerCallFailed
from agentic.core.process.application.worktree_sweep import sweep_all
from agentic.core.process.domain.worktree_sweep import (
    FULL_PASS_LIMITS,
    VERDICT_OUTCOMES,
    SweepLimits,
    Verdict,
)
from tests.fakes_worktree_sweep import DEAD, Clock, Lock, Workspace, world


def mark(ports: Ports, status: str, *tasks: str) -> None:
    """The document of each task, saved with `status`."""
    for task in tasks:
        ports.documents.save({"id": task, "status": status})


def full_pass(
    ports: Ports,
    lock: Lock,
    *,
    limits: SweepLimits = FULL_PASS_LIMITS,
    dry_run: bool = False,
    busy: Callable[[], frozenset[str]] = frozenset,
    on_verdict: Callable[[Verdict], None] = lambda _: None,
    on_dead: Callable[[str, LockRecord], None] = lambda _task, _dead: None,
    **more,
) -> list[Verdict]:
    return sweep_all(
        ports,
        lock,
        Clock(),
        limits=limits,
        dry_run=dry_run,
        busy=busy,
        on_verdict=on_verdict,
        on_dead=on_dead,
        **more,
    )


def outcomes(verdicts: list[Verdict]) -> dict[str, str]:
    return {verdict.task: verdict.outcome for verdict in verdicts}


def test_one_pass_takes_every_task_split_ones_first_each_group_by_issue_number() -> None:
    numbers = range(1, 14)
    ports, workspace, tracker = world(*(f"GH-{n}" for n in numbers), closed=tuple(numbers))
    mark(ports, "split", "GH-12", "GH-4")
    seen: list[Verdict] = []

    verdicts = full_pass(ports, Lock(), on_verdict=seen.append)

    ordered = [4, 12, 1, 2, 3, 5, 6, 7, 8, 9, 10, 11, 13]
    assert [v.task for v in verdicts] == [f"GH-{n}" for n in ordered]
    assert seen == verdicts
    assert {v.outcome for v in verdicts} == {"removed"}
    assert [v.reason for v in verdicts[:3]] == ["split", "split", "closed"]
    assert all(c.gone and c.size is None for v in verdicts for c in v.checkouts)
    assert workspace.stale_checkouts == [] and tracker.reads == ordered[2:]


def test_a_task_left_out_by_a_limit_is_not_reached() -> None:
    ports, workspace, _ = world("GH-1", "GH-2", "GH-3", closed=(1, 2, 3))
    mark(ports, "split", "GH-3")

    verdicts = full_pass(ports, Lock(), limits=SweepLimits(tasks=2, wall_s=None))

    assert outcomes(verdicts) == {"GH-3": "removed", "GH-1": "removed", "GH-2": "not_reached"}
    assert workspace.stale_checkouts == ["GH-2"]


def test_no_task_is_started_after_the_wall_limit() -> None:
    ports, workspace, _ = world("GH-1", "GH-2", closed=(1, 2))
    lock = Lock()

    verdicts = sweep_all(
        ports,
        lock,
        Clock(step=10),
        limits=SweepLimits(tasks=None, wall_s=15),
        dry_run=False,
        busy=frozenset,
        on_verdict=lambda _: None,
        on_dead=lambda _task, _dead: None,
    )

    assert outcomes(verdicts) == {"GH-1": "removed", "GH-2": "not_reached"}
    assert workspace.stale_checkouts == ["GH-2"]


def mixed_world() -> tuple[Ports, Workspace]:
    """A task of each kind the pass tells apart: split, closed, dirty, open, locked, busy and
    one whose dead lock is there to take over."""
    ports, workspace, _ = world(
        "GH-1",
        "GH-2",
        "merge-GH-2",
        "GH-3",
        "GH-4",
        "GH-5",
        "GH-6",
        closed=(1, 2, 5, 6),
        opened=(3,),
    )
    mark(ports, "split", "GH-4")
    workspace.uncommitted.add(workspace.checkout_path("merge-GH-2"))
    return ports, workspace


def test_a_dry_pass_says_what_the_real_one_does_and_touches_nothing() -> None:
    def run(dry_run: bool):
        ports, workspace = mixed_world()
        lock = Lock(held={"GH-5"}, dead={"GH-1"})
        dead: list[str] = []
        logged: list[str] = []
        verdicts = full_pass(
            ports,
            lock,
            dry_run=dry_run,
            busy=lambda: frozenset({"GH-6"}),
            on_dead=lambda task, _record: dead.append(task),
            log=logged.append,
        )
        return verdicts, ports, workspace, lock, dead, logged

    dry, ports, workspace, lock, dead, logged = run(dry_run=True)
    real, _, real_workspace, _, real_dead, _ = run(dry_run=False)

    def said(verdicts: list[Verdict]):
        return [
            (v.task, v.outcome, v.reason, v.error, [(c.name, c.fate) for c in v.checkouts])
            for v in verdicts
        ]

    assert said(dry) == said(real)
    assert outcomes(dry) == {
        "GH-4": "removed",
        "GH-1": "removed",
        "GH-2": "kept",
        "GH-3": "open",
        "GH-5": "held",
        "GH-6": "busy",
    }
    assert {v.task: v.error for v in dry if v.error} == {"GH-5": "GH-5 is running"}
    assert not any(c.gone for v in dry for c in v.checkouts)
    assert lock.events == [] and dead == [] and logged == []
    assert workspace.removed_checkouts == [] and workspace.cleaned == []
    assert ports.reaper.calls == [] and ports.reaper.within_calls == []
    assert real_dead == ["GH-1"] and real_workspace.cleaned == ["GH-4", "GH-1"]


def fates(verdict: Verdict) -> list[tuple[str, str, int | None, bool]]:
    return [(c.name, c.fate, c.size, c.gone) for c in verdict.checkouts]


@pytest.mark.parametrize("dry_run", [True, False])
def test_the_size_of_each_checkout_that_goes_is_read_while_it_is_still_there(dry_run: bool) -> None:
    ports, workspace, _ = world("GH-1", "merge-GH-1", "GH-2", closed=(1, 2))
    workspace.uncommitted.add(workspace.checkout_path("GH-2"))
    lock = Lock()
    reads: list[tuple[str, bool, list[tuple[str, str]]]] = []

    def measure(path: Path) -> int:
        reads.append((path.name, path.name in workspace.stale_checkouts, list(lock.events)))
        return len(path.name)

    verdicts = full_pass(ports, lock, dry_run=dry_run, measure=measure)

    held = [] if dry_run else [("acquire", "GH-1")]
    assert reads == [("GH-1", True, held), ("merge-GH-1", True, held)]
    assert [fates(v) for v in verdicts] == [
        [("GH-1", "clean", 4, not dry_run), ("merge-GH-1", "clean", 10, not dry_run)],
        [("GH-2", "changes", None, False)],
    ]


@pytest.mark.parametrize("failure", [OSError("unreadable"), ValueError("bad path")])
def test_a_size_that_cannot_be_read_is_unknown_and_the_checkout_still_goes(
    failure: Exception,
) -> None:
    ports, workspace, _ = world("GH-1", "merge-GH-1", closed=(1,))

    def measure(path: Path) -> int:
        if path.name == "GH-1":
            raise failure
        return 7

    [verdict] = full_pass(ports, Lock(), measure=measure)

    assert verdict.outcome == "removed" and verdict.error is None
    assert fates(verdict) == [("GH-1", "clean", None, True), ("merge-GH-1", "clean", 7, True)]
    assert workspace.stale_checkouts == []


@pytest.mark.parametrize("listing_fails", [False, True])
def test_a_removal_that_raises_halfway_keeps_what_was_read_and_what_is_proven_gone(
    listing_fails: bool,
) -> None:
    ports, workspace, _ = world("GH-7", "merge-GH-7", closed=(7,))
    workspace.cleanup_error = "worktree is locked"
    workspace.listing_fails_after_cleanup = listing_fails
    logged: list[str] = []

    [verdict] = full_pass(ports, Lock(), measure=lambda _: 7, log=logged.append)

    assert verdict.outcome == "removal_failed" and verdict.error == "worktree is locked"
    assert fates(verdict) == [
        ("GH-7", "clean", 7, False),
        ("merge-GH-7", "clean", 7, not listing_fails),
    ]
    assert logged == (
        [] if listing_fails else ["agentic: sweep: GH-7: removed merge-GH-7 (closed)"]
    )


def test_with_github_down_split_tasks_are_still_swept_and_every_other_one_fails() -> None:
    ports, workspace, tracker = world("GH-1", "GH-2", "GH-3", "GH-4", closed=(1, 2, 3, 4))
    mark(ports, "split", "GH-4")
    tracker.failure = TrackerCallFailed("gh timed out")

    verdicts = full_pass(ports, Lock())

    assert outcomes(verdicts) == {
        "GH-4": "removed",
        "GH-1": "read_failed",
        "GH-2": "not_read",
        "GH-3": "not_read",
    }
    assert all(VERDICT_OUTCOMES[v.outcome][1] for v in verdicts[1:])
    assert verdicts[1].error == "gh timed out" and tracker.reads == [1]
    assert workspace.stale_checkouts == ["GH-1", "GH-2", "GH-3"]


def test_an_issue_read_that_raises_a_value_error_fails_that_task_and_not_the_reads() -> None:
    ports, _, tracker = world("GH-1", "GH-2", closed=(1, 2))
    tracker.failure = ValueError("not json")

    verdicts = full_pass(ports, Lock())

    assert outcomes(verdicts) == {"GH-1": "read_failed", "GH-2": "read_failed"}
    assert tracker.reads == [1, 2]


def test_a_full_disk_fails_its_task_and_the_pass_goes_on() -> None:
    ports, workspace, _ = world("GH-1", "merge-GH-1", "GH-2", closed=(1, 2))
    workspace.full_for = {"merge-GH-1"}

    verdicts = full_pass(ports, Lock())

    assert outcomes(verdicts) == {"GH-1": "no_space", "GH-2": "removed"}
    assert workspace.cleaned == ["GH-2"]


def test_a_dead_lock_is_reported_even_when_the_removal_then_raises() -> None:
    ports, workspace, _ = world("GH-7", closed=(7,))
    workspace.cleanup_error = "worktree is locked"
    lock = Lock(dead={"GH-7"})
    dead: list[tuple[str, LockRecord]] = []

    [verdict] = full_pass(ports, lock, on_dead=lambda task, record: dead.append((task, record)))

    assert dead == [("GH-7", DEAD)]
    assert verdict.outcome == "removal_failed" and verdict.error == "worktree is locked"
    assert lock.events == [("acquire", "GH-7"), ("release", "GH-7")]


def test_what_the_verdict_callback_raises_propagates_after_the_lock_is_released() -> None:
    ports, _, _ = world("GH-1", "GH-2", closed=(1, 2))
    lock = Lock()
    calls: list[tuple[str, list[tuple[str, str]]]] = []

    def on_verdict(verdict: Verdict) -> None:
        calls.append((verdict.task, list(lock.events)))
        raise OSError("broken pipe")

    with pytest.raises(OSError, match="broken pipe"):
        full_pass(ports, lock, on_verdict=on_verdict)

    assert calls == [("GH-1", [("acquire", "GH-1"), ("release", "GH-1")])]


@pytest.mark.parametrize("callback", ["log", "on_dead"])
def test_an_error_from_a_callback_under_the_lock_counts_against_the_task(callback: str) -> None:
    ports, _, _ = world("GH-1", "GH-2", closed=(1, 2))
    lock = Lock(dead={"GH-1", "GH-2"})

    def broken(*_: object) -> None:
        raise OSError("broken pipe")

    verdicts = full_pass(ports, lock, **{callback: broken})

    assert outcomes(verdicts) == {"GH-1": "removal_failed", "GH-2": "removal_failed"}
    assert lock.events[-1] == ("release", "GH-2")


def test_any_other_exception_propagates_after_the_lock_is_released() -> None:
    ports, _, _ = world("GH-1", closed=(1,))
    lock = Lock()

    def measure(_: Path) -> int:
        raise TypeError("a bug")

    with pytest.raises(TypeError, match="a bug"):
        full_pass(ports, lock, measure=measure)

    assert lock.events == [("acquire", "GH-1"), ("release", "GH-1")]


def test_who_is_busy_is_asked_again_before_each_task() -> None:
    ports, workspace, _ = world("GH-1", "GH-2", closed=(1, 2))
    answers = iter([frozenset(), frozenset({"GH-2"})])

    verdicts = full_pass(ports, Lock(), busy=lambda: next(answers))

    assert outcomes(verdicts) == {"GH-1": "removed", "GH-2": "busy"}
    assert verdicts[1].reason is None and verdicts[1].checkouts == ()
    assert workspace.stale_checkouts == ["GH-2"]
