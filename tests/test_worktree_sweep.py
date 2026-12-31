"""The worktree sweep (GH-824), at `application.worktree_sweep.sweep`: fakes for every decision,
one real temp repo through `GitWorkspace` for what git does with a directory it lost."""

from __future__ import annotations

import errno
import io
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from agentic.core.process.adapters.git import GitWorkspace
from agentic.core.process.application.ports import (
    LockRecord,
    Ports,
    TrackerCallFailed,
)
from agentic.core.process.application.worktree_sweep import SweepCarry, sweep
from agentic.core.process.domain.worktree_sweep import (
    SWEEP_READS_MAX,
    SWEEP_WALL_S,
    SweepLimits,
    SweepMemory,
)
from agentic.shared.configuration import Configuration
from tests.fakes import MemoryDocuments, memory_ports
from tests.fakes_worktree_sweep import CLOSED, Clock, Lock, Tracker, world


def test_a_closed_task_loses_all_its_checkouts_and_keeps_its_branches() -> None:
    ports, workspace, _ = world(
        "GH-7", "GH-7.x", "merge-GH-7", "slice-GH-7", "GH-70", "perf-1", "playbook", closed=(7,)
    )
    workspace.existing_branches["agentic/GH-7"] = ("abc", "base")
    lock = Lock()

    lines, memory = sweep(ports, lock, SweepMemory(), Clock())

    assert workspace.cleaned == ["GH-7"]
    assert workspace.stale_checkouts == ["GH-70", "perf-1", "playbook"]
    assert not {"GH-70", "perf-1", "playbook"} & set(workspace.removed_checkouts)
    assert workspace.existing_branches == {"agentic/GH-7": ("abc", "base")}
    assert lock.events[:2] == [("acquire", "GH-7"), ("release", "GH-7")]
    assert memory.memos["GH-7"][1] == "removed"
    assert [line.split(" in ")[0] for line in lines] == ["agentic: sweep: removed 4 worktrees"]


def test_an_open_task_a_held_lock_and_an_unreadable_state_leave_the_task_untouched() -> None:
    ports, workspace, tracker = world(
        "GH-1", "GH-2", "GH-3", "GH-4", closed=(2, 3), opened=(1,)
    )  # GH-4 was never scripted: `gh` could not read it
    lock = Lock(held={"GH-2"})

    lines, memory = sweep(ports, lock, SweepMemory(), Clock())

    assert {
        name.removeprefix("merge-").removeprefix("slice-") for name in workspace.removed_checkouts
    } == {"GH-3"}
    assert workspace.cleaned == ["GH-3"]
    assert {t: memo[1] for t, memo in memory.memos.items()} == {
        "GH-1": "open",
        "GH-2": "held",
        "GH-3": "removed",
        "GH-4": "read_failed",
    }
    assert ("release", "GH-2") not in lock.events


def test_a_failing_tracker_stops_the_reads_of_the_round() -> None:
    ports, workspace, tracker = world("GH-1", "GH-2", closed=(1, 2))
    tracker.failure = TrackerCallFailed("gh timed out")

    lines, memory = sweep(ports, Lock(), SweepMemory(), Clock())

    assert tracker.reads == [1] and lines == [] and workspace.removed_checkouts == []
    assert memory.memos["GH-1"][1] == "read_failed" and "GH-2" not in memory.memos


@pytest.mark.parametrize("dirty", ["GH-7.x", "merge-GH-7"])
def test_one_dirty_checkout_keeps_the_whole_task_and_says_so_once(dirty: str) -> None:
    ports, workspace, _ = world("GH-7", "GH-7.x", "merge-GH-7", closed=(7,))
    workspace.uncommitted.add(workspace.checkout_path(dirty))
    carry = SweepCarry()

    first, carry.memory = sweep(ports, Lock(), carry.memory, Clock())
    second, carry.memory = sweep(ports, Lock(), carry.memory, Clock())

    assert workspace.removed_checkouts == [] and workspace.cleaned == []
    assert len(first) == 1 and dirty in first[0] and second == []
    assert carry.memory.memos["GH-7"][1] == "dirty"


def test_a_checkout_whose_status_cannot_be_read_keeps_the_task_and_the_next_task_goes() -> None:
    ports, workspace, _ = world("GH-7", "GH-8", closed=(7, 8))
    workspace.unreadable.add(workspace.checkout_path("GH-7"))

    lines, memory = sweep(ports, Lock(), SweepMemory(), Clock())

    assert workspace.cleaned == ["GH-8"]
    assert "cannot read" in lines[0] and memory.memos["GH-7"][1] == "dirty"


@pytest.mark.parametrize(
    ("attribute", "name", "said"),
    [
        ("off_refs", "GH-7.x", "kept, HEAD of GH-7.x is on no ref"),
        ("unreadable_refs", "GH-7.x", "kept, cannot read the state of GH-7.x"),
        ("unreadable", "merge-GH-7", "kept, cannot read the state of merge-GH-7"),
    ],
)
def test_a_kept_cause_keeps_every_checkout_and_is_said_once(
    attribute: str, name: str, said: str, capsys: pytest.CaptureFixture[str]
) -> None:
    ports, workspace, _ = world("GH-7", "GH-7.x", "merge-GH-7", closed=(7,))
    getattr(workspace, attribute).add(workspace.checkout_path(name))

    first, memory = sweep(ports, Lock(), SweepMemory(), Clock())
    for _ in range(30):  # the memo expires: judged again, not said again
        again, memory = sweep(ports, Lock(), memory, Clock())

    assert first == [f"agentic: sweep: GH-7: {said}"] and again == []
    assert workspace.removed_checkouts == [] and workspace.cleaned == []
    assert memory.memos["GH-7"][1] == "dirty" and capsys.readouterr().err == ""


def test_a_detached_scratch_checkout_goes_and_each_removal_has_its_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    ports, workspace, _ = world("GH-7", "merge-GH-7", closed=(7,))
    workspace.off_refs.add(workspace.checkout_path("merge-GH-7"))

    lines, memory = sweep(ports, Lock(), SweepMemory(), Clock())

    assert sorted(capsys.readouterr().err.splitlines()) == [
        "agentic: sweep: GH-7: removed GH-7 (closed)",
        "agentic: sweep: GH-7: removed merge-GH-7 (closed)",
    ]
    assert lines[0].startswith("agentic: sweep: removed 2 worktrees")
    assert memory.memos["GH-7"][1] == "removed"


class LockAfter(Lock):
    """A lock under which the disk changes: `change` runs as the lock is taken."""

    def __init__(self, change: Callable[[], None]) -> None:
        super().__init__()
        self.change = change

    def acquire(self, task_id: str, command: str) -> LockRecord | None:
        self.change()
        return super().acquire(task_id, command)


def test_a_checkout_that_appears_before_the_lock_is_judged() -> None:
    ports, workspace, _ = world("GH-7", closed=(7,))
    workspace.uncommitted.add(workspace.checkout_path("GH-7.late"))
    lock = LockAfter(lambda: workspace.stale_checkouts.append("GH-7.late"))

    lines, memory = sweep(ports, lock, SweepMemory(), Clock())

    assert workspace.removed_checkouts == [] and "GH-7.late" in lines[0]
    assert memory.memos["GH-7"][1] == "dirty"


def test_checkouts_gone_before_the_lock_say_nothing_and_leave_no_memo() -> None:
    ports, workspace, _ = world("GH-7", closed=(7,))
    lock = LockAfter(workspace.stale_checkouts.clear)

    lines, memory = sweep(ports, lock, SweepMemory(), Clock())

    assert lines == [] and workspace.cleaned == [] and "GH-7" not in memory.memos


def test_a_checkout_that_survives_is_removal_failed_said_once_and_the_rest_logged(
    capsys: pytest.CaptureFixture[str],
) -> None:
    ports, workspace, _ = world("GH-7", "merge-GH-7", "slice-GH-7", closed=(7,))
    workspace.stubborn = {"slice-GH-7"}

    first, memory = sweep(ports, Lock(), SweepMemory(), Clock())
    logged = capsys.readouterr().err
    for _ in range(30):
        again, memory = sweep(ports, Lock(), memory, Clock())

    assert first[0] == "agentic: sweep: GH-7: removal failed: slice-GH-7 still on disk"
    assert first[1].startswith("agentic: sweep: removed 2 worktrees") and again == []
    assert "removed GH-7 (closed)" in logged and "removed merge-GH-7 (closed)" in logged
    assert "slice-GH-7" not in logged
    assert memory.memos["GH-7"][1] == "removal_failed"


@pytest.mark.parametrize("listing_also_fails", [False, True])
def test_a_removal_that_raises_halfway_logs_what_went_and_keeps_its_own_error(
    listing_also_fails: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    ports, workspace, _ = world("GH-7", "merge-GH-7", closed=(7,))
    workspace.cleanup_error = "worktree is locked"
    workspace.listing_fails_after_cleanup = listing_also_fails

    lines, memory = sweep(ports, Lock(), SweepMemory(), Clock())

    assert lines[0] == "agentic: sweep: GH-7: removal failed: worktree is locked"
    assert memory.memos["GH-7"][1] == "removal_failed"
    logged = capsys.readouterr().err
    assert ("removed merge-GH-7 (closed)" in logged) is not listing_also_fails
    assert "removed GH-7 (closed)" not in logged


def test_a_final_listing_that_fails_alone_is_the_tasks_error_and_nothing_is_removed() -> None:
    ports, workspace, _ = world("GH-7", closed=(7,))
    workspace.listing_fails_after_cleanup = True

    lines, memory = sweep(ports, Lock(), SweepMemory(), Clock())

    assert lines == ["agentic: sweep: GH-7: removal failed: cannot list"]
    assert memory.memos["GH-7"][1] == "removal_failed"


class FullDisk(io.StringIO):
    """A stream on a full volume: every write fails."""

    def write(self, text: str) -> int:
        raise full_disk()


def test_a_print_that_fails_still_counts_every_checkout_that_went(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ports, _, _ = world("GH-7", "merge-GH-7", closed=(7,))
    monkeypatch.setattr(sys, "stderr", FullDisk())

    lines, memory = sweep(ports, Lock(), SweepMemory(), Clock())

    assert lines[0].startswith("agentic: sweep: GH-7: no space: ")
    assert lines[-1].startswith("agentic: sweep: removed 2 worktrees")
    assert memory.memos["GH-7"][1] == "no_space"


def test_a_dead_lock_is_taken_over_said_once_and_released() -> None:
    ports, workspace, _ = world("GH-7", closed=(7,))
    lock = Lock(dead={"GH-7"})

    lines, memory = sweep(ports, lock, SweepMemory(), Clock())

    assert "took over the lock left by pid 4242 on host (2026-11-16T08:00:00Z)" in lines[0]
    assert workspace.cleaned == ["GH-7"] and lock.events[-1] == ("release", "GH-7")
    assert ("GH-7", "dead_lock_taken") in memory.said


def test_a_checkout_without_git_is_discarded_before_release_task_and_the_task_goes() -> None:
    ports, workspace, _ = world("GH-7", "GH-7.1", closed=(7,))
    workspace.not_checkouts.add(workspace.checkout_path("GH-7.1"))
    workspace.journal = []

    sweep(ports, Lock(), SweepMemory(), Clock())

    assert workspace.journal.index("remove:GH-7.1") < workspace.journal.index("cleanup:GH-7")


def test_a_failing_cleanup_is_said_once_across_rounds_and_looked_at_again_later() -> None:
    ports, workspace, _ = world("GH-7", closed=(7,))
    workspace.cleanup_error = "worktree is locked"
    carry = SweepCarry()

    first, carry.memory = sweep(ports, Lock(), carry.memory, Clock())
    for _ in range(30):  # the memo expires; the next failure is the same cause
        again, carry.memory = sweep(ports, Lock(), carry.memory, Clock())

    assert len(first) == 1 and "worktree is locked" in first[0]
    assert again == [] and carry.memory.memos["GH-7"][1] == "removal_failed"


def test_one_task_failing_does_not_stop_the_next() -> None:
    ports, workspace, _ = world("GH-7", "GH-8", closed=(7, 8))
    workspace.cleanup_error = "locked"

    lines, memory = sweep(ports, Lock(), SweepMemory(), Clock())

    assert {t: m[1] for t, m in memory.memos.items()} == {
        "GH-7": "removal_failed",
        "GH-8": "removal_failed",
    }
    assert len(lines) == 2


def test_at_most_ten_issue_states_are_read_and_the_cursor_resumes_after_them() -> None:
    ports, _, tracker = world(*[f"GH-{n}" for n in range(1, 13)], opened=tuple(range(1, 13)))
    carry = SweepCarry()

    _, carry.memory = sweep(ports, Lock(), carry.memory, Clock())
    first = list(tracker.reads)
    _, carry.memory = sweep(ports, Lock(), carry.memory, Clock())

    assert first == list(range(1, SWEEP_READS_MAX + 1))
    assert tracker.reads[SWEEP_READS_MAX:] == [11, 12]


def test_no_task_starts_after_the_wall_budget() -> None:
    ports, workspace, tracker = world("GH-1", "GH-2", "GH-3", closed=(1, 2, 3))
    clock = Clock(step=SWEEP_WALL_S / 2)  # started at 15 s: the first task is within budget

    lines, memory = sweep(ports, Lock(), SweepMemory(), clock)

    assert tracker.reads == [1] and workspace.cleaned == ["GH-1"]
    assert set(memory.memos) == {"GH-1"} and lines[-1].startswith("agentic: sweep: removed")


@pytest.mark.parametrize(
    ("limits", "read"),
    [(SweepLimits(tasks=1, wall_s=None), [1]), (SweepLimits(tasks=None, wall_s=None), [1, 2, 3])],
)
def test_a_round_takes_the_limits_it_is_given(limits: SweepLimits, read: list[int]) -> None:
    ports, _, tracker = world("GH-1", "GH-2", "GH-3", closed=(1, 2, 3))

    sweep(ports, Lock(), SweepMemory(), Clock(step=SWEEP_WALL_S), limits=limits)

    assert tracker.reads == read


def git(*args: str, cwd: Path) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout


def test_real_git_a_directory_git_lost_is_removed_with_its_task_and_the_branches_stay(
    tmp_path: Path,
) -> None:
    root = tmp_path / "product"
    root.mkdir()
    git("init", "-q", "-b", "master", cwd=root)
    (root / "a.txt").write_text("a\n")
    git("add", "-A", cwd=root)
    git("commit", "-qm", "base", cwd=root)
    workspace = GitWorkspace(root, Configuration(product_dir=root).git_identity)
    task = workspace.task_checkout("GH-9")
    sub = workspace.subtask_checkout("GH-9", "1")
    (sub.path / ".git").unlink()  # git lost this directory: no `.git` file left
    tracker = Tracker()
    tracker.states[9] = CLOSED

    lines, _ = sweep(
        memory_ports(workspace=workspace, tracker=tracker), Lock(), SweepMemory(), Clock()
    )

    assert not task.path.exists() and not sub.path.exists()
    listing = git("worktree", "list", "--porcelain", cwd=root)
    # Match the checkouts' own paths, not "GH-9": the temp dir may itself hold that text.
    assert str(task.path) not in listing and str(sub.path) not in listing
    assert git("branch", "--list", "agentic/GH-9*", cwd=root).split() == [
        task.branch,
        sub.branch,
    ]
    assert workspace.task_checkout("GH-9").path.is_dir()
    assert lines and lines[-1].startswith("agentic: sweep: removed 2 worktrees")


def test_a_busy_task_is_skipped_before_any_read_and_leaves_no_memo() -> None:
    ports, workspace, tracker = world("GH-7", "GH-8", closed=(7, 8))
    lock = Lock()

    lines, memory = sweep(ports, lock, SweepMemory(), Clock(), busy=frozenset({"GH-7"}))

    assert tracker.reads == [8]
    assert "GH-7" not in memory.memos and memory.memos["GH-8"][1] == "removed"
    assert ("acquire", "GH-7") not in lock.events
    assert not {"GH-7"} & set(workspace.removed_checkouts)

    _, again = sweep(ports, lock, memory, Clock())  # the next round, no longer busy
    assert 7 in tracker.reads


def full_disk() -> OSError:
    return OSError(errno.ENOSPC, "No space left on device")


def test_no_space_from_the_lock_stops_the_round_after_one_read_and_one_acquire() -> None:
    ports, workspace, tracker = world("GH-1", "GH-2", "GH-3", closed=(1, 2, 3))
    lock = Lock()
    lock.failure = full_disk()
    carry = SweepCarry()

    lines, carry.memory = sweep(ports, lock, carry.memory, Clock())

    assert tracker.reads == [1] and lock.events == [("acquire", "GH-1")]
    assert len(lines) == 1 and lines[0].startswith("agentic: sweep: GH-1: no space: ")
    assert "No space left on device" in lines[0]
    assert {t: m[1] for t, m in carry.memory.memos.items()} == {"GH-1": "no_space"}
    assert workspace.removed_checkouts == []

    lock.failure = None  # the disk has room again
    lines, carry.memory = sweep(ports, lock, carry.memory, Clock())

    assert tracker.reads == [1, 1, 2, 3]
    assert workspace.cleaned == ["GH-1", "GH-2", "GH-3"]
    assert [line.split(" in ")[0] for line in lines] == ["agentic: sweep: removed 3 worktrees"]


def test_no_space_is_said_once_across_rounds() -> None:
    ports, _, _ = world("GH-1", closed=(1,))
    lock = Lock()
    lock.failure = full_disk()
    carry = SweepCarry()

    first, carry.memory = sweep(ports, lock, carry.memory, Clock())
    second, carry.memory = sweep(ports, lock, carry.memory, Clock())

    assert len(first) == 1 and second == []
    assert carry.memory.memos["GH-1"][1] == "no_space"


@pytest.mark.parametrize("code", [errno.ENOSPC, errno.EDQUOT])
def test_no_space_from_a_removal_rewinds_the_cursor_to_that_task(code: int) -> None:
    ports, workspace, tracker = world("GH-1", "GH-2", "GH-3", closed=(1, 2, 3))
    workspace.full_for = {"merge-GH-2"}  # `release_task` removes scratch names
    workspace.full_errno = code

    lines, memory = sweep(ports, Lock(), SweepMemory(), Clock())

    assert tracker.reads == [1, 2]
    assert {t: m[1] for t, m in memory.memos.items()} == {"GH-1": "removed", "GH-2": "no_space"}
    assert memory.cursor == 1
    assert any(line.startswith("agentic: sweep: GH-2: no space: ") for line in lines)


@pytest.mark.parametrize("code", [errno.EACCES, errno.EIO, errno.EROFS])
def test_any_other_errno_is_still_removal_failed_and_the_round_goes_on(code: int) -> None:
    ports, workspace, tracker = world("GH-1", "GH-2", closed=(1, 2))
    lock = Lock()
    lock.failure = OSError(code, "boom")

    lines, memory = sweep(ports, lock, SweepMemory(), Clock())

    assert tracker.reads == [1, 2]
    assert {t: m[1] for t, m in memory.memos.items()} == {
        "GH-1": "removal_failed",
        "GH-2": "removal_failed",
    }
    assert len(lines) == 2 and all("removal failed: " in line for line in lines)
    assert memory.cursor == 2


def mark(ports: Ports, status: str, *tasks: str) -> None:
    """The document of each task, saved with `status`."""
    for task in tasks:
        ports.documents.save({"id": task, "status": status})


def test_a_split_task_with_an_open_issue_is_swept_with_no_tracker_read(
    capsys: pytest.CaptureFixture[str],
) -> None:
    ports, workspace, tracker = world("GH-7", "GH-7.x", "GH-8", opened=(7, 8))
    mark(ports, "split", "GH-7")
    mark(ports, "approved", "GH-8")

    lines, memory = sweep(ports, Lock(), SweepMemory(), Clock())

    assert tracker.reads == [8] and workspace.stale_checkouts == ["GH-8"]
    assert {t: m[1] for t, m in memory.memos.items()} == {"GH-7": "removed", "GH-8": "open"}
    assert sorted(capsys.readouterr().err.splitlines()) == [
        "agentic: sweep: GH-7: removed GH-7 (split)",
        "agentic: sweep: GH-7: removed GH-7.x (split)",
    ]
    assert lines[0].startswith("agentic: sweep: removed 2 worktrees")


def test_a_split_task_with_a_checkout_that_must_be_kept_stays_whole() -> None:
    ports, workspace, tracker = world("GH-7", "GH-7.x", opened=(7,))
    mark(ports, "split", "GH-7")
    workspace.uncommitted.add(workspace.checkout_path("GH-7.x"))

    lines, memory = sweep(ports, Lock(), SweepMemory(), Clock())

    assert lines == ["agentic: sweep: GH-7: kept, GH-7.x has changes"]
    assert workspace.removed_checkouts == [] and workspace.cleaned == []
    assert memory.memos["GH-7"][1] == "dirty" and tracker.reads == []


def test_a_status_that_changes_as_the_lock_is_taken_leaves_the_task_alone() -> None:
    ports, workspace, tracker = world("GH-7", closed=(7,))
    mark(ports, "split", "GH-7")
    lock = LockAfter(lambda: mark(ports, "approved", "GH-7"))
    lock.dead = {"GH-7"}

    lines, memory = sweep(ports, lock, SweepMemory(), Clock())

    assert tracker.reads == [] and "GH-7" not in memory.memos
    assert workspace.removed_checkouts == [] and workspace.cleaned == []
    assert len(lines) == 1 and "took over the lock" in lines[0]
    assert lock.events == [("acquire", "GH-7"), ("release", "GH-7")]


class Unreadable(MemoryDocuments):
    """A store where the document of GH-7 cannot be parsed."""

    def load(self, task_id: str) -> dict[str, object] | None:
        if task_id == "GH-7":
            raise ValueError("bad front matter")
        return super().load(task_id)


def test_a_task_with_an_unreadable_document_is_judged_by_its_issue_and_the_next_one_too() -> None:
    ports, workspace, tracker = world("GH-7", "GH-8", closed=(7, 8))
    ports = replace(ports, documents=Unreadable())

    _, memory = sweep(ports, Lock(), SweepMemory(), Clock())

    assert tracker.reads == [7, 8] and workspace.cleaned == ["GH-7", "GH-8"]
    assert {t: m[1] for t, m in memory.memos.items()} == {"GH-7": "removed", "GH-8": "removed"}


def test_after_a_failing_tracker_read_only_split_tasks_are_still_swept() -> None:
    ports, workspace, tracker = world("GH-1", "GH-2", "GH-3", closed=(1, 2, 3))
    mark(ports, "split", "GH-3")
    tracker.failure = TrackerCallFailed("gh timed out")
    lock = Lock()

    _, memory = sweep(ports, lock, SweepMemory(), Clock())

    assert tracker.reads == [1] and workspace.cleaned == ["GH-3"]
    assert {t: m[1] for t, m in memory.memos.items()} == {"GH-1": "read_failed", "GH-3": "removed"}
    assert lock.events == [("acquire", "GH-3"), ("release", "GH-3")]


def test_an_unreadable_issue_that_is_not_a_failed_call_does_not_stop_the_reads() -> None:
    ports, _, tracker = world("GH-1", "GH-2", closed=(1, 2))
    tracker.failure = ValueError("not json")

    _, memory = sweep(ports, Lock(), SweepMemory(), Clock())

    assert tracker.reads == [1, 2]
    assert {t: m[1] for t, m in memory.memos.items()} == {
        "GH-1": "read_failed",
        "GH-2": "read_failed",
    }


def test_a_split_removal_that_raises_halfway_logs_what_went_as_split(
    capsys: pytest.CaptureFixture[str],
) -> None:
    ports, workspace, _ = world("GH-7", "merge-GH-7", opened=(7,))
    mark(ports, "split", "GH-7")
    workspace.cleanup_error = "worktree is locked"

    lines, _ = sweep(ports, Lock(), SweepMemory(), Clock())

    assert lines[0] == "agentic: sweep: GH-7: removal failed: worktree is locked"
    assert capsys.readouterr().err == "agentic: sweep: GH-7: removed merge-GH-7 (split)\n"


def test_a_dead_lock_then_a_raising_removal_says_both_lines_and_forgets_the_takeover() -> None:
    ports, workspace, _ = world("GH-7", closed=(7,))
    workspace.cleanup_error = "worktree is locked"
    lock = Lock(dead={"GH-7"})

    lines, memory = sweep(ports, lock, SweepMemory(), Clock())

    assert lines == [
        "agentic: sweep: GH-7: took over the lock left by pid 4242 on host "
        "(2026-11-16T08:00:00Z), no longer running",
        "agentic: sweep: GH-7: removal failed: worktree is locked",
    ]
    assert lock.events[-1] == ("release", "GH-7")
    assert ("GH-7", "dead_lock_taken") not in memory.said
