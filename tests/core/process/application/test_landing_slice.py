"""GH-297, subtask `slice-executor`: `land_slice` through the landing tick over fake
Workspace and Tracker, reproducing GH-53 (three approved units, the sync budget spent)."""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from agentic.core.process.adapters.github.tracker import pull_request_number
from agentic.core.process.application import landing, landing_plan, landing_slice
from agentic.core.process.application.ports import (
    LiveDocument,
    LiveSnapshot,
    RawResult,
    TrackerTurnRefused,
    Upstream,
)
from agentic.core.process.domain import ci, landing_order
from agentic.core.process.domain import landing as landing_rules
from agentic.core.process.domain.ci import CiCheck, CiReport
from agentic.core.process.domain.document import Summary
from agentic.core.process.domain.landing_batch import MergeBatch
from agentic.core.process.domain.presubmit import ApiBreakLine
from agentic.core.process.domain.task import PullRequest
from tests.core.process.application.landing_batch_doubles import a_record, snapshot, store
from tests.core.process.application.test_batch_cover import BrokenDocuments
from tests.core.process.application.test_landing_batch_facts import _merge_facts
from tests.core.process.application.test_poll import _cfg
from tests.core.process.application.test_poll_merge import HEAD, MASTER, URL, _HeldLocks, _ports
from tests.fakes import FakeLauncher, FakeReaper, MemoryWorkspace, ScriptedRunner

SLICE_URL = URL.format(9)
SLICE_HEAD = "5" * 40
HEADS = {"a": "1" * 40, "b": "2" * 40, "c": "3" * 40}
NOW = "2026-10-22T00:00:00+00:00"


class _Paths(MemoryWorkspace):
    """`changed_paths` per `(base, head)`: master's changes since a unit's head are
    `moved`, a unit's own are `own[unit]`."""

    def __init__(self) -> None:
        super().__init__()
        self.moved: tuple[str, ...] = ("other.py",)
        self.own: dict[str, tuple[str, ...]] = {
            "1" * 40: ("a.py",),
            "2" * 40: ("b.py",),
            "3" * 40: ("c.py",),
        }

    def changed_paths(self, base: str, head: str) -> tuple[str, ...]:
        if head == MASTER:
            return self.moved
        return self.own.get(head, ())


def _world(integration: frozenset[str], runner: ScriptedRunner | None = None):
    ports = _ports(5, checks=False, merge_attempts={"head": HEAD, "count": 3})
    workspace = _Paths()
    workspace.upstream_answer = Upstream("origin/master", MASTER, None)
    workspace.conflict_answers[(HEAD, MASTER)] = False
    workspace.integration_work = integration
    workspace.ancestors_by_ref[SLICE_HEAD] = {HEADS["a"], HEADS["b"]}
    workspace.ancestors_by_ref[MASTER] = set()
    ports = dataclasses.replace(ports, workspace=workspace)
    if runner is not None:
        ports = dataclasses.replace(ports, runner=runner)
    ports.tracker.url = SLICE_URL
    ports.tracker.prs[SLICE_URL] = PullRequest(
        state="OPEN",
        created_at="2026-10-22T00:00:00Z",
        merged_at=None,
        commits=(),
        head_oid=SLICE_HEAD,
    )
    document = ports.documents.load("GH-5") or {}
    ports.documents.save(
        {
            **document,
            "title": "t",
            "description": "d",
            "subtasks": {
                name: {"id": name, "status": "approved", "reviewed_head": head, "depends_on": []}
                for name, head in HEADS.items()
            }
            | {
                "integration": {
                    "id": "integration",
                    "status": "approved",
                    "reviewed_head": HEAD,
                    "depends_on": list(HEADS),
                }
            },
            "landing": [
                {
                    "head": f"{i}" * 40,
                    "step": "sync_master",
                    "refusal": "attempts_exhausted",
                    "resolved_at": "x",
                    "upstream": MASTER,
                }
                for i in range(6)
            ],
        }
    )
    return ports


def _land(ports, launcher=None, *, at: str = NOW):
    return landing.land(
        "GH-5",
        _cfg(Path("/nonexistent")),
        ports,
        _HeldLocks(),
        Upstream("origin/master", MASTER, None),
        frozenset(),
        lambda line: None,
        clock=lambda: at,
        launcher=launcher,
        resume=lambda number: 777,
        turn="head",
    )


def _doc(ports):
    return ports.documents.load("GH-5") or {}


def test_gh53_disjoint_paths_land_a_slice_then_the_main_pr_syncs_and_does_not_restart():
    ports = _world(frozenset({"integration.py"}))
    launcher = FakeLauncher()

    first = _land(ports, launcher)

    assert (first.kind, first.step) == ("dispatched", "land_slice")
    doc = _doc(ports)
    assert ports.tracker.merge_calls == [(SLICE_URL, SLICE_HEAD)]
    assert ports.tracker.closes_issue_calls == [False]
    assert doc["pull_request"] == URL.format(5)
    assert [s["units"] for s in doc["landed_slices"]] == [["a", "b"]]
    entry = doc["landing"][-1]
    assert entry["step"] == "land_slice" and entry["slice_units"] == ["a", "b"]
    assert entry["slice_pull_request"] == SLICE_URL and entry["resolved_at"]
    assert ports.workspace.slice_builds[0][3] == "agentic/GH-5.slice-1"
    assert launcher.spawned == []  # no restart

    ports.workspace.ancestors_by_ref[MASTER] = {HEADS["a"], HEADS["b"]}
    second = _land(ports, launcher)

    assert second.step == "sync_master"  # a new sync epoch: the budget is not spent
    assert launcher.spawned == [] or all("--fresh" not in argv for argv in launcher.spawned)


def test_gh53_crossed_paths_restart_with_the_reason_no_clean_slice():
    runner = ScriptedRunner(
        landing_diagnoser=[
            RawResult(
                {"markdown": "### Why\n\nx", "reason": "r", "verdict": "unlandable"}, 0.1, 1, "s"
            )
        ]
    )
    ports = _world(frozenset({"a.py", "b.py", "c.py"}), runner)

    result = _land(ports, FakeLauncher())

    assert result.step == "diagnose"
    entry = _doc(ports)["landing"][-1]
    assert (entry["step"], entry["restart_why"]) == ("diagnose", "no_clean_slice")
    assert entry.get("integration_work") is True  # the restart comment's "(integration work)"
    assert ports.tracker.merge_calls == [] and ports.tracker.closes_issue_calls == []


def test_gh53_master_moving_over_the_units_own_paths_restarts_with_no_clean_slice():
    runner = ScriptedRunner(
        landing_diagnoser=[
            RawResult(
                {"markdown": "### Why\n\nx", "reason": "r", "verdict": "unlandable"}, 0.1, 1, "s"
            )
        ]
    )
    ports = _world(frozenset({"integration.py"}), runner)  # the integration paths are disjoint
    ports.workspace.moved = ("a.py", "b.py", "c.py")  # master changed what each unit changed

    result = _land(ports, FakeLauncher())

    assert result.step == "diagnose"
    entry = _doc(ports)["landing"][-1]
    assert (entry["step"], entry["restart_why"]) == ("diagnose", "no_clean_slice")
    assert "integration_work" not in entry  # master, not the integrator, blocked the slices
    assert ports.tracker.merge_calls == [] and ports.workspace.slice_builds == []


def _stale_pairs(ports):
    """GH-463: a `ci:` product has no local attempts to spend; master overtaking the fresh runs
    of its head `CI_STALE_PAIRS_MAX` times is what sends it to the landing's sync and slices."""
    document = ports.documents.load("GH-5") or {}
    pairs = [
        {
            "head": HEAD,
            "master": f"{n}" * 40,
            "tested": f"{n + 3}" * 40,
            "mode": "push",
            "published_at": "2026-10-22T00:00:00+00:00",
            "republished": False,
            "superseded": [],
            "outcome": "stale",
        }
        for n in range(1, 1 + ci.CI_STALE_PAIRS_MAX)
    ]
    ports.documents.save({**document, "merge_ci": pairs})


def _ci(ports, conclusion: str | None, status: str = "COMPLETED", head: str = SLICE_HEAD):
    ports.stack.declared_ci_all = ("ci",)
    _stale_pairs(ports)
    checks = (CiCheck("ci", status, conclusion, "link"),)
    ports.tracker.ci_answers[SLICE_URL] = CiReport(head, None, None, "2026-10-22T00:00:00Z", checks)
    # the task's own pull request is green on CI, so its budget (the sync attempts) is what ends
    green = (CiCheck("ci", "COMPLETED", "SUCCESS", "link"),)
    ports.tracker.ci_answers[URL.format(5)] = CiReport(HEAD, "master", MASTER, NOW, green)


def test_a_slice_whose_ci_turns_red_after_opening_is_closed_and_its_entry_refused():
    ports = _world(frozenset({"integration.py"}))
    _ci(ports, None, status="IN_PROGRESS")
    _land(ports)
    assert ports.tracker.merge_calls == [] and ports.tracker.closed_pull_requests == []

    _ci(ports, "FAILURE")
    _land(ports)

    entry = _doc(ports)["landing"][-1]
    assert entry["step"] == "land_slice" and entry["closed_at"] and "resolved_at" not in entry
    assert ports.tracker.closed_pull_requests == [SLICE_URL]
    assert ports.tracker.merge_calls == [] and _doc(ports).get("landed_slices", []) == []


def test_a_slice_whose_master_moved_after_opening_is_closed_and_its_entry_refused():
    ports = _world(frozenset({"integration.py"}))
    _ci(ports, None, status="IN_PROGRESS")
    _land(ports)

    moved = "9" * 40
    ports.workspace.upstream_answer = Upstream("origin/master", moved, None)
    landing.land(
        "GH-5",
        _cfg(Path("/nonexistent")),
        ports,
        _HeldLocks(),
        Upstream("origin/master", moved, None),
        frozenset(),
        lambda line: None,
        clock=lambda: NOW,
        launcher=None,
        resume=lambda number: 777,
        turn="head",
    )

    entry = _doc(ports)["landing"][-1]
    assert entry["closed_at"] and "resolved_at" not in entry
    assert ports.tracker.closed_pull_requests == [SLICE_URL] and ports.tracker.merge_calls == []


def test_a_slice_waiting_for_its_ci_stays_open_and_merges_the_same_pull_request_later():
    ports = _world(frozenset({"integration.py"}))
    _ci(ports, None, status="IN_PROGRESS")

    _land(ports)

    entry = _doc(ports)["landing"][-1]
    assert entry["slice_pull_request"] == SLICE_URL
    assert "resolved_at" not in entry and "closed_at" not in entry
    assert ports.tracker.merge_calls == [] and len(ports.workspace.slice_builds) == 1

    _ci(ports, "SUCCESS")
    _land(ports)

    assert ports.tracker.merge_calls == [(SLICE_URL, SLICE_HEAD)]
    assert len(ports.workspace.slice_builds) == 1  # the same pull request, not rebuilt
    assert [s["units"] for s in _doc(ports)["landed_slices"]] == [["a", "b"]]
    assert _doc(ports)["landing"][-1]["resolved_at"]


def test_a_refused_write_turn_on_the_slice_merge_refuses_nothing_and_the_next_round_merges():
    ports = _world(frozenset({"integration.py"}))
    real_merge = ports.tracker.merge
    turn_refused = [True]

    def merge(reference, head_sha, *, method=None):
        pull_request_number(reference)
        if turn_refused:
            raise TrackerTurnRefused("gh pr merge write turn refused: over the 60 s bound")
        return real_merge(reference, head_sha, method=method)

    ports.tracker.merge = merge
    _land(ports)

    entry = _doc(ports)["landing"][-1]
    assert entry["slice_pull_request"] == SLICE_URL
    assert "resolved_at" not in entry and "closed_at" not in entry and "refused" not in str(entry)
    assert ports.tracker.closed_pull_requests == []  # `_refuse` closes the slice: it was not called
    assert _doc(ports).get("landed_slices", []) == []

    turn_refused.clear()
    _land(ports)

    assert ports.tracker.merge_calls == [(SLICE_URL, SLICE_HEAD)]
    assert [s["units"] for s in _doc(ports)["landed_slices"]] == [["a", "b"]]


def test_a_crash_between_the_merge_and_the_record_does_not_land_the_slice_twice():
    ports = _world(frozenset({"integration.py"}))
    ports.workspace.ancestors_by_ref[MASTER] = {HEADS["a"], HEADS["b"]}  # git: it landed
    doc = _doc(ports)
    ports.documents.save(
        {
            **doc,
            "landing": [
                *doc["landing"],
                {
                    "head": HEAD,
                    "step": "land_slice",
                    "refusal": "attempts_exhausted",
                    "at": NOW,
                    "slice_units": ["a", "b"],
                    "slice_pull_request": SLICE_URL,
                },
            ],
        }
    )

    _land(ports)

    saved = _doc(ports)
    assert [s["units"] for s in saved["landed_slices"]] == [["a", "b"]]
    assert saved["landing"][-1]["resolved_at"]
    assert ports.tracker.merge_calls == [] and ports.workspace.slice_builds == []
    assert ports.tracker.closes_issue_calls == []


def test_a_refused_slice_is_closed_and_its_set_is_excluded_after_two_refusals():
    ports = _world(frozenset({"integration.py"}))
    ports.workspace.slice_conflicts = {HEADS["a"]}  # the build does not merge on master

    _land(ports)
    _land(ports)
    third = _land(ports, FakeLauncher())

    slices = [e for e in _doc(ports)["landing"] if e["step"] == "land_slice"]
    assert [e["slice_units"] for e in slices] == [["a", "b"], ["a", "b"], ["a"]]
    assert all(e["closed_at"] and "resolved_at" not in e for e in slices)
    assert third.step == "land_slice"  # {a, b} is excluded: the smaller prefix is next
    assert ports.tracker.merge_calls == []


def test_the_slice_checkout_is_reaped_before_it_is_removed():
    ports = _world(frozenset({"integration.py"}))
    journal: list[str] = []
    assert isinstance(ports.workspace, MemoryWorkspace) and isinstance(ports.reaper, FakeReaper)
    ports.workspace.journal = journal
    ports.reaper.journal = journal

    _land(ports, FakeLauncher())

    assert journal == ["reap:slice-GH-5", "remove:slice-GH-5"]


def test_a_slice_that_pushes_a_criteria_document_past_its_cap_is_refused_not_merged():
    """GH-334: the incident (apostrophe PR #357) was a slice merge; the slice's decision
    reads the criteria regression like the main pull request's."""
    from agentic.core.knowledge.domain import knowledge
    from tests.fakes import MERGE_BASE

    ports = _world(frozenset({"integration.py"}))
    cap = knowledge.CRITERIA_MAX_LINES
    ports.workspace.files[(MERGE_BASE, knowledge.DESIGN_STANDARDS)] = "x\n" * (cap - 5)
    ports.workspace.files[(SLICE_HEAD, knowledge.DESIGN_STANDARDS)] = "x\n" * (cap + 5)

    _land(ports)

    entry = _doc(ports)["landing"][-1]
    assert entry["step"] == "land_slice" and entry["closed_at"] and "resolved_at" not in entry
    assert ports.tracker.merge_calls == []
    assert ports.tracker.closed_pull_requests == [SLICE_URL]


def test_a_slice_that_leaves_an_over_cap_document_as_it_was_still_merges():
    from agentic.core.knowledge.domain import knowledge
    from tests.fakes import MERGE_BASE

    ports = _world(frozenset({"integration.py"}))
    cap = knowledge.CRITERIA_MAX_LINES
    ports.workspace.files[(MERGE_BASE, knowledge.DESIGN_STANDARDS)] = "x\n" * (cap + 20)
    ports.workspace.files[(SLICE_HEAD, knowledge.DESIGN_STANDARDS)] = "x\n" * (cap + 20)

    _land(ports)

    assert ports.tracker.merge_calls == [(SLICE_URL, SLICE_HEAD)]


def _flaky_slice_world():
    """The slice world with one declared check that goes red, then green on its one rerun."""
    from tests.fakes import CommandResult, MemoryCommands, MemoryStack

    ports = _world(frozenset({"integration.py"}))
    red = CommandResult(1, "FAILED tests/a.py::one\n")
    return dataclasses.replace(
        ports,
        stack=MemoryStack(checks={"tests": "run tests"}),
        commands=MemoryCommands(**{"run tests": [red, CommandResult(0, "ok")]}),
    )


def test_a_flake_at_the_slice_gate_is_recorded_and_the_slice_still_lands():
    ports = _flaky_slice_world()

    _land(ports, FakeLauncher())

    assert ports.tracker.merge_calls == [(SLICE_URL, SLICE_HEAD)]
    [record] = _doc(ports)["flakes"]
    assert (record["check"], record["gate"], record["tests"]) == ("tests", "merge", [])
    assert [c for _, c in ports.commands.ran].count("run tests") == 2


def test_a_flake_record_that_cannot_be_written_never_refuses_the_slice():
    """Invariant 8: a document that refuses the flake write is logged and skipped."""
    ports = _flaky_slice_world()
    real = ports.documents.record_closure

    def refusing(task_id, changes):
        if "flakes" in changes:
            raise OSError("disk full")
        real(task_id, changes)

    ports.documents.record_closure = refusing  # type: ignore[method-assign]
    lines: list[str] = []

    landing.land(
        "GH-5",
        _cfg(Path("/nonexistent")),
        ports,
        _HeldLocks(),
        Upstream("origin/master", MASTER, None),
        frozenset(),
        lines.append,
        clock=lambda: NOW,
        launcher=FakeLauncher(),
        resume=lambda number: 777,
        turn="head",
    )

    assert ports.tracker.merge_calls == [(SLICE_URL, SLICE_HEAD)]
    assert any("flake not recorded: disk full" in line for line in lines)
    assert "flakes" not in _doc(ports)


def _matrix_ci(ports, *, pending=(), completed: bool | None = True):
    """GH-546: the slice's `pytest` is a matrix job id, so its runs are two expansions of it and
    a check nobody required (`docs`); `completed` is the report's `runs_completed`."""
    ports.stack.declared_ci_all = ("pytest",)
    _stale_pairs(ports)
    names = ("pytest (areas-1, a)", "pytest (areas-2, b)", "docs")
    checks = tuple(
        CiCheck(
            name,
            "IN_PROGRESS" if name in pending else "COMPLETED",
            None if name in pending else "SUCCESS",
            "link",
        )
        for name in names
    )
    ports.tracker.ci_answers[SLICE_URL] = CiReport(
        SLICE_HEAD, None, None, "2026-10-22T00:00:00Z", checks, runs_completed=completed
    )
    green = tuple(CiCheck(name, "COMPLETED", "SUCCESS", "link") for name in names)
    ports.tracker.ci_answers[URL.format(5)] = CiReport(HEAD, "master", MASTER, NOW, green)


def test_a_slice_whose_required_matrix_id_has_all_its_expansions_green_merges():
    ports = _world(frozenset({"integration.py"}))
    _matrix_ci(ports, pending=("pytest (areas-2, b)",), completed=False)
    _land(ports)
    assert ports.tracker.merge_calls == []

    _matrix_ci(ports)
    _land(ports)

    assert ports.tracker.merge_calls == [(SLICE_URL, SLICE_HEAD)]
    assert [s["units"] for s in _doc(ports)["landed_slices"]] == [["a", "b"]]


@pytest.mark.parametrize("completed", [None, False, True])
def test_a_slice_with_a_pending_matrix_shard_stays_open_and_escalates_no_unknown_names(completed):
    # `True` is a report that says its workflow runs are done while a shard still reads pending:
    # the one answer where only the matcher keeps `pytest` from being an unreported name.
    ports = _world(frozenset({"integration.py"}))
    _matrix_ci(ports, pending=("pytest (areas-2, b)",), completed=completed)

    _land(ports)
    # the slice has waited past the confirmation of an unreported name (`2 * ci.CI_POLL_S`)
    document = _doc(ports)
    ports.documents.save(
        {
            **document,
            "landing": [
                *document["landing"][:-1],
                {**document["landing"][-1], "at": "2026-10-21T23:58:00+00:00"},
            ],
        }
    )
    _land(ports)

    entry = _doc(ports)["landing"][-1]
    assert entry["slice_pull_request"] == SLICE_URL
    assert "resolved_at" not in entry and "closed_at" not in entry
    assert ports.tracker.merge_calls == [] and ports.tracker.closed_pull_requests == []
    assert all(e.get("refusal") != "ci_unknown_names" for e in _doc(ports)["landing"])
    assert all(e["step"] != "escalate" for e in _doc(ports)["landing"])


def _break_world(**document):
    ports = _world(frozenset({"integration.py"}))
    ports.stack.declared_api_break_line = ApiBreakLine("Breaking-API:", "docs", "api_breaks")
    ports.documents.save({**_doc(ports), **document})
    return ports


def test_a_slice_pull_request_carries_the_recorded_api_break_line_first():
    ports = _break_world(api_break="drops the v1 route")

    _land(ports, FakeLauncher())

    body = ports.tracker.pull_requests[0][2]
    assert body.startswith("Breaking-API: drops the v1 route\n\nSlice 1 of GH-5")


def test_a_slice_pull_request_of_a_task_with_no_recorded_break_is_what_it_was():
    ports = _break_world()

    _land(ports, FakeLauncher())

    assert ports.tracker.pull_requests[0][2].startswith("Slice 1 of GH-5")


def _later(seconds: float) -> str:
    return (datetime.fromisoformat(NOW) + timedelta(seconds=seconds)).isoformat()


class _Live:
    def __init__(self, ports) -> None:
        self.ports = ports
        self.reads = 0

    def snapshot(self):
        self.reads += 1
        return snapshot(self.ports)


def _batch_world(*, key: bool = True):
    ports = _world(frozenset({"integration.py"}))
    ports.stack.declared_merge_batch = key
    return dataclasses.replace(ports, live=_Live(ports))


def _batch(age_s: float = 600) -> MergeBatch:
    return dataclasses.replace(a_record(), at=datetime.fromisoformat(_later(-age_s)))


def _dissolve(ports) -> None:
    ports.documents.record_closure("GH-1", {"merge_batch": None})


def _slices(ports) -> list[dict]:
    return [e for e in _doc(ports)["landing"] if e["step"] == "land_slice"]


def test_a_held_slice_opens_nothing_and_after_the_hold_opens_with_a_full_ci_wait():
    ports = _batch_world()
    _ci(ports, None, status="IN_PROGRESS")
    store(ports, _batch(), 1)

    _land(ports)
    _land(ports, at=_later(1000))

    assert ports.workspace.slice_builds == [] and ports.tracker.closes_issue_calls == []
    [entry] = _slices(ports)
    assert entry["at"] == _later(1000)
    assert "closed_at" not in entry and "resolved_at" not in entry
    assert landing_rules.refused_slices(_doc(ports)["landing"]) == {}

    _dissolve(ports)
    _land(ports, at=_later(1030))
    # past the CI wait counted from the first pass, inside the one counted from the last held one
    _land(ports, at=_later(1000 + ci.CI_WAIT_MAX_S - 1))

    assert len(ports.workspace.slice_builds) == 1
    assert ports.tracker.closed_pull_requests == [] and ports.tracker.merge_calls == []
    assert "closed_at" not in _slices(ports)[-1]


def test_a_batch_composed_while_the_slice_is_checked_stops_its_merge_without_a_refusal():
    ports = _batch_world()
    opened = ports.tracker.open_pull_request

    def open_and_compose(*args, **kwargs):
        store(ports, _batch(), 1)
        return opened(*args, **kwargs)

    ports.tracker.open_pull_request = open_and_compose

    _land(ports)

    [entry] = _slices(ports)
    assert entry["slice_pull_request"] == SLICE_URL
    assert "closed_at" not in entry and "resolved_at" not in entry
    assert ports.tracker.merge_calls == [] and ports.tracker.closed_pull_requests == []

    _dissolve(ports)
    _land(ports)

    assert ports.tracker.merge_calls == [(SLICE_URL, SLICE_HEAD)]


@pytest.mark.parametrize("unreadable", [False, True])
def test_an_expired_or_unreadable_record_holds_no_slice(unreadable: bool):
    ports = _batch_world()
    store(ports, _batch(ci.CI_WAIT_MAX_S), 1)
    if unreadable:
        ports.documents.record_closure("GH-1", {"merge_batch": {"id": "half a record"}})

    _land(ports)

    assert ports.tracker.merge_calls == [(SLICE_URL, SLICE_HEAD)]


@pytest.mark.parametrize("beside", [False, True])
def test_a_document_with_broken_yaml_is_skipped_and_a_readable_record_beside_it_still_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, beside: bool
):
    ports = _batch_world()
    broken = BrokenDocuments(tmp_path, "GH-9")
    load = ports.documents.load
    monkeypatch.setattr(
        ports.documents, "load", lambda i: broken.load(i) if i == "GH-9" else load(i)
    )
    listed = ports.live.snapshot
    opaque = LiveDocument("GH-9", Summary(False, True, frozenset(), None, False))
    monkeypatch.setattr(ports.live, "snapshot", lambda: LiveSnapshot((opaque, *listed().documents)))
    if beside:
        store(ports, _batch(), 1)

    _land(ports)

    assert ports.tracker.merge_calls == ([] if beside else [(SLICE_URL, SLICE_HEAD)])


@pytest.mark.parametrize("unreadable", [False, True])
def test_with_the_key_off_or_unreadable_the_slice_lands_and_no_document_is_read_for_the_hold(
    unreadable: bool,
):
    ports = _batch_world(key=False)
    store(ports, _batch(), 1)
    if unreadable:

        def broken(revision: str) -> bool:
            raise ValueError("not a boolean")

        ports.stack.merge_batch = broken

    _land(ports)

    assert ports.tracker.merge_calls == [(SLICE_URL, SLICE_HEAD)]
    assert ports.live.reads == 0


def test_restamping_a_held_slice_changes_no_other_reading_of_at():
    ports = _batch_world()
    store(ports, _batch(), 1)
    diagnosis = {"head": HEAD, "step": "diagnose", "at": _later(-500), "resolved_at": "x"}
    refused = {"head": HEAD, "step": "land_slice", "at": _later(-400), "closed_at": "x"}
    held = {"head": HEAD, "step": "land_slice", "at": _later(-300), "slice_units": ["a", "b"]}
    pause_log = [
        {"kind": "escalation", "at": _later(-200)},
        {"kind": "resumed", "at": _later(-100)},
    ]
    ports.documents.save(
        {**_doc(ports), "landing": [diagnosis, refused, held], "pause_log": pause_log}
    )

    def readings():
        entries = landing_plan.live_entries(_doc(ports))
        since = datetime.fromisoformat(_later(-600))
        return (
            landing_order.unproductive_steps(entries, HEAD, since),
            landing_rules.verdict_in_force(entries[0], HEAD, False, _doc(ports)["pause_log"]),
        )

    before = readings()
    landing_slice.land_slice(
        landing_plan.LandingContext(
            task_id="GH-5",
            cfg=_cfg(Path("/nonexistent")),
            ports=ports,
            step=landing_rules.LandingStep("land_slice", "attempts_exhausted", units=("a", "b")),
            head=HEAD,
            upstream=Upstream("origin/master", MASTER, None),
            facts=_merge_facts(),
            log=lambda line: None,
            clock=lambda: NOW,
        )
    )

    assert _slices(ports)[-1]["at"] == NOW != held["at"]
    assert readings() == before == (1, False)
