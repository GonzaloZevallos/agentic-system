"""GH-1248: `landing_regenerate.regenerate` on the memory ports -- one test per outcome, each
pinning the exact `reintegrations` row, the checkout it leaves and what it pushed. The fakes model
a conflict loosely; the chain over real git is `test_landing_regenerate_for_real`."""

from __future__ import annotations

import dataclasses
import logging
import re
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from agentic.core.process.application import landing, landing_plan, landing_regenerate
from agentic.core.process.application.landing_regenerate import RegenerateOutcome, regenerate
from agentic.core.process.application.poll import Abandoned, assess_merge
from agentic.core.process.application.ports import (
    CommandResult,
    GitError,
    UnstageablePath,
    Upstream,
    UpstreamMerge,
)
from agentic.core.process.application.stack_facts import StackMemo
from agentic.core.process.domain import landing as landing_rules
from agentic.core.process.domain import rules
from agentic.core.process.domain.docs import Docs
from agentic.core.process.domain.landing import LandingStep
from agentic.core.process.domain.merge_probe import MergeProbe
from agentic.core.process.domain.rules import Commit, MergeFacts
from tests.core.process.application.test_landing_plan import _conflict_facts
from tests.core.process.application.test_poll import _cfg
from tests.core.process.application.test_poll_merge import _HeldLocks, _pr
from tests.fakes import MemoryCommands, MemoryDocuments, MemoryStack, MemoryWorkspace, memory_ports

HEAD = "a" * 40
UPSTREAM = "b" * 40
DOC = "docs/gen/a.md"
DOCS = Docs("make docs", ("docs/gen/**",))
BRANCH = rules.task_branch("GH-5")
AT = "2026-11-28T10:00:00+00:00"
MERGE_CONFLICT = {"head": "c" * 40, "master": "d" * 40, "at": "2026-11-27T00:00:00+00:00"}


class ProbingWorkspace(MemoryWorkspace):
    """The memory workspace with a probe that names paths, a merge commit that closes the merge
    as git does, a hard reset that ends one, and a `commit_paths` that may make no commit or
    refuse a path."""

    def __init__(self) -> None:
        super().__init__()
        self.probe: MergeProbe | None = None
        self.regeneration: str | None = "r" * 40
        self.commit_paths_raises: GitError | None = None
        self.committed = False
        self.checkout_at = HEAD

    def merge_conflicts(self, head: str, master: str) -> MergeProbe | None:
        self.conflict_probes.append((head, master))
        return self.probe

    def reset_hard(self, path: Path, sha: str) -> None:
        super().reset_hard(path, sha)
        self.merge_heads.pop(path, None)  # as git: a hard reset ends any merge

    def commit_all(self, path: Path, message: str) -> str | None:
        made = super().commit_all(path, message)
        self.merge_heads.pop(path, None)
        return made

    def commit_paths(self, path: Path, relatives, message: str) -> str | None:
        if self.commit_paths_raises is not None:
            raise self.commit_paths_raises
        super().commit_paths(path, relatives, message)
        self.committed = True
        return None if self.regeneration is None else self.regeneration[:7]

    def full_head(self, path: Path) -> str:
        """`head` until the regeneration is committed, then that commit."""
        return (self.regeneration if self.committed else None) or self.checkout_at


class Ticks:
    """A scripted monotonic clock: each call answers the next figure."""

    def __init__(self, *figures: float) -> None:
        self._figures = iter(figures)

    def __call__(self) -> float:
        return next(self._figures)


class World:
    def __init__(self, tmp_path: Path, **stack: object) -> None:
        self.workspace = ProbingWorkspace()
        self.workspace.probe = MergeProbe(True, (DOC,))
        self.workspace.upstream_merges[UPSTREAM] = UpstreamMerge(False, (DOC,), HEAD)
        self.workspace.remote_tips[BRANCH] = HEAD
        self.commands = MemoryCommands()
        self.stack = MemoryStack(**({"docs": DOCS} | stack))
        self.ports = memory_ports(
            workspace=self.workspace, commands=self.commands, stack=self.stack
        )
        self.cfg = _cfg(tmp_path)
        self.state = {"id": "GH-5", "status": "ready_for_review", "subtasks": {}}
        self.ports.documents.save(self.state)
        self.path = self.workspace.task_checkout("GH-5").path

    def run(self, ticks: Ticks | None = None) -> RegenerateOutcome:
        return regenerate(
            self.ports,
            self.cfg,
            self.state,
            HEAD,
            UPSTREAM,
            clock=lambda: AT,
            monotonic=ticks or Ticks(0.0, 1.0, 2.26, 7.04),
        )

    def document(self) -> dict:
        loaded = self.ports.documents.load("GH-5")
        assert loaded is not None
        return loaded

    def rows(self) -> list[dict]:
        return self.document().get("reintegrations", [])

    def left_at_head(self) -> bool:
        return (
            (self.path, HEAD) in self.workspace.resets
            and self.path not in self.workspace.merge_heads
            and not self.workspace.pushes
        )


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def test_a_docs_only_conflict_is_regenerated_pushed_and_recorded(world: World) -> None:
    assert world.run() == "regenerated"

    workspace = world.workspace
    assert workspace.conflict_probes == [(HEAD, UPSTREAM)]
    assert workspace.settle_owned_calls == [(world.path, (DOC,), UPSTREAM)]
    assert world.commands.ran[0] == (world.path, "make docs")
    assert [call[1] for call in workspace.path_commits] == [DOCS.paths]
    assert workspace.restored == [world.path]
    assert world.commands.ran[1][1] == "pytest"  # the fast tier, after the commit
    assert workspace.pushes == [(BRANCH, HEAD)]
    assert world.rows() == [
        {
            "at": AT,
            "upstream": UPSTREAM,
            "mode": "mechanical",
            "cause": "regenerated",
            "attempt_s": 7.0,
            "resumed": False,
            "generate_s": 1.3,
            "regeneration": "r" * 40,
        }
    ]


def test_generate_that_changes_nothing_pushes_the_merge_and_records_no_commit(world: World) -> None:
    world.workspace.regeneration = None

    assert world.run() == "regenerated"

    assert world.workspace.pushes == [(BRANCH, HEAD)]
    assert "regeneration" not in world.rows()[0]
    assert world.rows()[0]["cause"] == "regenerated"


def test_a_failed_generate_pushes_nothing_and_puts_the_checkout_back(world: World) -> None:
    world.commands.queues["make docs"] = [CommandResult(2, "boom")]

    assert world.run(Ticks(0.0, 1.0, 2.0, 3.0)) == "generate_failed"

    assert world.left_at_head()
    assert [call[1] for call in world.commands.ran] == ["make docs"]
    assert world.rows() == [
        {
            "at": AT,
            "upstream": UPSTREAM,
            "mode": "mechanical",
            "cause": "generate_failed",
            "attempt_s": 3.0,
            "resumed": False,
            "generate_s": 1.0,
        }
    ]


@pytest.mark.parametrize(
    "error", [GitError("git add failed"), UnstageablePath([".agentic/tasks/GH-5.md"])]
)
def test_a_regeneration_commit_git_refuses_is_a_failed_generate(
    world: World, error: GitError
) -> None:
    world.workspace.commit_paths_raises = error

    assert world.run() == "generate_failed"

    assert world.left_at_head()
    assert world.rows()[0]["cause"] == "generate_failed"
    assert "regeneration" not in world.rows()[0]


@pytest.mark.parametrize(
    "result", [CommandResult(1, "red"), CommandResult(124, "", timed_out=True)]
)
def test_red_or_timed_out_checks_stop_before_the_push(world: World, result: CommandResult) -> None:
    world.commands.queues["pytest"] = [result, result]  # a failed check is run once more

    assert world.run() == "checks_red"

    assert world.left_at_head()
    row = world.rows()[0]
    assert row["cause"] == "checks_red"
    assert "regeneration" not in row  # the commit was never pushed
    assert row["generate_s"] == 1.3


def test_a_mixed_conflict_touches_no_checkout(world: World) -> None:
    world.workspace.probe = MergeProbe(True, (DOC, "app/code.py"))

    assert world.run(Ticks(0.0, 4.04)) == "mixed"

    assert world.workspace.upstream_merge_calls == []
    assert world.workspace.resets == []
    assert world.commands.ran == []
    assert world.rows() == [
        {
            "at": AT,
            "upstream": UPSTREAM,
            "mode": "mechanical",
            "cause": "foreign_conflict",
            "attempt_s": 4.0,
            "resumed": False,
        }
    ]


@pytest.mark.parametrize(
    "probe",
    [None, MergeProbe(False, ()), MergeProbe(True, None), MergeProbe(True, ())],
    ids=["unread", "clean", "unknown paths", "no paths"],
)
def test_an_unread_probe_is_unknown(world: World, probe: MergeProbe | None) -> None:
    world.workspace.probe = probe

    assert world.run(Ticks(0.0, 1.0)) == "unknown"

    assert world.workspace.upstream_merge_calls == []
    assert world.rows()[0]["cause"] == "unknown"


def test_a_stack_without_docs_is_unknown(tmp_path: Path) -> None:
    world = World(tmp_path, docs=None)

    assert world.run(Ticks(0.0, 1.0)) == "unknown"

    assert world.commands.ran == []
    assert world.rows()[0]["cause"] == "unknown"


def test_a_conflict_set_other_than_the_probes_is_unknown(world: World) -> None:
    world.workspace.upstream_merges[UPSTREAM] = UpstreamMerge(False, (DOC, "app/code.py"), HEAD)

    assert world.run(Ticks(0.0, 1.0)) == "unknown"

    assert world.left_at_head()
    assert world.workspace.settle_owned_calls == []
    assert world.commands.ran == []
    assert "generate_s" not in world.rows()[0]


def test_a_git_failure_on_the_merge_is_unknown(world: World) -> None:
    world.workspace.upstream_merge_error = "merge refused"

    assert world.run(Ticks(0.0, 1.0)) == "unknown"

    assert world.left_at_head()
    assert world.rows()[0]["cause"] == "unknown"


def test_a_lost_lease_is_unknown_and_nothing_stays_pushed(world: World) -> None:
    world.workspace.remote_tips[BRANCH] = "f" * 40  # somebody pushed after the head was read

    assert world.run() == "unknown"

    assert world.workspace.pushes == []
    assert (world.path, HEAD) in world.workspace.resets
    [row] = world.rows()  # written before the push: made and green, not pushed
    assert row["cause"] == "regenerated" and row["generate_s"] == 1.3
    assert row["regeneration"] == "r" * 40


def test_only_the_reintegrations_of_the_document_change(world: World) -> None:
    world.ports.documents.save(
        {**world.state, "landing": [{"step": "sync_master", "head": HEAD}], "cost_usd": 1.5}
    )
    before = {k: v for k, v in world.document().items() if k != "reintegrations"}

    world.run()

    after = world.document()
    assert {k: v for k, v in after.items() if k != "reintegrations"} == before
    assert len(after["reintegrations"]) == 1


def test_a_write_made_during_the_attempt_survives_the_row(world: World) -> None:
    ports = world.ports
    concurrent = {
        **world.state,
        "merge_conflict": MERGE_CONFLICT,
        "landing": [{"step": "regenerate_master", "head": HEAD, "upstream": "e" * 40}],
    }

    class Writing(MemoryCommands):
        def run(self, cwd, command, timeout_s, *, env=None):
            if command == "make docs":
                ports.documents.save(concurrent)
            return super().run(cwd, command, timeout_s, env=env)

    ports.commands.__class__ = Writing  # the same fake, now writing mid-attempt

    assert world.run() == "regenerated"

    after = world.document()
    assert after["merge_conflict"] == MERGE_CONFLICT
    assert after["landing"] == concurrent["landing"]
    assert len(after["reintegrations"]) == 1


def test_a_failed_save_raises_before_the_push(world: World) -> None:
    class Refusing(MemoryDocuments):
        def save(self, state):
            raise OSError("disk full")

    documents = world.ports.documents
    saved = list(documents.saved)
    refusing = Refusing()
    refusing.saved = saved
    ports = dataclasses.replace(world.ports, documents=refusing)

    with pytest.raises(OSError):
        regenerate(ports, world.cfg, world.state, HEAD, UPSTREAM, clock=lambda: AT)

    assert world.left_at_head()


def test_the_decision_never_reads_a_recorded_conflict(world: World) -> None:
    # A recorded conflict that says "clean" for this very pair contradicts the probe.
    world.ports.documents.save(
        {**world.state, "merge_conflict": {"head": HEAD, "master": UPSTREAM, "at": AT}}
    )
    assert world.run() == "regenerated"

    # And with nothing recorded at all, a mixed probe is mixed.
    world.workspace.probe = MergeProbe(True, (DOC, "app/code.py"))
    assert world.run(Ticks(0.0, 1.0)) == "mixed"


def test_the_source_never_names_the_conflict_record() -> None:
    source = Path(landing_regenerate.__file__).read_text(encoding="utf-8")

    assert re.search(r"\bmerge_conflict\b|merge_conflicts_from", source) is None


@pytest.mark.parametrize("why", ["merge open", "not at head", "uncommitted work"])
def test_a_checkout_that_is_not_the_one_asked_about_gets_no_merge_and_ends_at_head(
    world: World, why: str
) -> None:
    workspace = world.workspace
    if why == "merge open":
        workspace.merge_heads[world.path] = "f" * 40
        workspace.dirty.add(world.path)  # git: unmerged paths are not a clean tree
    elif why == "not at head":
        workspace.checkout_at = "e" * 40
    else:
        workspace.uncommitted.add(world.path)

    assert world.run() == "unknown"

    assert world.left_at_head()  # reset to head, no merge open, nothing pushed
    assert workspace.aborted == []  # `abort_merge` has one caller, `landing_sync`
    assert workspace.upstream_merge_calls == []
    assert world.commands.ran == []
    assert world.rows()[0]["cause"] == "unknown"


# ---- regenerate_master (GH-1273) ----------------------------------------------------------


def _step_world(tmp_path: Path) -> tuple[World, landing_plan.LandingContext, list[int]]:
    world = World(tmp_path)
    unit = {"id": "only", "status": "approved", "reviewed_head": HEAD}
    entry = {"head": HEAD, "step": "regenerate_master", "refusal": "merge_conflict"}
    world.state = {
        **world.state,
        "subtasks": {"only": unit},
        "pull_request": "https://x/pull/5",
        "landing": [{**entry, "upstream": UPSTREAM, "at": AT}],
    }
    world.ports.documents.save(world.state)
    spawned: list[int] = []

    def resume(number: int) -> int:
        spawned.append(number)
        return 1

    context = landing_plan.LandingContext(
        "GH-5",
        world.cfg,
        world.ports,
        LandingStep("regenerate_master", "merge_conflict"),
        HEAD,
        Upstream("origin/master", UPSTREAM, None),
        cast(MergeFacts, SimpleNamespace(pr_head=HEAD)),
        lambda line: None,
        resume=resume,
    )
    return world, context, spawned


_CAUSES = {
    "generate_failed": "generate_failed",
    "checks_red": "checks_red",
    "mixed": "foreign_conflict",
    "unknown": "unknown",
}


@pytest.mark.parametrize("failure", list(_CAUSES))
def test_a_failed_regeneration_closes_its_one_entry_and_the_next_step_is_the_sync(
    tmp_path: Path, failure: str
) -> None:
    world, context, spawned = _step_world(tmp_path)
    if failure == "generate_failed":
        world.commands.queues["make docs"] = [CommandResult(2, "boom")]
    elif failure == "checks_red":
        red = CommandResult(1, "red")
        world.commands.queues["pytest"] = [red, red]
    elif failure == "mixed":
        world.workspace.probe = MergeProbe(True, (DOC, "app/code.py"))
    else:
        world.workspace.checkout_at = "e" * 40

    landing_regenerate.regenerate_master(context)

    document = world.document()
    [entry] = document["landing"]
    assert entry["closed_at"] and "resolved_at" not in entry and "lacks" not in entry
    assert [row["cause"] for row in world.rows()] == [_CAUSES[failure]]
    assert spawned == [] and world.workspace.pushes == []
    step = landing_plan.step_for(
        {"title": "", "description": "", **document},
        "merge_conflict",
        _conflict_facts(),
        turn="head",
        regenerable=True,
    )
    assert step.kind == "sync_master"  # a failed regeneration falls through, once


def test_the_master_tip_moving_after_the_step_was_chosen_changes_nothing_it_runs(
    tmp_path: Path,
) -> None:
    world, context, _ = _step_world(tmp_path)
    world.ports.workspace.upstream_answer = Upstream("origin/master", "f" * 40, None)

    landing_regenerate.regenerate_master(context)

    [entry] = world.document()["landing"]
    assert entry["upstream"] == UPSTREAM and entry["head"] == HEAD
    assert [row["upstream"] for row in world.rows()] == [UPSTREAM]
    assert world.workspace.conflict_probes == [(HEAD, UPSTREAM)]


def test_dispatch_runs_the_executor_for_regenerate_master_and_logs_no_idle_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, context, _ = _step_world(tmp_path)
    lines: list[str] = []
    ran: list[str] = []
    monkeypatch.setattr(landing_regenerate, "regenerate_master", lambda c: ran.append(c.task_id))

    landing._dispatch(dataclasses.replace(context, log=lines.append))

    assert ran == ["GH-5"]
    assert not any("nothing to do" in line for line in lines)


def test_a_regeneration_whose_scope_is_not_carried_reopens_the_unit_and_owes_the_resume(
    tmp_path: Path,
) -> None:
    world, context, spawned = _step_world(tmp_path)

    landing_regenerate.regenerate_master(context)

    document = world.document()
    [entry] = document["landing"]
    assert entry["step"] == "regenerate_master" and "resolved_at" not in entry
    assert entry["regeneration_settled"] == world.workspace.regeneration
    assert document["subtasks"]["only"]["status"] == "delivered"
    assert document["subtasks"]["only"]["reviewed_head"] == HEAD  # nothing was carried
    assert spawned == []  # no resume is spawned by the step
    assert all(e["step"] != "re_review" for e in document["landing"])
    assert world.rows()[0]["cause"] == "regenerated"
    assert landing_rules.resume_owed(document, datetime.fromisoformat("2026-11-29T00:00:00+00:00"))


def test_a_missing_upstream_runs_nothing(tmp_path: Path) -> None:
    world, context, _ = _step_world(tmp_path)

    landing_regenerate.regenerate_master(
        dataclasses.replace(context, upstream=Upstream("origin/master", None, None))
    )

    assert world.workspace.conflict_probes == [] and world.rows() == []


def test_a_fresh_docs_only_conflict_is_regenerated_through_land_and_the_verdict_carries(
    tmp_path: Path,
) -> None:
    world = World(tmp_path)
    ports, workspace = world.ports, world.workspace
    url = "https://github.com/o/r/pull/5"
    ports.tracker.prs[url] = _pr()
    workspace.upstream_answer = Upstream("origin/master", UPSTREAM, None)
    workspace.conflict_answers[(HEAD, UPSTREAM)] = True
    workspace.regeneration = regeneration = "9" * 40  # a full hex id, as the merge rules read it
    # What the regeneration pushes: the merge of master concluded with the docs regenerated.
    workspace.first_parent_line = (Commit(regeneration, (HEAD, UPSTREAM)),)
    workspace.ancestors = {HEAD, UPSTREAM}
    workspace.ancestors_by_ref = {UPSTREAM: {UPSTREAM}}
    workspace.ancestries[("e" * 40, "e" * 40)] = "same"
    workspace.merge_bases = {(regeneration, UPSTREAM): "e" * 40, (UPSTREAM, UPSTREAM): "e" * 40}
    workspace.merge_resolutions = {regeneration: f"diff --git a/{DOC} b/{DOC}\n+| row |"}
    record = {"head": HEAD, "master": UPSTREAM, "at": AT, "paths": [DOC]}
    ports.documents.save(
        {
            "id": "GH-5",
            "status": "ready_for_review",
            "pull_request": url,
            "subtasks": {"only": {"id": "only", "status": "approved", "reviewed_head": HEAD}},
            "merge_conflict": record,
        }
    )
    resumed: list[int] = []

    def resume(number: int) -> int:
        resumed.append(number)
        return 1

    result = landing.land(
        "GH-5",
        world.cfg,
        ports,
        _HeldLocks(),
        Upstream("origin/master", UPSTREAM, None),
        frozenset(),
        lambda line: None,
        clock=lambda: AT,
        live=frozenset({"regenerate_master"}),
        resume=resume,
        turn="head",
    )

    assert (result.kind, result.step) == ("dispatched", "regenerate_master")
    document = world.document()
    [entry] = document["landing"]
    assert entry["step"] == "regenerate_master" and entry["resolved_at"]  # one entry, settled
    assert resumed == [] and not document.get("runs")  # no role and no resume ran
    assert world.rows()[0]["cause"] == "regenerated"
    unit = document["subtasks"]["only"]
    assert unit["status"] == "approved" and unit["reviewed_head"] == regeneration
    [scope] = document["review_scopes"]
    assert (scope["scope"], scope["cause"]) == ("carried", "regenerated")
    assert all(e["step"] != "re_review" for e in document["landing"])
    assert landing_plan.spent(document, regeneration, None, UPSTREAM).passes == 0
    ports.tracker.head_oid = regeneration  # the push moved the pull request's head
    again = assess_merge(
        ports, "GH-5", document, 5, frozenset(), UPSTREAM, cfg=world.cfg, memo=StackMemo()
    )
    assert not isinstance(again, Abandoned)
    assert again.decision.reason != "head_not_reviewed"


# ---- the row before the push (GH-1463) ----------------------------------------------------


def test_regenerate_master_writes_its_one_row_before_the_push(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, context, _ = _step_world(tmp_path)
    workspace = world.workspace
    at_push: list[list[dict]] = []
    push = workspace.push

    def observed(branch: str, *, lease: str | None = None) -> None:
        at_push.append(world.rows())
        push(branch, lease=lease)

    monkeypatch.setattr(workspace, "push", observed)

    landing_regenerate.regenerate_master(context)

    [seen] = at_push
    assert [row["regeneration"] for row in seen] == ["r" * 40]
    assert world.rows() == seen


def _open_entry(world: World) -> None:
    entry = {"head": HEAD, "step": "regenerate_master", "upstream": UPSTREAM, "at": AT}
    world.state = {**world.state, "landing": [entry]}
    world.ports.documents.save(world.state)


def _unsettled(world: World, pr_head: str) -> bool:
    document = world.document()
    return landing_rules.regeneration_unsettled(
        document["landing"], document["reintegrations"], pr_head
    )


def test_a_lost_lease_leaves_one_row_and_no_unsettled_regeneration(world: World) -> None:
    _open_entry(world)
    foreign = "f" * 40
    world.workspace.remote_tips[BRANCH] = foreign

    assert world.run() == "unknown"

    assert world.left_at_head()
    assert [row["cause"] for row in world.rows()] == ["regenerated"]
    assert _unsettled(world, foreign) is False


def test_a_cut_between_the_row_and_the_push_is_not_read_as_unsettled(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _open_entry(world)

    def cut(branch: str, *, lease: str | None = None) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(world.workspace, "push", cut)

    with pytest.raises(KeyboardInterrupt):
        world.run()

    assert [row["regeneration"] for row in world.rows()] == ["r" * 40]
    assert world.left_at_head()
    assert _unsettled(world, HEAD) is False  # the pull request never moved to the recorded sha
    assert _unsettled(world, "r" * 40) is True  # what the same cut after a push would read


def test_with_no_document_nothing_is_pushed_and_the_line_is_logged_once(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    documents = MemoryDocuments()
    world.ports = dataclasses.replace(world.ports, documents=documents)

    with caplog.at_level(logging.INFO, logger=landing_regenerate.__name__):
        assert world.run() == "unknown"

    assert world.left_at_head()
    assert documents.saved == []
    assert caplog.text.count("regenerate: no document to record on") == 1


def test_a_second_step_on_the_same_upstream_leaves_a_second_row(world: World) -> None:
    world.commands.queues["make docs"] = [CommandResult(2, "boom"), CommandResult(2, "boom")]
    times = iter((AT, "2026-11-28T10:05:00+00:00"))

    for _ in range(2):
        regenerate(
            world.ports,
            world.cfg,
            world.state,
            HEAD,
            UPSTREAM,
            clock=lambda: next(times),
        )

    assert [(row["upstream"], row["at"]) for row in world.rows()] == [
        (UPSTREAM, AT),
        (UPSTREAM, "2026-11-28T10:05:00+00:00"),
    ]


# ---- the attempt on its own ---------------------------------------------------------------


def _attempted(
    world: World, *, document: bool = True
) -> tuple[landing_regenerate.RegenerationAttempt, list[tuple[object, int]]]:
    """The attempt, and what each `before_push` call was given, with the pushes made by then."""
    calls: list[tuple[object, int]] = []

    def before_push(made: landing_regenerate.RegenerationAttempt) -> bool:
        calls.append((made, len(world.workspace.pushes)))
        return document

    attempt = landing_regenerate.attempt_regeneration(
        world.ports,
        world.cfg,
        world.state,
        HEAD,
        UPSTREAM,
        before_push=before_push,
        monotonic=Ticks(1.0, 2.26),
    )
    return attempt, calls


@pytest.mark.parametrize("regeneration", ["r" * 40, None], ids=["commit", "no commit"])
def test_the_attempt_calls_back_before_every_push_and_writes_no_row(
    world: World, regeneration: str | None
) -> None:
    world.workspace.regeneration = regeneration

    attempt, calls = _attempted(world)

    green = landing_regenerate.RegenerationAttempt("regenerated", 1.3, regeneration)
    assert calls == [(green, 0)]
    assert attempt == dataclasses.replace(green, recorded=True)
    assert world.workspace.pushes == [(BRANCH, HEAD)]
    assert world.rows() == []


def test_a_callback_with_no_document_stops_the_push(world: World) -> None:
    attempt, _ = _attempted(world, document=False)

    assert (attempt.outcome, attempt.recorded) == ("unknown", True)
    assert world.left_at_head()


@pytest.mark.parametrize("failure", ["generate_failed", "checks_red", "mixed", "unknown"])
def test_an_attempt_that_never_reaches_the_push_is_left_for_the_caller_to_record(
    world: World, failure: str
) -> None:
    if failure == "generate_failed":
        world.commands.queues["make docs"] = [CommandResult(2, "boom")]
    elif failure == "checks_red":
        red = CommandResult(1, "red")
        world.commands.queues["pytest"] = [red, red]
    elif failure == "mixed":
        world.workspace.probe = MergeProbe(True, (DOC, "app/code.py"))
    else:
        world.workspace.upstream_merge_error = "merge refused"

    attempt, calls = _attempted(world)

    assert (attempt.outcome, attempt.recorded) == (failure, False)
    assert calls == [] and world.rows() == []
