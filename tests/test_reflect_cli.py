"""`agentic reflect` end to end over a real git repository (ADR-0043): the cap per run, the
first run that only starts the clock, a candidate PR closed unmerged that is never asked
twice and never re-proposed, and the proof that the default branch and the closed task
documents are left alone. gh and the runner are fakes; git, the files and the lock are real.

Seam: `agentic.cli reflect (agentic reflect verb)`, `_reflect` over real ports."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from agentic import cli
from agentic.core.process.adapters.filesystem.documents import FilesystemTaskDocuments
from agentic.core.process.adapters.filesystem.prompts import FilesystemPrompts
from agentic.core.process.adapters.git.workspace import GitWorkspace
from agentic.core.process.application import reflect_run
from agentic.core.process.application.ports import (
    BranchPullRequest,
    GitError,
    ListedPullRequest,
    Ports,
)
from agentic.core.process.domain import playbook as pb
from agentic.core.process.domain import playbook_candidates as pc
from agentic.core.process.domain.ci import CiReport
from agentic.shared.configuration import Configuration
from tests.core.process.application.test_reflect import reflection
from tests.fakes import (
    FakeReflectionRecord,
    MemoryInbox,
    MemoryTracker,
    ScriptedRunner,
    memory_ports,
)

pytestmark = pytest.mark.anyio

LESSON = "Run every declared check before delivering, not only the single test file."
CLOSED = "2026-10-0{day}T09:00:00.000+00:00"


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True, env=_ENV
    )
    return result.stdout.strip()


_ENV = {
    "PATH": __import__("os").environ["PATH"],
    "HOME": __import__("os").environ["HOME"],
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
}


def add_delta(task: str) -> dict:
    return {
        "op": "add",
        "slug": "developer",
        "category": "standard-other",
        "lesson": LESSON,
        "item_id": "",
        "tasks": [task],
        "confidence": "high",
    }


def product(tmp_path: Path, tasks: int) -> tuple[Path, Configuration, Ports, MemoryTracker]:
    root = tmp_path / "product"
    remote = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "remote", "add", "origin", str(remote))
    cfg = Configuration(product_dir=root)
    documents = FilesystemTaskDocuments(root)
    for n in range(1, tasks + 1):
        documents.save(
            {
                "id": f"GH-{n}",
                "title": "A task",
                "description": "the request",
                "type": "feature",
                "status": "ready_for_review",
                "change_history": [
                    {
                        "pair": "Tech Lead→Developer:parser",
                        "category": "standard-other",
                        "reason": "left a check unrun",
                    }
                ],
                "sections": {"Tech Lead: review parser": "### Verdict\n\nthe review"},
            }
        )
        documents.record_closure(
            f"GH-{n}", {"closed_at": CLOSED.format(day=n), "delivery_outcome": "merged"}
        )
    git(root, "add", "-A")
    git(root, "commit", "-qm", "closed tasks", "--allow-empty")
    tracker = MemoryTracker()
    ports = memory_ports(
        ScriptedRunner(reflector=[reflection(add_delta(f"GH-{n}"), cost=0.3) for n in range(1, 9)]),
        documents=documents,
        prompts=FilesystemPrompts(root),
        workspace=GitWorkspace(root, cfg.git_identity),
        tracker=tracker,
    )
    return root, cfg, ports, tracker


def list_with_head(root: Path, tracker: MemoryTracker, *pulls: ListedPullRequest) -> None:
    """List `pulls`, each with the playbook branch's tip as the head GitHub reports."""
    tracker.listed = list(pulls)
    head = git(root, "rev-parse", "agentic/playbook")
    tracker.ci_answers = {pr.url: CiReport(head, None, None, None, ()) for pr in pulls}


def listed(root: Path, tracker: MemoryTracker, state: str) -> None:
    branch_name, _, body = tracker.pull_requests[-1]
    list_with_head(root, tracker, ListedPullRequest(7, tracker.url, state, body, "", branch_name))


async def test_the_cap_reflects_five_of_eight_and_leaves_the_default_branch_and_documents_alone(
    tmp_path, capsys
):
    root, cfg, ports, tracker = product(tmp_path, 8)
    before = git(root, "rev-parse", "HEAD")
    await cli._reflect(cfg, ports, None, "2026-10-01")
    assert "reflected 5, 3 left for the next run" in capsys.readouterr().out
    assert git(root, "rev-parse", "HEAD") == before
    assert git(root, "status", "--porcelain", "--", ".agentic/tasks") == ""
    ledger = pc.parse_ledger(git(root, "show", f"agentic/playbook:{pc.LEDGER_FILE}"))
    assert list(ledger.tasks) == [f"GH-{n}@review" for n in range(1, 6)]
    [(branch, _, body)] = tracker.pull_requests
    assert branch == "agentic/playbook"
    assert pc.parse_block(body) is not None
    assert "must be read" in body or "Read each one" in body
    assert tracker.labels == [] and tracker.comments == []


async def test_the_first_run_of_a_product_with_nothing_closed_only_starts_the_clock(
    tmp_path, capsys
):
    root, cfg, ports, tracker = product(tmp_path, 0)
    await cli._reflect(cfg, ports, None, None)
    assert "reflected 0, 0 left for the next run" in capsys.readouterr().out
    ledger = pc.parse_ledger(git(root, "show", f"agentic/playbook:{pc.LEDGER_FILE}"))
    assert ledger.started_at and not ledger.tasks
    assert ports.runner.calls == []
    assert len(tracker.pull_requests) == 1


async def test_the_first_run_with_closed_tasks_reflects_them_and_starts_the_clock_at_the_floor(
    tmp_path, capsys
):
    root, cfg, ports, _tracker = product(tmp_path, 3)
    await cli._reflect(cfg, ports, None, None)
    assert "reflected 3, 0 left for the next run" in capsys.readouterr().out
    ledger = pc.parse_ledger(git(root, "show", f"agentic/playbook:{pc.LEDGER_FILE}"))
    assert ledger.started_at == CLOSED.format(day=1)
    assert list(ledger.tasks) == [f"GH-{n}@review" for n in range(1, 4)]


async def test_a_pr_closed_unmerged_is_never_asked_twice_and_its_lesson_is_refused(
    tmp_path, capsys
):
    root, cfg, ports, tracker = product(tmp_path, 8)
    await cli._reflect(cfg, ports, None, "2026-10-01")
    calls = len(ports.runner.calls)
    assert calls == 5
    listed(root, tracker, "CLOSED")  # the person closed the candidate without merging
    await cli._reflect(cfg, ports, None, "2026-10-01")
    assert "reflected 3, 0 left for the next run" in capsys.readouterr().out.splitlines()[-2]
    assert len(ports.runner.calls) == calls + 3  # GH-6..8 only
    ledger = pc.parse_ledger(git(root, "show", f"agentic/playbook:{pc.LEDGER_FILE}"))
    assert set(ledger.tasks) == {f"GH-{n}@review" for n in range(1, 9)}
    # The lesson the closed PR proposed is refused for good: no playbook item, one record.
    rejected = pc.parse_rejected(git(root, "show", f"agentic/playbook:{pc.REJECTED_FILE}"))
    assert [r.slug for r in rejected] == ["developer"]
    shown = subprocess.run(
        ["git", "show", f"agentic/playbook:{pc.playbook_file('developer')}"],
        cwd=root,
        capture_output=True,
        text=True,
    )
    assert shown.returncode != 0 or "items: []" in shown.stdout
    assert git(root, "branch", "--list", "archive/playbook-*")
    assert len(tracker.pull_requests) == 2  # a fresh candidate, never an edit of the old
    assert not reflect_run.pending(cfg, ports)


async def test_an_auto_merged_task_is_reflected_like_a_merged_one(tmp_path, capsys):
    """ADR-0056 addendum: the review door admits every delivery that landed. `pc.KEPT`
    stays what the scorecard counts as kept by a person, so `auto_merged` is not in it."""
    root, cfg, ports, _tracker = product(tmp_path, 2)
    ports.documents.record_closure(
        "GH-2", {"closed_at": CLOSED.format(day=2), "delivery_outcome": "auto_merged"}
    )
    git(root, "add", "-A")
    git(root, "commit", "-qm", "GH-2 auto-merged")
    assert "auto_merged" not in pc.KEPT and "auto_merged" in pc.REFLECTABLE
    pending = reflect_run.pending(cfg, ports, since="2026-10-01")
    assert [d["id"] for d in pending] == ["GH-1", "GH-2"]
    await cli._reflect(cfg, ports, None, "2026-10-01")
    assert "reflected 2, 0 left for the next run" in capsys.readouterr().out
    ledger = pc.parse_ledger(git(root, "show", f"agentic/playbook:{pc.LEDGER_FILE}"))
    assert list(ledger.tasks) == ["GH-1@review", "GH-2@review"]
    assert ledger.started_at == "2026-10-01"
    assert not reflect_run.pending(cfg, ports)


async def test_a_replaced_candidate_branch_is_pushed_on_a_lease_at_the_tip_remote_tip_read(
    tmp_path,
):
    """The playbook branch is the system's own: the replace asks `remote_tip` and leases
    on that sha (the first push, with no remote branch, is plain)."""
    root, cfg, ports, tracker = product(tmp_path, 8)
    leases: list[str | None] = []
    tips: list[str | None] = []

    class Spy(GitWorkspace):
        def push(self, branch, *, lease=None):
            leases.append(lease)
            super().push(branch, lease=lease)

        def remote_tip(self, path, branch):
            tip = super().remote_tip(path, branch)
            tips.append(tip)
            return tip

    ports = dataclasses.replace(ports, workspace=Spy(root, cfg.git_identity))
    await cli._reflect(cfg, ports, None, "2026-10-01")
    assert leases == [None]
    first = git(root, "rev-parse", "agentic/playbook")
    listed(root, tracker, "CLOSED")
    await cli._reflect(cfg, ports, None, "2026-10-01")
    assert tips == [None, None, first, first] and leases == [None, first]


# ---- the playbook branch is brought up to date before a run (GH-1660) ---------------------

PLAYBOOK = "agentic/playbook"
FIRST = "Run every declared check before delivering, not only the single test file."
SECOND = "Quote the failing command and its output when you report a check."
SINCE = "2026-10-01"


class FailingPush(GitWorkspace):
    failures = 1

    def push(self, branch, *, lease=None):
        if self.failures:
            self.failures -= 1
            raise GitError("push refused")
        super().push(branch, lease=lease)


def tracked(tmp_path: Path, tasks: int, *, upstream: bool = True, per_run: int = 1):
    """`product` with one task per run and, with `upstream`, a `main` that tracks the remote,
    so the default branch is known."""
    root, cfg, ports, tracker = product(tmp_path, tasks)
    if upstream:
        git(root, "push", "-qu", "origin", "main")
    cfg = cfg.model_copy(update={"reflect_max_tasks_per_run": per_run})
    workspace = ports.workspace
    assert isinstance(workspace, GitWorkspace)
    return root, cfg, dataclasses.replace(ports, pending_paths=workspace), tracker


def on_default(root: Path, files: dict[str, str]) -> str:
    """Commit `files` on the remote's default branch only: the local `main` stays behind."""
    before = git(root, "rev-parse", "HEAD")
    for relative, text in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    git(root, "add", "--", *files)
    git(root, "commit", "-qm", "on default")
    head = git(root, "rev-parse", "HEAD")
    git(root, "push", "-q", "origin", "HEAD:main")
    git(root, "reset", "-q", "--hard", before)
    return head


def commit_on_playbook(root: Path, files: dict[str, str]) -> str:
    git(root, "checkout", "-q", PLAYBOOK)
    for relative, text in files.items():
        (root / relative).write_text(text, encoding="utf-8")
    git(root, "add", "--", *files)
    git(root, "commit", "-qm", "edit on the playbook branch")
    head = git(root, "rev-parse", "HEAD")
    git(root, "checkout", "-q", "main")
    return head


async def reflect(cfg: Configuration, ports: Ports, task_id: str | None = None):
    return await reflect_run.reflect(
        cfg,
        ports,
        now="2026-11-01T00:00:00.000+00:00",
        summarise=lambda *_: ("summary", []),
        since=SINCE,
        task_id=task_id,
    )


def lessons(ports: Ports, *texts: str) -> None:
    queue = [reflection({**add_delta("GH-1"), "lesson": text}, cost=0.3) for text in texts]
    assert isinstance(ports.runner, ScriptedRunner)
    ports.runner.queues["reflector"] = queue


def ledger_at(root: Path, ref: str = PLAYBOOK) -> pc.Ledger:
    return pc.parse_ledger(git(root, "show", f"{ref}:{pc.LEDGER_FILE}"))


def refused_at(root: Path) -> list[str]:
    text = git(root, "show", f"{PLAYBOOK}:{pc.REJECTED_FILE}")
    return [r.lesson for r in pc.parse_rejected(text)]


def is_in(root: Path, sha: str, ref: str = PLAYBOOK) -> bool:
    command = ["git", "merge-base", "--is-ancestor", sha, ref]
    return subprocess.run(command, cwd=root, capture_output=True).returncode == 0


def archives(root: Path) -> list[str]:
    return git(root, "branch", "--list", "archive/playbook-*", "--format=%(refname)").split()


def pull_request(tracker: MemoryTracker, state: str, commit: str = "") -> ListedPullRequest:
    body = tracker.pull_requests[-1][2]
    return ListedPullRequest(7, tracker.url, state, body, commit, PLAYBOOK)


async def test_a_branch_behind_default_after_its_merge_starts_the_run_from_default(
    tmp_path,
):
    root, cfg, ports, tracker = tracked(tmp_path, 2)
    await reflect(cfg, ports)
    file = pc.playbook_file("developer")
    fixed = git(root, "show", f"{PLAYBOOK}:{file}")
    commit_on_playbook(root, {file: fixed.replace("items:", "items:\n- {bogus: 1}")})
    before = git(root, "rev-parse", "HEAD")
    git(root, "merge", "-q", "--no-ff", "-m", "merge the playbook PR", PLAYBOOK)
    merge = git(root, "rev-parse", "HEAD")
    git(root, "push", "-q", "origin", "main")
    git(root, "reset", "-q", "--hard", before)
    git(root, "checkout", "-q", merge)
    (root / file).write_text(fixed + "\n", encoding="utf-8")
    git(root, "commit", "-qam", "fix the item")
    default = git(root, "rev-parse", "HEAD")
    git(root, "push", "-q", "origin", "HEAD:main")
    git(root, "checkout", "-q", "main")
    list_with_head(root, tracker, pull_request(tracker, "MERGED", merge))

    await reflect(cfg, ports)

    assert git(root, "rev-parse", f"{PLAYBOOK}~1") == default
    assert set(ledger_at(root).tasks) == {"GH-1@review", "GH-2@review"}
    assert "bogus" not in git(root, "show", f"{PLAYBOOK}:{file}")
    assert "bogus" not in tracker.pull_requests[-1][2]
    assert not archives(root)


async def test_local_commits_beyond_a_closed_head_are_archived_and_their_task_reflected_again(
    tmp_path, capsys
):
    root, cfg, ports, tracker = tracked(tmp_path, 3)
    lessons(ports, FIRST)
    await reflect(cfg, ports)
    head = git(root, "rev-parse", PLAYBOOK)
    list_with_head(root, tracker, pull_request(tracker, "OPEN"))
    lessons(ports, SECOND)
    failing = dataclasses.replace(ports, workspace=FailingPush(root, cfg.git_identity))
    with pytest.raises(GitError):
        await reflect(cfg, failing)
    local = git(root, "rev-parse", PLAYBOOK)
    tracker.listed = [dataclasses.replace(tracker.listed[0], state="CLOSED")]
    assert head != local
    lessons(ports, FIRST, SECOND)
    capsys.readouterr()

    outcome = await reflect(cfg, ports)

    assert "omitted: GH-2@review" in capsys.readouterr().err
    assert [git(root, "rev-parse", a) for a in archives(root)] == [local]
    assert set(ledger_at(root).tasks) == {"GH-1@review", "GH-3@review"}
    assert refused_at(root) == [FIRST.lower()] and outcome.left == 0
    record = pc.parse_block(tracker.pull_requests[-1][2])
    assert record is not None and FIRST.lower() not in [a.lesson for a in record.adds]

    list_with_head(root, tracker, pull_request(tracker, "OPEN"))
    await reflect(cfg, ports)
    assert "GH-2@review" in ledger_at(root).tasks
    assert refused_at(root) == [FIRST.lower()]


async def test_what_only_default_holds_survives_and_its_task_is_not_asked_again(tmp_path):
    root, cfg, ports, tracker = tracked(tmp_path, 2, per_run=2)
    started = "2026-09-01T00:00:00+00:00"
    held = pc.Ledger(started, {"GH-9@review": pc.Entry(0.1), "GH-1@review": pc.Entry(0.2)})
    refusal = pb.Rejected("developer", "standard-other", SECOND.lower())
    default = on_default(
        root,
        {
            pc.LEDGER_FILE: pc.render_ledger(held),
            pc.REJECTED_FILE: pc.render_rejected([refusal]),
        },
    )
    lessons(ports, FIRST)

    outcome = await reflect(cfg, ports)

    assert isinstance(ports.runner, ScriptedRunner) and len(ports.runner.calls) == 1
    assert (outcome.reflected, outcome.left) == (1, 0)
    ledger = ledger_at(root)
    assert ledger.started_at == started
    assert set(ledger.tasks) == {"GH-9@review", "GH-1@review", "GH-2@review"}
    assert refused_at(root) == [SECOND.lower()]
    assert git(root, "rev-parse", f"{PLAYBOOK}~1") == default
    record = pc.parse_block(tracker.pull_requests[-1][2])
    assert record is not None and list(record.tasks) == ["GH-2@review"]


async def test_a_batch_default_already_holds_commits_nothing_and_asks_no_model(tmp_path):
    root, cfg, ports, tracker = tracked(tmp_path, 1)
    held = pc.Ledger("2026-09-01T00:00:00+00:00", {"GH-1@review": pc.Entry(0.2)})
    default = on_default(root, {pc.LEDGER_FILE: pc.render_ledger(held)})

    outcome = await reflect(cfg, ports)

    assert (outcome.reflected, outcome.left, outcome.url) == (0, 0, "")
    assert git(root, "rev-parse", PLAYBOOK) == default
    assert isinstance(ports.runner, ScriptedRunner) and ports.runner.calls == []
    assert tracker.pull_requests == []
    assert not ports.workspace.checkout_path("playbook").exists()


async def test_a_merge_commit_only_the_remote_has_is_fetched_before_it_is_read(tmp_path):
    root, cfg, ports, tracker = tracked(tmp_path, 2)
    await reflect(cfg, ports)
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(tmp_path / "origin.git"), str(other))
    git(other, "checkout", "-q", "-b", "squashed", f"origin/{PLAYBOOK}")
    git(other, "commit", "-qm", "squash", "--allow-empty")
    merge = git(other, "rev-parse", "HEAD")
    git(other, "push", "-q", "origin", "squashed")
    listed(root, tracker, "MERGED")
    tracker.listed = [dataclasses.replace(tracker.listed[0], merge_commit="0" * 40)]

    with pytest.raises(ValueError, match=f"at commit {'0' * 40}: .*cannot be fetched"):
        await reflect(cfg, ports)
    assert refused_at(root) == []

    tracker.listed = [dataclasses.replace(tracker.listed[0], merge_commit=merge)]
    await reflect(cfg, ports)
    assert refused_at(root) == []


async def test_a_replacement_with_nothing_left_to_reflect_still_writes_its_waiting_retry(
    tmp_path,
):
    root, cfg, ports, tracker = tracked(tmp_path, 2)
    assert isinstance(ports.runner, ScriptedRunner)
    ports.runner.queues["reflector"] = [RuntimeError("down")]
    await reflect(cfg, ports, task_id="GH-1")
    retry = ledger_at(root).tasks["GH-1@review"]
    listed(root, tracker, "CLOSED")
    held = pc.Ledger("2026-09-01T00:00:00+00:00", {"GH-2@review": pc.Entry(0.2)})
    default = on_default(root, {pc.LEDGER_FILE: pc.render_ledger(held)})

    outcome = await reflect(cfg, ports, task_id="GH-2")

    assert outcome.reflected == 0 and len(ports.runner.calls) == 1
    assert git(root, "rev-parse", f"{PLAYBOOK}~1") == default
    kept = ledger_at(root).tasks["GH-1@review"]
    assert (kept.attempts, kept.cost_usd) == (retry.attempts, retry.cost_usd) and kept.attempts
    assert len(archives(root)) == 1


@pytest.mark.parametrize("upstream", [True, False])
async def test_two_crashes_before_the_commit_leave_one_archive_and_the_next_run_delivers(
    tmp_path, monkeypatch, upstream
):
    root, cfg, ports, tracker = tracked(tmp_path, 2, upstream=upstream)
    await reflect(cfg, ports)
    listed(root, tracker, "CLOSED")

    async def broken(*args, **kwargs):
        raise KeyError("a bug")

    with monkeypatch.context() as patch:
        patch.setattr(reflect_run, "reflect_task", broken)
        for _ in range(2):
            with pytest.raises(KeyError):
                await reflect(cfg, ports)
    await reflect(cfg, ports)

    assert len(archives(root)) == 1
    assert len(tracker.pull_requests) == 2
    assert set(ledger_at(root).tasks) == {"GH-1@review", "GH-2@review"}


@pytest.mark.parametrize("fails", ["push", "open_pull_request"])
async def test_a_delivery_that_failed_is_made_by_the_next_run_with_nothing_archived(
    tmp_path, fails
):
    root, cfg, ports, tracker = tracked(tmp_path, 2, upstream=False)
    if fails == "push":
        first = dataclasses.replace(ports, workspace=FailingPush(root, cfg.git_identity))
    else:
        first, tracker.open_failures = ports, 1
    with pytest.raises((GitError, ValueError)):
        await reflect(cfg, first)
    earlier = git(root, "rev-parse", PLAYBOOK)

    await reflect(cfg, ports)

    assert len(tracker.pull_requests) == 1 and not archives(root)
    assert is_in(root, earlier)
    assert git(tmp_path / "origin.git", "rev-parse", PLAYBOOK) == git(root, "rev-parse", PLAYBOOK)


@pytest.mark.parametrize("upstream", [True, False])
async def test_a_push_that_failed_after_a_closed_pr_is_delivered_later_without_a_replacement(
    tmp_path, upstream
):
    root, cfg, ports, tracker = tracked(tmp_path, 3, upstream=upstream)
    await reflect(cfg, ports)
    listed(root, tracker, "CLOSED")
    failing = dataclasses.replace(ports, workspace=FailingPush(root, cfg.git_identity))
    with pytest.raises(GitError):
        await reflect(cfg, failing)
    earlier = git(root, "rev-parse", PLAYBOOK)

    await reflect(cfg, ports)

    assert is_in(root, earlier) and len(archives(root)) == 1
    assert git(tmp_path / "origin.git", "rev-parse", PLAYBOOK) == git(root, "rev-parse", PLAYBOOK)
    record = pc.parse_block(tracker.pull_requests[-1][2])
    assert record is not None and list(record.tasks) == ["GH-2@review", "GH-3@review"]


async def test_a_new_pull_request_lists_nothing_default_held_when_the_branch_started(tmp_path):
    root, cfg, ports, tracker = tracked(tmp_path, 2)
    add = {"op": "add", "slug": "developer", "category": "standard-other", "lesson": SECOND}
    held = pc.Ledger("2026-09-01T00:00:00+00:00", {"GH-9@review": pc.Entry(0.1, applied=(add,))})
    on_default(root, {pc.LEDGER_FILE: pc.render_ledger(held)})
    lessons(ports, FIRST, FIRST)
    failing = dataclasses.replace(ports, workspace=FailingPush(root, cfg.git_identity))
    with pytest.raises(GitError):
        await reflect(cfg, failing)

    await reflect(cfg, ports)

    record = pc.parse_block(tracker.pull_requests[-1][2])
    assert record is not None and list(record.tasks) == ["GH-1@review", "GH-2@review"]
    assert SECOND.lower() not in [a.lesson for a in record.adds]


async def test_a_retry_default_holds_is_listed_once_it_succeeds(tmp_path):
    root, cfg, ports, tracker = tracked(tmp_path, 1)
    held = pc.Ledger("2026-09-01T00:00:00+00:00", {"GH-1@review": pc.Entry(0.1, attempts=1)})
    on_default(root, {pc.LEDGER_FILE: pc.render_ledger(held)})

    await reflect(cfg, ports)

    record = pc.parse_block(tracker.pull_requests[-1][2])
    assert record is not None and list(record.tasks) == ["GH-1@review"]


def playbook_worktree(ports: Ports) -> Path:
    return ports.workspace.task_checkout("playbook").path


@pytest.mark.parametrize("detached", [False, True])
async def test_a_worktree_with_work_in_it_stops_the_run_and_keeps_every_file(tmp_path, detached):
    root, cfg, ports, tracker = tracked(tmp_path, 2)
    await reflect(cfg, ports)
    worktree = playbook_worktree(ports)
    (worktree / "notes.txt").write_text("mine", encoding="utf-8")
    if detached:
        git(worktree, "checkout", "-q", "--detach")
        git(worktree, "add", "notes.txt")
        git(worktree, "commit", "-qm", "on no branch")
    else:
        (worktree / pc.LEDGER_FILE).write_text("edited", encoding="utf-8")
    state = git(worktree, "status", "--porcelain"), git(worktree, "rev-parse", "HEAD")
    named = "on no branch" if detached else f"{pc.LEDGER_FILE}, notes.txt"

    with pytest.raises(ValueError, match=f"{worktree}.*{named}"):
        await reflect(cfg, ports)

    assert (git(worktree, "status", "--porcelain"), git(worktree, "rev-parse", "HEAD")) == state
    assert (worktree / "notes.txt").read_text(encoding="utf-8") == "mine"
    assert isinstance(ports.runner, ScriptedRunner) and len(ports.runner.calls) == 1


async def test_a_worktree_that_lost_its_git_file_is_kept_aside_and_the_run_delivers(tmp_path):
    root, cfg, ports, tracker = tracked(tmp_path, 2)
    await reflect(cfg, ports)
    worktree = playbook_worktree(ports)
    (worktree / "notes.txt").write_text("mine", encoding="utf-8")
    (worktree / ".git").unlink()

    outcome = await reflect(cfg, ports)

    assert outcome.reflected == 1
    [kept] = root.glob(".agentic/kept/playbook/orphaned-*/notes.txt")
    assert kept.read_text(encoding="utf-8") == "mine"
    assert len(tracker.pull_requests) == 2
    assert git(tmp_path / "origin.git", "rev-parse", PLAYBOOK) == git(root, "rev-parse", PLAYBOOK)


async def test_a_worktree_folder_deleted_by_hand_does_not_block_a_replacement(tmp_path):
    root, cfg, ports, tracker = tracked(tmp_path, 2)
    await reflect(cfg, ports)
    listed(root, tracker, "CLOSED")
    shutil.rmtree(playbook_worktree(ports))

    outcome = await reflect(cfg, ports)

    assert outcome.reflected == 1 and len(archives(root)) == 1


async def test_a_failed_fetch_leaves_the_branch_unsynced_and_says_so(tmp_path, capsys):
    root, cfg, ports, _tracker = tracked(tmp_path, 2)
    await reflect(cfg, ports)
    # The last fetch saw a default that holds the branch and is ahead of the local `main`.
    git(root, "push", "-q", "origin", f"{PLAYBOOK}:main")
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", "-b", "main", str(tmp_path / "origin.git"), str(other))
    git(other, "commit", "-qm", "merged since", "--allow-empty")
    git(other, "push", "-q", "origin", "HEAD:main")
    git(root, "fetch", "-q", "origin")
    default = git(root, "rev-parse", "origin/main")
    git(other, "commit", "-qm", "never fetched", "--allow-empty")
    git(other, "push", "-q", "origin", "HEAD:main")
    # Only the fetch of default fails, on a locked tracking ref it has to move: the remote
    # still answers for the playbook branch.
    (root / ".git/refs/remotes/origin/main.lock").write_text("", encoding="utf-8")
    capsys.readouterr()

    await reflect(cfg, ports)

    err = capsys.readouterr().err
    assert f"{PLAYBOOK} was not synced with default" in err and "fetch failed" in err
    assert not is_in(root, default)


@pytest.mark.parametrize("case", ["listed fork", "unlisted without a block", "unlisted with ours"])
async def test_only_a_pull_request_of_this_repository_is_the_branchs(tmp_path, case):
    root, cfg, ports, tracker = tracked(tmp_path, 2)
    await reflect(cfg, ports)
    body = tracker.pull_requests[-1][2]
    state = "OPEN" if case == "unlisted with ours" else "CLOSED"
    tracker.on_branch[PLAYBOOK] = [BranchPullRequest(9, state, tracker.url)]
    if case == "listed fork":
        tracker.listed = [ListedPullRequest(9, tracker.url, state, body, "", PLAYBOOK, True)]
    if case != "unlisted without a block":
        tracker.bodies[tracker.url] = body

    await reflect(cfg, ports)

    assert not archives(root) and tracker.ci_reads == []
    if case == "unlisted with ours":
        assert len(tracker.pull_requests) == 1 and [n for n, _ in tracker.updated_bodies] == [9]
    else:
        assert len(tracker.pull_requests) == 2


@pytest.mark.parametrize(
    "unknown, reason",
    [("pull request", "cannot be determined"), ("head", "head cannot be read or fetched")],
)
async def test_what_cannot_be_read_stops_the_run_before_any_model_call(tmp_path, unknown, reason):
    root, cfg, ports, tracker = tracked(tmp_path, 2)
    await reflect(cfg, ports)
    if unknown == "head":
        listed(root, tracker, "CLOSED")
        tracker.ci_answers = {}
    else:
        tracker.lookup_error = "gh failed"
    tip = git(root, "rev-parse", PLAYBOOK)

    with pytest.raises(ValueError, match=reason):
        await reflect(cfg, ports)

    assert git(root, "rev-parse", PLAYBOOK) == tip and not archives(root)
    assert isinstance(ports.runner, ScriptedRunner) and len(ports.runner.calls) == 1


def edit_remote(tmp_path: Path, files: dict[str, str]) -> str:
    """Commit `files` on the remote's playbook branch, as someone editing the pull request."""
    other = tmp_path / "editor"
    if not other.exists():
        git(tmp_path, "clone", "-q", str(tmp_path / "origin.git"), str(other))
    git(other, "fetch", "-q", "origin")
    git(other, "checkout", "-q", "-B", PLAYBOOK, f"origin/{PLAYBOOK}")
    for relative, text in files.items():
        (other / relative).write_text(text, encoding="utf-8")
    git(other, "add", "--", *files)
    git(other, "commit", "-qm", "edit on the pull request")
    git(other, "push", "-q", "origin", PLAYBOOK)
    return git(other, "rev-parse", "HEAD")


async def test_the_records_a_remote_edit_added_are_read_after_it_is_merged(tmp_path):
    root, cfg, ports, tracker = tracked(tmp_path, 3)
    await reflect(cfg, ports)
    tracker.listed = [pull_request(tracker, "OPEN")]
    held = ledger_at(root)
    held.tasks["GH-2@review"] = pc.Entry(0.2)
    refusal = pb.Rejected("developer", "standard-other", SECOND.lower())
    edit_remote(
        tmp_path,
        {
            pc.LEDGER_FILE: pc.render_ledger(held),
            pc.REJECTED_FILE: pc.render_rejected([refusal]),
        },
    )

    await reflect(cfg.model_copy(update={"reflect_max_tasks_per_run": 2}), ports)

    assert isinstance(ports.runner, ScriptedRunner) and len(ports.runner.calls) == 2
    assert set(ledger_at(root).tasks) == {"GH-1@review", "GH-2@review", "GH-3@review"}
    assert refused_at(root) == [SECOND.lower()]


class Recording(GitWorkspace):
    """Keeps the lease of every push."""

    def __init__(self, root: Path, cfg: Configuration) -> None:
        super().__init__(root, cfg.git_identity)
        self.leases: list[str | None] = []

    def push(self, branch, *, lease=None):
        self.leases.append(lease)
        super().push(branch, lease=lease)


@pytest.mark.parametrize("unpushed", [False, True])
async def test_a_remote_edit_of_an_open_pull_request_is_included_and_pushed_without_a_lease(
    tmp_path, unpushed
):
    root, cfg, ports, tracker = tracked(tmp_path, 2)
    await reflect(cfg, ports)
    tracker.listed = [pull_request(tracker, "OPEN")]
    edit = edit_remote(tmp_path, {"theirs.txt": "theirs"})
    mine = git(root, "rev-parse", PLAYBOOK)
    if unpushed:
        mine = commit_on_playbook(root, {"mine.txt": "mine"})
    spy = Recording(root, cfg)

    await reflect(cfg, dataclasses.replace(ports, workspace=spy))

    origin = tmp_path / "origin.git"
    assert is_in(origin, edit) and is_in(origin, mine) and spy.leases == [None]
    assert git(origin, "rev-parse", PLAYBOOK) == git(root, "rev-parse", PLAYBOOK)
    assert set(ledger_at(root).tasks) == {"GH-1@review", "GH-2@review"}
    assert [number for number, _ in tracker.updated_bodies] == [7]


@pytest.mark.parametrize("local_branch", [True, False])
async def test_a_remote_edit_squash_merged_leaves_the_next_run_starting_from_default(
    tmp_path, local_branch
):
    """Without the local branch only the remote's verdict needs the pull request's head."""
    root, cfg, ports, tracker = tracked(tmp_path, 2)
    await reflect(cfg, ports)
    edit = edit_remote(tmp_path, {"theirs.txt": "theirs"})
    other = tmp_path / "editor"
    git(other, "checkout", "-q", "-B", "main", "origin/main")
    git(other, "merge", "-q", "--squash", PLAYBOOK)
    git(other, "commit", "-qm", "squash the playbook PR")
    default = git(other, "rev-parse", "HEAD")
    git(other, "push", "-q", "origin", "main")
    tracker.listed = [pull_request(tracker, "MERGED", default)]
    tracker.ci_answers = {tracker.url: CiReport(edit, None, None, None, ())}
    if not local_branch:
        git(root, "branch", "-qD", PLAYBOOK)

    await reflect(cfg, ports)

    assert git(root, "rev-parse", f"{PLAYBOOK}~1") == default
    assert git(root, "show", f"{PLAYBOOK}:theirs.txt") == "theirs"
    assert git(tmp_path / "origin.git", "rev-parse", PLAYBOOK) == git(root, "rev-parse", PLAYBOOK)
    assert tracker.ci_reads == [tracker.url]


class MovingRemote(GitWorkspace):
    """Someone pushes to the playbook branch right after the first read of the remote."""

    def __init__(self, root: Path, cfg: Configuration, move: Callable[[], str]) -> None:
        super().__init__(root, cfg.git_identity)
        self.move = move
        self.moved: list[str] = []

    def remote_tip(self, path, branch, *, bounded=False):
        tip = super().remote_tip(path, branch, bounded=bounded)
        if not self.moved:
            self.moved.append(self.move())
        return tip


async def test_a_remote_that_moves_during_the_run_is_not_overwritten_and_the_next_run_delivers(
    tmp_path,
):
    root, cfg, ports, tracker = tracked(tmp_path, 3)
    await reflect(cfg, ports)
    tracker.listed = [pull_request(tracker, "OPEN")]
    moving = MovingRemote(root, cfg, lambda: edit_remote(tmp_path, {"theirs.txt": "theirs"}))
    origin = tmp_path / "origin.git"

    with pytest.raises(ValueError, match="moved during the run"):
        await reflect(cfg, dataclasses.replace(ports, workspace=moving))

    [edit] = moving.moved
    stranded = git(root, "rev-parse", PLAYBOOK)
    assert git(origin, "rev-parse", PLAYBOOK) == edit
    assert "GH-2@review" in ledger_at(root).tasks and not tracker.updated_bodies

    await reflect(cfg, ports)

    assert is_in(origin, edit) and is_in(origin, stranded)


async def test_a_remote_edit_that_conflicts_with_an_unpushed_commit_stops_the_run(tmp_path):
    root, cfg, ports, tracker = tracked(tmp_path, 2)
    await reflect(cfg, ports)
    tracker.listed = [pull_request(tracker, "OPEN")]
    edit = edit_remote(tmp_path, {"note.txt": "theirs"})
    mine = commit_on_playbook(root, {"note.txt": "mine"})

    with pytest.raises(ValueError, match=f"{mine}.*{edit}"):
        await reflect(cfg, ports)

    assert git(tmp_path / "origin.git", "rev-parse", PLAYBOOK) == edit
    assert git(root, "rev-parse", PLAYBOOK) == mine
    assert isinstance(ports.runner, ScriptedRunner) and len(ports.runner.calls) == 1


class UnreadableRemote(GitWorkspace):
    def remote_tip(self, path, branch, *, bounded=False):
        raise GitError("ls-remote failed")


@pytest.mark.parametrize(
    "case, reason",
    [("edited after it closed", "no open pull request"), ("unreadable", "ls-remote failed")],
)
async def test_a_remote_that_may_not_be_touched_stops_the_run_before_any_model_call(
    tmp_path, case, reason
):
    root, cfg, ports, tracker = tracked(tmp_path, 2)
    await reflect(cfg, ports)
    origin = tmp_path / "origin.git"
    if case == "unreadable":
        unreadable = UnreadableRemote(root, cfg.git_identity)
        ports = dataclasses.replace(ports, workspace=unreadable)
    else:
        listed(root, tracker, "CLOSED")
        edit_remote(tmp_path, {"theirs.txt": "theirs"})
    held = git(origin, "rev-parse", PLAYBOOK)

    with pytest.raises(ValueError, match=reason) as stopped:
        await reflect(cfg, ports)

    assert all(a.removeprefix("refs/heads/") in str(stopped.value) for a in archives(root))
    assert len(archives(root)) == (case == "edited after it closed")
    assert git(origin, "rev-parse", PLAYBOOK) == held
    assert isinstance(ports.runner, ScriptedRunner) and len(ports.runner.calls) == 1


# ---- the failure notice around the verb (GH-1668) ----------------------------------------


def notice_lines(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if "failure notice" in line]


def key_of(root: Path) -> str:
    return hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:12]


def break_the_ledger(root: Path) -> None:
    """Commit a ledger no run can read, so every `reflect` fails."""
    target = root / pc.LEDGER_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("{{{", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "broken ledger")


async def test_a_success_with_no_record_lists_once_and_writes_the_file_under_the_state_dir(
    tmp_path, capsys
):
    root, cfg, ports, _tracker = product(tmp_path, 1)

    await cli._reflect(cfg, ports, None, "2026-10-01")

    assert notice_lines(capsys.readouterr().err) == []
    assert isinstance(ports.inbox, MemoryInbox) and ports.inbox.refs_calls == 1
    path = tmp_path / "xdg-state" / "agentic" / "reflection" / f"{key_of(root)}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert (data["streak"], data["pending"]) == (0, False)


async def test_a_listing_that_raises_changes_nothing_but_one_stderr_line(tmp_path, capsys):
    root, cfg, ports, tracker = product(tmp_path, 1)
    assert isinstance(ports.inbox, MemoryInbox)
    ports.inbox.refs_error = ValueError("gh failed")
    record = FakeReflectionRecord()

    await cli._reflect(cfg, ports, None, "2026-10-01", record=record)

    out, err = capsys.readouterr()
    assert out == f"reflected 1, 0 left for the next run\ncandidate:  {tracker.url}\n"
    assert len(notice_lines(err)) == 1
    assert record.records[key_of(root)].pending


async def test_the_third_failing_run_opens_one_issue_in_the_products_tracker(tmp_path):
    root, cfg, ports, tracker = product(tmp_path, 1)
    break_the_ledger(root)
    record = FakeReflectionRecord()
    system = reflect_run.SystemRepo(tracker=MemoryTracker(), inbox=MemoryInbox())
    messages = []

    for n in range(1, 4):
        assert len(tracker.opened_issues) == 0, n
        with pytest.raises(cli.CannotStart) as caught:
            await cli._reflect(cfg, ports, None, None, system=system, record=record)
        messages.append(str(caught.value))

    assert len(set(messages)) == 1 and messages[0].startswith("reflect: ")
    assert len(tracker.opened_issues) == 1 and tracker.opened_label_sets == [()]
    assert isinstance(system.tracker, MemoryTracker) and system.tracker.open_issue_calls == 0
    assert record.records[key_of(root)].streak == 3


async def test_a_system_repo_that_cannot_be_built_is_a_failed_run(tmp_path, monkeypatch):
    root, cfg, ports, _tracker = product(tmp_path, 1)
    record = FakeReflectionRecord()

    def refused(*args, **kwargs):
        raise ValueError("no token")

    monkeypatch.setattr(cli.composition, "system_repo", refused)

    with pytest.raises(cli.CannotStart, match="reflect: no token"):
        await cli._reflect(cfg, ports, None, "2026-10-01", record=record)

    assert record.records[key_of(root)].streak == 1


async def test_a_bug_escapes_as_itself_and_counts_as_a_failed_run(tmp_path, monkeypatch):
    root, cfg, ports, _tracker = product(tmp_path, 1)
    record = FakeReflectionRecord()
    bug = KeyError("a bug")

    async def broken(*args, **kwargs):
        raise bug

    monkeypatch.setattr(reflect_run, "reflect_task", broken)

    with pytest.raises(KeyError) as caught:
        await cli._reflect(cfg, ports, None, "2026-10-01", record=record)

    assert caught.value is bug
    assert record.records[key_of(root)].streak == 1


async def test_the_record_is_touched_only_under_the_lock_and_not_when_it_is_refused(tmp_path):
    _root, cfg, ports, _tracker = product(tmp_path, 1)
    lock = cli._lock_for(cfg)
    held: list[bool] = []

    class Watched(FakeReflectionRecord):
        def load(self, product):
            held.append(lock.read("playbook") is not None)
            return super().load(product)

        def save(self, product, health):
            held.append(lock.read("playbook") is not None)
            super().save(product, health)

    await cli._reflect(cfg, ports, None, "2026-10-01", run_lock=lock, record=Watched())
    assert held and all(held)

    held.clear()
    lock.acquire("playbook", "another run")
    with pytest.raises(cli.CannotStart):
        await cli._reflect(cfg, ports, None, "2026-10-01", run_lock=lock, record=Watched())
    assert held == []
