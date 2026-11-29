"""`GitWorkspace.first_parent_since` on a real temporary repository: the span it returns, and
every input it must refuse with None rather than a prefix or an empty tuple."""

import subprocess
from pathlib import Path

import pytest

from agentic.core.process.adapters.git.workspace import GitWorkspace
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


def commit(repo: Path, label: str) -> str:
    (repo / f"{label}.txt").write_text(label)
    git("add", "-A", cwd=repo)
    git("commit", "-q", "-m", label, cwd=repo)
    return git("rev-parse", "HEAD", cwd=repo)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    git("init", "-q", "-b", "master", cwd=path)
    return path


@pytest.fixture
def ws(repo: Path) -> GitWorkspace:
    return GitWorkspace(repo, IDENTITY)


def merge_side(repo: Path, name: str) -> tuple[str, str]:
    """A side branch with one commit, merged `--no-ff` into master: (side commit, merge)."""
    git("checkout", "-q", "-b", name, cwd=repo)
    side = commit(repo, name)
    git("checkout", "-q", "master", cwd=repo)
    git("merge", "-q", "--no-ff", "-m", f"merge {name}", name, cwd=repo)
    return side, git("rev-parse", "HEAD", cwd=repo)


def test_the_span_is_the_first_parent_commits_after_last_green_newest_first(repo, ws):
    green = commit(repo, "green")
    side, merge = merge_side(repo, "feature")
    after = commit(repo, "after")
    tip = git("rev-parse", "HEAD", cwd=repo)

    span = ws.first_parent_since(green, tip, 100)

    assert span == (after, merge)
    assert side not in span


def test_last_green_equal_to_the_tip_gives_an_empty_span(repo, ws):
    commit(repo, "a")
    tip = commit(repo, "b")

    assert ws.first_parent_since(tip, tip, 100) == ()


def test_last_green_reachable_only_through_a_second_parent_is_none(repo, ws):
    commit(repo, "base")
    side, _ = merge_side(repo, "feature")
    tip = git("rev-parse", "HEAD", cwd=repo)

    assert ws.first_parent_since(side, tip, 100) is None


def test_a_commit_on_a_sibling_branch_is_none(repo, ws):
    commit(repo, "base")
    git("checkout", "-q", "-b", "other", cwd=repo)
    sibling = commit(repo, "sibling")
    git("checkout", "-q", "master", cwd=repo)
    tip = commit(repo, "tip")

    assert ws.first_parent_since(sibling, tip, 100) is None


def test_an_unknown_sha_is_none(repo, ws):
    tip = commit(repo, "a")

    assert ws.first_parent_since("a" * 40, tip, 100) is None
    assert ws.first_parent_since(tip, "b" * 40, 100) is None


def test_a_short_or_uppercase_sha_is_none_even_when_it_names_a_commit(repo, ws):
    green = commit(repo, "green")
    tip = commit(repo, "tip")

    assert ws.first_parent_since(green[:12], tip, 100) is None
    assert ws.first_parent_since(green.upper(), tip, 100) is None
    assert ws.first_parent_since(green, tip.upper(), 100) is None
    assert ws.first_parent_since(green, tip[:12], 100) is None
    assert ws.first_parent_since(green, tip, 100) == (tip,)


def test_the_window_is_limit_commits_after_last_green_and_one_more_is_none(repo, ws):
    green = commit(repo, "green")
    newer = [commit(repo, f"c{i}") for i in range(3)]
    tip = newer[-1]

    assert ws.first_parent_since(green, tip, 3) == tuple(reversed(newer))
    assert ws.first_parent_since(green, tip, 2) is None


def test_limit_one_with_last_green_the_parent_of_the_tip(repo, ws):
    green = commit(repo, "green")
    tip = commit(repo, "tip")

    assert ws.first_parent_since(green, tip, 1) == (tip,)


@pytest.mark.parametrize("limit", [0, -1, True, False])
def test_a_limit_that_is_not_an_int_of_at_least_one_is_none(repo, ws, limit):
    green = commit(repo, "green")
    tip = commit(repo, "tip")

    assert ws.first_parent_since(green, tip, limit) is None


def test_a_directory_that_is_not_a_repository_is_none(tmp_path):
    ws = GitWorkspace(tmp_path / "nowhere", IDENTITY)

    assert ws.first_parent_since("a" * 40, "b" * 40, 100) is None
