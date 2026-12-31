"""The poller's master-health step (landing trust 5b): the gate, the read, the closed verdict
table, the save order and the bounded master-red issue, and (at the end) the flake cover (#1344)."""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agentic.core.process.application import master_health as mh
from agentic.core.process.application import poll
from agentic.core.process.application.ports import (
    CiLogs,
    GitError,
    IssueRef,
    ListMayBeCut,
    NullGhCallLog,
    Ports,
    TrackerUnreachable,
    Upstream,
)
from agentic.core.process.domain import merge_trust
from agentic.core.process.domain.ci import CiCheck, CiReport, CiUnreadable, JobLog
from agentic.core.process.domain.gh_calls import GH_CALLERS, GhCaller
from agentic.core.process.domain.merge_trust import MasterHealth
from agentic.core.process.domain.presubmit import RerunForm
from agentic.core.process.domain.task import JobLogCause
from agentic.shared.configuration import Configuration
from tests.fakes import (
    FakeCiLogs,
    FakeLauncher,
    MemoryInbox,
    MemoryRunRegistry,
    MemoryStack,
    MemoryTracker,
    MemoryWorkspace,
    memory_ports,
)

TIP, TIP2, GREEN, M1, M2 = ("a" * 40, "f" * 40, "b" * 40, "c" * 40, "d" * 40)
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
PRODUCT = "demo"
ROOT = Path(__file__).resolve().parents[4]


class Store:
    def __init__(self, health: MasterHealth | None = None) -> None:
        self.health, self.saved, self.fail = health, [], False

    def load(self) -> MasterHealth | None:
        return self.health

    def save(self, health: MasterHealth) -> None:
        if self.fail:
            raise OSError("disk full")
        self.saved.append(health)
        self.health = health


class Log(NullGhCallLog):
    """A GhCallLog that remembers the scope each call ran in."""

    def __init__(self) -> None:
        self.scopes: list[str] = []
        self.seen: list[tuple[str, str]] = []

    @contextmanager
    def _scope(self, c: str) -> Iterator[None]:
        self.scopes.append(c)
        try:
            yield
        finally:
            self.scopes.pop()

    def caller(self, c: GhCaller) -> AbstractContextManager[None]:
        return self._scope(c)

    def note(self, what: str) -> None:
        self.seen.append((what, self.scopes[-1] if self.scopes else "none"))


class Tracker(MemoryTracker):
    log = Log()
    on_ci: Callable[[], None] | None = None
    ci_error: Exception | None = None

    def watched_branch_ci(self, branch: str) -> CiReport | CiUnreadable:
        self.log.note("ci")
        if self.ci_error is not None:
            raise self.ci_error
        if self.on_ci is not None:
            self.on_ci()
        return super().watched_branch_ci(branch)

    def open_issue(
        self, title: str, body: str, *, label: str | None = None, labels: Sequence[str] = ()
    ) -> str:
        self.log.note("open")
        return super().open_issue(title, body, label=label, labels=labels)


class Inbox(MemoryInbox):
    log = Log()
    saves_seen: list[int] = []
    store: Store | None = None

    def open_issue_refs(self) -> list[IssueRef]:
        self.log.note("list")
        if self.store is not None:
            self.saves_seen.append(len(self.store.saved))
        return super().open_issue_refs()


class Workspace(MemoryWorkspace):
    history_error: Exception | None = None

    def first_parent_since(self, last_green: str, tip: str, limit: int) -> tuple[str, ...] | None:
        if self.history_error is not None:
            raise self.history_error
        return super().first_parent_since(last_green, tip, limit)


def check(conclusion: str | None = "SUCCESS") -> CiCheck:
    status = "COMPLETED" if conclusion else "IN_PROGRESS"
    return CiCheck("ci", status, conclusion, "https://github.com/o/r/actions/runs/9/job/1")


def report(
    head: str = TIP,
    conclusion: str | None = "SUCCESS",
    completed: bool | None = True,
    cancelled: frozenset[str] = frozenset(),
) -> CiReport:
    return CiReport(head, None, None, None, (check(conclusion),), completed, cancelled)


class World:
    def __init__(self, health: MasterHealth | None = None, ref: str = "origin/master") -> None:
        self.log = Log()
        self.store = Store(health)
        self.tracker = Tracker()
        self.tracker.log = self.log
        self.inbox = Inbox()
        self.inbox.log = self.log
        self.inbox.store = self.store
        self.inbox.saves_seen = []
        self.workspace = Workspace()
        self.workspace.first_parent_since_answer = (M2, M1)
        self.stack = MemoryStack(
            merge_disjoint=True, product="demo", ci={TIP: ("ci",), TIP2: ("ci",)}
        )
        self.upstream = Upstream(ref, TIP, None)
        self.carry = mh.MasterRedCarry()
        self.documents: list[tuple[int, dict[str, object]]] = []
        self.clock = [0.0]
        self.when = NOW
        self.cover: CiLogs | None = None

    def ports(self) -> Ports:
        return memory_ports(
            tracker=self.tracker,
            inbox=self.inbox,
            workspace=self.workspace,
            stack=self.stack,
            master_health=self.store,
            master_ci_logs=self.cover,
            gh_calls=self.log,
        )

    def observe(
        self,
        *,
        dry_run: bool = False,
        held: bool = False,
        carry: mh.MasterRedCarry | None = None,
        merge_batch: bool = False,
    ) -> list[str]:
        return mh.observe(
            ports=self.ports(),
            upstream=self.upstream,
            product=PRODUCT,
            now=self.when,
            carry=carry or self.carry,
            dry_run=dry_run,
            held=held,
            documents=lambda: self.documents,
            monotonic=lambda: self.clock[0],
            merge_batch=merge_batch,
        )

    def ci(self, read: CiReport | CiUnreadable, branch: str = "master") -> None:
        self.tracker.watched_reports[branch] = read

    @property
    def reads(self) -> list[str]:
        return self.tracker.watched_reads

    @property
    def opened(self) -> list[tuple[str, str]]:
        return self.tracker.opened_issues


def red_world() -> World:
    world = World()
    world.ci(report(conclusion="FAILURE"))
    return world


def test_dry_run_or_a_volume_hold_touches_nothing() -> None:
    for kwargs in ({"dry_run": True}, {"held": True}):
        world = red_world()
        assert world.observe(**kwargs) == []
        assert world.reads == [] and world.store.saved == [] and world.inbox.refs_calls == 0


def test_no_key_or_a_failed_fetch_touches_nothing() -> None:
    world = red_world()
    world.upstream = replace(world.upstream, fetch_failed=True)
    assert world.observe() == [] and world.reads == [] and world.store.saved == []
    keyless = replace(red_world().ports(), master_health=None)
    out = mh.observe(
        ports=keyless,
        upstream=Upstream("origin/master", TIP, None),
        product=PRODUCT,
        now=NOW,
        carry=mh.MasterRedCarry(),
        dry_run=False,
        held=False,
        documents=list,
    )
    assert out == []


@pytest.mark.parametrize(
    "change",
    [
        {"sha": None},
        {"sha": "abc"},
        {"sha": "A" * 40},
        {"left_out": ("deadbee",)},
        {"ref": "HEAD"},
    ],
)
def test_the_gate_refuses_a_tip_it_cannot_trust(change: dict[str, object]) -> None:
    world = red_world()
    world.upstream = replace(world.upstream, **change)
    assert world.observe() == [] and world.reads == [] and world.store.saved == []


def test_a_stack_without_the_key_reads_nothing() -> None:
    world = red_world()
    world.stack = MemoryStack(merge_disjoint=False, ci={TIP: ("ci",)})
    assert world.observe() == [] and world.reads == []


def test_merge_batch_alone_reads_and_saves_health_and_opens_no_issue() -> None:
    world = red_world()
    world.stack = MemoryStack(merge_disjoint=False, ci={TIP: ("ci",)})
    assert world.observe(merge_batch=True) == []
    assert [health.state for health in world.store.saved] == ["red"]
    assert world.opened == [] and world.inbox.refs_calls == 0


def test_due_asks_the_stack_last() -> None:
    up = Upstream("origin/master", TIP, None)

    def asked(**kw: bool) -> tuple[bool, int]:
        calls: list[int] = []
        args = {"has_store": True, "dry_run": False, "held": False, **kw}
        verdict = mh.due(upstream=up, merge_disjoint=lambda: calls.append(1) or True, **args)
        return verdict, len(calls)

    assert asked() == (True, 1)
    assert asked(held=True) == (False, 0)
    assert asked(has_store=False) == (False, 0)


@pytest.mark.parametrize(
    ("ref", "branch"),
    [("origin/master", "master"), ("origin/release/1.0", "release/1.0"), ("master", "master")],
)
def test_branch_of_strips_through_the_first_slash(ref: str, branch: str) -> None:
    assert mh.branch_of(ref) == branch


def test_a_release_ref_reads_its_stripped_branch() -> None:
    world = World(ref="origin/release/1.0")
    world.ci(report(), "release/1.0")
    world.observe()
    assert world.reads == ["release/1.0"]
    assert world.store.saved == [MasterHealth(TIP, NOW, "green", None)]


def test_a_failed_hold_read_still_runs_the_step() -> None:
    # The caller passes the volume hold only: a failed agentic-hold read leaves it False.
    world = World()
    world.ci(report())
    world.observe(held=False)
    assert world.store.saved


def test_green_push_saves_green() -> None:
    world = World(MasterHealth(GREEN, NOW - timedelta(hours=1), "green", None))
    world.ci(report())
    assert world.observe() == []
    assert world.store.saved == [MasterHealth(TIP, NOW, "green", None)]


def test_a_sha_mismatch_saves_nothing() -> None:
    world = World()
    world.ci(report(head=TIP2))
    assert world.observe() == [] and world.store.saved == []
    assert world.reads == ["master"]


def test_an_unreadable_ci_saves_nothing_and_says_so() -> None:
    world = World()
    world.ci(CiUnreadable("gh_unavailable"))
    assert world.observe() == ["agentic: poll: master health: ci_unread"]
    assert world.store.saved == []


def test_a_tracker_that_raises_saves_nothing() -> None:
    world = World()
    world.tracker.ci_error = OSError("gh")
    assert world.observe() == ["agentic: poll: master health: ci_unread"]
    assert world.store.saved == []


def test_a_pending_tip_refreshes_last_seen_and_keeps_last_green() -> None:
    world = World(MasterHealth(GREEN, NOW - timedelta(minutes=10), "green", None))
    world.ci(report(conclusion=None, completed=False))
    world.observe()
    assert world.store.saved == [MasterHealth(GREEN, NOW, "pending", None)]


def test_red_then_a_pending_tip_stays_red() -> None:
    world = red_world()
    world.observe()
    world.ci(report(conclusion=None, completed=False))
    world.when = NOW + timedelta(minutes=2)
    world.observe()
    assert world.store.saved[-1] == MasterHealth(None, world.when, "red", TIP)


def test_an_unreadable_load_after_red_and_pending_keeps_trust_closed() -> None:
    world = red_world()
    world.observe()
    world.store.health = None  # the file went unreadable
    world.ci(report(conclusion=None, completed=False))
    world.observe()
    health = world.store.saved[-1]
    assert health == MasterHealth(None, NOW, "pending", None)
    assert merge_trust.trust_open(health, NOW, None) == (False, "unread")


def test_a_cancelled_run_is_not_red_and_opens_no_issue() -> None:
    world = World()
    world.ci(report(conclusion="CANCELLED", cancelled=frozenset({"9"})))
    world.observe()
    assert world.store.saved[-1].state == "pending"
    assert world.opened == []


def test_a_red_push_opens_one_issue_with_both_labels_after_the_save() -> None:
    world = red_world()
    lines = world.observe()
    assert lines == [f"agentic: poll: trust held: master red at {TIP}, last green unknown"]
    assert world.tracker.opened_label_sets == [("agentic", "needs-triage")]
    title, body = world.opened[0]
    assert title == f"Master is red at {TIP[:12]}"
    assert merge_trust.master_red_open(body, PRODUCT) and world.carry.opened == {TIP}
    assert world.store.saved[0].state == "red"
    assert [w for w, _ in world.log.seen] == ["ci", "list", "open"]
    assert world.inbox.saves_seen == [1]  # the list is read after the round's save


def test_one_issue_while_one_is_open_whatever_the_next_sha() -> None:
    world = red_world()
    world.observe()
    world.inbox.refs = [IssueRef("u", "t", world.opened[0][1])]
    world.observe()  # same sha: the carry holds it
    world.upstream = replace(world.upstream, sha=TIP2)
    world.ci(report(head=TIP2, conclusion="FAILURE"))
    world.observe()  # a new red sha: the fresh list shows the open issue
    assert len(world.opened) == 1 and TIP2 in world.carry.opened


def test_a_crash_between_open_issue_and_the_carry_opens_no_second_issue() -> None:
    world = red_world()
    world.observe()
    world.inbox.refs = [IssueRef("u", "t", world.opened[0][1])]
    world.observe(carry=mh.MasterRedCarry())  # the restarted poller has no memory
    assert len(world.opened) == 1


def test_a_manual_merge_without_a_document_is_listed_as_a_culprit() -> None:
    world = red_world()
    world.store.health = MasterHealth(GREEN, NOW, "green", None)
    world.documents = [(7, {"merge_commit": M2})]
    world.observe()
    body = world.opened[0][1]
    assert f"- {M1} (manual)" in body and f"- {M2} issue #7 (checked)" in body
    assert world.workspace.first_parent_since_asks == [(GREEN, TIP, 200)]


def test_no_known_green_opens_the_issue_with_unknown() -> None:
    world = red_world()
    world.observe()
    assert "Last green master: unknown." in world.opened[0][1]
    assert world.workspace.first_parent_since_asks == []


def test_an_unreadable_history_opens_with_unread_merges() -> None:
    world = red_world()
    world.store.health = MasterHealth(GREEN, NOW, "green", None)
    world.workspace.first_parent_since_answer = None
    world.observe()
    assert "unread" in world.opened[0][1]


def test_a_git_error_in_the_history_is_one_line_and_the_issue_still_opens() -> None:
    world = red_world()
    world.store.health = MasterHealth(GREEN, NOW, "green", None)
    world.workspace.history_error = GitError("no")
    lines = world.observe()
    assert "agentic: poll: master health: git_unread" in lines
    assert len(world.opened) == 1


def test_a_cut_list_opens_nothing_keeps_the_freeze_and_retries_after_900s() -> None:
    world = red_world()
    world.inbox.refs_error = ListMayBeCut("cut")
    lines = world.observe()
    assert lines[0].startswith("agentic: poll: trust held")
    assert "agentic: poll: master health: issues_cut" in lines
    assert world.store.saved[-1].state == "red" and world.opened == []
    world.when = NOW + timedelta(seconds=899)
    assert world.observe()[0].startswith("agentic: poll: trust held")
    assert world.inbox.refs_calls == 1
    world.when = NOW + timedelta(seconds=900)
    world.inbox.refs_error = None
    world.observe()
    assert world.inbox.refs_calls == 2 and len(world.opened) == 1


def test_a_failing_list_read_spaces_the_retry() -> None:
    world = red_world()
    world.inbox.refs_error = ValueError("gh")
    assert "agentic: poll: master health: tracker_unread" in world.observe()
    world.when = NOW + timedelta(seconds=60)
    world.observe()
    assert world.inbox.refs_calls == 1


def test_a_failing_open_issue_spaces_the_retry_the_same() -> None:
    world = red_world()
    world.tracker.open_issue_fails_on = {0}
    assert "agentic: poll: master health: tracker_unread" in world.observe()
    world.when = NOW + timedelta(seconds=60)
    world.observe()
    assert world.tracker.open_issue_calls == 1
    world.when = NOW + timedelta(seconds=901)
    world.observe()
    assert world.tracker.open_issue_calls == 2 and len(world.opened) == 1


def test_a_save_that_fails_reads_no_list() -> None:
    world = red_world()
    world.store.fail = True
    assert world.observe() == ["agentic: poll: master health: save_failed"]
    assert world.inbox.refs_calls == 0 and world.opened == []


def test_the_wall_bound_stops_the_round_between_reads() -> None:
    world = red_world()
    world.tracker.on_ci = lambda: world.clock.__setitem__(0, mh.MASTER_HEALTH_WALL_S + 1)
    world.observe()
    assert world.store.saved == [] and world.inbox.refs_calls == 0


def test_a_young_green_tip_is_not_read_again() -> None:
    world = World(MasterHealth(TIP, NOW - timedelta(seconds=299), "green", None))
    world.ci(report())
    assert world.observe() == [] and world.reads == [] and world.store.saved == []
    world.store.health = MasterHealth(TIP, NOW - timedelta(seconds=301), "green", None)
    world.observe()
    assert world.reads == ["master"]
    world.store.health = MasterHealth(GREEN, NOW - timedelta(seconds=10), "green", None)
    world.observe()
    assert len(world.reads) == 2  # an older green sha: read even when young


def test_every_gh_call_runs_under_the_master_health_caller() -> None:
    world = red_world()
    world.observe()
    assert world.log.seen and {scope for _, scope in world.log.seen} == {"master_health"}
    assert "master_health" in GH_CALLERS


def savers_in(source: str) -> bool:
    """Whether `source` calls `.save(...)` with a health: an argument that is a `MasterHealth(...)`
    call, or a receiver or argument whose text names a health."""
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "save"
            and (
                any(
                    isinstance(sub, ast.Call) and ast.unparse(sub.func).endswith("MasterHealth")
                    for arg in node.args
                    for sub in ast.walk(arg)
                )
                or re.search(r"health", ast.unparse(node), re.IGNORECASE)
            )
        ):
            return True
    return False


def test_the_saver_guard_flags_a_second_saver_and_ignores_other_saves() -> None:
    assert savers_in("ports.master_health.save(x)")
    assert savers_in("s.save(MasterHealth(None, now, 'pending', None))")
    assert savers_in("s.save(merge_trust.MasterHealth(None, now, 'pending', None))")
    assert not savers_in("store.save(entries)")


def test_only_master_health_saves_a_health() -> None:
    savers = {
        path.name
        for path in sorted((ROOT / "agentic").rglob("*.py"))
        if savers_in(path.read_text())
    }
    # composition.py holds the lazy wrapper of the port, which only delegates `save`.
    assert savers - {"composition.py"} == {"master_health.py"}


class _Registry(MemoryRunRegistry):
    def __init__(self, events: list[str]) -> None:
        super().__init__()
        self.events = events

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        self.events.append("exclusive")
        yield


class _Lock:
    def acquire(self, task_id: str, command: str) -> None:
        return None

    def release(self, task_id: str) -> None:
        return None

    def read(self, task_id: str) -> None:
        return None

    def refusal(self, task_id: str) -> None:
        return None


def _round(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    dry_run: bool = False,
    carry: bool = True,
    volume_held: bool = False,
    holds_unread: bool = False,
) -> tuple[list[str], list[dict[str, object]]]:
    events: list[str] = []
    seen: list[dict[str, object]] = []

    def spy(**kw: object) -> list[str]:
        events.append("observe")
        seen.append(kw)
        return []

    def execute(*args: object, **kw: object) -> list[str]:
        events.append("execute")
        return []

    monkeypatch.setattr(poll, "observe_master_health", spy)
    monkeypatch.setattr(poll, "execute", execute)
    monkeypatch.setattr(
        poll.scratch_sweep,
        "read_holds",
        lambda cfg, ports: (("scratch",) if volume_held else (), []),
    )
    tracker = MemoryTracker()
    if holds_unread:
        tracker.held_issues_error = TrackerUnreachable("gh down")
    poll.run_once(
        Configuration(product_dir=tmp_path),
        memory_ports(tracker=tracker),
        _Registry(events),
        FakeLauncher(),
        NOW,
        "agentic",
        lock=_Lock(),
        current_boot=None,
        dry_run=dry_run,
        master_red_carry=mh.MasterRedCarry() if carry else None,
    )
    return events, seen


def test_run_once_observes_once_before_exclusive_and_execute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events, seen = _round(tmp_path, monkeypatch)
    assert events.count("observe") == 1
    assert events.index("observe") < events.index("exclusive") < events.index("execute")
    assert seen[0]["dry_run"] is False and seen[0]["held"] is False
    assert _round(tmp_path, monkeypatch, carry=False)[0].count("observe") == 0


def test_run_once_hands_the_step_the_dry_run_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, seen = _round(tmp_path, monkeypatch, dry_run=True)
    assert [kw["dry_run"] for kw in seen] == [True]


def test_run_once_passes_the_volume_hold_and_not_a_failed_hold_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, seen = _round(tmp_path, monkeypatch, holds_unread=True)
    assert [kw["held"] for kw in seen] == [False]  # the agentic-hold read failed: still runs
    _, seen = _round(tmp_path, monkeypatch, volume_held=True)
    assert [kw["held"] for kw in seen] == [True]


# --- the flake cover (#1344): a CiLogs double, the red read from a report of the red sha ----------

STEP = "Run tests"
FORMS = {"tests": RerunForm("pytest --lf", r"(?m)^FAILED (\S[^\n]*?)(?= - |$)")}
RED_LINK = "https://github.com/o/r/actions/runs/9/job/1"


def job_log(
    *ids: str,
    steps: tuple[str, ...] = (STEP,),
    error: str | None = None,
    cause: JobLogCause = "read",
) -> JobLog:
    rows = [f"ci\t{step}\t2026-12-02T18:00:00Z started" for step in steps]
    rows += [f"ci\t{steps[0]}\t2026-12-02T18:00:01Z FAILED {i} - boom" for i in ids]
    if error is not None:
        rows += [
            f"ci\t{steps[0]}\t2026-12-02T18:00:02Z === short test summary info ===",
            f"ci\t{steps[0]}\t2026-12-02T18:00:03Z ERROR {error}",
        ]
    text = "\n".join(rows) if cause == "read" else ""
    return JobLog("ci", RED_LINK, text, len(text), cause, 0)


def flake_line(*ids: str) -> str:
    return 'agentic-flakes: {"v":1,"check":"tests","tests":' + json.dumps(list(ids)) + "}"


class Cover(FakeCiLogs):
    """A CiLogs that notes the scope of its reads and may spend fake time in them."""

    def __init__(self, world: World, logs: list[JobLog], block: list[str]) -> None:
        super().__init__(logs)
        self.world = world
        self.blocks = [("ci", block)]
        self.scopes: list[str] = []
        self.spend = 0.0

    def failed_job_logs(self, reference: str, head: str) -> list[JobLog]:
        self.scopes.append(self.world.log.scopes[-1] if self.world.log.scopes else "none")
        self.world.clock[0] += self.spend
        return super().failed_job_logs(reference, head)


def cover_world(logs: list[JobLog], block: list[str]) -> tuple[World, Cover]:
    world = World(MasterHealth(GREEN, NOW - timedelta(hours=1), "green", None))
    world.stack = MemoryStack(
        merge_disjoint=True, product="demo", ci={TIP: ("ci",)}, rerun_checks=FORMS
    )
    world.ci(report(conclusion="FAILURE"))
    cover = Cover(world, logs, block)
    world.cover = cover
    return world, cover


def test_a_flake_covered_red_opens_no_issue_and_stays_red() -> None:
    world, cover = cover_world([job_log("t::a")], [flake_line("t::a", "t::b")])
    lines = world.observe()
    assert world.opened == [] and world.inbox.refs_calls == 1
    assert world.store.health == MasterHealth(GREEN, NOW, "red", TIP)
    assert "agentic: poll: master health: flake_covered" in lines
    assert any(line.startswith("agentic: poll: trust held") for line in lines)
    assert world.carry.cover == {TIP: NOW} and world.carry.opened == set()
    assert cover.asked == [("master", TIP)] and cover.scopes == ["master_health"]
    assert cover.flake_asked == [("master", TIP, ("ci",))]
    assert GREEN in world.stack.revisions  # declared checks read at last_green, not at the red sha


def test_a_covered_red_stays_quiet_in_the_next_round_without_reading_again() -> None:
    world, cover = cover_world([job_log("t::a")], [flake_line("t::a")])
    world.observe()
    world.when = NOW + timedelta(minutes=5)
    assert world.observe()[-1].startswith("agentic: poll: trust held")
    assert world.opened == [] and len(cover.asked) == 1 and world.inbox.refs_calls == 1


def test_a_cover_that_outlived_its_hour_opens_the_issue_and_is_not_read_again() -> None:
    world, cover = cover_world([job_log("t::a")], [flake_line("t::a")])
    world.observe()
    world.when = NOW + timedelta(seconds=merge_trust.MASTER_RED_COVER_S)
    world.observe()
    assert len(world.opened) == 1 and world.carry.opened == {TIP}
    assert len(cover.asked) == 1


@pytest.mark.parametrize(
    "logs",
    [
        [job_log("t::a", "t::out")],
        [job_log("t::a", steps=(STEP, "Another step"))],
        [job_log("t::a", error="t::boom")],
        [job_log("t::a", cause="unreadable")],
        [job_log("t::a", cause="timed_out")],
        [],
    ],
    ids=[
        "id outside the block",
        "two failed steps",
        "ERROR line",
        "unreadable",
        "timed out",
        "none",
    ],
)
def test_a_red_the_declared_flakes_do_not_explain_opens_one_issue(logs: list[JobLog]) -> None:
    world, _ = cover_world(logs, [flake_line("t::a")])
    lines = world.observe()
    assert len(world.opened) == 1 and world.carry.opened == {TIP}
    assert "agentic: poll: master health: flake_covered" not in lines
    assert world.carry.cover == {}


def test_a_block_that_could_not_be_read_opens_one_issue_and_is_not_memoised() -> None:
    world, cover = cover_world([job_log("t::a")], [flake_line("t::a")])
    cover.blocks = CiUnreadable("gh_unreadable")
    world.observe()
    assert len(world.opened) == 1 and world.carry.judged == set() and world.carry.cover == {}


def test_a_read_that_spent_the_whole_budget_opens_the_issue_in_the_same_round() -> None:
    world, cover = cover_world([job_log("t::a")], [flake_line("t::a")])
    cover.spend = mh.MASTER_COVER_BUDGET_S + 1
    world.observe()
    assert len(world.opened) == 1
    assert world.carry.cover == {} and world.carry.judged == set()  # a deadline is never memoised
    assert cover.flake_asked == []


def test_an_unread_report_entry_is_not_memoised_as_a_verdict() -> None:
    world, cover = cover_world([JobLog("ci", "", "", 0, "unreadable", 0)], [flake_line("t::a")])
    world.observe()
    assert len(world.opened) == 1 and world.carry.judged == set() and world.carry.cover == {}


def test_a_cover_never_reads_when_an_issue_is_already_open() -> None:
    world, cover = cover_world([job_log("t::a")], [flake_line("t::a")])
    world.inbox.refs = [IssueRef(7, "master red", merge_trust.master_red_marker(PRODUCT, M1))]
    world.observe()
    assert cover.asked == [] and world.opened == []


def test_without_master_ci_logs_a_new_red_opens_its_issue_as_before() -> None:
    world, _ = cover_world([job_log("t::a")], [flake_line("t::a")])
    world.cover = None
    lines = world.observe()
    assert len(world.opened) == 1
    assert world.carry == mh.MasterRedCarry(opened={TIP})
    assert world.reads == ["master"] and world.inbox.refs_calls == 1  # GH-1340's calls only
    assert lines == [
        f"agentic: poll: trust held: master red at {TIP}, last green {GREEN}",
    ]
