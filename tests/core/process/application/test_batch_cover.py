"""`BatchCover` (GH-1481): a green landing batch covers a member only on the exact tree its run
tested, and whatever is off or unread leaves the merge on today's path."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from agentic.core.process.adapters.filesystem import FilesystemTaskDocuments
from agentic.core.process.application.batch_cover import BatchCover
from agentic.core.process.application.ports import (
    GitError,
    IssueState,
    LiveDocument,
    LiveSnapshot,
    MergeStep,
    MergeStepClean,
    MergeStepUnread,
)
from agentic.core.process.domain import document, landing_batch
from agentic.core.process.domain.task import PullRequest
from agentic.core.process.domain.tracker_refs import pull_request_number
from tests.fakes import MemoryDocuments, MemoryStack, MemoryTracker, memory_ports

MASTER, MOVED = "a" * 40, "9" * 40
HEAD_1, HEAD_2, OTHER = "1" * 40, "2" * 40, "3" * 40
BASE_TREE, TREE_1, TREE_2 = "b" * 40, "c" * 40, "d" * 40
NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
RECORD = landing_batch.MergeBatch(
    "batch-1",
    landing_batch.Base(MASTER, BASE_TREE),
    (landing_batch.BatchMember(1, HEAD_1), landing_batch.BatchMember(2, HEAD_2)),
    (TREE_1, TREE_2),
    "refs/agentic/batch",
    "77",
    1,
    NOW,
    NOW,
)


def url(issue: int) -> str:
    return f"https://github.com/o/r/pull/{issue}"


class Git:
    def __init__(self) -> None:
        self.trees: dict[str, str] = {MASTER: BASE_TREE, MOVED: "e" * 40}
        self.step: MergeStep = MergeStepClean(TREE_1, "f" * 40)
        self.calls: list[str] = []
        self.error: Exception | None = None

    def merge_step(self, base_commit: str, head: str) -> MergeStep:
        self.calls.append("merge_step")
        return self.step

    def tree_of(self, commit: str) -> str | None:
        self.calls.append("tree_of")
        if self.error is not None:
            raise self.error
        return self.trees.get(commit)

    def publish_batch(self, owner_task_id: str, sha: str) -> None:
        raise AssertionError("the cover publishes nothing")


class Live:
    def __init__(self, *ids: str) -> None:
        self.ids = ids
        self.scans = 0

    def snapshot(self) -> LiveSnapshot:
        self.scans += 1
        summary = document.Summary(False, False, frozenset({"merge_batch"}), None, False)
        return LiveSnapshot(tuple(LiveDocument(i, summary) for i in self.ids))


class BrokenDocuments(MemoryDocuments):
    """`task_id` is a file with broken YAML, read by the real adapter."""

    def __init__(self, root: Path, task_id: str) -> None:
        super().__init__()
        self.broken = task_id
        self.real = FilesystemTaskDocuments(root)
        path = self.real.path_for(task_id)
        path.parent.mkdir(parents=True)
        path.write_text(f"---\nid: {task_id}\nmerge_batch: [\n---\n")

    def load(self, task_id: str) -> dict[str, object] | None:
        return self.real.load(task_id) if task_id == self.broken else super().load(task_id)


class World:
    def __init__(
        self,
        record: landing_batch.MergeBatch = RECORD,
        documents: MemoryDocuments | None = None,
    ) -> None:
        self.documents = documents or MemoryDocuments()
        self.tracker = MemoryTracker()
        self.stack = MemoryStack(merge_batch=True)
        self.git: Any = Git()
        self.live: Live | None = Live("GH-1")
        self.head: str | None = HEAD_1
        self.master = MASTER
        self.lines: list[str] = []
        stored = landing_batch.serialize_merge_batch(record)
        self.save("GH-1", pull_request=url(1), merge_batch=stored)
        self.save("GH-2", pull_request=url(2))
        for issue, head in ((1, HEAD_1), (2, HEAD_2)):
            self.tracker.states[issue] = IssueState("OPEN", "", None, None, ())
            self.pr(issue, head)

    def save(self, task_id: str, **keys: Any) -> None:
        self.documents.save({"id": task_id, **keys})

    def pr(self, issue: int, head: str | None) -> None:
        self.tracker.prs[url(issue)] = PullRequest(
            state="OPEN",
            created_at="2026-12-30T00:00:00Z",
            merged_at=None,
            commits=(),
            head_oid=head,
        )

    def covering(self, number: int = 1) -> landing_batch.MergeBatch | None:
        ports = memory_ports(
            documents=self.documents,
            tracker=self.tracker,
            stack=self.stack,
            live=self.live,
            batch_git=self.git,
        )
        held = {"id": f"GH-{number}", "pull_request": url(number)}
        cover = BatchCover(
            ports,
            number,
            held,
            self.head,
            self.master,
            self.lines.append,
        )
        return cover.covering()


def test_the_member_right_after_master_is_covered_and_nothing_is_written():
    world = World()
    saved = len(world.documents.saved)

    assert world.covering() == RECORD
    assert world.lines == []
    assert len(world.documents.saved) == saved and world.documents.closures == {}


def moved_master(world: World) -> None:
    world.master = MOVED


def other_head(world: World) -> None:
    world.head = OTHER


def not_green(world: World) -> None:
    record = landing_batch.serialize_merge_batch(RECORD)
    del record["green_at"]
    world.save("GH-1", pull_request=url(1), merge_batch=record)


def other_merged_tree(world: World) -> None:
    assert world.git is not None
    world.git.step = MergeStepClean(TREE_2, "f" * 40)


def other_member_waits(world: World) -> None:
    world.tracker.states[2] = IssueState("OPEN", "", None, None, ("needs-human",))


@pytest.mark.parametrize(
    "change", [moved_master, other_head, not_green, other_merged_tree, other_member_waits]
)
def test_a_batch_that_does_not_speak_for_this_merge_covers_nothing(change):
    world = World()
    change(world)

    assert world.covering() is None


def key_unreadable(world: World) -> None:
    def broken(revision: str) -> bool:
        raise ValueError("merge_batch is not a boolean")

    world.stack.merge_batch = broken


def no_master_tree(world: World) -> None:
    assert world.git is not None
    world.git.trees.clear()


def git_fails(world: World) -> None:
    assert world.git is not None
    world.git.error = GitError("boom")


def merge_unread(world: World) -> None:
    assert world.git is not None
    world.git.step = MergeStepUnread()


def no_document(world: World) -> None:
    world.documents.saved = [s for s in world.documents.saved if s["id"] != "GH-2"]


def no_pull_request(world: World) -> None:
    world.tracker.prs[url(2)] = None


def no_head(world: World) -> None:
    world.pr(2, None)


def no_issue(world: World) -> None:
    world.tracker.state_errors.add(2)


def no_labels(world: World) -> None:
    world.tracker.states[2] = IssueState("OPEN", "", None, None, None)


def wrong_type(world: World) -> None:
    # A hand-edited document: the real adapter parses the reference as text and raises.
    world.tracker.pull_request = lambda reference: pull_request_number(reference)
    world.save("GH-2", pull_request=2)


def two_records(world: World) -> None:
    stored = landing_batch.serialize_merge_batch(RECORD)
    world.save("GH-2", pull_request=url(2), merge_batch=stored)
    world.live = Live("GH-1", "GH-2")


@pytest.mark.parametrize(
    "change",
    [
        key_unreadable,
        no_master_tree,
        git_fails,
        merge_unread,
        no_document,
        no_pull_request,
        no_head,
        no_issue,
        no_labels,
        wrong_type,
        two_records,
    ],
)
def test_what_cannot_be_read_covers_nothing_with_one_log_line(change):
    world = World()
    change(world)

    assert world.covering() is None
    assert len(world.lines) == 1


@pytest.mark.parametrize(
    ("broken", "listed"),
    [("GH-9", ("GH-1", "GH-9")), ("GH-2", ("GH-1",))],
    ids=["a listed document", "the other member's document"],
)
def test_a_document_with_broken_yaml_covers_nothing_with_one_log_line(tmp_path, broken, listed):
    world = World(documents=BrokenDocuments(tmp_path, broken))
    world.live = Live(*listed)

    assert world.covering() is None
    assert len(world.lines) == 1 and broken in world.lines[0]
    assert "ParserError" in world.lines[0] and "\n" not in world.lines[0]


def test_a_listed_document_that_is_gone_leaves_exactly_one_record_unproven():
    world = World()
    world.live = Live("GH-1", "GH-404")

    assert world.covering() is None
    assert len(world.lines) == 1 and "GH-404" in world.lines[0]


def test_with_the_key_off_nothing_but_the_key_is_read():
    world = World()
    world.stack.declared_merge_batch = False

    assert world.covering() is None
    assert world.live is not None and world.live.scans == 0
    assert world.git is not None and world.git.calls == []
    assert world.tracker.events == [] and not world.tracker.issue_state_calls
    assert world.lines == []


@pytest.mark.parametrize("missing", ["live", "git"])
def test_without_a_port_nothing_is_covered(missing):
    world = World()
    setattr(world, missing, None)

    assert world.covering() is None
