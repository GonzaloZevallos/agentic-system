"""GH-242: `agentic land` on a task whose landing entry was written but whose resume child
never ran (the GH-227 shape: last entry `re_review`, a subtask reopened, status `developing`).
Before, a second `land` answered `skipped/not_live` for good; now the reopened pass is
respawned, twice at most, never within the grace period of a spawn, never for a closed PR."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agentic.core.process.adapters.filesystem.lock import FilesystemRunLock
from agentic.core.process.adapters.github.tracker import pull_request_number
from agentic.core.process.application import landing, landing_sync
from agentic.core.process.application.ports import LockHeld, Upstream
from agentic.core.process.domain import landing as landing_rules
from tests.core.process.application.test_poll import _cfg
from tests.core.process.application.test_poll_merge import (
    HEAD,
    MASTER,
    URL,
    _HeldLocks,
    _ports,
    _pr,
)

T0 = datetime(2026, 10, 14, 12, 30, tzinfo=UTC)
ENTRY = {
    "head": HEAD,
    "step": "re_review",
    "refusal": "head_not_reviewed",
    "at": "2026-10-14T12:23:27+00:00",
    "cost_base": 27.9541,
}


class _Spawner:
    def __init__(self, pid: int | None = 4242) -> None:
        self.pid = pid
        self.spawned: list[int] = []

    def __call__(self, number: int) -> int | None:
        self.spawned.append(number)
        return self.pid


class _Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> str:
        return self.now.isoformat(timespec="seconds")

    def advance(self, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)


def _stuck(**more):
    """Task 5 as GH-227 left it: the entry on disk, the unit back at its review, no child."""
    return _ports(
        5,
        status="developing",
        landing=[dict(ENTRY)],
        subtasks={"only": {"id": "only", "status": "delivered", "reviewed_head": HEAD}},
        **more,
    )


def _land(ports, spawner, clock, lines=None):
    return landing.land(
        "GH-5",
        _config(),
        ports,
        _HeldLocks(),
        Upstream("origin/master", MASTER, None),
        frozenset(),
        (lines if lines is not None else []).append,
        clock=clock,
        resume=spawner,
        turn="head",
    )


def _config():
    return _cfg(Path("/nonexistent"))


def _last(ports) -> dict:
    return ports.documents.load("GH-5")["landing"][-1]


def test_a_reopened_landing_without_a_child_is_respawned_and_counted():
    ports, spawner, clock, lines = _stuck(), _Spawner(), _Clock(), []

    result = _land(ports, spawner, clock, lines)

    assert (result.kind, result.step) == ("dispatched", "re_review")
    assert spawner.spawned == [5]
    assert _last(ports)["resume_spawns"] == 1
    assert _last(ports)["resume_spawned_at"] == clock()
    assert _last(ports)["cost_base"] == 27.9541
    assert "agentic: land: GH-5: reopened pass not running, resume -> pid 4242 (1 of 2)" in lines


def test_a_second_land_after_the_grace_period_spawns_again_and_a_third_is_spent():
    ports, spawner, clock = _stuck(), _Spawner(), _Clock()
    _land(ports, spawner, clock)

    clock.advance(301)
    second = _land(ports, spawner, clock)
    assert (second.kind, spawner.spawned) == ("dispatched", [5, 5])
    assert _last(ports)["resume_spawns"] == 2

    clock.advance(301)
    third = _land(ports, spawner, clock)
    assert (third.kind, third.reason) == ("skipped", "resume_spent")
    assert spawner.spawned == [5, 5]
    assert _last(ports)["resume_spawns"] == 2


def test_within_the_grace_period_of_a_spawn_nothing_is_spawned():
    ports, spawner, clock = _stuck(), _Spawner(), _Clock()
    _land(ports, spawner, clock)

    clock.advance(299)
    _land(ports, spawner, clock)

    assert spawner.spawned == [5]
    assert _last(ports)["resume_spawns"] == 1


def test_a_run_started_since_the_spawn_means_the_child_lives_and_nothing_is_respawned():
    ports, spawner, clock = _stuck(), _Spawner(), _Clock()
    _land(ports, spawner, clock)
    clock.advance(400)
    document = ports.documents.load("GH-5")
    started = (T0 + timedelta(seconds=60)).isoformat()
    ports.documents.save({**document, "runs": [{"role": "Tech Lead", "started_at": started}]})

    _land(ports, spawner, clock)

    assert spawner.spawned == [5]


def test_a_closed_pull_request_is_abandoned_and_spawns_nothing():
    ports, spawner = _stuck(), _Spawner()
    ports.tracker.prs[URL.format(5)] = _pr("CLOSED")

    result = _land(ports, spawner, _Clock())

    assert (result.kind, result.reason) == ("skipped", "pr_abandoned")
    assert spawner.spawned == []
    assert "resume_spawns" not in _last(ports)


def test_a_resume_that_answers_no_pid_writes_nothing_and_a_later_land_can_spawn():
    ports, clock = _stuck(), _Clock()
    silent = _Spawner(pid=None)
    _land(ports, silent, clock)

    assert silent.spawned == [5]
    assert "resume_spawns" not in _last(ports)
    assert "resume_spawned_at" not in _last(ports)

    working = _Spawner()
    _land(ports, working, clock)

    assert working.spawned == [5]
    assert _last(ports)["resume_spawns"] == 1


def test_an_unreadable_pull_request_stops_the_recovery_with_the_tracker_error():
    ports, spawner = _stuck(), _Spawner()

    def broken(reference):
        pull_request_number(reference)
        raise OSError("gh is down")

    ports.tracker.pull_request = broken

    result = _land(ports, spawner, _Clock())

    assert (result.kind, result.reason) == ("stopped", "tracker_error: gh is down")
    assert spawner.spawned == []


def test_an_escalated_task_is_not_respawned():
    ports, spawner = _stuck(escalated="needs a human"), _Spawner()

    _land(ports, spawner, _Clock())

    assert spawner.spawned == []


def _unstarted(**more):
    """The pass recorded and nothing reopened (GH-450): every unit approved on an older head, the
    last `re_review` entry open and without `cost_base`."""
    entry = {k: v for k, v in ENTRY.items() if k != "cost_base"}
    return _ports(
        5,
        landing=[entry],
        cost_usd=30.0,
        subtasks={"only": {"id": "only", "status": "approved", "reviewed_head": "e" * 40}},
        **more,
    )


def test_an_unstarted_pass_is_run_by_land_on_its_own_entry(monkeypatch):
    ports, clock, lines, seen = _unstarted(), _Clock(), [], []

    def executor(context):
        # What `landing_sync._reopened` does with the entry the document already holds.
        state = ports.documents.load("GH-5")
        seen.append(len(state["landing"]))
        marked = landing_rules.with_cost_base(
            state["landing"], context.head, context.step.kind, state["cost_usd"], 0
        )
        ports.documents.save({**state, "landing": marked})

    monkeypatch.setattr(landing_sync, "re_review", executor)
    before = ports.documents.load("GH-5")["landing"]
    assert len(before) == 1 and "cost_base" not in before[0]

    result = landing.land(
        "GH-5",
        _config(),
        ports,
        _HeldLocks(),
        Upstream("origin/master", MASTER, None),
        frozenset({"re_review"}),
        lines.append,
        clock=clock,
        turn="head",
    )

    after = ports.documents.load("GH-5")["landing"]
    assert (result.kind, result.step) == ("dispatched", "re_review"), (result, lines)
    assert seen == [1]  # the executor met the entry, no second one was appended before it
    assert len(after) == 1  # the pass is counted once
    assert after[0]["head"] == HEAD and after[0]["step"] == "re_review"
    assert after[0]["cost_base"] == 30.0  # stamped by the executor, as ever
    assert not any("already taken" in line for line in lines)


def test_a_stamped_pass_is_resumed_not_run_again(monkeypatch):
    """The input the reuse must reject: with `cost_base` the entry is an `unfinished` pass, so
    `land` respawns its resume child and never hands the entry to the executor again."""
    ports, lines, ran, spawner = _stuck(), [], [], _Spawner()
    state = ports.documents.load("GH-5")
    ports.documents.save(
        {
            **state,
            "subtasks": {"only": {"id": "only", "status": "approved", "reviewed_head": "e" * 40}},
        }
    )
    monkeypatch.setattr(landing_sync, "re_review", ran.append)
    result = landing.land(
        "GH-5",
        _config(),
        ports,
        _HeldLocks(),
        Upstream("origin/master", MASTER, None),
        frozenset({"re_review"}),
        lines.append,
        clock=_Clock(),
        resume=spawner,
        turn="head",
    )
    assert ran == [] and spawner.spawned == [5]
    assert len(ports.documents.load("GH-5")["landing"]) == 1
    assert result.kind == "dispatched"


NOT_HEAD = "not the head of the landing order: run by the owner"


def test_a_manual_land_of_a_task_that_is_not_the_head_says_so_and_runs_anyway():
    ports = _ports(5, 3)
    ports.documents.record_closure("GH-3", {"landing_queued_at": "2026-10-14T08:00:00+00:00"})
    ports.documents.record_closure("GH-5", {"landing_queued_at": "2026-10-14T09:00:00+00:00"})
    lines: list[str] = []

    result = _land(ports, _Spawner(), _Clock(), lines)

    assert lines.count(NOT_HEAD) == 1
    assert result is not None  # the owner's call: it runs


def test_a_manual_land_of_the_head_says_nothing_about_the_order():
    ports = _ports(5, 3)
    ports.documents.record_closure("GH-5", {"landing_queued_at": "2026-10-14T08:00:00+00:00"})
    ports.documents.record_closure("GH-3", {"landing_queued_at": "2026-10-14T09:00:00+00:00"})
    lines: list[str] = []

    _land(ports, _Spawner(), _Clock(), lines)

    assert NOT_HEAD not in lines


# ---- the land's own lock and the resume it spawns (GH-1555) ----------------------------------


class _LockWatcher:
    """A resumer that records, at the moment it is called, what the resume it stands for would
    be told by the real lock."""

    def __init__(self, lock: FilesystemRunLock, pid: int | None = 4242) -> None:
        self.lock, self.pid = lock, pid
        self.refusals: list[str | None] = []

    def __call__(self, number: int) -> int | None:
        self.refusals.append(self.lock.refusal(f"GH-{number}"))
        return self.pid


def _land_locked(ports, lock, resume, lines=None, clock=None):
    return landing.land(
        "GH-5",
        _config(),
        ports,
        lock,
        Upstream("origin/master", MASTER, None),
        frozenset(),
        (lines if lines is not None else []).append,
        clock=clock or _Clock(),
        resume=resume,
        turn="head",
    )


def test_a_recovery_spawns_its_resume_with_the_task_lock_free(tmp_path):
    ports, lock = _stuck(), FilesystemRunLock(tmp_path / "runs")
    watcher = _LockWatcher(lock)

    _land_locked(ports, lock, watcher)

    assert watcher.refusals == [None]
    assert lock.read("GH-5") is None


def _no_pid(number: int) -> int | None:
    return None


def _no_process(number: int) -> int | None:
    raise OSError("no more processes")


@pytest.mark.parametrize(
    ("failing", "reason"),
    [
        (_no_pid, "the launcher answered no pid"),
        (_no_process, "spawn failed: no more processes"),
    ],
    ids=["no_pid", "os_error"],
)
@pytest.mark.parametrize(
    "before",
    [{}, {"resume_spawns": 1, "resume_spawned_at": "2026-10-14T12:00:00+00:00"}],
    ids=["never_spawned", "spawned_once"],
)
def test_a_resume_that_does_not_start_is_stopped_and_the_next_land_spawns_it(
    tmp_path, failing, reason, before
):
    ports = _stuck()
    ports.documents.record_closure("GH-5", {"landing": [{**ENTRY, **before}]})
    lock, clock = FilesystemRunLock(tmp_path / "runs"), _Clock()
    units = ports.documents.load("GH-5")["subtasks"]

    result = _land_locked(ports, lock, failing, clock=clock)

    assert (result.kind, result.reason) == ("stopped", f"resume_not_started: {reason}")
    assert _last(ports) == {**ENTRY, **before}
    assert ports.documents.load("GH-5")["subtasks"] == units
    assert lock.read("GH-5") is None

    watcher = _LockWatcher(lock)
    again = _land_locked(ports, lock, watcher, clock=clock)

    assert (again.kind, watcher.refusals) == ("dispatched", [None])


@pytest.mark.parametrize("holder", ["another_process", "taken_between_read_and_acquire"])
def test_a_document_whose_lock_somebody_else_holds_is_not_written_back(tmp_path, holder):
    ports, lines = _stuck(), []
    runs = tmp_path / "runs"

    class _Lock(FilesystemRunLock):
        def read(self, task_id):
            # A holder that `read` does not show yet and `acquire` then finds.
            return None if holder == "taken_between_read_and_acquire" else super().read(task_id)

        def acquire(self, task_id, command):
            record = FilesystemRunLock.read(self, task_id)
            if record is not None:
                raise LockHeld(record, "held")
            return super().acquire(task_id, command)

    lock = _Lock(runs)

    def takes_the_lock_and_fails(number: int) -> int | None:
        record = {"pid": 1, "host": "elsewhere", "started_at": "t", "command": "resume"}
        runs.mkdir(parents=True, exist_ok=True)
        (runs / "GH-5.lock").write_text(json.dumps(record), encoding="utf-8")
        return None

    result = _land_locked(ports, lock, takes_the_lock_and_fails, lines)

    assert result.kind == "stopped"
    assert _last(ports)["resume_spawns"] == 1
    assert any("document left alone" in line for line in lines)
    assert FilesystemRunLock(runs).read("GH-5").host == "elsewhere"


def test_a_mark_somebody_rewrote_since_is_not_put_back(tmp_path):
    ports, lock = _stuck(), FilesystemRunLock(tmp_path / "runs")
    later = {**ENTRY, "resume_spawns": 2, "resume_spawned_at": "2026-10-14T13:00:00+00:00"}

    def rewritten_and_failed(number: int) -> int | None:
        ports.documents.record_closure("GH-5", {"landing": [later]})
        return None

    _land_locked(ports, lock, rewritten_and_failed)

    assert _last(ports) == later
