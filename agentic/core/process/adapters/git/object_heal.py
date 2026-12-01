"""The empty-object heal of a product checkout (GH-1295): what `GitWorkspace.heal_objects`
delegates to. The only module that reads or writes the heal marker, `heal.lock` and the
quarantine directory. It reads no environment variable: git's arrives through `env`."""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import os
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path

from ...application.ports import CheckoutCorrupt, FreeSpace
from ...domain.git_objects import (
    HealMarker,
    HealReport,
    HealState,
    heal_due,
    loose_object,
    parse_marker,
    render_marker,
)

# How long one `fsck --connectivity-only` (and the local `rev-parse` that finds the common
# dir) may take. Declared, not measured; `workspace.py` re-exports it for the heal window.
FSCK_TIMEOUT_S: float = 120
_MARKER = "heal.json"
_LOCK = "heal.lock"
_LOGGED_MOVES = 50
_TAIL_LINES = 20
_TAIL_CHARS = 2000
_OUT_OF_SPACE = (errno.ENOSPC, errno.EDQUOT)


def heal(
    product_dir: Path,
    *,
    quarantine: Path,
    free_space: FreeSpace,
    floor_bytes: int,
    window_s: float,
    env: Callable[[], Mapping[str, str]],
    remote: Callable[[], str | None],
    fetch: Callable[[str], str | None],
    git: Callable[..., subprocess.CompletedProcess[str]],
    clock: Callable[[], datetime],
) -> HealReport:
    """Move the empty loose objects of `product_dir`'s repository into `quarantine`, fetch
    the tracked remote and check connectivity with `fsck`. A healthy repository costs one
    `lstat` per loose object: no subprocess, no lock, no write. Never deletes a file that
    has content. Raises `CheckoutCorrupt` when `fsck` is still red, `RuntimeError` when
    `quarantine` lies inside the repository or the checkout. `free_space`, `floor_bytes`
    and `env` are accepted for the refetch that a later part adds and not read here."""
    common = _common_dir(product_dir, git)
    if common is None:
        return HealReport("none", 0, "")
    empties, found = _empty_objects(common)
    root = quarantine.resolve()
    state_dir = root / hashlib.sha256(str(common).encode()).hexdigest()[:16]
    marker_path = state_dir / _MARKER
    decision = heal_due(_read_marker(marker_path), clock(), found, window_s)
    if decision != "heal":
        return HealReport(decision, 0, "")
    if state_dir.is_relative_to(common) or state_dir.is_relative_to(product_dir.resolve()):
        raise RuntimeError("quarantine lies inside the repository or its checkout")
    try:
        for directory in (root, state_dir):
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock_fd = os.open(state_dir / _LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        # The error's message names the quarantine: it must not travel with the exception.
        raise CheckoutCorrupt(common, "", "move_failed") from None
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return HealReport("wait", 0, "refetch_contended")
        again = heal_due(_read_marker(marker_path), clock(), found, window_s)
        if again != "heal":
            return HealReport(again, 0, "")
        return _heal_locked(
            product_dir, common, empties, root, state_dir, remote, fetch, git, clock, window_s
        )
    finally:
        os.close(lock_fd)


def _heal_locked(
    product_dir: Path,
    common: Path,
    empties: list[Path],
    root: Path,
    state_dir: Path,
    remote: Callable[[], str | None],
    fetch: Callable[[str], str | None],
    git: Callable[..., subprocess.CompletedProcess[str]],
    clock: Callable[[], datetime],
    window_s: float,
) -> HealReport:
    marker_path = state_dir / _MARKER

    def mark(state: HealState) -> bool:
        """Write the marker; False when the volume would not take it (the report stands)."""
        text = render_marker(HealMarker(state, clock()))
        temp = state_dir / f"{_MARKER}.tmp"
        try:
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as handle:
                handle.write(text)
            os.replace(temp, marker_path)
        except OSError:
            return False
        return True

    moved = 0
    if empties:
        if not mark("moving"):
            raise CheckoutCorrupt(common, "", "move_failed")
        moved, out_of_space = _move_all(empties, state_dir, common)
        if out_of_space:
            mark("no_space")
            return HealReport("no_space", moved, "")
    name = remote()
    if name is not None and fetch(name) is not None:
        mark("unreachable")
        return HealReport("unreachable", moved, "fetch_failed")
    try:
        fsck = git("fsck", "--connectivity-only", timeout=FSCK_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        mark("unreachable")
        return HealReport("unreachable", moved, "fsck_timed_out")
    if fsck.returncode == 0:
        # Settled: the marker moves aside, so `heal_due` sees none and nothing is deleted.
        with contextlib.suppress(OSError):
            os.replace(marker_path, state_dir / f"heal.healed.{time.time_ns()}")
        return HealReport("healed", moved, "")
    raise CheckoutCorrupt(
        common, _fsck_tail(fsck.stdout + fsck.stderr, root), "refetch_unavailable"
    )


def _common_dir(
    product_dir: Path, git: Callable[..., subprocess.CompletedProcess[str]]
) -> Path | None:
    """The repository's common dir, read from files; git itself answers only when they are
    ambiguous. None when neither can say."""
    try:
        dot_git = product_dir / ".git"
        if dot_git.is_dir():
            return dot_git.resolve()
        lines = dot_git.read_text().splitlines()
        if len(lines) == 1 and lines[0].startswith("gitdir: "):
            gitdir = (product_dir / lines[0].removeprefix("gitdir: ").strip()).resolve()
            pointer = gitdir / "commondir"
            target = (gitdir / pointer.read_text().strip()) if pointer.is_file() else gitdir
            if (target / "objects").is_dir():
                return target.resolve()
    except (OSError, UnicodeDecodeError):
        pass
    try:
        out = git("rev-parse", "--git-common-dir", timeout=FSCK_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0 or not out.stdout.strip():
        return None
    return (product_dir / out.stdout.strip()).resolve()


def _empty_objects(common: Path) -> tuple[list[Path], bool]:
    """The zero-byte loose objects under `<common>/objects/xx`, by one `scandir` pass and
    `lstat`s only; never `tmp_obj_*`, `pack`, `info`, the index or refs."""
    empties: list[Path] = []
    try:
        with os.scandir(common / "objects") as fanout:
            for directory in fanout:
                if not loose_object(directory.name, "0" * 38):
                    continue
                with os.scandir(directory.path) as entries:
                    for entry in entries:
                        info = entry.stat(follow_symlinks=False)
                        if loose_object(directory.name, entry.name) and (
                            stat.S_ISREG(info.st_mode) and info.st_size == 0
                        ):
                            empties.append(Path(entry.path))
    except OSError:
        pass
    return empties, bool(empties)


def _read_marker(path: Path) -> HealMarker | None:
    try:
        return parse_marker(path.read_bytes().decode(errors="replace"))
    except FileNotFoundError:
        return None
    except OSError:
        return parse_marker("")


def _move_all(empties: list[Path], state_dir: Path, common: Path) -> tuple[int, bool]:
    """Move each empty object to `<state_dir>/<sha>.<epoch_ns>`; returns how many moved and
    True when the volume ran out of space (stopping there). Any other failure raises
    `CheckoutCorrupt`. Logs to stderr: at most 50 moves and the total."""
    moved = 0
    try:
        for source in empties:
            sha = source.parent.name + source.name
            dest = state_dir / f"{sha}.{time.time_ns()}"
            try:
                if not _move(source, dest):
                    continue
            except OSError as err:
                if err.errno in _OUT_OF_SPACE:
                    return moved, True
                name = errno.errorcode.get(err.errno or 0, "UNKNOWN")
                sys.stderr.write(f"agentic: git: could not move empty object {sha}: {name}\n")
                raise CheckoutCorrupt(common, "", "move_failed") from None
            moved += 1
            if moved <= _LOGGED_MOVES:
                sys.stderr.write(f"agentic: git: moved empty object {sha} to {dest}\n")
    finally:
        if moved:
            sys.stderr.write(f"agentic: git: moved {moved} empty objects in total\n")
    return moved, False


def _move(source: Path, dest: Path) -> bool:
    """Rename `source` to `dest`; across volumes, create `dest` empty and unlink the
    zero-byte `source`. False when another process already moved it."""
    try:
        os.rename(source, dest)
        return True
    except FileNotFoundError:
        return False
    except OSError as err:
        if err.errno != errno.EXDEV:
            raise
    os.close(os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    try:
        if os.lstat(source).st_size != 0:
            return False
        os.unlink(source)
    except FileNotFoundError:
        return False
    return True


def _fsck_tail(output: str, root: Path) -> str:
    """The last 20 lines of `output`, at most 2,000 characters, without any line that
    names the quarantine."""
    lines = [line for line in output.splitlines() if str(root) not in line]
    return "\n".join(lines[-_TAIL_LINES:])[-_TAIL_CHARS:]
