"""`DesignDirectionReader` over git: the design direction of a product as a commit of its repo
holds it, read with plumbing only and never from the worktree.

Every git call goes through `_run`, the one place a subprocess starts: an argv list, no shell,
the product directory as `cwd`, a timeout and a scrubbed environment. A refusal carries its
cause alone (`DesignDirectionUnreadable`): git's output, paths and ids never leave this module.
The runner and the environment are this module's own, not shared with the spec reader.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping
from pathlib import Path

from ....process.application.ports import DesignDirectionUnreadable
from ....process.domain.spec_delivery import spec_commit_ok
from ...domain.design_direction import DESIGN_DIRECTION, MOODBOARD_DIR

GIT_TIMEOUT_S = 30.0
DIRECTION_MAX_BYTES = 64 * 1024
MOODBOARD_MAX_ENTRIES = 500

_REGULAR_FILE_MODES = frozenset({b"100644", b"100755"})


def _git_env(environ: Mapping[str, str]) -> dict[str, str]:
    """`environ` without any `GIT_*` key (a `GIT_DIR` or an index of the caller must not decide
    what is read), then the four settings that keep git inside the repo's own objects."""
    env = {key: value for key, value in environ.items() if not key.startswith("GIT_")}
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    env["GIT_NO_LAZY_FETCH"] = "1"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _run(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[bytes]:
    """The only git subprocess of this module. Raises `DesignDirectionUnreadable("git")` on a
    timeout or an `OSError` and nothing else: every exit code returns, for the caller to read."""
    try:
        return subprocess.run(
            argv,
            cwd=cwd,
            shell=False,
            capture_output=True,
            timeout=GIT_TIMEOUT_S,
            env=_git_env(os.environ),
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        raise DesignDirectionUnreadable("git") from None


class GitDesignDirectionReader:
    def __init__(self, product_dir: Path):
        self.product_dir = product_dir

    def read(self, commit: str) -> tuple[str | None, tuple[str, ...]]:
        if not spec_commit_ok(commit):
            raise DesignDirectionUnreadable("commit")
        self._require_commit(commit)
        return self._text(commit), self._moodboard(commit)

    def _require_commit(self, commit: str) -> None:
        result = _run(
            ["git", "rev-parse", "--verify", "--quiet", "--end-of-options", f"{commit}^{{commit}}"],
            self.product_dir,
        )
        if result.returncode == 1:
            raise DesignDirectionUnreadable("commit")
        if result.returncode != 0:
            raise DesignDirectionUnreadable("git")
        if result.stdout.decode("ascii", errors="replace").strip() != commit:
            raise DesignDirectionUnreadable("commit")

    def _text(self, commit: str) -> str | None:
        """The direction at `commit`, or None when it holds no regular file there."""
        listing = _run(
            ["git", "ls-tree", "-l", "-z", commit, "--", DESIGN_DIRECTION], self.product_dir
        )
        if listing.returncode != 0:
            raise DesignDirectionUnreadable("git")
        records = [record for record in listing.stdout.split(b"\0") if record]
        if not records:
            return None
        left, _, _name = records[0].partition(b"\t")
        fields = left.split()
        if len(records) != 1 or len(fields) != 4:
            raise DesignDirectionUnreadable("git")
        mode, kind, sha, size = fields
        if kind != b"blob" or mode not in _REGULAR_FILE_MODES:
            return None
        if not size.isdigit():
            raise DesignDirectionUnreadable("git")
        if int(size) > DIRECTION_MAX_BYTES:
            raise DesignDirectionUnreadable("too_large")
        blob = _run(["git", "cat-file", "blob", sha.decode("ascii")], self.product_dir)
        if blob.returncode != 0:
            raise DesignDirectionUnreadable("git")
        if len(blob.stdout) > DIRECTION_MAX_BYTES:
            raise DesignDirectionUnreadable("too_large")
        try:
            return blob.stdout.decode("utf-8")
        except UnicodeDecodeError:
            raise DesignDirectionUnreadable("encoding") from None

    def _moodboard(self, commit: str) -> tuple[str, ...]:
        """The regular files under the moodboard directory at `commit`, relative to it. An
        absent directory, or a file where the directory should be, is empty."""
        directory = f"{commit}:{MOODBOARD_DIR.rstrip('/')}"
        kind = _run(["git", "cat-file", "-t", directory], self.product_dir)
        if kind.returncode != 0 or kind.stdout.strip() != b"tree":
            return ()
        listing = _run(["git", "ls-tree", "-r", "-z", directory], self.product_dir)
        if listing.returncode != 0:
            raise DesignDirectionUnreadable("git")
        names: list[bytes] = []
        for record in listing.stdout.split(b"\0"):
            if not record:
                continue
            left, separator, name = record.partition(b"\t")
            fields = left.split()
            if not separator or len(fields) != 3:
                raise DesignDirectionUnreadable("git")
            # Symlinks and submodules are dropped before the count: they are not files.
            if fields[0] in _REGULAR_FILE_MODES:
                names.append(name)
        if len(names) > MOODBOARD_MAX_ENTRIES:
            raise DesignDirectionUnreadable("too_many_entries")
        try:
            return tuple(name.decode("utf-8") for name in names)
        except UnicodeDecodeError:
            raise DesignDirectionUnreadable("encoding") from None
