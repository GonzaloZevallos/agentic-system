"""GH-1245 (landing trust 6b, ADR-0045 addendum GH-1241): the merge verb skips the checks on a
trust decision, writes the `merge_trust` record beside the intent and says what it relied on.
Every case runs `merge_task` over the fakes, as `test_merge_gain.py` does."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agentic.core.process.application import merge, merge_trust_cover
from agentic.core.process.application.ports import TrackerTurnRefused, Upstream
from agentic.core.process.domain.merge_trust import MasterHealth, parse_trust_record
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
        **doc: object,
    ) -> None:
        self.health = _Health(_green() if health is None else health)
        self.ports = memory_ports(
            tracker=MemoryTracker(),
            stack=_Stack({NEW: True, HEAD: True} if at is None else at, checks={"tests": "pytest"}),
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
        self.ports.documents.save(
            {
                "id": "GH-7",
                "status": "ready_for_review",
                "pull_request": URL,
                "subtasks": {"only": {"id": "only", "status": "approved", "reviewed_head": HEAD}},
                "merge_checks": {
                    "head": HEAD,
                    "master": rows_on,
                    "passed": True,
                    "duration_s": 1.0,
                    "checks": [{"name": "tests", "passed": True, "master": rows_on}],
                },
                **doc,
            }
        )

    def merge(self):
        cfg = Configuration(product_dir=self.ports.workspace.ROOT)
        upstream = Upstream("origin/master", NEW, None)
        return merge.merge_task("GH-7", 7, cfg, self.ports, upstream, frozenset(), lambda _: None)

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
