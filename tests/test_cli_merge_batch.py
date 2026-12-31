"""GH-1482: `agentic merge --issue N --batch ...`, the batch merge child. The seam is the CLI
entry: its arguments, its registration, the members' locks and their closure."""

from __future__ import annotations

import pytest

from agentic import cli
from agentic.core.process.application.merge import MergeResult
from agentic.core.process.application.ports import IssueState, Upstream
from agentic.core.process.domain.tracker_refs import pull_request_number
from tests.core.process.application.test_merge_batch import (
    HEAD_2,
    NEXT_MASTER,
    TREE_1,
    TREE_2,
    URL,
    _batched,
    _git,
)
from tests.core.process.application.test_merge_ci_run import _check, _report
from tests.core.process.application.test_poll import _cfg
from tests.core.process.application.test_poll_merge import HEAD, _pr
from tests.fakes import MemoryRunRegistry
from tests.test_cli import FakeLock


class Lock(FakeLock):
    """Records its acquires and releases among the closures, and refuses the busy ids."""

    def __init__(self, events: list[str], busy: tuple[str, ...] = ()) -> None:
        super().__init__()
        self.events = events
        self.busy = busy

    def refusal(self, task_id):
        return "held by a live process" if task_id in self.busy else None

    def acquire(self, task_id, command):
        taken = super().acquire(task_id, command)
        self.events.append(f"lock {task_id}")
        return taken

    def release(self, task_id):
        self.events.append(f"release {task_id}")


class World:
    def __init__(self, tmp_path, monkeypatch, busy: tuple[str, ...] = ()) -> None:
        self.events: list[str] = []
        self.cfg = _cfg(tmp_path)
        self.ports = _batched()
        self.lock = Lock(self.events, busy)
        self.registry = MemoryRunRegistry()
        self.tried: list[tuple[int, bool]] = []
        self.unclosed: tuple[str, ...] = ()
        monkeypatch.setattr(cli, "_lock_for", lambda cfg: self.lock)
        monkeypatch.setattr(cli, "_registry_for", lambda cfg: self.registry)
        monkeypatch.setattr(cli, "_upstream_eval_set", lambda ports, upstream: frozenset())
        monkeypatch.setattr(cli, "_close_document", self.close)

    def close(self, task_id, cfg, ports, **kwargs):
        self.events.append(f"close {task_id}")
        if task_id in self.unclosed:
            return cli._ClosureOutcome("tracker_error", "gh is down")
        return cli._ClosureOutcome("closed", "")

    def fake_merges(self, monkeypatch) -> None:
        def merge_task(task_id, issue, cfg, ports, upstream, eval_set, log, **kwargs):
            self.tried.append((issue, kwargs["batch_only"]))
            return MergeResult("merged")

        monkeypatch.setattr(cli, "merge_task", merge_task)

    async def merge(self, *batch: int, issue: int = 5) -> None:
        task_id = f"GH-{issue}"
        await cli._merge(task_id, issue, self.cfg, self.ports, batch=batch)


@pytest.mark.parametrize("value", ["", "12,", "12,,15", "0", "-3", "a", "1 2", "12,12"])
def test_a_malformed_batch_is_an_argument_error_before_anything_runs(value, capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.build_parser().root.parse_args(["merge", "--issue", "9", f"--batch={value}"])

    assert stopped.value.code == 2 and "--batch" in capsys.readouterr().err


def test_the_batch_is_parsed_in_order_and_left_out_without_the_flag():
    parser = cli.build_parser().root

    given = parser.parse_args(["merge", "--issue", "9", "--batch", "18,12,15"])

    assert given.batch == (18, 12, 15)
    assert parser.parse_args(["merge", "--issue", "9"]).batch is None


def test_main_hands_the_batch_to_the_child(tmp_path, monkeypatch):
    """Dropped, `--batch` would silently run the owner's single merge, checks and CI runs
    included."""
    (tmp_path / ".agentic").mkdir()
    world = World(tmp_path, monkeypatch)
    world.fake_merges(monkeypatch)
    monkeypatch.setattr(cli, "default_ports", lambda *args, **kwargs: world.ports)
    argv = ["agentic", "merge", "--issue", "5", "--batch", "5,6", "--product-dir", str(tmp_path)]
    monkeypatch.setattr("sys.argv", argv)

    cli.main()

    assert world.tried == [(5, True), (6, True)]


@pytest.mark.anyio
async def test_each_member_is_closed_under_its_own_lock_before_the_next(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch)
    world.fake_merges(monkeypatch)

    await world.merge(5, 6)

    assert world.tried == [(5, True), (6, True)]
    assert world.events == [
        *("lock GH-5", "close GH-5", "release GH-5"),
        *("lock GH-6", "close GH-6", "release GH-6"),
    ]


@pytest.mark.anyio
async def test_the_child_registers_once_under_the_issue_that_is_in_no_batch(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch)
    world.fake_merges(monkeypatch)

    await world.merge(5, 6, issue=40)

    assert [task for _, task in world.registry.registered] == ["GH-40"]
    assert world.registry.registered_kinds == ["merge"]
    assert world.registry.unregistered == 1
    assert "lock GH-40" not in world.events


@pytest.mark.anyio
async def test_a_held_member_lock_stops_the_child_at_that_member(tmp_path, monkeypatch, capsys):
    world = World(tmp_path, monkeypatch, busy=("GH-6",))
    world.fake_merges(monkeypatch)

    await world.merge(5, 6, 7)

    assert world.tried == [(5, True)]
    assert "lock GH-7" not in world.events
    out = capsys.readouterr().out
    assert "agentic: merge: GH-5 -> merged" in out
    assert "agentic: merge: GH-6 -> stopped: member_busy" in out


@pytest.mark.anyio
async def test_a_closure_that_fails_says_so_and_does_not_stop_the_batch(
    tmp_path, monkeypatch, capsys
):
    world = World(tmp_path, monkeypatch)
    world.fake_merges(monkeypatch)
    world.unclosed = ("GH-5",)

    await world.merge(5, 6)

    assert [issue for issue, _ in world.tried] == [5, 6]
    assert "agentic: merge: GH-5: not closed yet: gh is down" in capsys.readouterr().out


@pytest.mark.anyio
async def test_a_green_batch_lands_both_members_through_merge_task(tmp_path, monkeypatch):
    """The real `merge_task`: master moves to the first prefix once member 5 has landed."""
    world = World(tmp_path, monkeypatch)
    ports = world.ports
    ports.tracker.ci_answers = [_report(_check()), _report(_check(), head=HEAD_2)]
    ports.workspace.conflict_answers[(HEAD_2, NEXT_MASTER)] = False
    git = ports.batch_git
    git.trees[NEXT_MASTER] = TREE_1
    merged = ports.tracker.merge

    def merge_and_move(reference, head_oid):
        pull_request_number(reference)
        answer = merged(reference, head_oid)
        ports.workspace.upstream_answer = Upstream("origin/master", NEXT_MASTER, None)
        ports.tracker.states[5] = IssueState("CLOSED", "", None, None, ())
        git.step = _git(NEXT_MASTER, TREE_1, TREE_2).step
        return answer

    ports.tracker.merge = merge_and_move

    await world.merge(5, 6)

    assert ports.tracker.merge_calls == [(URL.format(5), HEAD), (URL.format(6), HEAD_2)]
    assert ports.workspace.ci_ref_calls == [] and ports.commands.ran == []


@pytest.mark.anyio
async def test_with_the_key_off_a_batch_call_merges_nothing(tmp_path, monkeypatch, capsys):
    world = World(tmp_path, monkeypatch)
    world.ports = _batched(key=False)
    world.ports.tracker.prs[URL.format(5)] = _pr()

    await world.merge(5, 6)

    assert world.ports.tracker.merge_calls == []
    assert "agentic: merge: GH-5 -> stopped: batch_uncovered" in capsys.readouterr().out
