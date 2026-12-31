"""GH-239, subtask `landing-sync`: `sync_master`, `re_review` and the `reopen` they share, the
`rules.resume_target` clause that lets a task with a pull request run again, and `deliver`
re-delivering under the pull request it already has.

The behaviour tests drive `poll.run_once` and `landing.land` (and `merge.merge_task` for the
final merge) on the in-memory ports: a round decides, spawns `agentic land` and
`agentic merge` in-process through a launcher fake, and the Developer / review that
`agentic resume` would run is simulated by writing the approved document the review would."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
from typing import cast

import anyio
import pytest

from agentic.core.measurement.domain import metrics
from agentic.core.process.adapters.filesystem import FilesystemTaskDocuments
from agentic.core.process.adapters.filesystem.lock import FilesystemRunLock
from agentic.core.process.application import landing, landing_sync, merge, registration
from agentic.core.process.application.deliver import deliver
from agentic.core.process.application.landing_plan import LandingContext
from agentic.core.process.application.ports import (
    GitError,
    RunRegistration,
    Upstream,
    UpstreamMerge,
)
from agentic.core.process.application.registration import REGISTER_WAIT_S, ResumeStart
from agentic.core.process.domain import landing as landing_rules
from agentic.core.process.domain import playbook, rules
from agentic.core.process.domain.check_results import check_key
from agentic.core.process.domain.ci import CiVerdict
from agentic.core.process.domain.design import Capture, Design
from agentic.core.process.domain.docs import Docs, conflict_line
from agentic.core.process.domain.landing import LandingStep
from agentic.core.process.domain.rules import Commit, MergeFacts
from agentic.core.process.domain.task import TaskState
from tests.core.process.application.spec_fixtures import (
    SPEC,
    NeverRead,
    SpecAt,
    spy_intact_at,
)
from tests.core.process.application.test_landing_dated_rename import _world as _dated_world
from tests.core.process.application.test_landing_renumber import _world as _renumber_world
from tests.core.process.application.test_poll import ESCALATED_AT, _cfg, _round
from tests.core.process.application.test_poll_merge import (
    HEAD,
    MASTER,
    URL,
    _HeldLocks,
    _ports,
)
from tests.fakes import FakeLauncher, MemoryRunRegistry, memory_ports

NEW = "d" * 40
FOREIGN = "c" * 40
LIVE = frozenset({"sync_master", "re_review"})
MASTER_CLEAN = UpstreamMerge(clean=True, conflicted=(), head=NEW)


def run(coroutine_function, *args):
    return anyio.run(coroutine_function, *args)


class _World(FakeLauncher):
    """Runs `agentic land` and `agentic merge` in-process the way their verbs would, and
    records the `agentic resume` the landing asks for instead of running it."""

    def __init__(self, ports, tmp_path):
        super().__init__()
        self.ports, self.tmp_path = ports, tmp_path
        self.resumed: list[int] = []
        self.merged: list[merge.MergeResult] = []
        self.landed: list[landing.LandResult] = []
        self.locks = _HeldLocks()
        self.await_resume = None
        self.lines: list[str] = []

    def resume(self, number: int) -> int:
        self.resumed.append(number)
        return 777

    def spawn(self, argv):
        pid = super().spawn(argv)
        task_id, upstream = f"GH-{argv[3]}", Upstream("origin/master", MASTER, None)
        if argv[1] == "land":
            self.landed.append(
                landing.land(
                    task_id,
                    _cfg(self.tmp_path),
                    self.ports,
                    self.locks,
                    upstream,
                    frozenset(),
                    self.lines.append,
                    clock=lambda: "2026-10-14T00:00:00+00:00",
                    live=LIVE,
                    resume=self.resume,
                    await_resume=self.await_resume,
                    turn="head",
                )
            )
        elif argv[1] == "merge":
            self.merged.append(
                merge.merge_task(
                    task_id,
                    int(argv[3]),
                    _cfg(self.tmp_path),
                    self.ports,
                    upstream,
                    frozenset(),
                    lambda line: None,
                )
            )
        return pid

    def tick(self) -> list[str]:
        return _round(
            _cfg(self.tmp_path),
            self.ports,
            MemoryRunRegistry(),
            self,
            ESCALATED_AT,
            live_steps=LIVE,
        )


def _diffs(ports, *, merged: tuple[str, ...], own: tuple[str, ...]) -> None:
    """What `changed_paths` answers: the paths the merge of master brought in (between the
    reviewed head and the synced one), the branch's own (from its base to the reviewed
    head), and their union for the whole pull request."""

    def changed(base: str, head: str) -> tuple[str, ...]:
        if base == HEAD and head == NEW:
            return merged
        if head == HEAD:
            return own
        return (*own, *merged)

    ports.workspace.changed_paths = changed


def _document(ports, number: int = 5) -> TaskState:
    return ports.documents.load(f"GH-{number}")


def _unit(ports, number: int = 5) -> dict:
    return _document(ports, number)["subtasks"]["only"]


def _reviewed_again(ports, head: str = NEW, number: int = 5) -> None:
    """What the technical stage leaves after the resume the landing asked for: the unit
    approved over the head the pull request now has."""
    document = _document(ports, number)
    unit = {**document["subtasks"]["only"], "status": "approved", "reviewed_head": head}
    ports.documents.save({**document, "subtasks": {"only": unit}})
    ports.tracker.head_oid = head


def _redeliver(ports, tmp_path, number: int = 5) -> TaskState:
    state = {"title": "t", "description": "d", **_document(ports, number)}
    return run(deliver, state, _cfg(tmp_path), ports)


def _behind(tmp_path, **document):
    """Task 5, approved at `HEAD` with the checks out of attempts on it: master moved and
    `attempts_exhausted` asks for a `sync_master`."""
    ports = _ports(5, checks=False, merge_attempts={"head": HEAD, "count": 3}, **document)
    ports.workspace.upstream_merges[MASTER] = MASTER_CLEAN
    _chain(ports)
    return ports, _World(ports, tmp_path)


def _chain(ports, *, tip: str = HEAD, merge: str = NEW, parents: tuple[str, ...] | None = None):
    """The first-parent chain `scope_of` reads after the sync: the one merge of master made on
    top of the accepted `tip` (`parents` overrides its parents, to make it a foreign merge)."""
    ports.workspace.first_parent_line = (Commit(merge, parents or (tip, MASTER)),)
    # Master is an ancestor of itself only for the kind check; whether the merge holds it is
    # the fake's own `merge_brings_nothing`, through `ancestors`.
    ports.workspace.ancestors_by_ref = {MASTER: {MASTER}}
    ports.workspace.ancestors = {tip}


# ---- the five behaviours -----------------------------------------------------------------


def test_a_branch_behind_master_merged_clean_carries_the_verdict_and_merges(tmp_path):
    ports, world = _behind(tmp_path)
    _diffs(ports, merged=("upstream.py",), own=("feature.py",))

    world.tick()

    assert [r.step for r in world.landed] == ["sync_master"]
    unit = _unit(ports)
    assert unit["reviewed_head"] == NEW
    assert unit["reviewed_head_carried_from"] == HEAD
    assert ports.workspace.pushed  # the synced branch is on the remote
    assert world.resumed == []  # nothing reopened: the verdict carried
    [entry] = _document(ports)["landing"]
    assert (entry["head"], entry["step"]) == (HEAD, "sync_master")
    assert entry["resolved_at"]

    ports.tracker.head_oid = NEW  # what GitHub reports once the push is there
    world.tick()

    assert [m.kind for m in world.merged] == ["merged"]
    assert ports.tracker.merge_calls == [(URL.format(5), NEW)]


def test_a_clean_sync_carries_the_verdict_even_where_master_touched_the_branchs_paths(tmp_path):
    ports, world = _behind(tmp_path)
    _diffs(ports, merged=("feature.py",), own=("feature.py",))

    world.tick()

    unit = _unit(ports)
    assert unit["reviewed_head"] == NEW
    assert unit["reviewed_head_carried_from"] == HEAD
    assert world.resumed == []  # no review is asked for
    [scope] = _document(ports)["review_scopes"]
    assert scope == {
        "unit": "only",
        "head": NEW,
        "base": HEAD,
        "scope": "carried",
        "cause": "clean",
        "at": scope["at"],
    }
    assert scope["at"]
    # `scope_of` reads the one remerge-diff of the merge it carries, and finds it empty.
    assert ports.workspace.merge_resolution_asks == [NEW]

    ports.tracker.head_oid = NEW
    world.tick()

    assert [m.kind for m in world.merged] == ["merged"]
    assert ports.tracker.merge_calls == [(URL.format(5), NEW)]


def test_the_carried_head_is_not_refused_as_unreviewed(tmp_path):
    ports, world = _behind(tmp_path)
    world.tick()
    unit = _unit(ports)

    decision = rules.auto_merge_decision(_merge_facts(reviewed_head=unit["reviewed_head"]))

    assert decision != rules.MergeDecision("refuse", "head_not_reviewed")


def test_a_head_accepted_only_through_close_docs_still_carries(tmp_path):
    docs_head = "e" * 40
    close_docs = {"parent": HEAD, "head": docs_head, "paths": ["docs/product/area.md"]}
    ports = _ports(
        5, checks=False, merge_attempts={"head": docs_head, "count": 3}, close_docs=close_docs
    )
    ports.workspace.upstream_merges[MASTER] = MASTER_CLEAN
    _chain(ports, tip=docs_head)
    ports.tracker.head_oid = docs_head
    world = _World(ports, tmp_path)

    world.tick()

    assert [r.step for r in world.landed] == ["sync_master"]
    unit = _unit(ports)
    assert unit["reviewed_head"] == NEW
    # The accepted tip is the close-docs head, a descendant of the reviewed `HEAD`.
    assert unit["reviewed_head_carried_from"] == docs_head
    [scope] = _document(ports)["review_scopes"]
    assert (scope["scope"], scope["cause"], scope["base"]) == ("carried", "clean", docs_head)


def test_a_head_the_review_does_not_cover_carries_nothing_and_records_nothing(tmp_path):
    ports = _ports(5, checks=False, merge_attempts={"head": FOREIGN, "count": 3})
    ports.workspace.upstream_merges[MASTER] = MASTER_CLEAN
    ports.tracker.head_oid = FOREIGN
    world = _World(ports, tmp_path)

    world.tick()

    unit = _unit(ports)
    assert unit["reviewed_head"] == HEAD
    assert "reviewed_head_carried_from" not in unit
    assert "review_scopes" not in _document(ports)
    assert unit["status"] == "delivered"  # it goes back to its review
    assert world.resumed == [5]
    assert ports.workspace.merge_resolution_asks == []


def _merge_facts(**over) -> rules.MergeFacts:
    """A pull request whose head is the synced one, with the checks recorded green on the
    head it had before the sync."""
    base = rules.MergeFacts(
        open_escalation=False,
        task_id="GH-5",
        status="ready_for_review",
        reviewed_unit_approved=True,
        reviewed_head=NEW,
        open_blocking=0,
        open_important=0,
        pr_state="OPEN",
        pr_head=NEW,
        in_eval_set=False,
        touched_paths=("feature.py",),
        attempts=0,
        checks_head=HEAD,
        checks_master=MASTER,
        checks_passed=True,
        current_master=MASTER,
    )
    return replace(base, **over)


def test_a_pass_recorded_on_the_old_head_does_not_cover_the_carried_head():
    decision = rules.auto_merge_decision(_merge_facts())
    assert decision.kind == "run_checks"  # the carried head owes its own run, as ever


def test_with_ci_a_run_on_the_old_head_does_not_cover_the_carried_head():
    stale = _merge_facts(
        ci_required=("check",),
        ci_untrusted=False,
        ci_head=HEAD,
        ci_verdict=CiVerdict("green", (), ()),
        ci_fresh=False,
        ci_waited_s=10.0,
        ci_covered=False,
    )
    decision = rules.auto_merge_decision(stale)
    assert decision.kind not in {"merge", "run_checks"}


def test_a_reusable_pass_is_keyed_by_the_tree_so_the_carried_head_never_inherits_it():
    before = check_key("p", "tests", "pytest", "tree-of-" + HEAD, "fp")
    after = check_key("p", "tests", "pytest", "tree-of-" + NEW, "fp")
    assert before != after


def test_a_conflicting_sync_gives_the_conflict_to_a_developer_pass_then_merges(tmp_path):
    ports = _ports(
        5,
        checks=False,
        merge_checks={"head": HEAD, "master": MASTER, "passed": False, "failed_step": "conflict"},
    )
    ports.workspace.upstream_merges[MASTER] = UpstreamMerge(
        clean=False, conflicted=("shared.py",), head=HEAD
    )
    world = _World(ports, tmp_path)

    world.tick()

    assert [r.step for r in world.landed] == ["sync_master"]
    unit = _unit(ports)
    assert unit["status"] == "returned"
    assert "shared.py" in unit["reason"]  # the conflict is the Developer's input
    assert unit["reviewed_head"] == HEAD
    assert "review_scopes" not in _document(ports)
    assert unit["change_category"] == "integration-crosscut"
    assert world.resumed == [5]
    assert rules.dispatched_subtasks(_document(ports)) == ["only"]
    assert not _document(ports).get("returns")  # the pair's counter is untouched
    # While the pass runs the poller leaves the task alone.
    spawned = len(world.spawned)
    world.tick()
    assert len(world.spawned) == spawned

    _reviewed_again(ports)
    _redeliver(ports, tmp_path)
    world.tick()

    assert [m.kind for m in world.merged] == ["merged"]


def test_a_head_pushed_by_somebody_else_is_re_reviewed_and_never_carried(tmp_path):
    ports = _ports(5)
    ports.tracker.head_oid = FOREIGN
    world = _World(ports, tmp_path)

    world.tick()

    assert [r.step for r in world.landed] == ["re_review"]
    unit = _unit(ports)
    assert unit["status"] == "delivered"
    assert unit["reviewed_head"] == HEAD  # the verdict stays on the head it was given on
    assert "reviewed_head_carried_from" not in unit
    assert ports.workspace.fetched_commits[0] == FOREIGN  # the foreign head is brought in
    assert world.resumed == [5]
    assert world.merged == []


def test_a_guarded_path_pull_request_merges_and_the_merge_records_the_guarded_paths(tmp_path):
    ports, world = _behind(tmp_path)
    guarded = (".agentic/stack.yaml", "feature.py")
    _diffs(ports, merged=("upstream.py",), own=guarded)

    world.tick()  # sync: carried
    ports.tracker.head_oid = NEW
    world.tick()  # merge

    assert [m.kind for m in world.merged] == ["merged"]
    assert _document(ports)["auto_merge_guarded"] == [".agentic/stack.yaml"]


# ---- deliver ------------------------------------------------------------------------------


def _task(**more) -> TaskState:
    return {
        "id": "GH-5",
        "title": "t",
        "description": "d",
        "type": "feature",
        "sections": {"PM": "### Consolidated definition\n\nSix numbers."},
        **more,
    }


def test_the_body_of_a_delivery_leads_with_the_guarded_changes(tmp_path):
    ports = memory_ports()
    ports.workspace.diff_paths = (".agentic/stack.yaml", "CODING_STANDARDS.md", "src/a.py")
    run(deliver, _task(), _cfg(tmp_path), ports)
    body = ports.tracker.pull_requests[0][2]
    assert body.startswith("## Guarded changes")
    assert "- `.agentic/stack.yaml`" in body and "- `CODING_STANDARDS.md`" in body
    assert "src/a.py" not in body


def test_a_delivery_without_guarded_paths_has_the_body_it_always_had(tmp_path):
    ports = memory_ports()
    ports.workspace.diff_paths = ("src/a.py", ".agentic/tasks/GH-5.md")  # the task's own record
    run(deliver, _task(), _cfg(tmp_path), ports)
    body = ports.tracker.pull_requests[0][2]
    assert body == "## PM\n\n### Consolidated definition\n\nSix numbers."


def test_a_delivery_that_cannot_read_the_diff_opens_the_pull_request_without_the_preface(
    tmp_path,
):
    ports = memory_ports()

    def unreadable(base, head):
        raise GitError("no such revision")

    ports.workspace.changed_paths = unreadable
    run(deliver, _task(), _cfg(tmp_path), ports)
    assert "Guarded" not in ports.tracker.pull_requests[0][2]


def test_a_task_with_a_pull_request_is_re_delivered_by_a_push_alone(tmp_path):
    ports = memory_ports()
    entry = {"head": HEAD, "step": "sync_master", "refusal": "x", "at": "t", "cost_base": 1.0}
    state = _task(pull_request=URL.format(5), landing=[entry], cost_usd=3.5)
    patch = run(deliver, state, _cfg(tmp_path), ports)
    assert patch["pull_request"] == URL.format(5)
    assert ports.tracker.pull_requests == []
    assert ports.workspace.pushed
    [closed] = ports.documents.load("GH-5")["landing"]
    assert closed["resolved_at"]
    assert closed["cost_usd"] == pytest.approx(2.5)


# ---- resume_target ------------------------------------------------------------------------


def _with_pr(status: str, *, landing_entries=None) -> TaskState:
    state: TaskState = {
        "id": "GH-5",
        "status": "ready_for_review",
        "pull_request": URL.format(5),
        "subtasks": {"only": {"id": "only", "status": status}},
    }
    return {**state, "landing": landing_entries} if landing_entries is not None else state


OPEN = [{"head": HEAD, "step": "re_review", "refusal": "not_approved", "at": "t"}]


def test_a_reopened_task_with_a_pull_request_resumes_into_the_fan_in():
    assert rules.resume_target(_with_pr("returned", landing_entries=OPEN)) == "integrate"
    assert rules.resume_target(_with_pr("delivered", landing_entries=OPEN)) == "integrate"


@pytest.mark.parametrize(
    "state",
    [
        pytest.param(_with_pr("delivered"), id="delivered_no_landing"),
        pytest.param(_with_pr("approved"), id="approved_no_landing"),
        pytest.param(
            _with_pr("returned", landing_entries=[{**OPEN[0], "resolved_at": "t2"}]),
            id="landing_resolved",
        ),
        pytest.param(_with_pr("approved", landing_entries=OPEN), id="nothing_reopened"),
    ],
)
def test_a_task_with_a_pull_request_and_no_open_landing_still_has_nowhere_to_go(state):
    assert rules.resume_target(state) is None


# ---- reopen -------------------------------------------------------------------------------


def _planned() -> TaskState:
    return {
        "id": "GH-5",
        "title": "t",
        "status": "ready_for_review",
        "pull_request": URL.format(5),
        "changes_requested": {"Tech Lead→Developer:a": 1},
        "change_history": [
            {"pair": "Tech Lead→Developer:a", "category": "bug", "reason": "earlier"}
        ],
        "subtasks": {
            "a": {"id": "a", "status": "approved", "reviewed_head": HEAD},
            "integration": {
                "id": "integration",
                "status": "approved",
                "reviewed_head": HEAD,
                "depends_on": ["a"],
            },
        },
    }


def test_reopen_returns_units_for_a_developer_pass_and_sends_the_integration_back():
    state = _planned()
    reopened = landing_sync.reopen(
        state, ["a"], "conflict in x.py", "integration-crosscut", "returned"
    )

    assert reopened["status"] == "developing"
    assert reopened["subtasks"]["a"]["status"] == "returned"
    assert reopened["subtasks"]["a"]["reason"] == "conflict in x.py"
    assert reopened["subtasks"]["integration"]["status"] == "pending"
    assert reopened["pull_request"] == state["pull_request"]
    assert rules.dispatched_subtasks(reopened) == ["a"]


def test_reopen_for_a_review_alone_marks_the_unit_delivered_without_a_reason():
    reopened = landing_sync.reopen(
        _planned(), ["integration"], "review it", "integration-crosscut", "delivered"
    )
    assert reopened["subtasks"]["integration"]["status"] == "delivered"
    assert "reason" not in reopened["subtasks"]["integration"]
    assert reopened["subtasks"]["a"]["status"] == "approved"


def test_a_landing_reopen_is_in_the_history_by_landing_and_never_a_return():
    state = _planned()
    reopened = landing_sync.reopen(state, ["a"], "why", "integration-crosscut", "returned")

    assert reopened["changes_requested"] == state["changes_requested"]  # `returns` unchanged
    assert reopened["change_history"][:1] == state["change_history"]
    [entry] = reopened["change_history"][1:]
    assert entry["by"] == "landing" and entry["category"] == "integration-crosscut"
    # What reads the history does not take it for a return somebody made.
    assert metrics.changes_by_category(reopened) == {"bug": 1}
    assert metrics.change_categories({"change_history": [entry]}) == []
    assert metrics.invocation_returns_by_category({"change_history": [entry]}) == {}
    assert playbook.accountable(entry, "feature") is None


def test_the_same_entry_without_the_landing_mark_is_still_a_return_somebody_made():
    entry = {"pair": "Tech Lead→Developer:a", "category": "integration-crosscut", "reason": "r"}
    assert metrics.changes_by_category({"change_history": [entry]}) == {"integration-crosscut": 1}
    assert playbook.accountable(entry, "feature") == "tech_lead"


# ---- spawn_and_mark (GH-242) ---------------------------------------------------------------


class _Resumer:
    def __init__(self, pid: int | None) -> None:
        self.pid, self.numbers = pid, []

    def __call__(self, number: int) -> int | None:
        self.numbers.append(number)
        return self.pid


class _Spawning:
    """The part of a landing context `spawn_and_mark` reads."""

    def __init__(self, ports, resume, log=lambda line: None, await_resume=None) -> None:
        self.task_id, self.ports, self.resume, self.log = "GH-5", ports, resume, log
        self.await_resume = await_resume


def _on_disk(tmp_path):
    """Task 5 saved the way `_reopened` saves it, on the real filesystem adapter: a block
    `landing` the writer re-rendered, with the entry's cost base."""
    ports = memory_ports(documents=FilesystemTaskDocuments(tmp_path))
    entry = {"head": HEAD, "step": "re_review", "refusal": "head_not_reviewed", "at": "t"}
    marked = landing_rules.with_cost_base([entry], HEAD, "re_review", 3.5, 0)
    ports.documents.save({"id": "GH-5", "title": "t", "description": "d", "landing": marked})
    return ports


def test_a_spawn_that_answers_a_pid_is_counted_on_the_last_entry_and_keeps_the_cost_base(
    tmp_path,
):
    ports = _on_disk(tmp_path)
    resumer = _Resumer(4242)

    pid = landing_sync.spawn_and_mark(
        _Spawning(ports, resumer), lambda: "2026-10-14T12:00:00+00:00"
    )

    assert (pid, resumer.numbers) == (4242, [5])
    [entry] = ports.documents.load("GH-5")["landing"]
    assert entry["resume_spawns"] == 1
    assert entry["resume_spawned_at"] == "2026-10-14T12:00:00+00:00"
    assert entry["cost_base"] == 3.5

    landing_sync.spawn_and_mark(_Spawning(ports, resumer), lambda: "2026-10-14T12:10:00+00:00")
    [entry] = ports.documents.load("GH-5")["landing"]
    assert entry["resume_spawns"] == 2
    assert entry["resume_spawned_at"] == "2026-10-14T12:10:00+00:00"


def test_with_no_resumer_nothing_is_written(tmp_path):
    ports = _on_disk(tmp_path)
    before = ports.documents.load("GH-5")

    assert landing_sync.spawn_and_mark(_Spawning(ports, None)) is None

    assert ports.documents.load("GH-5") == before


@pytest.mark.parametrize("before", [{}, {"resume_spawns": 1, "resume_spawned_at": "t0"}])
def test_a_failed_start_carries_what_puts_the_mark_back(tmp_path, before):
    ports = _on_disk(tmp_path)
    [entry] = ports.documents.load("GH-5")["landing"]
    ports.documents.record_closure("GH-5", {"landing": [{**entry, **before}]})

    with pytest.raises(landing_sync.ResumeNotStarted) as raised:
        landing_sync.spawn_and_mark(_Spawning(ports, _Resumer(None)), lambda: "t1")

    [marked] = ports.documents.load("GH-5")["landing"]
    assert marked["resume_spawned_at"] == "t1"
    landing_sync.put_mark_back(ports, "GH-5", raised.value)
    assert ports.documents.load("GH-5")["landing"] == [{**entry, **before}]


def test_the_mark_is_on_the_document_when_the_resume_is_spawned(tmp_path):
    ports = _on_disk(tmp_path)
    seen: list[object] = []

    def resume(number: int) -> int:
        seen.append(ports.documents.load("GH-5")["landing"][-1].get("resume_spawns"))
        return 4242

    landing_sync.spawn_and_mark(_Spawning(ports, resume))

    assert seen == [1]


def test_with_no_landing_entry_there_is_nothing_to_mark_and_it_still_spawns(tmp_path):
    ports = memory_ports(documents=FilesystemTaskDocuments(tmp_path))
    ports.documents.save({"id": "GH-5", "title": "t", "description": "d"})
    resumer = _Resumer(4242)

    assert landing_sync.spawn_and_mark(_Spawning(ports, resumer)) == 4242
    assert resumer.numbers == [5]
    assert not ports.documents.load("GH-5").get("landing")


def test_a_reopened_landing_is_resumed_through_spawn_and_mark(tmp_path):
    ports = _ports(5)
    ports.tracker.head_oid = FOREIGN
    world = _World(ports, tmp_path)

    world.tick()

    assert world.resumed == [5]
    entry = _document(ports)["landing"][-1]
    assert entry["resume_spawns"] == 1 and entry["resume_spawned_at"]
    assert "cost_base" in entry


def test_a_reopened_landing_whose_resume_answers_no_pid_counts_nothing(tmp_path):
    ports = _ports(5)
    ports.tracker.head_oid = FOREIGN
    world = _World(ports, tmp_path)
    world.resume = lambda number: None

    world.tick()

    entry = _document(ports)["landing"][-1]
    assert "resume_spawns" not in entry and "resume_spawned_at" not in entry
    assert "cost_base" in entry


# ---- the wait for the spawned resume to register (GH-270) -----------------------------------


def _entry(kind="role", product="product", task_id="GH-5"):
    return RunRegistration(pid=7, host="h", product=product, task_id=task_id, kind=kind)


def _waiting_on(entries, slept=None):
    """What `cli._land` wires: the shared wait over a registry, this product's `role` entry."""
    registry = MemoryRunRegistry(entries)

    def wait(task_id: str) -> ResumeStart:
        found = registration.await_registration(
            registry, task_id, 2.0, (slept if slept is not None else []).append,
            kind="role", product="product",
        )  # fmt: skip
        return ResumeStart("registered") if found else ResumeStart("pending", "still alive")

    return wait


def _spawn_waiting(tmp_path, entries):
    ports = _on_disk(tmp_path)
    lines: list[str] = []
    context = _Spawning(ports, _Resumer(4242), lines.append, _waiting_on(entries))
    pid = landing_sync.spawn_and_mark(context, lambda: "2026-10-14T12:00:00+00:00")
    return pid, lines, ports


def test_this_products_role_entry_satisfies_the_wait_and_nothing_is_logged_for_it(tmp_path):
    pid, lines, ports = _spawn_waiting(tmp_path, [_entry()])

    assert pid == 4242
    assert not [line for line in lines if "not registered" in line]
    assert ports.documents.load("GH-5")["landing"][-1]["resume_spawns"] == 1


@pytest.mark.parametrize(
    "entries",
    [
        [_entry(product="other")],  # the same task id in another product
        [_entry(kind="land_model")],  # this land's own entry
        [],
    ],
    ids=["other_product", "own_land_entry", "nothing"],
)
def test_an_entry_that_is_not_this_products_role_expires_the_wait_with_one_line(tmp_path, entries):
    ports = _on_disk(tmp_path)
    lines: list[str] = []
    context = _Spawning(ports, _Resumer(4242), lines.append, _waiting_on(entries))

    with pytest.raises(landing_sync.ResumeNotRegistered, match="still alive"):
        landing_sync.spawn_and_mark(context, lambda: "2026-10-14T12:00:00+00:00")

    expired = [line for line in lines if "not registered" in line]
    assert expired == [
        f"agentic: land: GH-5: resume pid 4242 not registered after {REGISTER_WAIT_S:g} s"
    ]
    assert ports.documents.load("GH-5")["landing"][-1]["resume_spawns"] == 1


def test_a_resume_that_exited_is_a_failed_start_that_carries_its_reason(tmp_path):
    ports = _on_disk(tmp_path)
    context = _Spawning(
        ports, _Resumer(4242), await_resume=lambda t: ResumeStart("exited", "refused: busy")
    )

    with pytest.raises(landing_sync.ResumeNotStarted, match="refused: busy") as raised:
        landing_sync.spawn_and_mark(context, lambda: "2026-10-14T12:00:00+00:00")

    landing_sync.put_mark_back(ports, "GH-5", raised.value)
    assert "resume_spawns" not in ports.documents.load("GH-5")["landing"][-1]


def test_a_wait_that_raises_propagates_and_leaves_the_mark_written(tmp_path):
    ports = _on_disk(tmp_path)

    def boom(task_id: str) -> ResumeStart:
        raise OSError("registry unreadable")

    context = _Spawning(ports, _Resumer(4242), await_resume=boom)
    with pytest.raises(OSError, match="registry unreadable"):
        landing_sync.spawn_and_mark(context, lambda: "2026-10-14T12:00:00+00:00")

    [entry] = ports.documents.load("GH-5")["landing"]
    assert entry["resume_spawns"] == 1
    assert entry["resume_spawned_at"] == "2026-10-14T12:00:00+00:00"


def test_the_mark_is_written_before_the_wait_starts(tmp_path):
    ports = _on_disk(tmp_path)
    seen: list[object] = []

    def look(task_id: str) -> ResumeStart:
        seen.append(ports.documents.load("GH-5")["landing"][-1].get("resume_spawns"))
        return ResumeStart("registered")

    landing_sync.spawn_and_mark(_Spawning(ports, _Resumer(4242), await_resume=look))

    assert seen == [1]


def test_with_no_pid_there_is_no_wait(tmp_path):
    ports = _on_disk(tmp_path)
    waited: list[str] = []

    def wait(task_id: str) -> ResumeStart:
        waited.append(task_id)
        return ResumeStart("registered")

    context = _Spawning(ports, _Resumer(None), await_resume=wait)

    with pytest.raises(landing_sync.ResumeNotStarted):
        landing_sync.spawn_and_mark(context)
    assert waited == []


def _foreign_head():
    ports = _ports(5)
    ports.tracker.head_oid = FOREIGN
    return ports


def _conflicting():
    ports = _ports(
        5,
        checks=False,
        merge_checks={"head": HEAD, "master": MASTER, "passed": False, "failed_step": "conflict"},
    )
    ports.workspace.upstream_merges[MASTER] = UpstreamMerge(False, ("shared.py",), HEAD)
    return ports


@pytest.mark.parametrize(
    ("reopening", "step"),
    [(_foreign_head, "re_review"), (_conflicting, "sync_master")],
    ids=["re_review", "sync_master"],
)
def test_a_reopening_spawns_its_resume_with_the_task_lock_free(tmp_path, reopening, step):
    ports = reopening()
    world = _World(ports, tmp_path)
    world.locks = FilesystemRunLock(tmp_path / "runs")
    at_spawn: list[tuple[str | None, object]] = []

    def resume(number: int) -> int:
        entry = _document(ports)["landing"][-1]
        at_spawn.append((world.locks.refusal(f"GH-{number}"), entry.get("resume_spawns")))
        return 777

    world.resume = resume

    world.tick()

    assert [r.step for r in world.landed] == [step]
    assert at_spawn == [(None, 1)]


def test_the_land_has_let_go_of_the_task_lock_when_it_starts_waiting_for_its_resume(tmp_path):
    """The resume's `--detach` refuses a task whose lock a live pid holds, so the land must
    not hold it while it waits for that resume to register."""
    ports = _ports(5)
    ports.tracker.head_oid = FOREIGN
    world = _World(ports, tmp_path)
    world.locks = FilesystemRunLock(tmp_path / "runs")
    held_during_wait: list[str | None] = []

    def wait(task_id: str) -> ResumeStart:
        held_during_wait.append(world.locks.refusal(task_id))
        return ResumeStart("registered")

    world.await_resume = wait

    world.tick()

    assert world.resumed == [5]
    assert held_during_wait == [None]


def _land_waiting(ports, tmp_path, resume, state, detail=""):
    return landing.land(
        "GH-5",
        _cfg(tmp_path),
        ports,
        FilesystemRunLock(tmp_path / "runs"),
        Upstream("origin/master", MASTER, None),
        frozenset(),
        lambda line: None,
        clock=lambda: "2026-10-14T00:00:00+00:00",
        live=LIVE,
        resume=resume,
        await_resume=lambda task_id: ResumeStart(state, detail),
        turn="head",
    )


@pytest.mark.parametrize(
    ("reopening", "step"),
    [(_foreign_head, "re_review"), (_conflicting, "sync_master")],
    ids=["re_review", "sync_master"],
)
def test_a_registered_resume_is_dispatched(tmp_path, reopening, step):
    result = _land_waiting(reopening(), tmp_path, _Resumer(777), "registered")

    assert (result.kind, result.step) == ("dispatched", step)


def test_a_resume_that_exited_is_stopped_with_its_reason_and_the_next_land_spawns_it(tmp_path):
    ports, resumer = _foreign_head(), _Resumer(777)

    result = _land_waiting(ports, tmp_path, resumer, "exited", "refused: busy")

    assert (result.kind, result.reason) == ("stopped", "resume_not_started: refused: busy")
    assert "resume_spawns" not in _document(ports)["landing"][-1]
    assert FilesystemRunLock(tmp_path / "runs").read("GH-5") is None
    assert _land_waiting(ports, tmp_path, resumer, "registered").kind == "dispatched"
    assert resumer.numbers == [5, 5]


def test_an_unregistered_live_resume_keeps_its_mark_and_is_not_spawned_twice(tmp_path):
    ports, resumer = _foreign_head(), _Resumer(777)

    result = _land_waiting(ports, tmp_path, resumer, "pending", "pid 777, log x.log")

    assert (result.kind, result.reason) == (
        "stopped",
        "resume_not_registered: pid 777, log x.log",
    )
    marked = _document(ports)["landing"][-1]
    assert marked["resume_spawns"] == 1
    assert FilesystemRunLock(tmp_path / "runs").read("GH-5") is None
    _land_waiting(ports, tmp_path, resumer, "registered")  # inside the grace
    assert resumer.numbers == [5]
    assert _document(ports)["landing"][-1] == marked


def test_a_land_whose_wait_fails_still_leaves_no_lock_behind(tmp_path):
    ports = _ports(5)
    ports.tracker.head_oid = FOREIGN
    world = _World(ports, tmp_path)
    world.locks = FilesystemRunLock(tmp_path / "runs")

    def boom(task_id: str) -> ResumeStart:
        raise OSError("registry unreadable")

    world.await_resume = boom

    try:
        world.tick()
    except OSError:
        pass  # whether the land lets it out or records it is not this test's business

    assert world.locks.read("GH-5") is None


def test_the_conflict_reason_is_what_it_was_without_docs_and_regenerates_with_them():
    docs = Docs(generate="make docs", paths=("docs/architecture/generated/**",))
    plain = landing_sync._conflict_reason(["a.md"], "abc123")
    assert landing_sync._conflict_reason(["a.md"], "abc123", None) == plain
    assert plain.endswith("commit the merge.")
    declared = landing_sync._conflict_reason(["a.md"], "abc123", docs)
    assert declared == plain + conflict_line(docs)
    assert "do not merge them by hand" in declared
    assert "run `make docs` and commit its output" in declared


# ---- one computer of scope (GH-976) ------------------------------------------------------

OWNED_HUNK = "diff --git a/docs/gen/a.md b/docs/gen/a.md\n+| row |"


def test_a_settled_docs_conflict_is_carried_regenerated_and_pushed(tmp_path):
    ports, world = _behind(tmp_path)
    docs = Docs("make docs", ("docs/gen/**",), mode="validate")
    ports.stack.declared_docs = docs
    ports.workspace.upstream_merges[MASTER] = UpstreamMerge(False, ("docs/gen/a.md",), NEW)
    ports.workspace.full_head = lambda path: NEW  # the concluded merge commit
    ports.workspace.ancestors.add(MASTER)  # a settled merge holds master
    ports.workspace.ancestries[("e" * 40, "e" * 40)] = "same"  # master's merge-base on both sides
    ports.workspace.merge_bases = {(NEW, MASTER): "e" * 40, (MASTER, MASTER): "e" * 40}
    ports.workspace.merge_resolutions = {NEW: OWNED_HUNK}

    world.tick()

    assert ports.workspace.settle_owned_calls  # settled from master's side, no Developer
    assert world.resumed == []
    [scope] = _document(ports)["review_scopes"]
    assert (scope["scope"], scope["cause"], scope["base"]) == ("carried", "regenerated", HEAD)
    assert _unit(ports)["reviewed_head"] == NEW
    assert ports.workspace.pushed


# ---- the verifiers' remit over a carried head (GH-1229, part 7) --------------------------

PRODUCT_HUNK = "diff --git a/docs/product/a.md b/docs/product/a.md\n+| row |"
UI_FEATURE = {"type": "feature", "flags": {"touches_ui": True}}
CONTRADICTING = [
    {"unit": "only", "head": HEAD, "base": None, "scope": "full", "cause": "first", "at": "t"}
]


def _regenerating_product_docs(tmp_path, under: str = "docs/product", **document):
    """`_behind`, with a settled conflict in `<under>/a.md` that is under `docs.paths`: a
    `carried` / `regenerated` verdict that touches `<under>/` (`docs/product/` by default)."""
    ports, world = _behind(tmp_path, **document)
    ports.stack.declared_docs = Docs("make docs", (f"{under}/**",), mode="validate")
    ports.workspace.upstream_merges[MASTER] = UpstreamMerge(False, (f"{under}/a.md",), NEW)
    ports.workspace.full_head = lambda path: NEW
    ports.workspace.ancestors.add(MASTER)
    ports.workspace.ancestries[("e" * 40, "e" * 40)] = "same"
    ports.workspace.merge_bases = {(NEW, MASTER): "e" * 40, (MASTER, MASTER): "e" * 40}
    ports.workspace.merge_resolutions = {NEW: PRODUCT_HUNK.replace("docs/product", under)}
    return ports, world


def test_a_regeneration_under_the_capability_dir_is_not_carried_when_pm_validates(tmp_path):
    ports, world = _regenerating_product_docs(tmp_path, **UI_FEATURE)

    world.tick()

    unit = _unit(ports)
    assert unit["reviewed_head"] == HEAD  # not moved: the result goes to review as it is
    assert "reviewed_head_carried_from" not in unit
    assert not _document(ports).get("review_scopes")
    assert not ports.workspace.pushed
    assert world.resumed == [5]  # the review of the result as it is, the resolution branch


def test_the_same_regeneration_on_a_platform_enhancement_is_carried_as_today(tmp_path):
    ports, world = _regenerating_product_docs(tmp_path, type="platform_enhancement")

    world.tick()

    [scope] = _document(ports)["review_scopes"]
    assert (scope["scope"], scope["cause"]) == ("carried", "regenerated")
    assert _unit(ports)["reviewed_head"] == NEW
    assert ports.workspace.pushed
    assert world.resumed == []


def test_a_feature_whose_regeneration_stays_outside_the_capability_dir_still_carries(tmp_path):
    ports, world = _regenerating_product_docs(tmp_path, under="docs/other", **UI_FEATURE)

    world.tick()

    assert _unit(ports)["reviewed_head"] == NEW
    assert world.resumed == []


def test_a_recorded_review_scopes_row_changes_nothing_about_the_carry(tmp_path):
    refused, refusing = _regenerating_product_docs(
        tmp_path / "a", review_scopes=[{**CONTRADICTING[0], "scope": "carried"}], **UI_FEATURE
    )
    refusing.tick()
    assert _unit(refused)["reviewed_head"] == HEAD and refusing.resumed == [5]

    carried, carrying = _regenerating_product_docs(
        tmp_path / "b", review_scopes=CONTRADICTING, type="platform_enhancement"
    )
    carrying.tick()
    assert _unit(carried)["reviewed_head"] == NEW and carrying.resumed == []


def test_a_merge_the_sync_did_not_make_from_master_is_not_carried_and_not_pushed(tmp_path):
    ports, world = _behind(tmp_path)
    _chain(ports, parents=(HEAD, FOREIGN))  # `_bring_in`'s merge brought something else

    world.tick()

    assert _unit(ports)["reviewed_head"] == HEAD
    assert not _document(ports).get("review_scopes")
    assert not ports.workspace.pushed
    assert world.resumed == [5]


def test_a_git_error_reading_the_scope_is_not_carried_and_not_pushed(tmp_path):
    ports, world = _behind(tmp_path)
    ports.workspace.first_parent_error = "git log failed: scripted"

    world.tick()

    assert _unit(ports)["reviewed_head"] == HEAD
    assert not _document(ports).get("review_scopes")
    assert not ports.workspace.pushed


# ---- the spec carry gate (GH-594, part 4b-3b) --------------------------------------------


def _behind_with_spec(tmp_path, reader):
    """`_behind` for a delivery under a spec, read through `reader`."""
    ports, _ = _behind(tmp_path, spec=SPEC)
    ports = replace(ports, spec_reader=reader)
    return ports, _World(ports, tmp_path)


def test_a_sync_whose_spec_changed_at_the_new_head_carries_nothing(tmp_path):
    ports, world = _behind_with_spec(tmp_path, SpecAt(lambda commit: commit == NEW))
    _diffs(ports, merged=("upstream.py",), own=("feature.py",))

    world.tick()

    unit = _unit(ports)
    assert unit["reviewed_head"] == HEAD
    assert "reviewed_head_carried_from" not in unit
    assert not _document(ports).get("review_scopes")
    assert ports.workspace.pushed  # master was merged and the branch pushed all the same
    [entry] = _document(ports)["landing"]
    assert entry["resolved_at"]
    assert any(
        f"master synced, pushed {NEW} (spec changed, review not carried)" in line
        for line in world.lines
    )
    assert not any("verdict carried" in line for line in world.lines)


def test_a_sync_whose_upstream_changed_only_the_spec_carries_nothing(tmp_path):
    ports, world = _behind_with_spec(tmp_path, SpecAt(lambda commit: commit == NEW))
    _diffs(ports, merged=("docs/specs/a.md",), own=("feature.py",))

    world.tick()

    assert _unit(ports)["reviewed_head"] == HEAD
    assert not _document(ports).get("review_scopes")


def test_a_sync_whose_spec_is_intact_at_the_new_head_still_carries(tmp_path):
    reader = SpecAt()
    ports, world = _behind_with_spec(tmp_path, reader)
    _diffs(ports, merged=("upstream.py",), own=("feature.py",))

    world.tick()

    assert _unit(ports)["reviewed_head"] == NEW
    assert [scope["scope"] for scope in _document(ports)["review_scopes"]] == ["carried"]
    assert any((NEW, "docs/specs/a.md") == call for call in reader.calls)


def test_a_sync_without_a_spec_never_reads_one(tmp_path):
    ports, _ = _behind(tmp_path)
    ports = replace(ports, spec_reader=NeverRead())
    world = _World(ports, tmp_path)
    _diffs(ports, merged=("upstream.py",), own=("feature.py",))

    world.tick()

    assert _unit(ports)["reviewed_head"] == NEW


def test_the_sync_carry_asks_the_gate_with_the_spec_of_the_state(tmp_path, monkeypatch):
    seen = spy_intact_at(monkeypatch)
    ports, world = _behind_with_spec(tmp_path, SpecAt())
    _diffs(ports, merged=("upstream.py",), own=("feature.py",))

    world.tick()

    assert seen == [True]


def _renumber_with_spec(tmp_path, reader, *, extra=()):
    ports, head = _renumber_world(tmp_path, extra=extra)
    ports = replace(ports, spec_reader=reader)
    ports.documents.save({**ports.documents.load("GH-5"), "spec": SPEC})
    return ports, head


def _renumber_land(tmp_path, ports) -> list[str]:
    lines: list[str] = []
    landing.land(
        "GH-5",
        _cfg(tmp_path),
        ports,
        _HeldLocks(),
        Upstream("origin/master", ports.workspace.master_sha, None),
        frozenset(),
        lines.append,
        clock=lambda: "2026-10-14T00:00:00+00:00",
        live=frozenset({"renumber"}),
        turn="head",
    )
    return lines


def test_a_renumber_whose_spec_changed_at_the_new_head_is_not_carried(tmp_path):
    ports, head = _renumber_with_spec(tmp_path, SpecAt(lambda commit: True))
    lines = _renumber_land(tmp_path, ports)

    document = ports.documents.load("GH-5")
    new = ports.workspace.branch_commits[-1].sha
    assert new != head
    assert document["subtasks"]["only"]["reviewed_head"] == head
    assert "reviewed_head_carried_from" not in document["subtasks"]["only"]
    assert not document.get("review_scopes")
    assert document["adr_renumbered"][-1]["carried"] is False
    assert any(f"pushed {new} (spec changed, review not carried)" in line for line in lines)


def test_a_renumber_whose_spec_is_intact_is_still_carried(tmp_path):
    ports, head = _renumber_with_spec(tmp_path, SpecAt())

    lines = _renumber_land(tmp_path, ports)

    document = ports.documents.load("GH-5")
    new = ports.workspace.branch_commits[-1].sha
    assert document["subtasks"]["only"]["reviewed_head"] == new
    assert document["adr_renumbered"][-1]["carried"] is True
    assert [scope["scope"] for scope in document["review_scopes"]] == ["carried"]
    assert not any("review not carried" in line for line in lines)


def test_a_renumber_without_a_spec_never_reads_one(tmp_path):
    ports, _ = _renumber_world(tmp_path)
    ports = replace(ports, spec_reader=NeverRead())

    _renumber_land(tmp_path, ports)

    assert ports.documents.load("GH-5")["adr_renumbered"][-1]["carried"] is True


def test_the_renumber_carry_asks_the_gate_with_the_spec_of_the_state(tmp_path, monkeypatch):
    seen = spy_intact_at(monkeypatch)
    ports, _ = _renumber_with_spec(tmp_path, SpecAt())

    _renumber_land(tmp_path, ports)

    assert seen == [True]


def test_a_dated_rename_whose_spec_changed_at_the_new_head_is_not_carried(tmp_path):
    ports, head, _ = _dated_world(tmp_path)
    ports = replace(ports, spec_reader=SpecAt(lambda commit: True))
    ports.documents.save({**ports.documents.load("GH-5"), "spec": SPEC})
    lines: list[str] = []

    landing.land(
        "GH-5",
        _cfg(tmp_path),
        ports,
        _HeldLocks(),
        Upstream("origin/master", ports.workspace.master_sha, None),
        frozenset(),
        lines.append,
        clock=lambda: "2026-11-12T00:00:00+00:00",
        live=frozenset({"renumber"}),
        turn="head",
    )

    document = ports.documents.load("GH-5")
    assert document["subtasks"]["only"]["reviewed_head"] == head
    assert not document.get("review_scopes")
    assert document["adr_renumbered"][-1]["carried"] is False
    assert any("(spec changed, review not carried)" in line for line in lines)


# ---- GH-1401: a carry under a drawing record that does not settle -------------------------

DRAWN = Design(
    prototype="docs/design",
    entry="home.png",
    sample_app="run app",
    compare="uv run compare",
    captures=(Capture(image="docs/design/home.png", screen="Home", paths=("web/home*",)),),
)
EMPTY_RECORD = {"head": HEAD, "rows": [], "open": 0}
ROWS_RECORD = {
    "head": HEAD,
    "rows": [{"subject": "Home", "ref": "home.png", "verdict": "matches"}],
    "open": 0,
}
DRAWING = "(drawing record does not settle, review not carried)"


def _behind_drawn(tmp_path, record, touched=("upstream.py",)):
    ports, world = _behind(tmp_path, **({"drawing_checks": record} if record else {}))
    ports.stack.declared_design = DRAWN
    ports.workspace.touched_by[(MASTER, NEW)] = touched
    _diffs(ports, merged=("upstream.py",), own=("feature.py",))
    return ports, world


def _refused(ports, world) -> None:
    unit = _unit(ports)
    assert unit["reviewed_head"] == HEAD
    assert "reviewed_head_carried_from" not in unit
    assert not _document(ports).get("review_scopes")
    assert ports.workspace.pushed  # master was merged and the branch pushed all the same
    [entry] = _document(ports)["landing"]
    assert entry["resolved_at"]
    assert entry["carry_refused"] == "drawing"
    assert any(f"master synced, pushed {NEW} {DRAWING}" in line for line in world.lines)
    assert not any("verdict carried" in line for line in world.lines)


def test_a_sync_without_a_drawing_record_carries_and_reads_no_screens(tmp_path):
    ports, world = _behind_drawn(tmp_path, None)

    world.tick()

    assert _unit(ports)["reviewed_head"] == NEW
    assert ports.workspace.touched_reads == []
    assert "carry_refused" not in _document(ports)["landing"][0]


def test_a_sync_under_an_empty_record_whose_head_owes_no_screen_carries(tmp_path):
    ports, world = _behind_drawn(tmp_path, EMPTY_RECORD)

    world.tick()

    assert _unit(ports)["reviewed_head"] == NEW
    assert ports.workspace.touched_reads == [(MASTER, NEW)]  # read on the published head


def test_a_sync_under_an_empty_record_whose_head_owes_a_screen_is_not_carried(tmp_path):
    ports, world = _behind_drawn(tmp_path, EMPTY_RECORD, touched=("web/home.tsx",))

    world.tick()

    _refused(ports, world)


def test_a_sync_under_an_empty_record_whose_screens_cannot_be_read_is_not_carried(tmp_path):
    ports, world = _behind_drawn(tmp_path, EMPTY_RECORD)
    ports.workspace.touched_error = "scripted"

    world.tick()

    _refused(ports, world)


def test_a_sync_under_a_record_with_rows_is_not_carried_and_reads_nothing(tmp_path):
    ports, world = _behind_drawn(tmp_path, ROWS_RECORD)

    world.tick()

    _refused(ports, world)
    assert ports.workspace.touched_reads == []


def test_a_refused_sync_carry_makes_the_next_landing_step_a_re_review(tmp_path):
    ports, world = _behind_drawn(tmp_path, EMPTY_RECORD, touched=("web/home.tsx",))
    world.tick()
    ports.tracker.head_oid = NEW
    world.landed.clear()

    world.tick()

    assert [r.step for r in world.landed] == ["re_review"]
    assert world.merged == []


def test_a_failed_push_returns_delivered_once_with_no_read_and_no_row(tmp_path):
    ports, world = _behind_drawn(tmp_path, EMPTY_RECORD, touched=("web/home.tsx",))
    ports.workspace.push_failures = 1

    world.tick()

    assert ports.workspace.touched_reads == []
    assert _unit(ports)["reviewed_head"] == HEAD
    assert not _document(ports).get("review_scopes")
    assert not any("master synced" in line for line in world.lines)


def test_a_drawing_refused_renumber_carries_nothing_and_says_why(tmp_path):
    ports, head = _renumber_world(tmp_path)
    ports.documents.save({**ports.documents.load("GH-5"), "drawing_checks": ROWS_RECORD})

    lines = _renumber_land(tmp_path, ports)

    document = ports.documents.load("GH-5")
    new = ports.workspace.branch_commits[-1].sha
    assert document["subtasks"]["only"]["reviewed_head"] == head
    assert not document.get("review_scopes")
    assert document["adr_renumbered"][-1]["carry_refused"] == "drawing"
    assert document["landing"][-1]["carry_refused"] == "drawing"
    assert any(f"pushed {new} {DRAWING}" in line for line in lines)


def test_an_empty_covering_record_still_lets_a_renumber_carry(tmp_path):
    ports, _ = _renumber_world(tmp_path)
    ports.documents.save({**ports.documents.load("GH-5"), "drawing_checks": EMPTY_RECORD})

    _renumber_land(tmp_path, ports)

    document = ports.documents.load("GH-5")
    assert document["adr_renumbered"][-1]["carried"] is True
    assert "carry_refused" not in document["adr_renumbered"][-1]


def test_a_drawing_refused_dated_rename_carries_nothing_and_says_why(tmp_path):
    ports, head, _ = _dated_world(tmp_path)
    ports.documents.save({**ports.documents.load("GH-5"), "drawing_checks": ROWS_RECORD})
    lines: list[str] = []

    landing.land(
        "GH-5",
        _cfg(tmp_path),
        ports,
        _HeldLocks(),
        Upstream("origin/master", ports.workspace.master_sha, None),
        frozenset(),
        lines.append,
        clock=lambda: "2026-11-12T00:00:00+00:00",
        live=frozenset({"renumber"}),
        turn="head",
    )

    document = ports.documents.load("GH-5")
    assert document["subtasks"]["only"]["reviewed_head"] == head
    assert not document.get("review_scopes")
    assert document["adr_renumbered"][-1]["carry_refused"] == "drawing"
    assert any(DRAWING in line for line in lines)


def test_a_repeated_drawing_refusal_ends_at_the_passes_ceiling_not_in_a_loop(tmp_path):
    ports, world = _behind_drawn(tmp_path, EMPTY_RECORD, touched=("web/home.tsx",))
    spent = [
        {"head": str(i) * 40, "step": "re_review", "at": "2026-10-13T00:00:00+00:00"}
        | {"resolved_at": "2026-10-13T01:00:00+00:00"}
        for i in range(landing_rules.LANDING_PASSES_MAX)
    ]
    ports.documents.save({**_document(ports), "landing": spent})
    world.tick()
    assert _document(ports)["landing"][-1]["carry_refused"] == "drawing"
    assert _unit(ports)["reviewed_head"] == HEAD
    assert not _document(ports).get("review_scopes")
    ports.tracker.head_oid = NEW
    world.landed.clear()

    out = world.tick()

    # The passes ceiling ends it: no re_review is spent, nothing merges (a carried head would
    # have merged), and the round leaves the unreviewed head to the human.
    assert world.landed == []
    assert world.merged == []
    assert world.resumed == []
    assert out == ["agentic: poll: auto-merge #5 -> left to the human: head_not_reviewed"]
    steps = [e.get("step") for e in _document(ports)["landing"]]
    assert steps.count("re_review") == landing_rules.LANDING_PASSES_MAX
    assert _unit(ports)["reviewed_head"] == HEAD


def test_an_empty_covering_record_still_lets_a_dated_rename_carry(tmp_path):
    ports, _, _ = _dated_world(tmp_path)
    ports.documents.save({**ports.documents.load("GH-5"), "drawing_checks": EMPTY_RECORD})

    landing.land(
        "GH-5",
        _cfg(tmp_path),
        ports,
        _HeldLocks(),
        Upstream("origin/master", ports.workspace.master_sha, None),
        frozenset(),
        lambda line: None,
        clock=lambda: "2026-11-12T00:00:00+00:00",
        live=frozenset({"renumber"}),
        turn="head",
    )

    document = ports.documents.load("GH-5")
    assert document["adr_renumbered"][-1]["carried"] is True
    assert "carry_refused" not in document["adr_renumbered"][-1]
    assert [scope["scope"] for scope in document["review_scopes"]] == ["carried"]


def _unsettled_world(tmp_path, **document):
    """`_regenerating_product_docs` with a `regenerate_master` entry open on `HEAD` for `MASTER` and
    its `mechanical` row naming `NEW`, the pushed regeneration, as the pull request's head."""
    opened = {
        "head": HEAD,
        "step": "regenerate_master",
        "refusal": "merge_conflict",
        "upstream": MASTER,
        "at": "2026-10-13T00:00:00+00:00",
    }
    row = {"at": "t", "upstream": MASTER, "mode": "mechanical", "cause": "regenerated"}
    ports, world = _regenerating_product_docs(
        tmp_path, landing=[opened], reintegrations=[{**row, "regeneration": NEW}], **document
    )
    ports.tracker.head_oid = NEW
    return ports, world


CARRIED = {"type": "platform_enhancement"}
SETTLED_AT = "2026-10-14T00:00:00+00:00"
OWED = datetime.fromisoformat(SETTLED_AT)


def _settling(ports, world, tmp_path) -> LandingContext:
    return LandingContext(
        "GH-5",
        _cfg(tmp_path),
        ports,
        LandingStep("regenerate_master", "merge_conflict"),
        HEAD,
        Upstream("origin/master", MASTER, None),
        cast(MergeFacts, SimpleNamespace(pr_head=HEAD)),
        world.lines.append,
        resume=world.resume,
    )


def _recovering(ports, world, tmp_path) -> landing.LandResult:
    return landing.land(
        "GH-5",
        _cfg(tmp_path),
        ports,
        world.locks,
        Upstream("origin/master", MASTER, None),
        frozenset(),
        world.lines.append,
        clock=lambda: SETTLED_AT,
        live=LIVE | {"regenerate_master"},
        resume=world.resume,
        turn="head",
    )


def test_settle_regeneration_carries_the_verdict_and_resolves_in_one_write(tmp_path):
    ports, world = _unsettled_world(tmp_path, **CARRIED)
    saved = len(ports.documents.saved)

    landing_sync.settle_regeneration(_settling(ports, world, tmp_path), _document(ports), NEW)

    assert len(ports.documents.saved) == saved + 1  # subtasks, scopes and landing: one save
    [entry] = _document(ports)["landing"]
    assert entry["resolved_at"] and "regeneration_settled" not in entry
    assert _unit(ports)["status"] == "approved" and _unit(ports)["reviewed_head"] == NEW
    [scope] = _document(ports)["review_scopes"]
    assert (scope["scope"], scope["cause"]) == ("carried", "regenerated")
    assert world.resumed == [] and not landing_rules.resume_owed(_document(ports), OWED)


def test_settle_regeneration_reopens_an_uncarried_scope_for_the_resume_it_owes(tmp_path):
    ports, world = _unsettled_world(tmp_path, **UI_FEATURE)  # the capability dir: not carried
    context = _settling(ports, world, tmp_path)
    saved = len(ports.documents.saved)

    landing_sync.settle_regeneration(context, _document(ports), NEW)

    assert len(ports.documents.saved) == saved + 1
    document = _document(ports)
    [entry] = document["landing"]  # no `re_review`, and the entry stays open and marked
    assert (entry["step"], entry["regeneration_settled"]) == ("regenerate_master", NEW)
    assert "resolved_at" not in entry and "closed_at" not in entry
    assert _unit(ports)["status"] == "delivered" and _unit(ports)["reviewed_head"] == HEAD
    assert not document.get("review_scopes")
    assert landing_rules.entry_of(entry)["regeneration_settled"] == NEW  # a rewrite keeps it
    assert world.resumed == []  # the step spawns nothing ...
    assert landing_rules.resume_owed(document, OWED) is True  # ... the poller's _recover will
    landing_sync.spawn_and_mark(context, clock=lambda: SETTLED_AT)
    assert world.resumed == [5]
    assert not landing_rules.resume_owed(_document(ports), OWED)  # within the grace


@pytest.mark.parametrize("document", [CARRIED, UI_FEATURE], ids=["carried", "not carried"])
def test_the_fresh_path_and_the_recovery_of_a_cut_one_save_the_same_patch(tmp_path, document):
    fresh, fresh_world = _unsettled_world(tmp_path / "a", **document)
    cut, cut_world = _unsettled_world(tmp_path / "b", **document)

    landing_sync.settle_regeneration(_settling(fresh, fresh_world, tmp_path), _document(fresh), NEW)
    result = _recovering(cut, cut_world, tmp_path)

    assert (result.kind, result.step) == ("dispatched", "regenerate_master")

    def patch(ports):
        state = _document(ports)
        entries = [{k: v for k, v in e.items() if k != "resolved_at"} for e in state["landing"]]
        return state["subtasks"], state.get("review_scopes"), entries, state["status"]

    assert patch(fresh) == patch(cut)
    assert cut_world.resumed == []  # recovery spawned nothing in the settling turn


def test_unsettled_regeneration_settles_before_recover(tmp_path):
    """GH-1273: an open `regenerate_master` whose regeneration is the head is settled before the
    recovery would spawn the resume a delivered unit owes; nothing else runs that turn."""
    opened = {
        "head": "e" * 40,
        "step": "regenerate_master",
        "refusal": "merge_conflict",
        "upstream": MASTER,
        "at": "2026-10-13T00:00:00+00:00",
    }
    row = {"at": "t", "upstream": MASTER, "mode": "mechanical", "cause": "regenerated"}
    ports = _ports(
        5,
        checks=False,
        landing=[opened],
        reintegrations=[{**row, "regeneration": HEAD}],
    )
    document = _document(ports)
    unit = {**document["subtasks"]["only"], "status": "delivered", "reviewed_head": "e" * 40}
    ports.documents.save({**document, "subtasks": {"only": unit}})
    world = _World(ports, tmp_path)
    assert (
        landing_rules.resume_owed(
            _document(ports), datetime.fromisoformat("2026-10-14T00:00:00+00:00")
        )
        is True
    )

    result = landing.land(
        "GH-5",
        _cfg(tmp_path),
        ports,
        world.locks,
        Upstream("origin/master", MASTER, None),
        frozenset(),
        world.lines.append,
        clock=lambda: "2026-10-14T00:00:00+00:00",
        live=LIVE | {"regenerate_master"},
        resume=world.resume,
        turn="head",
    )

    assert (result.kind, result.step) == ("dispatched", "regenerate_master")
    assert world.resumed == []  # recovery did not run: no spawn in the settling turn
    [entry] = _document(ports)["landing"]
    assert entry["regeneration_settled"] == HEAD and "resolved_at" not in entry
    assert _unit(ports)["status"] == "delivered" and _unit(ports)["reviewed_head"] == "e" * 40
    assert landing_rules.resume_owed(
        _document(ports), datetime.fromisoformat("2026-10-14T00:00:00+00:00")
    )  # the entry stays open: the next turn's recovery relaunches the unit

    again = landing.land(
        "GH-5",
        _cfg(tmp_path),
        ports,
        world.locks,
        Upstream("origin/master", MASTER, None),
        frozenset(),
        world.lines.append,
        clock=lambda: "2026-10-14T00:00:00+00:00",
        live=LIVE | {"regenerate_master"},
        resume=world.resume,
        turn="head",
    )

    assert world.resumed == [5]  # the recovery's respawn, not a second settling
    assert again.kind == "dispatched"
    assert _document(ports)["landing"][0]["resume_spawns"] == 1
