"""GH-492: `Workspace.merge` answers a closed result on a real repository -- `None` for a clean
merge, `MergeConflict` when the merge left unmerged paths, `MergeFailed` for any other
refusal -- and `merge_conflicts` (merge-tree) reads the same pair the same way."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from agentic.core.process.adapters.git import GitWorkspace
from agentic.core.process.adapters.git import workspace as workspace_module
from agentic.core.process.application.ports import MergeConflict, MergeFailed
from agentic.core.process.domain.merge_probe import MergeProbe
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


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "product"
    root.mkdir()
    git("init", "-q", "-b", "master", cwd=root)
    (root / "shared.txt").write_text("base\n")
    (root / "other.txt").write_text("base\n")
    git("add", "-A", cwd=root)
    git("commit", "-q", "-m", "v0", cwd=root)
    git("branch", "clean", cwd=root)
    git("checkout", "-q", "-b", "conflicting", cwd=root)
    (root / "shared.txt").write_text("head\n")
    git("commit", "-qam", "head edit", cwd=root)
    git("checkout", "-q", "clean", cwd=root)
    (root / "added.txt").write_text("added\n")
    git("add", "-A", cwd=root)
    git("commit", "-qm", "clean edit", cwd=root)
    git("checkout", "-q", "master", cwd=root)
    (root / "shared.txt").write_text("master\n")
    git("commit", "-qam", "master edit", cwd=root)
    return root


@pytest.fixture
def workspace(repo: Path) -> GitWorkspace:
    return GitWorkspace(repo, IDENTITY)


def test_a_clean_merge_answers_none_and_commits(workspace, repo):
    assert workspace.merge(repo, "clean") is None
    assert (repo / "added.txt").exists()


def test_a_message_is_the_merge_commit_message(workspace, repo):
    assert workspace.merge(repo, "clean", "fresh run") is None
    assert git("log", "-1", "--format=%s", cwd=repo) == "fresh run"


def test_a_conflicting_edit_of_a_tracked_file_names_the_path(workspace, repo):
    result = workspace.merge(repo, "conflicting")
    assert isinstance(result, MergeConflict)
    assert result.paths == ("shared.txt",)
    assert "CONFLICT" in result.reason


def test_a_conflict_is_undone_so_the_checkout_stays_clean(workspace, repo):
    workspace.merge(repo, "conflicting")
    assert git("status", "--porcelain", cwd=repo) == ""
    assert not (repo / ".git" / "MERGE_HEAD").exists()


def test_a_branch_that_does_not_exist_is_a_failure_not_a_conflict(workspace, repo):
    result = workspace.merge(repo, "no-such-branch")
    assert isinstance(result, MergeFailed)
    assert result.reason == "merge: no-such-branch - not something we can merge"


def test_a_refusal_without_unmerged_paths_is_a_failure(workspace, repo):
    # An untracked file the merge would overwrite: git refuses, no path is left unmerged.
    git("checkout", "-q", "-B", "side", "master~1", cwd=repo)
    (repo / "added.txt").write_text("mine\n")
    result = workspace.merge(repo, "clean")
    assert isinstance(result, MergeFailed)
    assert "added.txt" in result.reason
    assert (repo / "added.txt").read_text() == "mine\n"


def test_merge_tree_and_merge_agree_on_the_conflicting_pair(workspace, repo):
    head, master = git("rev-parse", "conflicting", cwd=repo), git("rev-parse", "master", cwd=repo)
    assert workspace.merge_conflicts(head, master).conflicts is True
    assert isinstance(workspace.merge(repo, "conflicting"), MergeConflict)


def test_merge_tree_and_merge_agree_on_the_clean_pair(workspace, repo):
    head, master = git("rev-parse", "clean", cwd=repo), git("rev-parse", "master", cwd=repo)
    assert workspace.merge_conflicts(head, master).conflicts is False
    assert workspace.merge(repo, "clean") is None


def _diverge(
    root: Path,
    base: dict[str, str],
    head_edit,
    master_edit,
) -> tuple[str, str]:
    """A base commit of `base`, then `head_edit` on one branch and `master_edit` on master;
    returns the two shas (head, master). Each edit is a function of the checkout."""
    root.mkdir()
    git("init", "-q", "-b", "master", cwd=root)
    for name, text in base.items():
        (root / name).write_text(text)
    git("add", "-A", cwd=root)
    git("commit", "-qm", "base", cwd=root)
    git("checkout", "-qb", "head", cwd=root)
    head_edit(root)
    git("add", "-A", cwd=root)
    git("commit", "-qm", "head", cwd=root)
    git("checkout", "-q", "master", cwd=root)
    master_edit(root)
    git("add", "-A", cwd=root)
    git("commit", "-qm", "master", cwd=root)
    return git("rev-parse", "head", cwd=root), git("rev-parse", "master", cwd=root)


def _write(name: str, text: str):
    return lambda root: (root / name).write_text(text)


def test_two_files_edited_on_both_sides_name_both_paths_in_git_order(tmp_path):
    root = tmp_path / "p"
    head, master = _diverge(
        root,
        {"a.txt": "b\n", "b.txt": "b\n"},
        lambda r: (_write("a.txt", "h\n")(r), _write("b.txt", "h\n")(r)),
        lambda r: (_write("a.txt", "m\n")(r), _write("b.txt", "m\n")(r)),
    )
    assert GitWorkspace(root, IDENTITY).merge_conflicts(head, master) == MergeProbe(
        True, ("a.txt", "b.txt")
    )


def test_a_non_conflicting_file_beside_a_conflict_is_not_named(tmp_path):
    root = tmp_path / "p"
    head, master = _diverge(
        root,
        {"a.txt": "b\n", "b.txt": "b\n"},
        lambda r: (_write("a.txt", "h\n")(r), _write("b.txt", "h\n")(r)),
        _write("a.txt", "m\n"),
    )
    assert GitWorkspace(root, IDENTITY).merge_conflicts(head, master) == MergeProbe(
        True, ("a.txt",)
    )


def test_a_clean_merge_is_a_probe_with_no_paths(tmp_path):
    root = tmp_path / "p"
    head, master = _diverge(root, {"a.txt": "b\n"}, _write("c.txt", "h\n"), _write("a.txt", "m\n"))
    assert GitWorkspace(root, IDENTITY).merge_conflicts(head, master) == MergeProbe(False, ())


def test_a_file_deleted_on_one_side_and_edited_on_the_other_has_unknown_paths(tmp_path):
    root = tmp_path / "p"
    head, master = _diverge(
        root,
        {"a.txt": "b\n"},
        lambda r: (r / "a.txt").unlink(),
        _write("a.txt", "m\n"),
    )
    assert GitWorkspace(root, IDENTITY).merge_conflicts(head, master) == MergeProbe(True, None)


def test_a_file_renamed_two_ways_has_unknown_paths(tmp_path):
    root = tmp_path / "p"
    head, master = _diverge(
        root,
        {"a.txt": "b\n"},
        lambda r: (r / "a.txt").rename(r / "b.txt"),
        lambda r: (r / "a.txt").rename(r / "c.txt"),
    )
    assert GitWorkspace(root, IDENTITY).merge_conflicts(head, master) == MergeProbe(True, None)


def test_a_directory_in_the_way_of_a_file_has_unknown_paths(tmp_path):
    root = tmp_path / "p"

    def head_edit(r: Path) -> None:
        (r / "x").mkdir()
        (r / "x" / "y").write_text("h\n")

    head, master = _diverge(root, {"a.txt": "b\n"}, head_edit, _write("x", "m\n"))
    assert GitWorkspace(root, IDENTITY).merge_conflicts(head, master) == MergeProbe(True, None)


def test_a_conflict_in_a_non_utf8_file_name_is_a_conflict_with_unknown_paths(tmp_path):
    root = tmp_path / "p"
    name = os.fsdecode(b"\xff.txt")
    head, master = _diverge(root, {name: "b\n"}, _write(name, "h\n"), _write(name, "m\n"))
    assert GitWorkspace(root, IDENTITY).merge_conflicts(head, master) == MergeProbe(True, None)


def test_the_probe_runs_merge_tree_with_name_only_z_under_the_c_locale(
    workspace, repo, monkeypatch
):
    head, master = git("rev-parse", "conflicting", cwd=repo), git("rev-parse", "master", cwd=repo)
    seen: list[tuple[list[str], dict[str, str], bool | None]] = []
    real_run = subprocess.run

    def spy(cmd, **kwargs):
        if cmd[1] == "merge-tree":
            seen.append((cmd, kwargs["env"], kwargs.get("text")))
        return real_run(cmd, **kwargs)

    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
    monkeypatch.setattr(workspace_module.subprocess, "run", spy)
    assert workspace.merge_conflicts(head, master) == MergeProbe(True, ("shared.txt",))
    [(cmd, env, text)] = seen
    assert cmd[1:] == ["merge-tree", "--write-tree", "--name-only", "-z", master, head]
    assert env["LC_ALL"] == "C"
    assert not text


def test_a_merge_tree_exit_that_is_not_zero_or_one_is_unread(workspace, repo, monkeypatch):
    # An old git rejects --write-tree with exit 129: unread, never a verdict.
    head, master = git("rev-parse", "conflicting", cwd=repo), git("rev-parse", "master", cwd=repo)
    monkeypatch.setattr(
        workspace,
        "_run_bytes",
        lambda *args: subprocess.CompletedProcess(args, 129, b"", b"usage"),
    )
    assert workspace.merge_conflicts(head, master) is None
