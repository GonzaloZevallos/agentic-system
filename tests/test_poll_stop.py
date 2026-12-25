"""The poller stops promptly on a real SIGTERM, and starts nothing after it (GH-1500).

The subprocess cases run `tests/poll_stop_child`: a real `cli._poll` under
`cli._signal_guarded`, signalled from outside as systemd would. The in-process ones cover what
`cli.main()` wires for `poll` and the rate-limit wait a stopped round skips.
"""

from __future__ import annotations

import json
import signal
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from agentic import cli
from agentic.core.process.adapters.github.gh_call_log import InProcessGhCallLog
from agentic.core.process.application import poll
from agentic.core.process.application.ports import TrackerRateLimited
from agentic.shared.configuration import Configuration
from tests.fakes import FakeLauncher, MemoryRunRegistry, memory_ports

REPO = Path(__file__).resolve().parent.parent
EXIT_WITHIN_S = 15.0


def signalled(scenario: str, workdir: Path, signals: int = 1) -> dict[str, Any]:
    """Runs the child, sends it SIGTERM once it is busy, and returns its report."""
    child = subprocess.Popen(
        [sys.executable, "-m", "tests.poll_stop_child", scenario, str(workdir)], cwd=REPO
    )
    try:
        end = time.monotonic() + 60
        while not (workdir / "ready").exists():
            assert child.poll() is None, "child ended before it was busy"
            assert time.monotonic() < end, "child never got busy"
            time.sleep(0.02)
        for _ in range(signals):
            child.send_signal(signal.SIGTERM)
            time.sleep(0.05)
        (workdir / "release").write_text("1")
        assert child.wait(timeout=EXIT_WITHIN_S) == 1
    finally:
        child.kill()
        child.wait()
    assert list((workdir / ".agentic" / "runs").glob("*")) == []
    report: dict[str, Any] = json.loads((workdir / "report.json").read_text())
    return report


def test_without_a_signal_the_same_world_launches_and_reflects(tmp_path: Path) -> None:
    child = subprocess.run(
        [sys.executable, "-m", "tests.poll_stop_child", "free", str(tmp_path)],
        cwd=REPO,
        timeout=60,
    )

    report = json.loads((tmp_path / "report.json").read_text())
    assert child.returncode == 0
    assert [spawn[0] for spawn in report["spawns"]] == ["run", "run", "reflect"]
    assert report["charged"] == [1, 2]


def test_sigterm_while_a_gatherer_blocks_launches_nothing(tmp_path: Path) -> None:
    assert signalled("gather", tmp_path) == {"spawns": [], "charged": []}


def test_sigterm_between_rounds_ends_the_poller(tmp_path: Path) -> None:
    report = signalled("sleep", tmp_path)

    assert report["charged"] == [1, 2]


def test_sigterm_sent_twice_ends_the_poller_the_same_way(tmp_path: Path) -> None:
    # Sent while the round is blocked: after the poller ends, a second signal would meet the
    # restored default handler.
    assert signalled("gather", tmp_path, signals=2) == {"spawns": [], "charged": []}


def test_sigterm_during_a_spawn_finishes_that_action_and_starts_no_other(tmp_path: Path) -> None:
    report = signalled("execute", tmp_path)

    assert [spawn[0] for spawn in report["spawns"]] == ["run"]
    assert report["charged"] == [1]


def test_main_gives_poll_the_stop_that_the_signal_handler_sets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bool] = []
    handlers: list[Callable[[], None]] = []

    async def guarded(
        work: Callable[[], Awaitable[None]],
        stop: object = None,
        *,
        on_stop: Callable[[], None] | None = None,
    ) -> None:
        assert on_stop is not None
        handlers.append(on_stop)
        await work()

    async def fake_poll(*args: object, stop: Callable[[], bool], **kwargs: object) -> None:
        seen.append(stop())
        handlers[0]()
        handlers[0]()
        seen.append(stop())

    (tmp_path / ".agentic").mkdir()
    monkeypatch.setattr(sys, "argv", ["agentic", "poll", "--product-dir", str(tmp_path)])
    monkeypatch.setattr(cli, "poll_wiring", lambda *a, **k: (memory_ports(), None))
    monkeypatch.setattr(cli, "_signal_guarded", guarded)
    monkeypatch.setattr(cli, "_poll", fake_poll)

    cli.main()

    assert seen == [False, True]


class Watch:
    def __init__(self) -> None:
        self.readings = 0

    def take(self) -> bool:
        return True

    def reading(self) -> None:
        self.readings += 1


class Ended(Exception):
    pass


@pytest.mark.anyio
@pytest.mark.parametrize("stopped", [True, False])
async def test_a_stopped_round_waits_on_no_rate_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stopped: bool
) -> None:
    asked: list[bool] = []
    budget_reads: list[int] = []
    watch = Watch()

    def run_once(*args: object, **kwargs: object) -> list[str]:
        if stopped:
            asked.append(True)
        raise TrackerRateLimited("gh", resets_at=None)

    async def sleep(seconds: float) -> None:
        raise Ended

    monkeypatch.setattr(poll, "run_once", run_once)

    with pytest.raises(Ended):
        await cli._poll(
            Configuration(product_dir=tmp_path),
            memory_ports(),
            60.0,
            run_lock=cli._lock_for(Configuration(product_dir=tmp_path)),
            registry=MemoryRunRegistry(),
            launcher=FakeLauncher(),
            argv0="agentic",
            sleep=sleep,
            watch=watch,
            budget_read=lambda: budget_reads.append(1),
            gh_calls=InProcessGhCallLog(),
            stop=lambda: bool(asked),
        )

    assert bool(watch.readings) is not stopped
    assert bool(budget_reads) is not stopped
