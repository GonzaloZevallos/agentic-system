"""`GitWorkspace.heal_objects` and `object_heal.heal` against real git (GH-1295): empty loose
objects are moved into a quarantine and never deleted, the marker and `heal.lock` keep
rounds apart, and a repository fsck still finds broken is handed to a person."""

import errno
import fcntl
import json
import os
import signal
import subprocess
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from agentic.core.process.adapters.git import GitWorkspace, object_heal
from agentic.core.process.application.ports import CheckoutCorrupt
from agentic.core.process.domain.git_objects import (
    HEAL_CORRUPT_RETRY_S,
    HEAL_RETRY_S,
    HealReport,
    refetch_supported,
)
from agentic.core.process.domain.scratch import SpaceReading
from agentic.shared.configuration import Configuration

IDENTITY = Configuration(product_dir=Path("/tmp/p")).git_identity


class _Space:
    def read(self, path: Path) -> SpaceReading:
        return SpaceReading(free_bytes=10**12, free_inodes=10**6)


class _Clock:
    """A clock that only moves when the test says so."""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@dataclass
class Repo:
    product: Path
    remote: Path
    quarantine: Path
    clock: _Clock

    def workspace(self, path: Path | None = None, quarantine: Path | None = None) -> GitWorkspace:
        return GitWorkspace(
            path or self.product,
            IDENTITY,
            quarantine=quarantine or self.quarantine,
            free_space=_Space(),
            floor_bytes=1024,
            clock=self.clock,
        )

    def state_dir(self) -> Path:
        (state,) = self.quarantine.iterdir()
        return state

    def marker(self) -> dict[str, str]:
        return json.loads((self.state_dir() / "heal.json").read_text())


def _git(*args: str, cwd: Path, input: str | None = None, check: bool = True) -> str:
    done = subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=cwd,
        input=input,
        capture_output=True,
        text=True,
        check=check,
    )
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    seed = tmp_path / "seed"
    seed.mkdir()
    _git("init", "-b", "main", cwd=seed)
    (seed / "a.txt").write_text("a\n")
    _git("add", "a.txt", cwd=seed)
    _git("commit", "-m", "seed", cwd=seed)
    remote = tmp_path / "remote.git"
    _git("clone", "--bare", str(seed), str(remote), cwd=tmp_path)
    product = tmp_path / "product"
    _git("clone", "--no-hardlinks", str(remote), str(product), cwd=tmp_path)
    for path in (remote, product):
        _git("config", "gc.auto", "0", cwd=path)
    return Repo(product, remote, tmp_path / "quarantine", _Clock())


def _loose(product: Path, sha: str) -> Path:
    return product / ".git" / "objects" / sha[:2] / sha[2:]


def _empty(path: Path) -> None:
    """Empty `path` the way a poweroff does: a new zero-byte file, never a truncation."""
    path.unlink()
    path.open("x").close()
    assert path.exists() and path.stat().st_size == 0


def _dangling_blob(repo: Repo, text: str = "dangling\n") -> tuple[str, Path]:
    sha = _git("hash-object", "-w", "--stdin", cwd=repo.product, input=text)
    path = _loose(repo.product, sha)
    _empty(path)
    return sha, path


def _break_remote(repo: Repo, tmp_path: Path) -> None:
    _git("remote", "set-url", "origin", str(tmp_path / "gone.git"), cwd=repo.product)


def _quarantined(repo: Repo, sha: str) -> list[Path]:
    return sorted(repo.state_dir().glob(f"{sha}.*"))


def test_a_local_only_commit_with_an_emptied_blob_is_checkout_corrupt(repo, capsys):
    (repo.product / "b.txt").write_text("local only\n")
    _git("add", "b.txt", cwd=repo.product)
    _git("commit", "-m", "local", cwd=repo.product)
    sha = _git("rev-parse", "HEAD:b.txt", cwd=repo.product)
    path = _loose(repo.product, sha)
    _empty(path)
    assert subprocess.run(["git", "cat-file", "-e", sha], cwd=repo.remote).returncode != 0

    with pytest.raises(CheckoutCorrupt) as raised:
        repo.workspace().heal_objects()

    assert raised.value.common_dir == (repo.product / ".git").resolve()
    assert raised.value.cause == _expected_red_cause()
    assert str(repo.quarantine) not in str(raised.value)
    assert not path.exists()
    assert len(_quarantined(repo, sha)) == 1
    err = capsys.readouterr().err
    assert f"agentic: git: moved empty object {sha}\n" in err
    assert str(repo.quarantine) not in err


def _git_supports_refetch() -> bool:
    return refetch_supported(
        subprocess.run(["git", "--version"], capture_output=True, text=True).stdout
    )


def _expected_red_cause() -> str:
    """What a heal that cannot cure the checkout says: with git below 2.36 there is no
    `--refetch` to try, with a newer one it was tried and fsck is still red."""
    return "refetch_incomplete" if _git_supports_refetch() else "refetch_unavailable"


def test_a_healthy_checkout_and_a_linked_worktree_cost_no_subprocess(repo, monkeypatch):
    linked = repo.product.parent / "linked"
    _git("worktree", "add", "-b", "wt", str(linked), "origin/main", cwd=repo.product)

    def boom(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a healthy heal started a subprocess")

    monkeypatch.setattr(subprocess, "Popen", boom)
    monkeypatch.setattr(subprocess, "run", boom)

    assert repo.workspace().heal_objects() == HealReport("none", 0, "")
    assert repo.workspace(linked).heal_objects() == HealReport("none", 0, "")
    assert not repo.quarantine.exists()


def test_an_unreachable_remote_waits_and_heals_when_it_is_back(repo, tmp_path, capsys):
    sha, path = _dangling_blob(repo)
    _break_remote(repo, tmp_path)

    first = repo.workspace().heal_objects()

    assert first == HealReport("unreachable", 1, "fetch_failed")
    assert repo.marker()["state"] == "unreachable"
    assert not path.exists()
    assert (repo.state_dir().stat().st_mode & 0o777) == 0o700
    assert ((repo.state_dir() / "heal.json").stat().st_mode & 0o777) == 0o600
    assert "agentic: git: moved 1 empty objects in total" in capsys.readouterr().err

    repo.clock.advance(HEAL_RETRY_S - 1)
    assert repo.workspace().heal_objects() == HealReport("wait", 0, "")

    _git("remote", "set-url", "origin", str(repo.remote), cwd=repo.product)
    repo.clock.advance(2)
    assert repo.workspace().heal_objects() == HealReport("healed", 0, "")
    assert not (repo.state_dir() / "heal.json").exists()
    assert len(list(repo.state_dir().glob("heal.healed.*"))) == 1
    (kept,) = _quarantined(repo, sha)
    assert kept.stat().st_size == 0


def test_a_linked_worktree_and_its_main_checkout_share_one_state_directory(repo, tmp_path):
    linked = repo.product.parent / "linked"
    _git("worktree", "add", "-b", "wt", str(linked), "origin/main", cwd=repo.product)
    _dangling_blob(repo)
    _break_remote(repo, tmp_path)

    assert repo.workspace(linked).heal_objects().outcome == "unreachable"
    assert repo.workspace().heal_objects() == HealReport("wait", 0, "")
    assert len(list(repo.quarantine.iterdir())) == 1


def test_a_corrupt_loose_object_with_content_is_not_touched(repo):
    sha = _git("hash-object", "-w", "--stdin", cwd=repo.product, input="intact\n")
    path = _loose(repo.product, sha)
    path.chmod(0o644)
    path.write_bytes(b"not a zlib stream")

    assert repo.workspace().heal_objects() == HealReport("none", 0, "")
    assert path.read_bytes() == b"not a zlib stream"
    assert not repo.quarantine.exists()


def _rename_raising(monkeypatch, code: int) -> None:
    real = os.rename

    def rename(source: Any, dest: Any) -> None:
        if "objects" in str(source):
            raise OSError(code, os.strerror(code))
        real(source, dest)

    monkeypatch.setattr(os, "rename", rename)


def test_a_rename_across_volumes_still_quarantines_the_object(repo, monkeypatch):
    sha, path = _dangling_blob(repo)
    _rename_raising(monkeypatch, errno.EXDEV)

    assert repo.workspace().heal_objects() == HealReport("healed", 1, "")

    assert not path.exists()
    (kept,) = _quarantined(repo, sha)
    assert kept.stat().st_size == 0
    assert (kept.stat().st_mode & 0o777) == 0o600


def test_a_refused_rename_is_checkout_corrupt_move_failed(repo, monkeypatch, capsys):
    sha, path = _dangling_blob(repo)
    _rename_raising(monkeypatch, errno.EACCES)

    with pytest.raises(CheckoutCorrupt) as raised:
        repo.workspace().heal_objects()

    assert raised.value.cause == "move_failed"
    assert raised.value.fsck_tail == ""
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    assert path.exists()
    err = capsys.readouterr().err
    assert f"agentic: git: could not move empty object {sha}: EACCES" in err
    assert str(repo.quarantine) not in str(raised.value)


def test_a_full_volume_is_no_space_and_the_marker_says_so(repo, monkeypatch):
    _, path = _dangling_blob(repo)
    _rename_raising(monkeypatch, errno.ENOSPC)

    assert repo.workspace().heal_objects() == HealReport("no_space", 0, "")

    assert repo.marker()["state"] == "no_space"
    assert path.exists()


def test_a_held_lock_is_wait_and_leaves_the_marker_alone(repo, tmp_path):
    sha, _ = _dangling_blob(repo)
    _break_remote(repo, tmp_path)
    repo.workspace().heal_objects()
    marker = (repo.state_dir() / "heal.json").read_text()
    _dangling_blob(repo, "another\n")
    repo.clock.advance(HEAL_RETRY_S + 1)

    with (repo.state_dir() / "heal.lock").open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        report = repo.workspace().heal_objects()

    assert report == HealReport("wait", 0, "refetch_contended")
    assert (repo.state_dir() / "heal.json").read_text() == marker


@pytest.mark.parametrize("where", [".git/quarantine", "quarantine"])
def test_a_quarantine_inside_the_repository_or_checkout_is_refused(repo, where):
    _, path = _dangling_blob(repo)

    with pytest.raises(RuntimeError, match="quarantine") as raised:
        repo.workspace(quarantine=repo.product / where).heal_objects()

    assert str(repo.product / where) not in str(raised.value)

    assert path.exists() and path.stat().st_size == 0


def _fake_checkout(tmp_path: Path) -> Path:
    product = tmp_path / "p"
    objects = product / ".git" / "objects" / "ab"
    objects.mkdir(parents=True)
    (objects / ("c" * 38)).touch()
    return product


def _heal_with(product: Path, quarantine: Path, git: Any) -> HealReport:
    return object_heal.heal(
        product,
        quarantine=quarantine,
        free_space=_Space(),
        floor_bytes=0,
        window_s=1000,
        env=dict,
        remote=lambda: None,
        fetch=lambda name: None,
        git=git,
        clock=_Clock(),
    )


def test_the_fsck_tail_is_capped_and_never_names_the_quarantine(tmp_path):
    product = _fake_checkout(tmp_path)
    quarantine = tmp_path / "q"
    lines = [f"error line {n}" for n in range(60)]
    lines[-3] = f"leak {quarantine.resolve()}/abc"
    lines[-2] = "x" * 5000
    output = "\n".join(lines)

    def git(*args: str, timeout: float) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 1, "", output)

    with pytest.raises(CheckoutCorrupt) as raised:
        _heal_with(product, quarantine, git)

    tail = raised.value.fsck_tail
    assert str(quarantine) not in tail
    assert len(tail) <= 2000
    assert len(tail.splitlines()) <= 20
    assert tail.endswith("error line 59")


def test_a_fsck_that_times_out_is_unreachable(tmp_path):
    product = _fake_checkout(tmp_path)

    def git(*args: str, timeout: float) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(args, timeout)

    assert _heal_with(product, tmp_path / "q", git) == HealReport(
        "unreachable", 1, "fsck_timed_out"
    )


def test_an_ambiguous_dot_git_is_asked_of_git_and_unanswered_is_none(tmp_path):
    product = tmp_path / "p"
    product.mkdir()
    (product / ".git").write_text("gitdir: a\ngitdir: b\n")
    asked: list[tuple[str, ...]] = []

    def git(*args: str, timeout: float) -> subprocess.CompletedProcess[str]:
        asked.append(args)
        return subprocess.CompletedProcess(args, 128, "", "not a repository")

    assert _heal_with(product, tmp_path / "q", git) == HealReport("none", 0, "")
    assert asked == [("rev-parse", "--git-common-dir")]


def test_at_most_fifty_moves_are_logged_and_the_total_is_exact(repo, capsys):
    for n in range(55):
        _dangling_blob(repo, f"blob {n}\n")

    assert repo.workspace().heal_objects() == HealReport("healed", 55, "")

    err = capsys.readouterr().err
    assert err.count("agentic: git: moved empty object ") == 50
    assert "agentic: git: moved 55 empty objects in total" in err


def test_a_quarantine_that_cannot_take_the_lock_is_checkout_corrupt_not_an_oserror(
    repo, monkeypatch
):
    _, path = _dangling_blob(repo)
    real = os.open

    def refuse(file: Any, *args: Any, **kwargs: Any) -> int:
        if str(file).endswith("heal.lock"):
            raise OSError(errno.EACCES, os.strerror(errno.EACCES), str(file))
        return real(file, *args, **kwargs)

    monkeypatch.setattr(os, "open", refuse)

    with pytest.raises(CheckoutCorrupt) as raised:
        repo.workspace().heal_objects()

    assert raised.value.cause == "move_failed"
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    assert str(repo.quarantine) not in str(raised.value)
    assert path.exists()


# --- the refetch (GH-1313) ---

NEEDS_REFETCH = pytest.mark.skipif(
    not _git_supports_refetch(), reason="git fetch --refetch needs git 2.36"
)


def _publish_blob(repo: Repo) -> Path:
    """A commit the remote has and the product has only as loose objects, its blob emptied."""
    seed = repo.product.parent / "seed"
    (seed / "b.txt").write_text("only on the remote\n")
    _git("add", "b.txt", cwd=seed)
    _git("commit", "-m", "second", cwd=seed)
    _git("push", str(repo.remote), "main", cwd=seed)
    _git("-c", "fetch.unpackLimit=100", "fetch", cwd=repo.product)
    path = _loose(repo.product, _git("rev-parse", "origin/main:b.txt", cwd=repo.product))
    _empty(path)
    return path


@NEEDS_REFETCH
def test_a_plain_fetch_leaves_fsck_red_and_refetch_heals(repo):
    path = _publish_blob(repo)
    path.unlink()
    _git("fetch", cwd=repo.product)
    red = subprocess.run(
        ["git", "fsck", "--connectivity-only"], cwd=repo.product, capture_output=True
    )
    assert red.returncode != 0
    path.open("x").close()

    report = repo.workspace().heal_objects()

    assert report == HealReport("healed", 1, "")
    assert not path.exists() or path.stat().st_size > 0
    assert (repo.state_dir() / "refetch.json").is_file()
    assert subprocess.run(["git", "fsck"], cwd=repo.product, capture_output=True).returncode == 0


class _Git:
    """A scripted git: `--version` says `version`, each fsck answers the next of `fsck` (the
    last repeats), and every call is recorded."""

    def __init__(self, version: str = "git version 2.40.0", fsck: tuple[int, ...] = (1,)):
        self.version = version
        self.fsck = list(fsck)
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *args: str, timeout: float) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        if args == ("--version",):
            return subprocess.CompletedProcess(args, 0, self.version, "")
        code = self.fsck.pop(0) if len(self.fsck) > 1 else self.fsck[0]
        return subprocess.CompletedProcess(args, code, "", "error: broken" if code else "")

    def fscks(self) -> int:
        return sum(1 for call in self.calls if call[:1] == ("fsck",))


class _Child:
    pid = 1

    def __init__(self, code: int):
        self.code = code

    def wait(self, timeout: float | None = None) -> int:
        return self.code


class _Popen:
    """Stands in for `subprocess.Popen`: records the launch, never starts a process."""

    def __init__(self, code: int = 0, seen: Any = None):
        self.code = code
        self.launched: list[tuple[list[str], dict[str, Any]]] = []
        self.seen = seen

    def __call__(self, argv: list[str], **kwargs: Any) -> _Child:
        if self.seen is not None:
            self.seen()
        self.launched.append((argv, kwargs))
        return _Child(self.code)


class _Tiny:
    def __init__(self, free_bytes: int):
        self.free_bytes = free_bytes

    def read(self, path: Path) -> SpaceReading:
        return SpaceReading(free_bytes=self.free_bytes, free_inodes=10**6)


def _heal_fake(
    product: Path,
    quarantine: Path,
    git: Any,
    *,
    clock: _Clock,
    remote: str | None = "origin",
    space: Any = None,
    floor: int = 0,
) -> HealReport:
    return object_heal.heal(
        product,
        quarantine=quarantine,
        free_space=space or _Space(),
        floor_bytes=floor,
        window_s=1000,
        env=lambda: {"GIT_TEST": "1"},
        remote=lambda: remote,
        fetch=lambda name: None,
        git=git,
        clock=clock,
    )


def _state(quarantine: Path) -> Path:
    (state,) = quarantine.iterdir()
    return state


def _marker_state(quarantine: Path) -> str:
    return json.loads((_state(quarantine) / "heal.json").read_text())["state"]


def _another_empty(product: Path) -> None:
    fanout = product / ".git" / "objects" / "cd"
    fanout.mkdir(exist_ok=True)
    (fanout / ("d" * 38)).touch()


def test_an_unrecoverable_checkout_launches_one_refetch_then_defers(tmp_path, monkeypatch):
    product = _fake_checkout(tmp_path)
    quarantine = tmp_path / "q"
    clock, git, popen = _Clock(), _Git(), _Popen()
    monkeypatch.setattr(object_heal, "popen", popen)

    with pytest.raises(CheckoutCorrupt) as first:
        _heal_fake(product, quarantine, git, clock=clock)
    assert first.value.cause == "refetch_incomplete"
    assert first.value.fsck_tail == "error: broken"
    assert _marker_state(quarantine) == "corrupt"
    assert len(popen.launched) == 1
    argv, kwargs = popen.launched[0]
    assert argv == ["git", "fetch", "--refetch", "origin"]
    assert kwargs["start_new_session"] is True
    assert kwargs["stdin"] == kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL
    assert kwargs["env"] == {"GIT_TEST": "1"} and kwargs["cwd"] == product

    clock.advance(60)
    assert _heal_fake(product, quarantine, git, clock=clock) == HealReport("wait", 0, "")
    assert len(popen.launched) == 1

    _another_empty(product)
    clock.advance(60)
    fscks = git.fscks()
    with pytest.raises(CheckoutCorrupt) as third:
        _heal_fake(product, quarantine, git, clock=clock)
    assert third.value.cause == "refetch_deferred"
    assert git.fscks() == fscks + 1
    assert len(popen.launched) == 1
    assert len(list(_state(quarantine).glob("cd" + "d" * 38 + ".*"))) == 1
    assert not (product / ".git" / "objects" / "cd" / ("d" * 38)).exists()
    assert _marker_state(quarantine) == "corrupt"

    clock.advance(HEAL_CORRUPT_RETRY_S)
    with pytest.raises(CheckoutCorrupt) as later:
        _heal_fake(product, quarantine, git, clock=clock)
    assert later.value.cause == "refetch_incomplete"
    assert len(popen.launched) == 2


def test_the_stamp_is_written_before_the_launch_and_a_healed_refetch_settles(tmp_path, monkeypatch):
    product = _fake_checkout(tmp_path)
    quarantine = tmp_path / "q"
    stamp_at_launch: list[bool] = []
    popen = _Popen(
        seen=lambda: stamp_at_launch.append((_state(quarantine) / "refetch.json").is_file())
    )
    monkeypatch.setattr(object_heal, "popen", popen)

    report = _heal_fake(product, quarantine, _Git(fsck=(1, 0)), clock=_Clock())

    assert report == HealReport("healed", 1, "")
    assert stamp_at_launch == [True]
    assert not (_state(quarantine) / "heal.json").exists()


@pytest.mark.parametrize(("code", "note"), [(1, "refetch_failed"), (None, "refetch_timed_out")])
def test_a_refetch_that_failed_or_timed_out_is_unreachable_with_its_note(
    tmp_path, monkeypatch, code, note
):
    product = _fake_checkout(tmp_path)
    quarantine = tmp_path / "q"

    def run(*args: Any) -> str:
        return "failed" if code else "timed_out"

    monkeypatch.setattr(object_heal, "_run_refetch", run)

    report = _heal_fake(product, quarantine, _Git(), clock=_Clock())

    assert report == HealReport("unreachable", 1, note)
    assert _marker_state(quarantine) == "unreachable"
    assert (_state(quarantine) / "refetch.json").is_file()


def test_a_fsck_that_times_out_after_the_refetch_is_unreachable(tmp_path, monkeypatch):
    product = _fake_checkout(tmp_path)
    monkeypatch.setattr(object_heal, "popen", _Popen())
    runs = {"fsck": 0}

    def git(*args: str, timeout: float) -> subprocess.CompletedProcess[str]:
        if args == ("--version",):
            return subprocess.CompletedProcess(args, 0, "git version 2.40.0", "")
        runs["fsck"] += 1
        if runs["fsck"] == 2:
            raise subprocess.TimeoutExpired(args, timeout)
        return subprocess.CompletedProcess(args, 1, "", "error")

    assert _heal_fake(product, tmp_path / "q", git, clock=_Clock()) == HealReport(
        "unreachable", 1, "fsck_timed_out"
    )


def test_free_space_below_the_floor_never_launches_a_refetch(tmp_path, monkeypatch):
    product = _fake_checkout(tmp_path)
    quarantine = tmp_path / "q"
    popen = _Popen()
    monkeypatch.setattr(object_heal, "popen", popen)

    report = _heal_fake(product, quarantine, _Git(), clock=_Clock(), space=_Tiny(500), floor=1000)

    assert report == HealReport("no_space", 1, "")
    assert popen.launched == []
    assert _marker_state(quarantine) == "no_space"
    assert not (_state(quarantine) / "refetch.json").exists()


def test_the_pack_must_fit_on_top_of_the_floor(tmp_path, monkeypatch):
    product = _fake_checkout(tmp_path)
    (product / ".git" / "objects" / "pack").mkdir()
    (product / ".git" / "objects" / "pack" / "pack-1.pack").write_bytes(b"x" * 400)
    popen = _Popen()
    monkeypatch.setattr(object_heal, "popen", popen)

    tight = _heal_fake(
        product, tmp_path / "q", _Git(), clock=_Clock(), space=_Tiny(1099), floor=700
    )
    assert tight == HealReport("no_space", 1, "")
    assert popen.launched == []

    _another_empty(product)
    clock = _Clock()
    clock.advance(HEAL_RETRY_S + 1)
    with pytest.raises(CheckoutCorrupt):
        _heal_fake(product, tmp_path / "q", _Git(), clock=clock, space=_Tiny(1100), floor=700)
    assert len(popen.launched) == 1


def test_an_unknown_pack_size_does_not_fit(tmp_path, monkeypatch):
    product = _fake_checkout(tmp_path)
    popen = _Popen()
    monkeypatch.setattr(object_heal, "popen", popen)
    monkeypatch.setattr(object_heal, "pack_bytes", lambda *args: None)

    assert _heal_fake(product, tmp_path / "q", _Git(), clock=_Clock()).outcome == "no_space"
    assert popen.launched == []


def test_a_stamp_the_volume_will_not_take_means_no_refetch(tmp_path, monkeypatch):
    product = _fake_checkout(tmp_path)
    popen = _Popen()
    monkeypatch.setattr(object_heal, "popen", popen)
    real = os.open

    def refuse(file: Any, *args: Any, **kwargs: Any) -> int:
        if str(file).endswith("refetch.json.tmp"):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        return real(file, *args, **kwargs)

    monkeypatch.setattr(os, "open", refuse)

    assert _heal_fake(product, tmp_path / "q", _Git(), clock=_Clock()).outcome == "no_space"
    assert popen.launched == []


def test_an_unreadable_stamp_counts_as_no_stamp(tmp_path, monkeypatch):
    product = _fake_checkout(tmp_path)
    quarantine = tmp_path / "q"
    popen = _Popen()
    monkeypatch.setattr(object_heal, "popen", popen)
    clock = _Clock()
    with pytest.raises(CheckoutCorrupt):
        _heal_fake(product, quarantine, _Git(), clock=clock)
    (_state(quarantine) / "refetch.json").write_text("not json")
    _another_empty(product)
    clock.advance(10)

    with pytest.raises(CheckoutCorrupt) as raised:
        _heal_fake(product, quarantine, _Git(), clock=clock)

    assert raised.value.cause == "refetch_incomplete"
    assert len(popen.launched) == 2


def test_a_stamp_in_another_offset_is_read_as_the_instant_it_names(tmp_path, monkeypatch):
    product = _fake_checkout(tmp_path)
    quarantine = tmp_path / "q"
    popen = _Popen()
    monkeypatch.setattr(object_heal, "popen", popen)
    clock = _Clock()
    with pytest.raises(CheckoutCorrupt):
        _heal_fake(product, quarantine, _Git(), clock=clock)
    young = (clock.now + timedelta(seconds=1)).astimezone(timezone(timedelta(hours=5)))
    (_state(quarantine) / "refetch.json").write_text(json.dumps({"at": young.isoformat()}))
    _another_empty(product)
    clock.advance(10)

    with pytest.raises(CheckoutCorrupt) as raised:
        _heal_fake(product, quarantine, _Git(), clock=clock)

    assert raised.value.cause == "refetch_deferred"
    assert len(popen.launched) == 1


def test_no_tracked_remote_is_refetch_unavailable_and_git_is_not_asked(tmp_path, monkeypatch):
    product = _fake_checkout(tmp_path)
    quarantine = tmp_path / "q"
    git, popen = _Git(), _Popen()
    monkeypatch.setattr(object_heal, "popen", popen)

    with pytest.raises(CheckoutCorrupt) as raised:
        _heal_fake(product, quarantine, git, clock=_Clock(), remote=None)

    assert raised.value.cause == "refetch_unavailable"
    assert ("--version",) not in git.calls
    assert popen.launched == []
    assert _marker_state(quarantine) == "corrupt"


@pytest.mark.parametrize("version", ["git version 2.35.9", "not git at all", ""])
def test_an_old_or_unreadable_git_is_refetch_unavailable(tmp_path, monkeypatch, version):
    product = _fake_checkout(tmp_path)
    popen = _Popen()
    monkeypatch.setattr(object_heal, "popen", popen)

    with pytest.raises(CheckoutCorrupt) as raised:
        _heal_fake(product, tmp_path / "q", _Git(version), clock=_Clock())

    assert raised.value.cause == "refetch_unavailable"
    assert popen.launched == []
    assert _marker_state(tmp_path / "q") == "corrupt"


def test_a_git_that_cannot_be_run_is_refetch_unavailable(tmp_path, monkeypatch):
    product = _fake_checkout(tmp_path)
    popen = _Popen()
    monkeypatch.setattr(object_heal, "popen", popen)

    def git(*args: str, timeout: float) -> subprocess.CompletedProcess[str]:
        if args == ("--version",):
            raise subprocess.TimeoutExpired(args, timeout)
        return subprocess.CompletedProcess(args, 1, "", "error")

    with pytest.raises(CheckoutCorrupt) as raised:
        _heal_fake(product, tmp_path / "q", git, clock=_Clock())

    assert raised.value.cause == "refetch_unavailable"
    assert popen.launched == []


def test_a_green_fsck_reads_no_version(tmp_path, monkeypatch):
    product = _fake_checkout(tmp_path)
    git = _Git(fsck=(0,))
    monkeypatch.setattr(object_heal, "popen", _Popen())

    assert _heal_fake(product, tmp_path / "q", git, clock=_Clock()).outcome == "healed"
    assert ("--version",) not in git.calls


# --- pack_bytes ---


def _pack_dir(tmp_path: Path) -> Path:
    common = tmp_path / "common"
    (common / "objects" / "pack").mkdir(parents=True)
    return common


def test_pack_bytes_sums_packs_and_loose_objects_and_counts_a_young_tmp_pack_only(tmp_path):
    common = _pack_dir(tmp_path)
    pack = common / "objects" / "pack"
    now = _Clock().now
    (pack / "pack-a.pack").write_bytes(b"1" * 100)
    (pack / "pack-a.idx").write_bytes(b"2" * 1000)
    young = pack / "tmp_pack_young"
    young.write_bytes(b"3" * 10)
    aged = pack / "tmp_pack_aged"
    aged.write_bytes(b"4" * 10000)
    os.utime(young, (now.timestamp() - 99, now.timestamp() - 99))
    os.utime(aged, (now.timestamp() - 101, now.timestamp() - 101))
    (common / "objects" / "ab").mkdir()
    (common / "objects" / "ab" / ("c" * 38)).write_bytes(b"5" * 7)
    (common / "objects" / "ab" / "tmp_obj_1").write_bytes(b"6" * 7000)
    (common / "objects" / "info").mkdir()

    assert object_heal.pack_bytes(common, now, 100) == 100 + 10 + 7


def test_pack_bytes_of_a_repository_with_no_objects_is_zero(tmp_path):
    assert object_heal.pack_bytes(tmp_path / "nowhere", _Clock().now, 100) == 0


def test_pack_bytes_skips_a_file_that_vanishes_and_gives_up_on_any_other_error(
    tmp_path, monkeypatch
):
    common = _pack_dir(tmp_path)
    (common / "objects" / "pack" / "pack-a.pack").write_bytes(b"1" * 100)
    (common / "objects" / "pack" / "pack-b.pack").write_bytes(b"1" * 50)
    real = os.lstat

    def vanish(path: Any) -> os.stat_result:
        if str(path).endswith("pack-b.pack"):
            raise FileNotFoundError(path)
        return real(path)

    monkeypatch.setattr(os, "lstat", vanish)
    assert object_heal.pack_bytes(common, _Clock().now, 100) == 100

    def deny(path: Any) -> os.stat_result:
        if str(path).endswith("pack-b.pack"):
            raise PermissionError(errno.EACCES, "denied")
        return real(path)

    monkeypatch.setattr(os, "lstat", deny)
    assert object_heal.pack_bytes(common, _Clock().now, 100) is None


# --- _run_refetch against a real child ---


def _sleeper(script: str) -> Any:
    """A `popen` that runs `sh -c script` where `_run_refetch` asked for git."""

    class Launch:
        def __init__(self) -> None:
            self.started: list[subprocess.Popen[bytes]] = []

        def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
            child = subprocess.Popen(["sh", "-c", script], **kwargs)
            self.started.append(child)
            return child

    return Launch()


def _signals(monkeypatch) -> list[int]:
    sent: list[int] = []
    real = os.killpg

    def killpg(pgid: int, sig: int) -> None:
        sent.append(sig)
        real(pgid, sig)

    monkeypatch.setattr(os, "killpg", killpg)
    return sent


def test_a_child_that_ignores_sigterm_gets_it_first_and_sigkill_after_the_grace(monkeypatch):
    sent = _signals(monkeypatch)
    launch = _sleeper("trap '' TERM; sleep 30 & wait")
    began = time.monotonic()

    result = object_heal._run_refetch(["fetch"], Path.cwd(), os.environ, 0.2, 0.4, launch)

    assert result == "timed_out"
    assert sent == [signal.SIGTERM, signal.SIGKILL]
    assert time.monotonic() - began >= 0.6
    (child,) = launch.started
    assert child.returncode == -signal.SIGKILL
    assert os.getpgid(0) != child.pid


def test_a_child_that_exits_zero_after_sigterm_is_still_timed_out(monkeypatch):
    sent = _signals(monkeypatch)
    launch = _sleeper("trap 'exit 0' TERM; sleep 30 & wait")

    result = object_heal._run_refetch(["fetch"], Path.cwd(), os.environ, 0.3, 5, launch)

    assert result == "timed_out"
    assert sent[0] == signal.SIGTERM
    assert launch.started[0].returncode == 0


@pytest.mark.parametrize(("script", "expected"), [("exit 0", "ok"), ("exit 3", "failed")])
def test_a_child_that_finishes_in_time_is_ok_or_failed_and_no_signal_is_sent(
    monkeypatch, script, expected
):
    sent = _signals(monkeypatch)

    assert (
        object_heal._run_refetch(["fetch"], Path.cwd(), os.environ, 5, 1, _sleeper(script))
        == expected
    )
    assert sent == []


def test_a_launch_that_fails_is_failed():
    def launch(argv: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
        raise FileNotFoundError("git")

    assert object_heal._run_refetch(["fetch"], Path.cwd(), {}, 5, 1, launch) == "failed"
