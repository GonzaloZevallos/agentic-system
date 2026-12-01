"""`GitWorkspace.heal_objects` and `object_heal.heal` against real git (GH-1295): empty loose
objects are moved into a quarantine and never deleted, the marker and `heal.lock` keep
rounds apart, and a repository fsck still finds broken is handed to a person."""

import errno
import fcntl
import json
import os
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agentic.core.process.adapters.git import GitWorkspace, object_heal
from agentic.core.process.application.ports import CheckoutCorrupt
from agentic.core.process.domain.git_objects import HEAL_RETRY_S, HealReport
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
    assert f"agentic: git: moved empty object {sha} to " in capsys.readouterr().err


def _expected_red_cause() -> str:
    return "refetch_unavailable"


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
