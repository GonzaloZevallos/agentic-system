"""GH-364, subtask `sync-turn-git`: the system's own `merge` and `worktree add` wait on a
git lock and retry when it is still held, so a Developer committing in a sibling worktree
of the same `.git` never fails a turn of the system. Nothing is written to the repository's
config, and an error that is not a lock error is not retried."""

from __future__ import annotations

import subprocess
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest

from agentic.core.process.adapters.git import GitWorkspace
from agentic.core.process.adapters.git import workspace as workspace_module
from agentic.core.process.application.ports import (
    Checkout,
    GitError,
    MergeConflict,
    MergeFailed,
)
from agentic.shared.configuration import Configuration

IDENTITY = Configuration(product_dir=Path("/tmp/p")).git_identity
LOCK_ERROR = "fatal: Unable to create '/p/.git/refs/heads/x.lock': File exists."
REF_LOCK_ERROR = "error: cannot lock ref 'refs/heads/x': is at abc but expected def"


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def completed(code: int, stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], code, stdout="", stderr=stderr)


class Scripted:
    """Stands in for `GitWorkspace._run`: answers the next scripted result for the
    command under test and delegates nothing, recording every argument list."""

    def __init__(self, *results: subprocess.CompletedProcess[str]) -> None:
        self.results = list(results)
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        return self.results.pop(0) if self.results else completed(0)


@pytest.fixture
def sleeps(monkeypatch) -> list[float]:
    waited: list[float] = []
    monkeypatch.setattr(workspace_module.time, "sleep", waited.append)
    return waited


def workspace(tmp_path: Path) -> GitWorkspace:
    return GitWorkspace(tmp_path, IDENTITY)


@pytest.mark.parametrize("error", [LOCK_ERROR, REF_LOCK_ERROR])
def test_a_merge_that_meets_a_held_lock_is_retried_until_it_goes_through(
    tmp_path, monkeypatch, sleeps, error
):
    run = Scripted(completed(128, error), completed(128, error), completed(0))
    monkeypatch.setattr(GitWorkspace, "_run", lambda self, *a, cwd=None: run(*a, cwd=cwd))

    assert workspace(tmp_path).merge(tmp_path, "agentic/GH-1.api") is None

    merges = [call for call in run.calls if "merge" in call]
    assert len(merges) == 3
    assert len(sleeps) == 2 and sleeps[0] < sleeps[1]  # growing backoff


def test_the_wait_travels_as_c_options_of_the_call_and_nothing_else(tmp_path, monkeypatch, sleeps):
    run = Scripted()
    monkeypatch.setattr(GitWorkspace, "_run", lambda self, *a, cwd=None: run(*a, cwd=cwd))

    workspace(tmp_path).merge(tmp_path, "agentic/GH-1.api")

    (call,) = run.calls
    assert call[:4] == (
        "-c",
        f"core.filesRefLockTimeout={workspace_module.LOCK_TIMEOUT_MS}",
        "-c",
        f"core.packedRefsTimeout={workspace_module.LOCK_TIMEOUT_MS}",
    )
    assert "config" not in call


def test_a_merge_that_keeps_meeting_the_lock_gives_up_after_the_bound(
    tmp_path, monkeypatch, sleeps
):
    run = Scripted(*[completed(128, LOCK_ERROR)] * 50)
    monkeypatch.setattr(GitWorkspace, "_run", lambda self, *a, cwd=None: run(*a, cwd=cwd))

    result = workspace(tmp_path).merge(tmp_path, "agentic/GH-1.api")

    assert isinstance(result, MergeFailed) and "Unable to create" in result.reason
    merges = [call for call in run.calls if "merge" in call and "--abort" not in call]
    assert len(merges) == workspace_module.LOCK_RETRIES + 1


def test_a_conflict_is_not_a_lock_error_and_is_not_retried(tmp_path, monkeypatch, sleeps):
    run = Scripted(
        completed(1, "CONFLICT (content): Merge conflict in shared.txt"),
        subprocess.CompletedProcess([], 0, stdout="UU shared.txt\n", stderr=""),
    )
    monkeypatch.setattr(GitWorkspace, "_run", lambda self, *a, cwd=None: run(*a, cwd=cwd))

    result = workspace(tmp_path).merge(tmp_path, "agentic/GH-1.api")

    assert isinstance(result, MergeConflict) and "shared.txt" in result.reason
    assert result.paths == ("shared.txt",)
    assert len([call for call in run.calls if "--no-edit" in call]) == 1
    assert sleeps == []


def test_a_worktree_add_that_meets_a_held_lock_is_retried_and_other_errors_are_not(
    tmp_path, monkeypatch, sleeps
):
    ws = workspace(tmp_path)
    monkeypatch.setattr(ws, "exclude_system_files", lambda: None)
    monkeypatch.setattr(ws, "_branch_exists", lambda branch: True)
    run = Scripted(
        completed(128, LOCK_ERROR),
        completed(0),  # worktree add, second try
        completed(0, ""),  # rev-parse of the base
    )
    monkeypatch.setattr(GitWorkspace, "_run", lambda self, *a, cwd=None: run(*a, cwd=cwd))

    ws.subtask_checkout("GH-1", "api")

    adds = [call for call in run.calls if "worktree" in call and "add" in call]
    assert len(adds) >= 2
    assert all(call[1].startswith("core.filesRefLockTimeout=") for call in adds)

    elsewhere = Scripted(completed(128, "fatal: 'x' is already checked out at '/y'"))
    monkeypatch.setattr(GitWorkspace, "_run", lambda self, *a, cwd=None: elsewhere(*a, cwd=cwd))
    sleeps.clear()
    with pytest.raises(GitError, match="already checked out"):
        ws.detached_checkout("scratch", "abc")
    assert sleeps == []
    assert len(elsewhere.calls) == 1


# -- the same calls on a real `.git`, against the lock file each really takes ----------------
#
# No process races the system's calls here: the test holds the lock file itself, so the
# contention is certain, and frees it only after the call under test has been seen to start.
# The wait is git's own (`-c` keys of the call), so the cases that must wait run without the
# adapter's retries, and the counterparts run without the wait, to show the lock is the cause.

# How long the held lock outlives the start of the call under test.
HOLD_S = 0.5
SUB = "api"


@dataclass
class Repo:
    root: Path
    ws: GitWorkspace
    task: Checkout

    def lock(self, name: str) -> Path:
        return self.root / ".git" / name


@dataclass
class Case:
    """One call of the system that takes a ref lock: the argument git sees it by, the lock
    file it takes (relative to `.git`), the call itself (its failure text, None when it went
    through) and what must hold afterwards."""

    word: str
    lock: str
    call: Callable[[], str | None]
    assert_done: Callable[[], None]
    assert_refused: Callable[[], None]


class Observed:
    """What the test saw, in order: `started`, `released`, `returned`."""

    def __init__(self) -> None:
        self.events: list[str] = []
        self.started = threading.Event()

    def start(self) -> None:
        if not self.started.is_set():
            self.events.append("started")
            self.started.set()


@contextmanager
def holding(
    monkeypatch: pytest.MonkeyPatch, repo: Repo, case: Case, *, releases_on_start: bool
) -> Iterator[Observed]:
    """Hold `case.lock`. A wrapper around the real `GitWorkspace._run` notes when the call
    under test starts; with `releases_on_start` a thread frees the lock `HOLD_S` after that,
    never before it, otherwise the lock is held until the call has returned."""
    seen = Observed()
    original = GitWorkspace._run

    def run(
        self: GitWorkspace, *args: str, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        if case.word in args:
            seen.start()
        return original(self, *args, cwd=cwd)

    monkeypatch.setattr(GitWorkspace, "_run", run)
    lock = repo.lock(case.lock)
    lock.touch(exist_ok=False)

    def release() -> None:
        if seen.started.wait(timeout=30):
            threading.Event().wait(HOLD_S)  # an event nobody sets: a bounded delay
            lock.unlink()
            seen.events.append("released")

    releaser = threading.Thread(target=release) if releases_on_start else None
    if releaser is not None:
        releaser.start()
    try:
        yield seen
    finally:
        if releaser is not None:
            releaser.join(timeout=30)
        lock.unlink(missing_ok=True)


def new_repo(tmp_path: Path) -> Repo:
    root = tmp_path / "product"
    root.mkdir()
    git("init", "-q", "-b", "master", cwd=root)
    (root / "README.md").write_text("v0\n")
    git("add", "-A", cwd=root)
    git("commit", "-q", "-m", "v0", cwd=root)
    ws = GitWorkspace(root, IDENTITY)
    return Repo(root, ws, ws.task_checkout("GH-9"))


def is_ancestor(repo: Repo, commit: str, of: str) -> bool:
    argv = ["git", "merge-base", "--is-ancestor", commit, of]
    return subprocess.run(argv, cwd=repo.root).returncode == 0


def merge_case(repo: Repo) -> Case:
    """`merge` of a subtask branch into the task branch: git takes the task branch's lock."""
    made = repo.ws.subtask_checkout("GH-9", SUB)
    (made.path / "api.txt").write_text("api\n")
    git("add", "-A", cwd=made.path)
    git("commit", "-q", "-m", "api", cwd=made.path)

    def call() -> str | None:
        result = repo.ws.merge(repo.task.path, made.branch)
        if result is None:
            return None
        assert isinstance(result, MergeFailed)
        return result.reason

    def assert_done() -> None:
        assert is_ancestor(repo, made.branch, repo.task.branch)
        assert (repo.task.path / "api.txt").is_file()

    def assert_refused() -> None:
        assert not repo.ws.merge_in_progress(repo.task.path)
        assert not is_ancestor(repo, made.branch, repo.task.branch)

    return Case("merge", "refs/heads/agentic/GH-9.lock", call, assert_done, assert_refused)


def branch_case(repo: Repo) -> Case:
    """The creation of a subtask branch: git takes `refs/heads/agentic/GH-9.<sub>.lock`."""
    branch = f"agentic/GH-9.{SUB}"
    path = repo.root / ".agentic" / "worktrees" / f"GH-9.{SUB}"

    def call() -> str | None:
        try:
            repo.ws.subtask_checkout("GH-9", SUB)
        except GitError as error:
            return str(error)
        return None

    def assert_done() -> None:
        assert git("rev-parse", branch, cwd=repo.root) == git(
            "rev-parse", repo.task.branch, cwd=repo.root
        )
        assert path.is_dir()

    def assert_refused() -> None:
        assert not repo.ws._branch_exists(branch)
        assert not path.exists()

    return Case("branch", f"refs/heads/{branch}.lock", call, assert_done, assert_refused)


CASES = pytest.mark.parametrize("build", [merge_case, branch_case], ids=["merge", "branch"])


def no_option_in_config(repo: Repo) -> None:
    config = repo.lock("config").read_text()
    assert "RefLockTimeout" not in config and "packedRefsTimeout" not in config


@CASES
def test_a_call_waits_on_a_lock_git_holds_and_goes_through_once_it_is_freed(
    tmp_path, monkeypatch, build
):
    """No retries of the adapter: what waits is git, on the `-c` keys the call carries."""
    monkeypatch.setattr(workspace_module, "LOCK_RETRIES", 0)
    repo = new_repo(tmp_path)
    case = build(repo)

    with holding(monkeypatch, repo, case, releases_on_start=True) as seen:
        refusal = case.call()
        seen.events.append("returned")

    assert refusal is None
    assert seen.events == ["started", "released", "returned"]
    assert not repo.lock(case.lock).exists()
    case.assert_done()
    no_option_in_config(repo)


@pytest.mark.parametrize(
    ("options", "retries"),
    [
        pytest.param((), 0, id="no-wait"),
        pytest.param(
            (
                "-c",
                "core.filesRefLockTimeout=200",
                "-c",
                "core.packedRefsTimeout=200",
            ),
            1,
            id="held-past-the-bound",
        ),
    ],
)
@CASES
def test_a_lock_that_is_held_until_the_call_returns_is_refused_and_names_the_lock(
    tmp_path, monkeypatch, build, options, retries
):
    """Without the wait (the counterpart: the lock is the cause of the refusal) and with a
    wait shorter than the hold, the call is refused and says which lock file stopped it."""
    monkeypatch.setattr(workspace_module, "_LOCK_OPTIONS", options)
    monkeypatch.setattr(workspace_module, "LOCK_RETRIES", retries)
    monkeypatch.setattr(workspace_module, "LOCK_BACKOFF_S", 0.01)
    repo = new_repo(tmp_path)
    case = build(repo)

    with holding(monkeypatch, repo, case, releases_on_start=False) as seen:
        refusal = case.call()
        seen.events.append("returned")

    assert refusal is not None and case.lock in refusal
    assert seen.events == ["started", "returned"]
    case.assert_refused()
