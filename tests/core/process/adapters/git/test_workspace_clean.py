"""`is_clean` over a real repository (GH-1570): asking whether a checkout has changes never
rewrites its index, even when the index's cached stat data is stale."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from agentic.core.process.adapters.git import GitWorkspace
from agentic.shared.configuration import Configuration


def git(*args: str, cwd: Path) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        capture_output=True,
        check=True,
    )


def stale_repo(root: Path) -> Path:
    """A repo whose one file has the committed content but a newer mtime than the index
    recorded, which makes a plain `git status` refresh and rewrite the index."""
    root.mkdir()
    git("init", "-q", "-b", "master", cwd=root)
    (root / "a.txt").write_text("a\n")
    git("add", "-A", cwd=root)
    git("commit", "-qm", "base", cwd=root)
    os.utime(root / "a.txt", ns=(1_000_000_000, 1_000_000_000))
    return root


def test_is_clean_answers_and_leaves_a_stale_index_as_it_was(tmp_path: Path) -> None:
    root = stale_repo(tmp_path / "p")
    workspace = GitWorkspace(root, Configuration(product_dir=root).git_identity)
    index = root / ".git" / "index"
    before = index.read_bytes(), index.stat().st_mtime_ns

    assert workspace.is_clean(root) is True
    assert (index.read_bytes(), index.stat().st_mtime_ns) == before

    (root / "new.txt").write_text("n\n")
    assert workspace.is_clean(root) is False
    assert (index.read_bytes(), index.stat().st_mtime_ns) == before
