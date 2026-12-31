"""GH-1245 (landing trust 6b, ADR-0045 addendum GH-1241): the merge verb skips the checks on a
trust decision, writes the `merge_trust` record beside the intent and says what it relied on.
Every case runs `merge_task` over the fakes, as `test_merge_gain.py` does."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agentic.core.process.application import merge, merge_trust_cover
from agentic.core.process.application.ports import IssueState, TrackerTurnRefused, Upstream
from agentic.core.process.domain.ci import CiCheck, CiReport
from agentic.core.process.domain.merge_trust import (
    DeltaVerdict,
    MasterHealth,
    merge_record,
    parse_trust_record,
    trust_mapping,
)
from agentic.core.process.domain.task import PullRequest
from agentic.core.process.domain.tracker_refs import pull_request_number
from agentic.shared.configuration import Configuration
from tests.fakes import MemoryCommands, MemoryStack, MemoryTracker, memory_ports

HEAD = "a" * 40
OLD = "b" * 40
NEW = "c" * 40
URL = "https://github.com/o/r/pull/7"
LINE = "CI relied on: green master"


class _Stack(MemoryStack):
    def __init__(self, at: dict[str, bool], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.at = at

    def merge_disjoint(self, revision: str) -> bool:
        return self.at.get(revision, False)


class _Health:
    def __init__(self, health: MasterHealth | None) -> None:
        self.health = health
        self.loads = 0

    def load(self) -> MasterHealth | None:
        self.loads += 1
        return self.health

    def save(self, health: MasterHealth) -> None:
        self.health = health


NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


def _pair(master: str) -> dict[str, Any]:
    return {
        "head": HEAD,
        "master": master,
        "tested": "d" * 40,
        "mode": "dispatch",
        "published_at": NOW.isoformat(),
        "republished": False,
        "superseded": [],
        "outcome": "green",
        "run_id": "5",
    }


def _report() -> CiReport:
    check = CiCheck("web", "COMPLETED", "SUCCESS", "https://github.com/o/r/actions/runs/1/job/5")
    return CiReport(HEAD, "master", OLD, "2026-11-03T09:00:00+00:00", (check,))


def _green(age_s: int = 60) -> MasterHealth:
    return MasterHealth(OLD, datetime.now(UTC) - timedelta(seconds=age_s), "green", None)


class World:
    def __init__(
        self,
        *,
        at: dict[str, bool] | None = None,
        health: MasterHealth | None = None,
        gain: tuple[str, ...] = ("other.md",),
        touched: tuple[str, ...] = ("src/app.py",),
        rows_on: str = OLD,
        ci: bool = False,
        unclosed: int = 0,
        **doc: object,
    ) -> None:
        self.health = _Health(_green() if health is None else health)
        self.ports = memory_ports(
            tracker=MemoryTracker(),
            stack=_Stack(
                {NEW: True, HEAD: True} if at is None else at,
                checks={"tests": "pytest"},
                ci=("web",) if ci else (),
            ),
            commands=MemoryCommands(),
            master_health=self.health,
        )
        workspace = self.ports.workspace
        workspace.upstream_answer = Upstream("origin/master", NEW, None)
        workspace.existing_branches["agentic/GH-7"] = ("tip", "taskbase1")
        workspace.diff_paths = touched
        workspace.contains_answer = "yes"
        workspace.gains[(OLD, NEW)] = gain
        workspace.first_parent_since_answer = ()
        self.ports.tracker.prs[URL] = PullRequest(
            state="OPEN",
            created_at="2026-10-05T00:00:00Z",
            merged_at=None,
            commits=(),
            head_oid=HEAD,
        )
        evidence: dict[str, object] = {
            "merge_checks": {
                "head": HEAD,
                "master": rows_on,
                "passed": True,
                "duration_s": 1.0,
                "checks": [{"name": "tests", "passed": True, "master": rows_on}],
            }
        }
        if ci:
            evidence = {"merge_ci": [_pair(rows_on)]}
            self.ports.tracker.ci_answers = [_report()]
            workspace.containment[(HEAD, NEW)] = "no"
        self.ports.documents.save(
            {
                "id": "GH-7",
                "status": "ready_for_review",
                "pull_request": URL,
                "subtasks": {"only": {"id": "only", "status": "approved", "reviewed_head": HEAD}},
                **evidence,
                **doc,
            }
        )
        for index in range(unclosed):
            reference = f"https://github.com/o/r/pull/{20 + index}"
            self.ports.tracker.prs[reference] = self.ports.tracker.prs[URL]
            self.ports.documents.save(
                {
                    "id": f"GH-{20 + index}",
                    "pull_request": reference,
                    "merge_trust": trust_mapping(
                        merge_record(
                            DeltaVerdict("disjoint"), (True, "open"), True, OLD, NEW, HEAD, NOW
                        )
                    ),
                }
            )

    def merge(self, at: str | None = None):
        cfg = Configuration(product_dir=self.ports.workspace.ROOT)
        upstream = Upstream("origin/master", NEW, None)
        clock = {} if at is None else {"clock": lambda: at}
        return merge.merge_task(
            "GH-7", 7, cfg, self.ports, upstream, frozenset(), lambda _: None, **clock
        )

    def doc(self) -> dict:
        return self.ports.documents.load("GH-7") or {}

    def ran(self) -> bool:
        return bool(self.ports.workspace.detached)

    def record(self):
        return parse_trust_record(self.doc().get("merge_trust"))

    def comments(self) -> list[str]:
        return [text for _, text in self.ports.tracker.comments if text.startswith("Auto-merged")]


def test_a_disjoint_delta_on_fresh_green_health_merges_without_checks_and_says_so():
    world = World()
    assert world.merge().kind == "merged"
    assert not world.ran() and world.ports.commands.ran == []
    record = world.record()
    assert record is not None and (record.mode, record.verdict, record.cause) == (
        "trust",
        "trust",
        "disjoint",
    )
    document = world.doc()
    assert "auto_merge_ci" not in document and "auto_merge_via" not in document
    assert "auto_merge_inert_from" not in document
    [comment] = world.comments()
    assert comment.count("CI relied on:") == 1 and LINE in comment


@pytest.mark.parametrize(
    ("health", "cause"),
    [
        (_green(age_s=100000), "stale"),
        (MasterHealth(OLD, datetime.now(UTC), "red", NEW), "red"),
    ],
)
def test_a_closed_opening_records_full_with_its_cause_and_runs_the_checks(health, cause):
    world = World(health=health)
    world.merge()
    record = world.record()
    assert record is not None and (record.mode, record.verdict, record.open_cause) == (
        "full",
        "trust",
        cause,
    )
    assert world.ran()
    assert "auto_merge_via" not in world.doc()
    assert all(LINE not in text for text in world.comments())


def test_an_overlap_gives_affected_and_full_and_runs_the_checks():
    world = World(gain=("src/app.py",))
    world.merge()
    record = world.record()
    assert record is not None and (record.verdict, record.mode, record.cause) == (
        "affected",
        "full",
        "overlap",
    )
    assert world.ran()


def test_the_key_only_at_the_head_gives_full_not_declared():
    world = World(at={NEW: True})
    world.merge()
    record = world.record()
    assert record is not None and (record.mode, record.cause) == ("full", "not_declared")
    assert world.ran()


def test_a_row_on_the_current_master_keeps_the_decision_and_records_full_with_no_open_cause():
    world = World(rows_on=NEW)
    assert world.merge().kind == "merged"
    assert not world.ran()
    record = world.record()
    assert record is not None and (record.mode, record.open_cause) == ("full", None)
    assert all(LINE not in text for text in world.comments())


def test_a_product_without_the_key_writes_no_record_and_loads_no_health():
    world = World(at={})
    world.merge()
    assert "merge_trust" not in world.doc()
    assert world.health.loads == 0
    assert world.ran()


def test_a_refused_turn_clears_the_record_and_a_retry_on_the_same_master_records_full(monkeypatch):
    world = World()

    def refuse(reference, head, **_):
        pull_request_number(reference)
        raise TrackerTurnRefused("no")

    monkeypatch.setattr(world.ports.tracker, "merge", refuse)
    assert world.merge().reason == "turn_refused"
    assert world.doc()["auto_merge_head"] == ""
    assert world.doc()["merge_trust"] is None
    monkeypatch.undo()
    document = world.doc()
    document["merge_checks"] = {
        "head": HEAD,
        "master": NEW,
        "passed": True,
        "duration_s": 1.0,
        "checks": [{"name": "tests", "passed": True, "master": NEW}],
    }
    world.ports.documents.save(document)
    assert world.merge().kind == "merged"
    record = world.record()
    assert record is not None and (record.mode, record.open_cause) == ("full", None)
    assert all(LINE not in text for text in world.comments())


def test_a_lost_merge_response_keeps_the_record_and_the_next_merge_is_held_by_the_pull_request():
    world = World()
    world.ports.tracker.merge_error = "lost"
    world.ports.tracker.merge_failure = "gh_unreadable"
    world.merge()
    assert world.record() is not None and world.doc()["auto_merge_head"] == ""
    other = World()
    other.ports.tracker.prs["https://github.com/o/r/pull/9"] = None
    other.ports.documents.save(
        {**world.doc(), "id": "GH-9", "pull_request": "https://github.com/o/r/pull/9"}
    )
    other.merge()
    record = other.record()
    assert record is not None and (record.mode, record.open_cause) == ("full", "unread")
    assert other.ran()


def test_a_rejected_merge_on_an_open_pull_request_clears_the_record():
    world = World()
    world.ports.tracker.merge_error = "no"
    world.ports.tracker.merge_failure = "gh_rejected"
    world.merge()
    assert world.doc()["merge_trust"] is None and world.doc()["auto_merge_head"] == ""


@pytest.mark.parametrize(("merge_sent", "trusted"), [(True, True), (False, False)])
def test_a_server_error_counts_one_transient_and_keeps_the_record_only_if_the_merge_was_sent(
    merge_sent, trusted
):
    world = World()
    world.ports.tracker.merge_error = "no"
    world.ports.tracker.merge_failure = "gh_transient"
    world.ports.tracker.merge_sent = merge_sent
    world.merge()
    assert world.doc()["auto_merge_head"] == ""
    assert (world.doc()["merge_trust"] is not None) is trusted
    failures = world.doc()["merge_failures"]
    assert (failures["count"], failures["transient"], failures["failure"]) == (0, 1, "gh_transient")


def test_an_unsent_attempt_after_a_sent_one_keeps_the_first_trust_record():
    world = World()
    world.ports.tracker.merge_error = "no"
    world.ports.tracker.merge_failure = "gh_transient"
    world.merge(at="2026-12-25T10:00:00+00:00")
    first = world.doc()["merge_trust"]
    world.ports.tracker.merge_sent = False
    world.merge(at="2026-12-25T11:00:00+00:00")
    assert len(world.ports.tracker.merge_calls) == 2
    assert first is not None and world.doc()["merge_trust"] == first


def test_a_cover_whose_record_cannot_be_built_runs_the_checks_as_today(monkeypatch):
    class Broken(merge_trust_cover.TrustCover):
        def record(self, ran_checks, ran_fresh):
            raise ValueError("no")

    monkeypatch.setattr(merge, "TrustCover", Broken)
    world = World()
    world.merge()
    assert world.ran()
    assert "merge_trust" not in world.doc()


def test_the_real_stack_file_of_this_checkout_declares_merge_disjoint(tmp_path):
    import subprocess
    from pathlib import Path

    from agentic.core.knowledge.adapters.git.stack import GitStack

    text = (Path(__file__).parents[4] / ".agentic/stack.yaml").read_text()
    (tmp_path / ".agentic").mkdir()
    (tmp_path / ".agentic/stack.yaml").write_text(text)
    for args in (
        ["init", "-q"],
        ["add", "-A"],
        ["-c", "user.email=a@b", "-c", "user.name=t", "commit", "-q", "-m", "s"],
    ):
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    assert GitStack(tmp_path).merge_disjoint("HEAD") is True


def test_a_ci_product_merges_on_a_green_pair_of_an_older_master_without_a_run_when_trust_holds(
    monkeypatch,
):
    monkeypatch.setattr(merge, "run_checks", _never)
    world = World(ci=True)
    assert world.merge().kind == "merged"
    assert world.ports.workspace.ci_ref_calls == []
    record = world.record()
    assert record is not None and (record.mode, record.cause) == ("trust", "disjoint")
    document = world.doc()
    assert "auto_merge_ci" not in document and "auto_merge_via" not in document
    assert "auto_merge_inert_from" not in document
    [comment] = world.comments()
    assert comment.count("CI relied on:") == 1 and LINE in comment


def test_a_ci_product_without_trust_still_asks_for_a_fresh_run():
    world = World(ci=True, health=_green(age_s=100000))
    assert world.merge().reason == "ci_wait"
    assert world.ports.workspace.ci_ref_calls != []
    assert "auto_merge_head" not in world.doc()


def test_capped_unclosed_trust_records_full_with_its_cause_and_runs_the_checks():
    world = World(unclosed=6)
    world.merge()
    record = world.record()
    assert record is not None and (record.verdict, record.mode, record.open_cause) == (
        "trust",
        "full",
        "unread",
    )
    assert world.ran()


def test_a_stacked_pull_request_records_full_stacked_and_runs_the_checks():
    parent = "e" * 40
    world = World(
        stack_parent={
            "issue": 9,
            "task_id": "GH-9",
            "head": parent,
            "started_at": "2026-12-01T10:00:00",
        }
    )
    world.ports.tracker.states[9] = IssueState("OPEN", "", (), None)
    world.ports.workspace.ancestors_by_ref[NEW] = {parent}
    world.ports.workspace.ancestors_by_ref[HEAD] = {parent}
    assert world.merge().kind == "merged"
    record = world.record()
    assert record is not None and (record.verdict, record.mode, record.cause) == (
        "full",
        "full",
        "stacked",
    )
    assert world.ran()


def test_a_ci_failed_landing_on_a_disjoint_head_steps_to_rerun_with_zero_gate_calls(monkeypatch):
    from agentic.core.process.application import merge_trust_gate
    from tests.core.process.application import gh374_shape as gh374
    from tests.core.process.application.test_landing_escalate import (
        _ci_world,
        _green,
        _release_view,
    )

    calls: list[object] = []

    def counting(*args: object, **_kwargs: object) -> None:
        calls.append(args)

    for module in (merge_trust_gate, merge_trust_cover, merge):
        monkeypatch.setattr(module, "trust_gate", counting, raising=False)
    ports = _ci_world(_green())
    monkeypatch.setattr(ports.stack, "merge_disjoint", lambda _revision: True)
    step = _release_view(gh374.document(), ports, True)
    assert step.kind == "rerun"
    assert calls == []


def _never(*_args, **_kwargs):
    raise AssertionError("a local check ran")
