"""GH-1157: `poll_wiring` gives the poller's ports and a watch on the latch they share. Every
test goes through `poll_wiring(cfg, NullStopFlag(), run=fake)` and the observable `watch.take()`,
never through a private latch."""

from __future__ import annotations

import ast
import importlib
import inspect
import json
import pkgutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, get_args

import pytest

import agentic
from agentic import composition
from agentic.core.process.adapters.git.batch_git import GitBatch
from agentic.core.process.adapters.github.board import GhBoard
from agentic.core.process.adapters.shell import NullStopFlag
from agentic.core.process.application import preflight
from agentic.core.process.application.ports import (
    Ports,
    RateLimitWatch,
    StoredLimits,
    TrackerRateLimited,
)
from agentic.core.process.domain.board import Etapa, FieldWrite
from agentic.core.process.domain.run_limit import ManualLimit
from agentic.shared.configuration import Configuration
from tests.core.process.adapters.github.test_board import identity, issue_node

AN_ETAPA = get_args(Etapa)[0]  # any option: the write only has to reach the field mutation
RATE_LIMITED = "gh: API rate limit exceeded for user ID 1. (HTTP 403)"
GRAPHQL_RATE_LIMITED = {"data": None, "errors": [{"extensions": {"code": "RATE_LIMITED"}}]}


class FakeRun:
    """A `gh` runner: `stderr` fails every call that is not answered by `answers` (a function
    of the argv returning stdout or `None`)."""

    def __init__(self, stderr: str = "", answers=lambda args, body: None) -> None:
        self.stderr = stderr
        self.answers = answers
        self.argv: list[list[str]] = []
        self.bodies: list[dict[str, Any]] = []

    def __call__(self, args, **kwargs):
        args = list(args)
        self.argv.append(args)
        body = None
        if "--input" in args:
            body = json.loads(Path(args[args.index("--input") + 1]).read_text())
            self.bodies.append(body)
        out = self.answers(args, body)
        if out is None:
            raise subprocess.CalledProcessError(1, args, output="", stderr=self.stderr)
        return subprocess.CompletedProcess(args, 0, stdout=out, stderr="")


def _repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


@pytest.fixture
def cfg(tmp_path, monkeypatch) -> Configuration:
    monkeypatch.setattr(preflight, "CHECKOUT", _repo(tmp_path / "system"))
    return Configuration(product_dir=_repo(tmp_path / "product"))


def _wire(cfg: Configuration, run: FakeRun) -> tuple[Ports, RateLimitWatch]:
    return composition.poll_wiring(cfg, NullStopFlag(), run=run)


def test_a_rate_limited_tracker_read_is_seen_by_the_watch_once(cfg):
    ports, watch = _wire(cfg, FakeRun(RATE_LIMITED))
    assert watch.take() is False
    with pytest.raises(TrackerRateLimited):
        ports.tracker.queue()
    assert [watch.take(), watch.take()] == [True, False]


def test_a_rate_limited_inbox_read_is_seen_by_the_watch_once(cfg):
    ports, watch = _wire(cfg, FakeRun(RATE_LIMITED))
    with pytest.raises(TrackerRateLimited):
        ports.inbox.open_issues()
    assert [watch.take(), watch.take()] == [True, False]


def _board_run() -> FakeRun:
    def answers(args: list[str], body: dict[str, Any] | None) -> str | None:
        if args[1:3] == ["issue", "view"]:
            return json.dumps(issue_node(7))
        assert body is not None
        query = body["query"]
        if "updateProjectV2ItemFieldValue" in query:
            return json.dumps(GRAPHQL_RATE_LIMITED)
        if "addProjectV2ItemById" in query:
            return json.dumps({"data": {"i7_add": {"item": {"id": "PVTI_7"}}}})
        return json.dumps(identity())

    return FakeRun("", answers)


def test_a_rate_limited_board_body_swallowed_by_the_verdict_is_seen_by_the_watch(cfg, monkeypatch):
    run = _board_run()
    # The board's memory file is named after the product, read from a stack the fixture lacks.
    monkeypatch.setattr(composition.GitStack, "product", lambda self, revision="HEAD": "demo")
    ports, watch = _wire(cfg.model_copy(update={"board_project": "o/3"}), run)
    assert isinstance(ports.board, GhBoard)
    # A new card, nothing sent before: the add goes through, the field mutation is limited. The
    # stop is swallowed by `_attempt` (`_verdict`), and re-raised only because nothing was written.
    with pytest.raises(TrackerRateLimited):
        ports.board.write([FieldWrite(7, "etapa", AN_ETAPA)])
    assert "updateProjectV2ItemFieldValue" in run.bodies[-1]["query"]
    assert [watch.take(), watch.take()] == [True, False]


def test_control_a_board_on_its_own_latch_leaves_the_watch_clear(cfg):
    run = _board_run()
    _, watch = _wire(cfg, run)
    alone = GhBoard(cfg.product_dir, "o", 3, run, log=lambda line: None)
    with pytest.raises(TrackerRateLimited):
        alone.write([FieldWrite(7, "etapa", AN_ETAPA)])
    assert "updateProjectV2ItemFieldValue" in run.bodies[-1]["query"]
    assert watch.take() is False


def test_the_rate_limit_reading_never_marks_but_a_tracker_read_does(cfg):
    ports, watch = _wire(cfg, FakeRun(RATE_LIMITED))
    assert watch.reading() is None
    assert watch.take() is False
    with pytest.raises(TrackerRateLimited):
        ports.tracker.queue()
    assert watch.take() is True


def test_the_watch_reads_the_documents_resources(cfg):
    document = {"resources": {"core": {"remaining": 0, "reset": 99}}}
    _, watch = _wire(cfg, FakeRun("", lambda args, body: json.dumps(document)))
    reading = watch.reading()
    assert reading is not None and reading.resources["core"] == (0, 99.0)
    assert watch.take() is False


def test_only_the_poller_wiring_carries_the_issue_read_cache(cfg):
    """GH-1239: `default_ports`, `offline_ports` and `evaluation_ports` leave `issue_cache` unset;
    `poll_wiring` sets it, and `issue_cache=` is assigned in one place under `agentic/`."""
    default = composition.default_ports(cfg, NullStopFlag())
    ports, _ = _wire(cfg, FakeRun())

    assert default.issue_cache is None
    assert composition.offline_ports(cfg).issue_cache is None
    assert composition.evaluation_ports(default, default.inbox).issue_cache is None
    assert ports.issue_cache is not None
    assert assigning_modules(every_agentic_source()) == ["agentic.composition"]


def test_the_poller_reads_live_tasks_through_the_documents_adapter(cfg):
    """GH-1498: one adapter instance answers `documents` and `live`, so they share a memo."""
    ports, _ = _wire(cfg, FakeRun())

    assert ports.live is not None
    assert ports.live is ports.documents


def test_the_issue_cache_file_name_carries_the_cache_version(cfg, monkeypatch):
    """GH-1320: the file is `<product>.v<ISSUE_CACHE_VERSION>.json`; an older version's file is
    never touched."""
    from datetime import UTC, datetime

    from agentic.core.process.domain.issue_cache import ISSUE_CACHE_VERSION, IssueCacheEntry

    ports, _ = _wire(cfg, FakeRun())
    monkeypatch.setattr(ports.stack, "product", lambda: "acme")
    cache = composition._ProductIssueCache(cfg, ports.stack)
    folder = cfg.run_registry_dir.parent / "issue-cache"
    folder.mkdir(parents=True)
    product = "acme"
    old = folder / f"{composition._file_name(product)}.v1.json"
    old.write_text("old")
    now = datetime(2026, 12, 1, tzinfo=UTC)
    cache.save({3: IssueCacheEntry(3, "t", None, None, None, now)})
    written = sorted(path.name for path in folder.iterdir() if path != old)
    assert len(written) == 1 and written[0].endswith(f".v{ISSUE_CACHE_VERSION}.json")
    assert written[0].startswith(composition._file_name(product))
    assert old.read_text() == "old"


def every_agentic_source() -> dict[str, str]:
    """The source of every module under `agentic/`, imported by name."""
    return {
        info.name: inspect.getsource(importlib.import_module(info.name))
        for info in pkgutil.walk_packages(agentic.__path__, "agentic.")
    }


def assigning_modules(sources: dict[str, str]) -> list[str]:
    """The modules that pass `issue_cache=` to any call; only `composition` may."""
    return [
        name
        for name, text in sorted(sources.items())
        if any(
            isinstance(node, ast.keyword) and node.arg == "issue_cache"
            for node in ast.walk(ast.parse(text))
        )
    ]


def test_the_single_assignment_guard_names_a_second_site_and_ignores_a_mention():
    sources = {
        "agentic.composition": "ports = replace(ports, issue_cache=cache)",
        "agentic.core.other": "def f(ports):\n    return Ports(issue_cache=None)",
        "agentic.core.mention": "# issue_cache=1 in a comment\nx = 'issue_cache='",
    }

    assert assigning_modules(sources) == ["agentic.composition", "agentic.core.other"]


def test_the_built_ports_carry_the_master_health_file_of_the_product(cfg, monkeypatch):
    """Landing trust part 4: `Ports.master_health` stores in a `FilesystemMasterHealth` at
    `run_registry_dir/master_health/<product>.json`, the name read at the first use."""
    from datetime import UTC, datetime

    from agentic.core.process.adapters.filesystem.master_health import FilesystemMasterHealth
    from agentic.core.process.domain.merge_trust import MasterHealth

    ports = composition.default_ports(cfg, NullStopFlag())
    monkeypatch.setattr(ports.stack, "product", lambda: "acme/prod")
    assert isinstance(ports.master_health, composition._ProductMasterHealth)
    assert ports.master_health.load() is None  # reads the stack, finds no file
    store = ports.master_health.store()
    assert isinstance(store, FilesystemMasterHealth)
    expected = cfg.run_registry_dir / "master_health" / "acme_prod.json"
    assert store.path == expected
    health = MasterHealth("a" * 40, datetime(2026, 12, 1, tzinfo=UTC), "green", None)
    ports.master_health.save(health)
    assert expected.is_file()
    assert ports.master_health.load() == health


def test_wiring_the_ports_of_a_checkout_with_no_stack_declaration_does_not_fail(tmp_path):
    """The name is read at the first use, not at wiring: a repository with no commit wires."""
    bare = tmp_path / "bare"
    bare.mkdir()
    subprocess.run(["git", "init", "-q", str(bare)], check=True)
    ports = composition.default_ports(Configuration(product_dir=bare), NullStopFlag())
    assert ports.master_health is not None


def test_the_poller_gets_a_master_ci_logs_with_a_short_wait_and_the_others_none(cfg):
    """GH-1344: the cover reads through its own `GhCiLogs`, never the Diagnoser's."""
    from agentic.core.process.adapters.github.ci_logs import CI_LOG_TIMEOUT_S, GhCiLogs
    from agentic.core.process.application.master_health import MASTER_COVER_READ_S

    ports, _ = _wire(cfg, FakeRun())
    assert isinstance(ports.master_ci_logs, GhCiLogs)
    assert ports.master_ci_logs is not ports.ci_logs
    assert ports.master_ci_logs._timeout_s == MASTER_COVER_READ_S < CI_LOG_TIMEOUT_S
    assert composition.default_ports(cfg, NullStopFlag(), run=FakeRun()).master_ci_logs is None


def test_the_built_ports_carry_the_run_limit_store_under_the_run_registry(cfg, tmp_path):
    """GH-1636: `limit/` under `run_registry_dir`, made by the first write and not by the
    wiring; the builder alone reads the same files."""
    cfg = cfg.model_copy(update={"run_registry_dir": tmp_path / "state" / "runs"})
    ports = composition.default_ports(cfg, NullStopFlag())
    assert not (tmp_path / "state" / "runs" / "limit").exists()
    value = ManualLimit(3, datetime(2026, 12, 26, tzinfo=UTC), None)

    ports.run_limits_store.set_manual(value)

    assert sorted((tmp_path / "state").rglob("*")) == [
        cfg.run_registry_dir,
        cfg.run_registry_dir / "limit",
        cfg.run_registry_dir / "limit" / "manual.json",
    ]
    assert composition.run_limit_store(cfg).read() == StoredLimits(manual=value)


def test_the_run_limit_directory_is_limit_under_the_run_registry(cfg, tmp_path):
    cfg = cfg.model_copy(update={"run_registry_dir": tmp_path / "runs"})
    assert composition.run_limit_directory(cfg) == tmp_path / "runs" / "limit"
    assert composition.run_limit_store(cfg).directory == composition.run_limit_directory(cfg)


def test_the_wired_batch_git_reads_the_product_repository_with_its_identity(cfg):
    ports, _ = _wire(cfg, FakeRun())

    assert isinstance(ports.batch_git, GitBatch)
    assert ports.batch_git.repo == cfg.product_dir
    assert ports.batch_git.identity == cfg.git_identity
