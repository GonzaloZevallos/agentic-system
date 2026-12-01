"""The empty-object heal of a product checkout (GH-1295): what `GitWorkspace.heal_objects`
delegates to. The only module that reads or writes the heal marker, `heal.lock` and the
quarantine directory. It reads no environment variable: git's arrives through `env`."""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import json
import os
import signal
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, NoReturn

from ...application.ports import CheckoutCorrupt, FreeSpace
from ...domain.git_objects import (
    HealMarker,
    HealNote,
    HealReport,
    HealState,
    heal_due,
    loose_object,
    parse_marker,
    refetch_due,
    refetch_fits,
    refetch_supported,
    render_marker,
)
from ...domain.instant import parse_instant

# How long one `fsck --connectivity-only` (and the local `rev-parse` that finds the common
# dir) may take. Declared, not measured; `workspace.py` re-exports it for the heal window.
FSCK_TIMEOUT_S: float = 120
# One `git fetch --refetch` may take `REFETCH_TIMEOUT_S`, then gets `REFETCH_GRACE_S` between
# SIGTERM and SIGKILL. Declared, not measured; `workspace.py` re-exports both for the window.
REFETCH_TIMEOUT_S: float = 600
REFETCH_GRACE_S: float = 10
# What reaping a killed refetch may still wait for: a SIGKILLed process is gone at once, so
# this only bounds a process stuck in the kernel.
_REAP_WAIT_S: float = 1
# Launches the refetch; a module attribute so a test can stand in for the child.
popen: Callable[..., subprocess.Popen[bytes]] = subprocess.Popen
RefetchResult = Literal["ok", "failed", "timed_out"]
_MARKER = "heal.json"
_STAMP = "refetch.json"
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
    has content. When `fsck` is still red it escalates to one `git fetch --refetch` of the
    tracked remote, and only when git is 2.36 or later, the last refetch is `HEAL_CORRUPT_RETRY_S`
    old (the `refetch.json` stamp, written before the launch), and `free_space` leaves
    `floor_bytes` free after the pack's size; the refetch gets its own session, no stdin and
    `env()`, and is killed at `REFETCH_TIMEOUT_S`. Raises `CheckoutCorrupt` when `fsck` is
    still red and no refetch cured it (a `corrupt` marker is written first), `RuntimeError`
    when `quarantine` lies inside the repository or the checkout."""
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
            _Locked(product_dir, common, root, state_dir, free_space, floor_bytes, window_s),
            empties,
            remote,
            fetch,
            git,
            env,
            clock,
        )
    finally:
        os.close(lock_fd)


@dataclass(frozen=True)
class _Locked:
    """What a heal that holds `heal.lock` works on."""

    product_dir: Path
    common: Path
    root: Path
    state_dir: Path
    free_space: FreeSpace
    floor_bytes: int
    window_s: float


def _heal_locked(
    where: _Locked,
    empties: list[Path],
    remote: Callable[[], str | None],
    fetch: Callable[[str], str | None],
    git: Callable[..., subprocess.CompletedProcess[str]],
    env: Callable[[], Mapping[str, str]],
    clock: Callable[[], datetime],
) -> HealReport:
    common, state_dir = where.common, where.state_dir

    def mark(state: HealState) -> bool:
        """Write the marker; False when the volume would not take it (the report stands)."""
        return _write_atomic(state_dir, _MARKER, render_marker(HealMarker(state, clock())))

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
    fsck = _fsck(git)
    if fsck is None:
        mark("unreachable")
        return HealReport("unreachable", moved, "fsck_timed_out")
    if fsck.returncode == 0:
        return _settled(state_dir, moved)
    tail = _fsck_tail(fsck.stdout + fsck.stderr, where.root)

    def corrupt(cause: HealNote, text: str = tail) -> NoReturn:
        mark("corrupt")
        raise CheckoutCorrupt(common, text, cause)

    if name is None or not _refetch_supported(git):
        corrupt("refetch_unavailable")
    stamp_path = state_dir / _STAMP
    if not refetch_due(_read_stamp(stamp_path), clock()):
        corrupt("refetch_deferred")
    size = pack_bytes(common, clock(), where.window_s)
    if size is None or not _fits(where, size):
        mark("no_space")
        return HealReport("no_space", moved, "")
    # The stamp comes first: a power cut mid-refetch then only delays the next one.
    if not _write_atomic(state_dir, _STAMP, _render_stamp(clock())):
        mark("no_space")
        return HealReport("no_space", moved, "")
    result = _run_refetch(
        ["fetch", "--refetch", name],
        where.product_dir,
        env(),
        REFETCH_TIMEOUT_S,
        REFETCH_GRACE_S,
        popen,
    )
    if result != "ok":
        mark("unreachable")
        return HealReport(
            "unreachable", moved, "refetch_timed_out" if result == "timed_out" else "refetch_failed"
        )
    again = _fsck(git)
    if again is None:
        mark("unreachable")
        return HealReport("unreachable", moved, "fsck_timed_out")
    if again.returncode == 0:
        return _settled(state_dir, moved)
    corrupt("refetch_incomplete", _fsck_tail(again.stdout + again.stderr, where.root))


def _fsck(
    git: Callable[..., subprocess.CompletedProcess[str]],
) -> subprocess.CompletedProcess[str] | None:
    """One `fsck --connectivity-only`; None when it timed out."""
    try:
        return git("fsck", "--connectivity-only", timeout=FSCK_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return None


def _settled(state_dir: Path, moved: int) -> HealReport:
    """Connectivity is sound: the marker moves aside, so `heal_due` sees none and nothing is
    deleted."""
    with contextlib.suppress(OSError):
        os.replace(state_dir / _MARKER, state_dir / f"heal.healed.{time.time_ns()}")
    return HealReport("healed", moved, "")


def _refetch_supported(git: Callable[..., subprocess.CompletedProcess[str]]) -> bool:
    """Whether the git in use takes `fetch --refetch`: `git --version`, read here and
    nowhere else, interpreted by `refetch_supported`. Unreadable is False."""
    try:
        out = git("--version", timeout=FSCK_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0 and refetch_supported(out.stdout)


def _fits(where: _Locked, size: int) -> bool:
    try:
        reading = where.free_space.read(where.common)
    except OSError:
        return False
    return refetch_fits(reading, where.floor_bytes, size)


def _write_atomic(state_dir: Path, name: str, text: str) -> bool:
    """Replace `<state_dir>/<name>` with `text` through a temp file of its own; False when
    the volume would not take it."""
    temp = state_dir / f"{name}.tmp"
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(text)
        os.replace(temp, state_dir / name)
    except OSError:
        return False
    return True


def _render_stamp(at: datetime) -> str:
    return json.dumps({"at": at.isoformat()})


def _read_stamp(path: Path) -> datetime | None:
    """When the last refetch began; None when there is no stamp or it cannot be read."""
    try:
        data = json.loads(path.read_bytes().decode(errors="replace"))
    except (OSError, ValueError, RecursionError):
        return None
    at = parse_instant(data.get("at")) if isinstance(data, dict) else None
    if at is None:
        return None
    try:
        return at.astimezone(UTC)
    except (OverflowError, ValueError):
        return None


def pack_bytes(common: Path, now: datetime, window_s: float) -> int | None:
    """What a refetch must find room for: every `objects/pack/*.pack`, every loose object and
    each `objects/pack/tmp_pack_*` younger than `window_s` at `now` (an older one is a dead
    run's leftover, not a download in flight). `.idx`, `.rev` and `.bitmap` are not counted:
    `floor_bytes` covers them. By `lstat`; a file that vanishes is skipped, any other
    `OSError` is None (the size is unknown, so it does not fit)."""
    total = 0
    objects = common / "objects"
    try:
        with os.scandir(objects) as fanout:
            for directory in fanout:
                if directory.name == "pack":
                    total += _pack_dir_bytes(Path(directory.path), now, window_s)
                elif loose_object(directory.name, "0" * 38):
                    total += _loose_dir_bytes(Path(directory.path), directory.name)
    except FileNotFoundError:
        return total
    except OSError:
        return None
    return total


def _size(path: Path) -> int:
    """The size of a regular file by `lstat`, 0 for a file that is gone or not regular."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return 0
    return info.st_size if stat.S_ISREG(info.st_mode) else 0


def _loose_dir_bytes(directory: Path, prefix: str) -> int:
    total = 0
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if loose_object(prefix, entry.name):
                    total += _size(Path(entry.path))
    except FileNotFoundError:
        pass
    return total


def _pack_dir_bytes(directory: Path, now: datetime, window_s: float) -> int:
    total = 0
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                path = Path(entry.path)
                if entry.name.endswith(".pack"):
                    total += _size(path)
                elif entry.name.startswith("tmp_pack_"):
                    total += _young_size(path, now, window_s)
    except FileNotFoundError:
        pass
    return total


def _young_size(path: Path, now: datetime, window_s: float) -> int:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return 0
    if stat.S_ISREG(info.st_mode) and now.timestamp() - info.st_mtime < window_s:
        return info.st_size
    return 0


def _run_refetch(
    argv: Sequence[str],
    cwd: Path,
    env: Mapping[str, str],
    timeout_s: float,
    grace_s: float,
    popen: Callable[..., subprocess.Popen[bytes]],
) -> RefetchResult:
    """`git <argv>` in `cwd`, in a session of its own, with no stdin and its output dropped.
    Past `timeout_s` the whole group gets SIGTERM, then SIGKILL after `grace_s`; any signal
    sent makes the result `timed_out`, whatever the exit code. Without one, exit 0 is `ok`
    and anything else, or a launch that fails, is `failed`."""
    try:
        child = popen(
            ["git", *argv],
            cwd=cwd,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return "failed"
    try:
        code = child.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        pass
    else:
        return "ok" if code == 0 else "failed"
    with contextlib.suppress(ProcessLookupError):
        os.killpg(child.pid, signal.SIGTERM)
    with contextlib.suppress(subprocess.TimeoutExpired):
        child.wait(timeout=grace_s)
    with contextlib.suppress(ProcessLookupError):
        os.killpg(child.pid, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired):
        child.wait(timeout=_REAP_WAIT_S)
    return "timed_out"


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
                sys.stderr.write(f"agentic: git: moved empty object {sha}\n")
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
