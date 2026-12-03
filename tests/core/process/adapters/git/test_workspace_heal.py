"""`Workspace.heal_objects` at its port seams (GH-1295): the adapter's arguments and its
delegation to `object_heal.heal`, and the doubles that answer "nothing to heal"."""

import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from agentic.core.process.adapters.evaluation import EvaluationWorkspace
from agentic.core.process.adapters.git import GitWorkspace
from agentic.core.process.adapters.git import object_heal as object_heal_module
from agentic.core.process.adapters.git import workspace as workspace_module
from agentic.core.process.application.ports import CheckoutCorrupt
from agentic.core.process.domain.git_objects import HealReport
from agentic.core.process.domain.scratch import SpaceReading
from agentic.shared.configuration import Configuration
from tests.fakes import MemoryWorkspace

IDENTITY = Configuration(product_dir=Path("/tmp/p")).git_identity
NOW = datetime(2026, 12, 1, tzinfo=UTC)


class _Space:
    def read(self, path: Path) -> SpaceReading:
        return SpaceReading(free_bytes=10**12, free_inodes=10**6)


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


def _workspace(tmp_path: Path, **overrides: Any) -> GitWorkspace:
    arguments: dict[str, Any] = {
        "quarantine": tmp_path / "quarantine",
        "free_space": _Space(),
        "floor_bytes": 1024,
        "clock": lambda: NOW,
    }
    arguments.update(overrides)
    return GitWorkspace(tmp_path / "product", IDENTITY, **arguments)


@pytest.mark.parametrize("missing", ["quarantine", "free_space", "floor_bytes"])
def test_an_unconfigured_workspace_raises_naming_the_missing_argument(
    tmp_path, monkeypatch, missing
):
    def never(*args: Any, **kwargs: Any) -> HealReport:
        raise AssertionError("heal ran on a misconfigured workspace")

    monkeypatch.setattr(object_heal_module, "heal", never)
    with pytest.raises(RuntimeError, match=missing):
        _workspace(tmp_path, **{missing: None}).heal_objects()


def test_the_first_missing_argument_is_the_one_named(tmp_path):
    bare = GitWorkspace(tmp_path / "product", IDENTITY)
    with pytest.raises(RuntimeError, match="quarantine"):
        bare.heal_objects()


def test_heal_objects_delegates_with_the_window_and_the_adapters_callables(tmp_path, monkeypatch):
    seen: dict[str, Any] = {}
    report = HealReport("healed", 2, "")

    def fake_heal(product_dir: Path, **kwargs: Any) -> HealReport:
        seen["product_dir"] = product_dir
        seen.update(kwargs)
        return report

    monkeypatch.setattr(object_heal_module, "heal", fake_heal)
    space = _Space()
    ws = _workspace(tmp_path, free_space=space)

    assert ws.heal_objects() is report
    assert seen["product_dir"] == tmp_path / "product"
    assert seen["quarantine"] == tmp_path / "quarantine"
    assert seen["free_space"] is space
    assert seen["floor_bytes"] == 1024
    assert seen["window_s"] == workspace_module.HEAL_WINDOW_S
    assert seen["fetch"] == ws._fetch
    assert seen["env"] == ws._git_env
    assert seen["clock"]() == NOW


def test_the_window_covers_two_fetches_a_refetch_and_two_fscks():
    module = workspace_module
    assert module.REFETCH_TIMEOUT_S == 600
    assert module.FSCK_TIMEOUT_S == 120
    assert module.REFETCH_GRACE_S == 10
    assert module.HEAL_WINDOW_S >= (
        2 * module.FETCH_TIMEOUT_S
        + module.REFETCH_TIMEOUT_S
        + module.REFETCH_GRACE_S
        + 2 * module.FSCK_TIMEOUT_S
    )


def test_a_missing_clock_means_now_in_utc(tmp_path, monkeypatch):
    seen: dict[str, Any] = {}

    def fake_heal(product_dir: Path, **kwargs: Any) -> HealReport:
        seen["now"] = kwargs["clock"]()
        return HealReport("none", 0, "")

    monkeypatch.setattr(object_heal_module, "heal", fake_heal)
    _workspace(tmp_path, clock=None).heal_objects()
    assert seen["now"].utcoffset().total_seconds() == 0


def test_the_git_callable_runs_in_the_product_dir_and_the_remote_is_the_tracked_one(
    tmp_path, monkeypatch
):
    product = tmp_path / "product"
    product.mkdir()
    _git("init", "-q", "-b", "master", cwd=product)
    _git(
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "v0",
        cwd=product,
    )
    seen: dict[str, Any] = {}

    def fake_heal(product_dir: Path, **kwargs: Any) -> HealReport:
        seen["root"] = kwargs["git"]("rev-parse", "--show-toplevel", timeout=30).stdout.strip()
        seen["remote"] = kwargs["remote"]()
        return HealReport("none", 0, "")

    monkeypatch.setattr(object_heal_module, "heal", fake_heal)
    _workspace(tmp_path).heal_objects()
    assert Path(seen["root"]).resolve() == product.resolve()
    assert seen["remote"] is None

    # A remote that exists but is not the branch's upstream is not the tracked one.
    _git("remote", "add", "origin", str(tmp_path / "elsewhere"), cwd=product)
    _workspace(tmp_path).heal_objects()
    assert seen["remote"] is None

    _git("config", "branch.master.remote", "origin", cwd=product)
    _git("config", "branch.master.merge", "refs/heads/master", cwd=product)
    _workspace(tmp_path).heal_objects()
    assert seen["remote"] == "origin"


def test_the_git_callable_passes_its_timeout_and_lets_the_expiry_through(tmp_path, monkeypatch):
    calls: list[dict[str, Any]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append({"argv": argv, **kwargs})
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    def fake_heal(product_dir: Path, **kwargs: Any) -> HealReport:
        with pytest.raises(subprocess.TimeoutExpired):
            kwargs["git"]("fsck", "--connectivity-only", timeout=120)
        return HealReport("none", 0, "")

    monkeypatch.setattr(object_heal_module, "heal", fake_heal)
    monkeypatch.setattr(subprocess, "run", fake_run)
    _workspace(tmp_path).heal_objects()
    assert calls[0]["argv"] == ["git", "fsck", "--connectivity-only"]
    assert calls[0]["timeout"] == 120
    assert calls[0]["cwd"] == tmp_path / "product"
    assert calls[0]["stdin"] == subprocess.DEVNULL


def test_checkout_corrupt_carries_only_its_three_fields():
    error = CheckoutCorrupt(Path("/repo/.git"), "tail line", "refetch_unavailable")
    assert error.common_dir == Path("/repo/.git")
    assert error.fsck_tail == "tail line"
    assert error.cause == "refetch_unavailable"
    assert str(error) == "checkout corrupt at /repo/.git (refetch_unavailable): tail line"


def test_the_memory_workspace_has_nothing_to_heal():
    assert MemoryWorkspace().heal_objects() == HealReport("none", 0, "")


def test_the_evaluation_workspace_has_nothing_to_heal():
    assert EvaluationWorkspace(MemoryWorkspace()).heal_objects() == HealReport("none", 0, "")
