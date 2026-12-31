"""The poller round with the stack key `merge_batch` (GH-1691): `read` before the registry lock,
`decide` inside it and `launch` after it, over fake ports."""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agentic.core.process.application import landing_batch_facts, master_health, merge, poll
from agentic.core.process.application.conflict_lane_round import ConflictLaneCandidate
from agentic.core.process.application.ports import (
    IssueComment,
    IssueState,
    LiveSnapshot,
    LockRecord,
    Ports,
    RunRegistration,
    TrackerUnreachable,
    Upstream,
)
from agentic.core.process.application.stack_facts import StackMemo
from agentic.core.process.domain import rules
from agentic.core.process.domain.ci import (
    CI_WAIT_MAX_S,
    CiCheck,
    CiReport,
    CiUnreadable,
    DispatchedRun,
)
from agentic.core.process.domain.landing_batch import ParentUnmerged, serialize_merge_batch
from agentic.core.process.domain.merge_trust import MasterHealth
from agentic.core.process.domain.task import PullRequest, StackParent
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

    def dispatched_ci(self, workflow: str, since: str) -> tuple[DispatchedRun, ...] | CiUnreadable:
        assert not self.lock_state.held, "gh under the registry lock"
        return super().dispatched_ci(workflow, since)


class Workspace(MemoryWorkspace):
    def __init__(self, lock_state: _Held) -> None:
        super().__init__()
        self.lock_state = lock_state

    def upstream(self) -> Upstream:
        assert not self.lock_state.held, "git fetch of master under the registry lock"
        return super().upstream()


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
        self.reads = 0

    def snapshot(self) -> LiveSnapshot:
        self.reads += 1
        return snapshot(self.ports())


class Health:
    def __init__(self, health: MasterHealth) -> None:
        self.health = health
        self.loads = 0

    def load(self) -> MasterHealth:
        self.loads += 1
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
        self.workspace = Workspace(state)
        self.workspace.upstream_answer = Upstream("origin/master", MASTER, None)
        self.documents = MemoryDocuments()
        self.stack = a_stack()
        self.stack.declared_merge_batch = key
        self.live = Live(lambda: self.ports)
        self.health = Health(MasterHealth(MASTER, NOW, "green", None))
        self.ports = memory_ports(
            documents=self.documents,
            workspace=self.workspace,
            stack=self.stack,
            tracker=self.tracker,
            master_health=self.health,
            batch_git=self.git,
            live=self.live,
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


def test_the_key_off_makes_the_calls_and_says_the_lines_of_a_round_with_no_batch_port(
    tmp_path: Path,
) -> None:
    world = World(tmp_path / "off", key=False)
    control = World(tmp_path / "control", key=False)
    control.ports = replace(control.ports, batch_git=None)

    lines = world.round()

    assert lines == control.round()
    assert (world.live.reads, world.health.loads) == (control.live.reads, control.health.loads)
    assert world.tracker.dispatched_reads == control.tracker.dispatched_reads
    assert world.git.calls == [] and world.git.merges == [] and world.git.fetched == []
    assert world.record() is None and world.tracker.dispatch_calls == []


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
    control = World(tmp_path / "control")
    control.git.absent = {sha("head 2")}
    control.round()
    assert control.git.fetched == [sha("head 2")]
    world = World(tmp_path / "stopped")
    world.git.absent = {sha("head 2")}

    world.round(stop=lambda: bool(world.git.merges))

    assert world.git.merges and world.git.fetched == []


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


def _stacked_follower(world: World) -> None:
    """GH-3, delivered and green, stacked on the unmerged head of GH-1."""
    world.ready(3)
    record = StackParent(issue=1, task_id="GH-1", head=sha("head 1"), started_at=NOW.isoformat())
    world.documents.record_closure("GH-3", {"stack_parent": dict(record)})
    world.tracker.states[1] = IssueState("OPEN", "", (), None)


def test_a_stacked_follower_assessed_under_a_ci_gate_has_no_decision_to_batch_on(
    tmp_path: Path,
) -> None:
    world = World(tmp_path)
    _stacked_follower(world)
    raw = world.documents.load("GH-3")
    assert raw is not None

    assessed = poll.assess_merge(
        world.ports,
        "GH-3",
        raw,
        3,
        frozenset(),
        MASTER,
        cfg=world.cfg,
        memo=StackMemo(),
    )

    assert isinstance(assessed, poll.MergeAssessment)
    assert assessed.decision == rules.MergeDecision("refuse", "stack_parent_unmerged")
    reading = landing_batch_facts.MemberReading(
        raw, head=sha("head 3"), facts=assessed.gated_facts, decision=assessed.decision
    )
    facts = landing_batch_facts.batch_facts({3: reading}, world.workspace, MASTER, NOW)[3]
    assert (facts.stack, facts.decision) == (ParentUnmerged(1), None)


def test_a_stacked_follower_stays_out_of_the_batch_its_parent_joins(tmp_path: Path) -> None:
    world = World(tmp_path)
    _stacked_follower(world)

    world.round()

    record = world.record()
    assert isinstance(record, dict)
    assert [member["issue"] for member in record["members"]] == [1, 2]


def _launched(world: World) -> set[tuple[str, int]]:
    """The `(verb, issue)` of every child the round spawned for an issue."""
    return {
        (argv[1], int(argv[argv.index("--issue") + 1]))
        for argv in world.launcher.spawned
        if "--issue" in argv
    }


def _in_flight(tmp_path: Path, *, key: bool = True, age_s: float = 10) -> World:
    """A stored batch of GH-1 and GH-2."""
    world = World(tmp_path, key=key)
    record = serialize_merge_batch(a_record(age_s=age_s))
    world.documents.record_closure("GH-1", {"merge_batch": record})
    return world


def _non_member_heads(world: World) -> None:
    """GH-3, no member, queued before both of them."""
    world.ready(3)
    world.documents.record_closure("GH-3", {"landing_queued_at": "2026-11-01T00:00:00+00:00"})


def _conflicts(world: World, number: int) -> None:
    world.workspace.conflict_answers[(sha(f"head {number}"), MASTER)] = True


def _break_the_read(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(commit: str) -> str | None:
        raise OSError("disk")

    monkeypatch.setattr(world.git, "tree_of", broken)


@pytest.mark.parametrize("unread", [False, True])
@pytest.mark.parametrize("head", [1, 3])
def test_a_batch_in_flight_holds_every_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, head: int, unread: bool
) -> None:
    control, world = _in_flight(tmp_path / "off", key=False), _in_flight(tmp_path / "on")
    for each in (control, world):
        if head == 3:
            _non_member_heads(each)
    if unread:
        _break_the_read(world, monkeypatch)

    control.round()
    lines = world.round()

    assert ("merge", head) in _launched(control)
    assert not _launched(world)
    assert ("agentic: poll: batch: read failed" in lines) is unread


@pytest.mark.parametrize("unread", [False, True])
@pytest.mark.parametrize(("head", "lands"), [(1, False), (3, True)])
def test_a_batch_in_flight_holds_only_its_members_landings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, head: int, lands: bool, unread: bool
) -> None:
    control, world = _in_flight(tmp_path / "off", key=False), _in_flight(tmp_path / "on")
    for each in (control, world):
        if head == 3:
            _non_member_heads(each)
        _conflicts(each, head)
    if unread:
        _break_the_read(world, monkeypatch)

    control.round()
    world.round()

    assert ("land", head) in _launched(control)
    assert (("land", head) in _launched(world)) is lands


@pytest.mark.parametrize(("lane", "goes"), [(2, False), (3, True)])
def test_a_batch_in_flight_holds_only_its_members_conflict_lanes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lane: int, goes: bool
) -> None:
    world = _in_flight(tmp_path)
    if lane == 3:
        world.ready(3)
    gather = poll.gather_merges
    waiting = f"agentic: poll: auto-merge #{lane} -> waiting (conflicts) behind #1"

    def with_a_lane(*args: Any, **kwargs: Any) -> list[int]:
        found = gather(*args, **kwargs)
        kwargs["conflict_lanes"].candidates = [
            ConflictLaneCandidate(lane, "sync_master", "land_model", False, waiting)
        ]
        kwargs["conflict_lanes"].head = 1
        return found

    monkeypatch.setattr(poll, "gather_merges", with_a_lane)

    lines = world.round()

    assert (("land", lane) in _launched(world)) is goes
    assert (waiting in lines) is not goes  # a held lane still says what it waits on


@pytest.mark.parametrize("record", ["expired", "unreadable"])
def test_a_failed_read_holds_nothing_without_a_readable_record_within_its_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record: str
) -> None:
    world = _in_flight(tmp_path, age_s=CI_WAIT_MAX_S)
    if record == "unreadable":
        world.documents.record_closure("GH-1", {"merge_batch": {"id": "half a record"}})
    _break_the_read(world, monkeypatch)

    world.round()

    assert ("merge", 1) in _launched(world)


@pytest.mark.parametrize("quiet", ["dry", "starts_nothing"])
def test_a_failed_read_holds_in_a_round_that_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quiet: str
) -> None:
    world = _in_flight(tmp_path)
    _break_the_read(world, monkeypatch)
    if quiet == "starts_nothing":
        world.tracker.held_issues_error = TrackerUnreachable("gh down")

    received: list[tuple[int, ...]] = []
    past = poll._past_batch_holds

    def seen(holds: tuple[int, ...], *args: Any) -> Any:
        received.append(holds)
        return past(holds, *args)

    monkeypatch.setattr(poll, "_past_batch_holds", seen)

    lines = world.round(dry_run=quiet == "dry")

    assert received == [(1, 2)]
    assert not [line for line in lines if line.startswith("would merge")]
    assert not _launched(world)


def test_a_held_merge_stays_among_what_the_round_acts_on_for_the_orphans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _in_flight(tmp_path)
    acted: list[set[int]] = []

    def orphans(*args: Any, **kwargs: Any) -> tuple[dict[int, int], list[str]]:
        acted.append(set(args[5]))
        return {}, []

    monkeypatch.setattr(poll, "gather_orphans", orphans)

    world.round()

    assert acted == [{1}]


def test_a_resume_goes_ahead_during_a_batch(tmp_path: Path) -> None:
    world = _in_flight(tmp_path)
    cut = {"kind": "failure", "value": "account_limit", "section": "Developer"}
    world.documents.save(
        {
            "id": "GH-4",
            "escalated": "Developer failed 2 times: API Error: 429",
            "pause_log": [cut, cut, {"kind": "escalation", "value": "failure"}],
        }
    )
    world.tracker.timestamped["GH-4"] = [
        IssueComment(body="Escalated: API Error: 429", created_at="2026-12-01T00:00:00Z")
    ]

    world.round()

    assert _launched(world) == {("resume", 4)}


def test_a_person_s_merge_order_on_a_member_goes_ahead_during_a_batch(tmp_path: Path) -> None:
    world = _in_flight(tmp_path)
    world.round()
    assert not _launched(world)  # the round holds the member's merge
    # the verb ages a CI run by the wall clock, so the order needs one opened just now
    green = CiCheck("test", "COMPLETED", "SUCCESS", "https://github.com/o/r/actions/runs/1", None)
    opened = (datetime.now(UTC) - timedelta(seconds=60)).isoformat()
    assert isinstance(world.tracker.ci_answers, dict)
    world.tracker.ci_answers[URL.format(1)] = CiReport(
        sha("head 1"), "master", MASTER, opened, (green,)
    )
    upstream = world.workspace.upstream_answer

    result = merge.merge_task("GH-1", 1, world.cfg, world.ports, upstream, frozenset(), print)

    assert result.kind == "merged"
