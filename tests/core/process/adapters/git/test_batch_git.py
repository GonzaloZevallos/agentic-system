"""GH-1479: `GitBatch` on a temporary repository with a bare `origin` -- the cumulative merge a
landing batch is built from, one step at a time, the trees it compares and the publication of a
batch head outside `refs/heads/`."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from agentic.core.process.adapters.git.batch_git import GitBatch
from agentic.core.process.application.ports import (
    GitError,
    MergeStepClean,
    MergeStepConflict,
    MergeStepUnread,
)
from agentic.shared.configuration import Configuration

IDENTITY = Configuration(product_dir=Path("/tmp/p")).git_identity


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def commit(repo: Path, branch: str, name: str, content: str, *, base: str = "master") -> str:
    """A commit on `branch`, cut from `base`, writing `content` to `name`; master is left
    checked out and the commit is pushed to `origin`."""
    git("checkout", "-q", "-B", branch, base, cwd=repo)
    (repo / name).write_text(content)
    git("add", "-A", cwd=repo)
    git("commit", "-q", "-m", f"{branch}: {name}", cwd=repo)
    sha = git("rev-parse", "HEAD", cwd=repo)
    git("push", "-q", "origin", branch, cwd=repo)
    git("checkout", "-q", "master", cwd=repo)
    return sha


@pytest.fixture
def origin(tmp_path: Path) -> Path:
    path = tmp_path / "origin.git"
    git("init", "-q", "--bare", "-b", "master", str(path), cwd=tmp_path)
    return path


@pytest.fixture
def repo(tmp_path: Path, origin: Path) -> Path:
    root = tmp_path / "product"
    git("clone", "-q", str(origin), str(root), cwd=tmp_path)
    git("checkout", "-q", "-B", "master", cwd=root)
    (root / "shared.txt").write_text("base\n")
    git("add", "-A", cwd=root)
    git("commit", "-q", "-m", "v0", cwd=root)
    git("push", "-q", "origin", "master", cwd=root)
    return root


@pytest.fixture
def batch(repo: Path) -> GitBatch:
    return GitBatch(repo, IDENTITY)


def master_of(repo: Path) -> str:
    return git("rev-parse", "master", cwd=repo)


def test_a_chain_of_steps_skips_the_conflicting_member_and_matches_real_merges(batch, repo):
    first = commit(repo, "first", "shared.txt", "first\n")
    second = commit(repo, "second", "second.txt", "second\n")
    clashing = commit(repo, "clashing", "shared.txt", "clashing\n")
    last = commit(repo, "last", "last.txt", "last\n")
    master = master_of(repo)

    prefix, steps = master, []
    for head in (first, second, clashing, last):
        step = batch.merge_step(prefix, head)
        steps.append(step)
        if isinstance(step, MergeStepClean):
            prefix = step.commit

    assert [type(step) for step in steps] == [
        MergeStepClean,
        MergeStepClean,
        MergeStepConflict,
        MergeStepClean,
    ]
    git("checkout", "-q", "--detach", master, cwd=repo)
    for head, step in zip((first, second, clashing, last), steps, strict=True):
        if not isinstance(step, MergeStepClean):
            continue
        git("merge", "-q", "--no-ff", "-m", "real", head, cwd=repo)
        real = git("rev-parse", "HEAD^{tree}", cwd=repo)
        assert step.tree == real
        assert batch.tree_of(step.commit) == real


def test_a_prefix_commit_depends_only_on_the_base_commit_and_the_head(
    batch, repo, origin, tmp_path, monkeypatch
):
    monkeypatch.setenv("GIT_COMMITTER_DATE", "@1000000000 +0300")
    base = commit(repo, "base", "base.txt", "base\n")
    monkeypatch.delenv("GIT_COMMITTER_DATE")
    head = commit(repo, "head", "head.txt", "head\n")
    other = tmp_path / "other"
    git("clone", "-q", str(origin), str(other), cwd=tmp_path)
    git("config", "i18n.commitEncoding", "ISO-8859-1", cwd=other)

    once = batch.merge_step(base, head)
    again = batch.merge_step(base, head)
    elsewhere = GitBatch(other, IDENTITY).merge_step(base, head)

    assert isinstance(once, MergeStepClean)
    assert once == again == elsewhere
    shown = git("show", "-s", "--format=%P|%ad|%cd|%cn|%B", "--date=raw", once.commit, cwd=repo)
    assert shown == (
        f"{base} {head}|1000000000 +0000|1000000000 +0000|{IDENTITY['GIT_COMMITTER_NAME']}|"
        f"agentic batch prefix: {head} onto {base}"
    )


def test_a_member_that_changes_nothing_is_clean_with_the_base_tree(batch, repo):
    head = commit(repo, "member", "member.txt", "member\n")
    git("merge", "-q", "--no-ff", "-m", "landed already", head, cwd=repo)

    step = batch.merge_step(master_of(repo), head)

    assert isinstance(step, MergeStepClean)
    assert step.tree == batch.tree_of(master_of(repo))


def refs(repo: Path, namespace: str = "refs/") -> dict[str, str]:
    listed = git("for-each-ref", "--format=%(refname) %(objectname)", namespace, cwd=repo)
    return dict(line.split(" ") for line in listed.splitlines())


DISPATCH_REF = "refs/agentic-ci-dispatch/batch-GH-12"


def test_a_publication_is_under_the_dispatch_namespace_and_the_next_one_overwrites_it(
    batch, repo, origin
):
    first = commit(repo, "first", "first.txt", "first\n")
    second = commit(repo, "second", "second.txt", "second\n")
    heads = refs(origin, "refs/heads/")
    prefix = batch.merge_step(master_of(repo), first)
    assert isinstance(prefix, MergeStepClean)

    batch.publish_batch("GH-12", prefix.commit)
    assert refs(origin)[DISPATCH_REF] == prefix.commit
    batch.publish_batch("GH-12", second)

    assert refs(origin)[DISPATCH_REF] == second
    assert refs(origin, "refs/heads/") == heads


def test_a_refused_push_is_a_git_error_with_what_git_said(batch, repo, origin):
    hook = origin / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho 'not today' >&2\nexit 1\n")
    hook.chmod(0o755)

    with pytest.raises(GitError) as raised:
        batch.publish_batch("GH-12", master_of(repo))

    assert "not today" in raised.value.stderr
    assert DISPATCH_REF not in refs(origin)


def test_a_refused_push_whose_remote_prints_non_utf8_bytes_is_still_a_git_error(
    batch, repo, origin
):
    hook = origin / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nprintf 'not today \\377\\n' >&2\nexit 1\n")
    hook.chmod(0o755)

    with pytest.raises(GitError) as raised:
        batch.publish_batch("GH-12", master_of(repo))

    assert "not today �" in raised.value.stderr


def test_a_fetch_whose_remote_prints_non_utf8_bytes_still_reads(repo, origin, tmp_path):
    clone = tmp_path / "behind"
    git("clone", "-q", str(origin), str(clone), cwd=tmp_path)
    head = commit(repo, "late", "late.txt", "late\n")
    noisy = tmp_path / "noisy-upload-pack"
    noisy.write_text("#!/bin/sh\nprintf '\\377\\n' >&2\nexec git-upload-pack \"$@\"\n")
    noisy.chmod(0o755)
    git("config", "remote.origin.uploadpack", str(noisy), cwd=clone)
    behind = GitBatch(clone, IDENTITY)

    assert behind.fetch_commit(head) is True
    assert isinstance(behind.merge_step(master_of(clone), head), MergeStepClean)


def checkout_state(repo: Path) -> tuple[object, ...]:
    return (
        refs(repo, "refs/heads/"),
        git("symbolic-ref", "HEAD", cwd=repo),
        git("status", "--porcelain", cwd=repo),
    )


def test_no_method_touches_a_local_branch_head_index_or_working_tree(batch, repo):
    head = commit(repo, "member", "member.txt", "member\n")
    (repo / "shared.txt").write_text("staged\n")
    git("add", "shared.txt", cwd=repo)
    (repo / "loose.txt").write_text("untracked\n")
    before = checkout_state(repo)

    step = batch.merge_step(master_of(repo), head)
    assert isinstance(step, MergeStepClean)
    assert checkout_state(repo) == before
    batch.tree_of(step.commit)
    assert checkout_state(repo) == before
    batch.publish_batch("GH-12", step.commit)
    assert checkout_state(repo) == before


def test_a_head_only_origin_has_is_unread_until_it_is_fetched(repo, origin, tmp_path):
    clone = tmp_path / "behind"
    git("clone", "-q", str(origin), str(clone), cwd=tmp_path)
    head = commit(repo, "late", "late.txt", "late\n")
    behind = GitBatch(clone, IDENTITY)

    assert behind.merge_step(master_of(clone), head) == MergeStepUnread()
    assert behind.merge_step(head, master_of(clone)) == MergeStepUnread()
    assert behind.tree_of(head) is None

    assert behind.fetch_commit(head) is True
    assert isinstance(behind.merge_step(master_of(clone), head), MergeStepClean)
    assert behind.tree_of(head) == git("rev-parse", f"{head}^{{tree}}", cwd=repo)


def test_a_commit_that_exists_nowhere_is_unread(batch, repo):
    missing = "1" * 40

    assert batch.merge_step(master_of(repo), missing) == MergeStepUnread()
    assert batch.merge_step(missing, master_of(repo)) == MergeStepUnread()
    assert batch.tree_of(missing) is None


def test_unrelated_histories_are_unread_not_a_conflict(batch, repo):
    git("checkout", "-q", "--orphan", "island", cwd=repo)
    git("commit", "-q", "-m", "island", cwd=repo)
    island = git("rev-parse", "HEAD", cwd=repo)
    git("checkout", "-q", "master", cwd=repo)

    assert batch.merge_step(master_of(repo), island) == MergeStepUnread()


def test_a_prefix_commit_git_refuses_to_write_is_unread(repo):
    head = commit(repo, "member", "member.txt", "member\n")
    nameless = GitBatch(repo, {**IDENTITY, "GIT_COMMITTER_NAME": ""})

    assert nameless.merge_step(master_of(repo), head) == MergeStepUnread()


def stall(monkeypatch: pytest.MonkeyPatch, subcommand: str) -> list[float | None]:
    """Every git call of the adapter is recorded with its timeout; the ones of `subcommand`
    time out instead of running."""
    run = subprocess.run
    timeouts: list[float | None] = []

    def fake(argv, **kwargs):
        if "env" not in kwargs:  # the test's own git, never the adapter's
            return run(argv, **kwargs)
        timeouts.append(kwargs.get("timeout"))
        if subcommand in argv:
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"], stderr=b"slow remote")
        return run(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake)
    return timeouts


@pytest.mark.parametrize("subcommand", ["cat-file", "merge-tree", "show", "commit-tree"])
def test_a_merge_step_that_times_out_is_unread(batch, repo, monkeypatch, subcommand):
    head = commit(repo, "member", "member.txt", "member\n")
    master = master_of(repo)
    timeouts = stall(monkeypatch, subcommand)

    assert batch.merge_step(master, head) == MergeStepUnread()
    assert timeouts and all(timeouts)


def test_a_fetch_that_times_out_is_unread_and_no_tree(batch, repo, monkeypatch):
    master = master_of(repo)
    timeouts = stall(monkeypatch, "fetch")

    assert batch.fetch_commit("1" * 40) is False
    assert batch.merge_step(master, "1" * 40) == MergeStepUnread()
    assert batch.tree_of("1" * 40) is None
    assert timeouts and all(timeouts)


def test_an_unknown_sha_is_not_fetched(batch):
    assert batch.fetch_commit("1" * 40) is False


def test_a_fetch_from_a_failing_remote_is_absent(repo, origin, tmp_path):
    clone = tmp_path / "behind"
    git("clone", "-q", str(origin), str(clone), cwd=tmp_path)
    head = commit(repo, "late", "late.txt", "late\n")
    git("remote", "set-url", "origin", str(tmp_path / "gone.git"), cwd=clone)

    assert GitBatch(clone, IDENTITY).fetch_commit(head) is False


def test_a_repository_git_cannot_run_in_is_absent(tmp_path):
    assert GitBatch(tmp_path / "gone", IDENTITY).fetch_commit("1" * 40) is False


def adapter_calls(
    monkeypatch: pytest.MonkeyPatch, *, skip: str | None = None
) -> list[tuple[list[str], dict[str, str]]]:
    """The argv and environment of every git call of the adapter; a call of `skip` reports
    success without running."""
    run = subprocess.run
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake(argv, **kwargs):
        if "env" not in kwargs:  # the test's own git, never the adapter's
            return run(argv, **kwargs)
        calls.append((list(argv), dict(kwargs["env"])))
        if skip in argv:
            return subprocess.CompletedProcess(argv, 0)
        return run(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake)
    return calls


def test_a_fetch_git_calls_a_success_is_absent_when_the_commit_is_not_here(batch, monkeypatch):
    calls = adapter_calls(monkeypatch, skip="fetch")

    assert batch.fetch_commit("1" * 40) is False
    assert any("fetch" in argv for argv, _ in calls)


def test_a_commit_already_here_is_present_without_a_fetch(batch, repo, monkeypatch):
    master = master_of(repo)
    calls = adapter_calls(monkeypatch)

    assert batch.fetch_commit(master) is True
    assert calls and not any("fetch" in argv for argv, _ in calls)


def test_no_read_fetches_or_lets_git_fetch_lazily(batch, repo, monkeypatch):
    head = commit(repo, "member", "member.txt", "member\n")
    master = master_of(repo)
    missing = "1" * 40
    monkeypatch.delenv("GIT_NO_LAZY_FETCH", raising=False)
    calls = adapter_calls(monkeypatch)

    assert isinstance(batch.merge_step(master, head), MergeStepClean)
    assert batch.tree_of(head) is not None
    assert batch.merge_step(master, missing) == MergeStepUnread()
    assert batch.merge_step(missing, head) == MergeStepUnread()
    assert batch.tree_of(missing) is None

    ran = {word for argv, _ in calls for word in argv}
    assert {"cat-file", "merge-tree", "show", "commit-tree", "rev-parse"} <= ran
    assert "fetch" not in ran
    assert [argv for argv, env in calls if env.get("GIT_NO_LAZY_FETCH") != "1"] == []


@pytest.mark.parametrize("subcommand", ["cat-file", "rev-parse"])
def test_a_tree_read_that_times_out_is_none(batch, repo, monkeypatch, subcommand):
    master = master_of(repo)
    timeouts = stall(monkeypatch, subcommand)

    assert batch.tree_of(master) is None
    assert timeouts and all(timeouts)


def test_a_push_that_times_out_is_a_git_error_with_stderr(batch, repo, monkeypatch):
    master = master_of(repo)
    timeouts = stall(monkeypatch, "push")

    with pytest.raises(GitError) as raised:
        batch.publish_batch("GH-12", master)

    assert raised.value.stderr == "slow remote"
    assert timeouts and all(timeouts)
