"""The poller round with the stack key `merge_batch` (GH-1691): `read` before the registry lock,
`decide` inside it and `launch` after it, over fake ports."""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from pathlib import Path

import pytest

from agentic.core.process.application import master_health, poll
from agentic.core.process.application.ports import (
    LiveSnapshot,
    LockRecord,
    Ports,
    RunRegistration,
    TrackerUnreachable,
    Upstream,
)
from agentic.core.process.domain.ci import CiCheck, CiReport, CiUnreadable
from agentic.core.process.domain.merge_trust import MasterHealth
from agentic.core.process.domain.task import PullRequest
from agentic.shared.configuration import Configuration
from tests.core.process.application.landing_batch_doubles import (
    MASTER,
    NOW,
    FakeBatchGit,
    FakeLock,
    a_record,
    a_stack,
    run,
    sha,
    snapshot,
    stored,
)
from tests.fakes import (
    FakeLauncher,
    MemoryDocuments,
    MemoryRunRegistry,
    MemoryTracker,
    MemoryWorkspace,
    memory_ports,
)

URL = "https://github.com/o/r/pull/{}"
STARTED = "agentic: poll: batch #1: started with 2 members"


class _Held:
    """Whether the registry lock is held, so a double can refuse network use under it."""

    held = False


class Git(FakeBatchGit):
    def __init__(self, lock_state: _Held) -> None:
        super().__init__()
        self.lock_state = lock_state

    def fetch_commit(self, sha: str) -> bool:
        assert not self.lock_state.held, "git fetch under the registry lock"
        return super().fetch_commit(sha)

    def publish_batch(self, owner_task_id: str, sha: str) -> None:
        assert not self.lock_state.held, "git push under the registry lock"
        super().publish_batch(owner_task_id, sha)


class Tracker(MemoryTracker):
    lock_state = _Held()

    def dispatch_ci(
        self, workflow: str, ref: str, inputs: Mapping[str, str]
    ) -> CiUnreadable | None:
        assert not self.lock_state.held, "gh under the registry lock"
        return super().dispatch_ci(workflow, ref, inputs)


class Registry(MemoryRunRegistry):
    def __init__(self, lock_state: _Held) -> None:
        super().__init__()
        self.lock_state = lock_state

    @contextlib.contextmanager
    def exclusive(self) -> Iterator[None]:
        self.lock_state.held = True
        try:
            yield
        finally:
            self.lock_state.held = False


class Locks(FakeLock):
    def read(self, task_id: str) -> LockRecord | None:
        return None

    def refusal(self, task_id: str) -> str | None:
        return None


class Live:
    def __init__(self, ports: Callable[[], Ports]) -> None:
        self.ports = ports

    def snapshot(self) -> LiveSnapshot:
        return snapshot(self.ports())


class Health:
    def __init__(self, health: MasterHealth) -> None:
        self.health = health

    def load(self) -> MasterHealth:
        return self.health

    def save(self, health: MasterHealth) -> None:
        self.health = health


class World:
    def __init__(self, tmp_path: Path, *, key: bool = True) -> None:
        self.cfg = Configuration(product_dir=tmp_path)
        state = _Held()
        self.git = Git(state)
        self.tracker = Tracker()
        self.tracker.lock_state = state
        self.registry = Registry(state)
        self.workspace = MemoryWorkspace()
        self.workspace.upstream_answer = Upstream("origin/master", MASTER, None)
        self.documents = MemoryDocuments()
        self.stack = a_stack()
        self.stack.declared_merge_batch = key
        self.ports = memory_ports(
            documents=self.documents,
            workspace=self.workspace,
            stack=self.stack,
            tracker=self.tracker,
            master_health=Health(MasterHealth(MASTER, NOW, "green", None)),
            batch_git=self.git,
            live=Live(lambda: self.ports),
            now=NOW.isoformat,
        )
        self.launcher = FakeLauncher()
        for number in (1, 2):
            self.ready(number)

    def ready(self, number: int) -> None:
        head, url = sha(f"head {number}"), URL.format(number)
        self.tracker.prs[url] = PullRequest(
            state="OPEN",
            created_at="2026-12-01T00:00:00Z",
            merged_at=None,
            commits=(),
            head_oid=head,
        )
        assert isinstance(self.tracker.ci_answers, dict)
        green = CiCheck("test", "COMPLETED", "SUCCESS", "", None)
        self.tracker.ci_answers[url] = CiReport(head, None, None, None, (green,))
        self.workspace.conflict_answers[(head, MASTER)] = False
        self.workspace.touched_by[(MASTER, head)] = (f"file{number}.py",)
        self.documents.save(
            {
                "id": f"GH-{number}",
                "status": "ready_for_review",
                "pull_request": url,
                "subtasks": {"only": {"id": "only", "status": "approved", "reviewed_head": head}},
                "landing_queued_at": f"2026-12-0{number}T00:00:00+00:00",
            }
        )

    def round(self, *, dry_run: bool = False, stop: Callable[[], bool] | None = None) -> list[str]:
        return poll.run_once(
            self.cfg,
            self.ports,
            self.registry,
            self.launcher,
            NOW,
            "agentic",
            lock=Locks(),
            current_boot=None,
            register_timeout_s=0,
            sleep=lambda seconds: None,
            master_red_carry=master_health.MasterRedCarry(),
            dry_run=dry_run,
            stop=stop,
        )

    def record(self) -> object:
        return stored(self.ports, 1)


def test_two_compatible_members_save_a_record_and_start_one_run_that_a_later_round_reads(
    tmp_path: Path,
) -> None:
    world = World(tmp_path)

    lines = world.round()

    record = world.record()
    assert isinstance(record, dict)
    assert STARTED in lines
    assert [owner for owner, _ in world.git.published] == ["GH-1"]
    assert len(world.tracker.dispatch_calls) == 1

    world.tracker.dispatched = [(replace(run(), display_title=f"ci {record['id']}"),)]
    world.round()

    judged = world.record()
    assert isinstance(judged, dict) and judged["green_at"] is not None
    assert len(world.tracker.dispatch_calls) == 1


def test_the_key_off_writes_no_batch_and_says_nothing_of_one(tmp_path: Path) -> None:
    world = World(tmp_path, key=False)

    lines = world.round()

    assert not [line for line in lines if "batch" in line]
    assert world.record() is None
    assert world.git.merges == [] and world.tracker.dispatch_calls == []


@pytest.mark.parametrize(("kind", "composes"), [("merge", False), ("land_checks", True)])
def test_only_a_live_merge_child_of_this_product_blocks_composing(
    tmp_path: Path, kind: str, composes: bool
) -> None:
    world = World(tmp_path)
    world.registry.entries = [RunRegistration(1, "host", world.ports.stack.product(), "GH-9", kind)]

    world.round()

    assert (world.record() is not None) is composes


def test_every_member_merged_by_hand_closes_the_record_though_no_task_awaits_a_merge(
    tmp_path: Path,
) -> None:
    world = World(tmp_path)
    world.round()
    for number in (1, 2):
        world.documents.record_closure(f"GH-{number}", {"closed_at": NOW.isoformat()})
    world.workspace.upstream_answer = Upstream("origin/master", sha("moved"), None)

    lines = world.round()

    assert world.record() is None
    assert "agentic: poll: batch #1: dissolved (master_moved)" in lines


def test_a_dry_round_saves_publishes_and_dispatches_nothing(tmp_path: Path) -> None:
    world = World(tmp_path)

    world.round(dry_run=True)

    assert world.record() is None
    assert world.git.published == [] and world.tracker.dispatch_calls == []


def test_a_round_that_starts_nothing_saves_publishes_and_dispatches_nothing(
    tmp_path: Path,
) -> None:
    world = World(tmp_path)
    world.tracker.held_issues_error = TrackerUnreachable("gh down")

    world.round()

    assert world.record() is None
    assert world.git.published == [] and world.tracker.dispatch_calls == []


def test_a_stop_after_decide_still_launches_the_saved_batch_once_and_fetches_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World(tmp_path)

    lines = world.round(stop=lambda: world.record() is not None)

    assert lines[-1] == "agentic: poll: stopped before execute"
    assert len(world.tracker.dispatch_calls) == 1
    assert STARTED not in lines
    assert STARTED in capsys.readouterr().err


def test_a_stop_fetches_no_missing_head(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.git.absent = {sha("head 2")}

    world.round(stop=lambda: bool(world.git.merges))

    assert world.git.fetched == []


def test_an_exception_from_execute_propagates_after_the_batch_is_launched_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(tmp_path)

    def boom(*args: object, **kwargs: object) -> list[str]:
        raise RuntimeError("spawn broke")

    monkeypatch.setattr(poll, "execute", boom)

    with pytest.raises(RuntimeError, match="spawn broke"):
        world.round()

    assert len(world.tracker.dispatch_calls) == 1


def test_a_launch_that_breaks_is_one_closed_line(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.git.publish_error = ValueError("secret git words")

    lines = world.round()

    assert "agentic: poll: batch #1: launch failed" in lines
    assert not [line for line in lines if "secret" in line]


def test_a_launch_that_breaks_hides_no_exception_of_the_round(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World(tmp_path)
    world.git.publish_error = ValueError("secret git words")

    def boom(*args: object, **kwargs: object) -> list[str]:
        raise RuntimeError("spawn broke")

    monkeypatch.setattr(poll, "execute", boom)

    with pytest.raises(RuntimeError, match="spawn broke"):
        world.round()
    assert "batch #1: launch failed" in capsys.readouterr().err


def test_a_batch_that_could_not_start_says_so_and_clears_its_record(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.tracker.dispatch_result = CiUnreadable("gh_unreadable")

    lines = world.round()

    assert "agentic: poll: batch #1: not started" in lines
    assert world.record() is None


def test_a_master_that_cannot_be_read_is_one_line_and_the_round_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(tmp_path)

    def broken(commit: str) -> str | None:
        raise OSError("disk")

    monkeypatch.setattr(world.git, "tree_of", broken)

    lines = world.round()

    assert "agentic: poll: batch: read failed" in lines
    assert world.record() is None and world.launcher.spawned


def test_the_sweep_keeps_the_batch_ref_of_a_closed_owner(tmp_path: Path) -> None:
    world = World(tmp_path, key=False)
    world.documents.record_closure(
        "GH-1", {"merge_batch": {"id": a_record().id}, "closed_at": NOW.isoformat()}
    )
    world.workspace.dispatch_refs["batch-GH-1"] = a_record().id

    world.round()

    assert "batch-GH-1" in world.workspace.dispatch_refs
