"""The poller waits through the GitHub rate limit inside its loop (GH-988).

Seam: `cli._poll` driven as in `tests/test_poll_budget.py` (fake ports, injected sleep, lock,
launcher, heartbeats, stage0 store and execve), with a fake clock behind `now`, a fake
`RateLimitWatch` and a `Gh` double that records every read the loop or the round could make and
fails the test when one is made while the poller must be waiting. `run_once` is a scripted stub,
except in the one test that drives the real one over a tracker whose `queue()` is rate limited.

Clock: every sleep moves it by `INTERVAL`. The first round ends on a limit that resets `RESET_IN`
after it, so the second turn falls inside the wait and the third on its first instant
(`reset_offset` is at most 30 s)."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
import pytest

from agentic import cli
from agentic.core.process.adapters.github.gh_call_log import InProcessGhCallLog
from agentic.core.process.adapters.telemetry import NoTelemetry
from agentic.core.process.application.ports import TrackerRateLimited
from agentic.core.process.application.preflight import product_name
from agentic.core.process.domain.rate_limit import reset_offset
from agentic.core.process.domain.rate_limit_wait import (
    RATE_WAIT_ENV,
    RateLimitReading,
    RateWait,
    decode,
)
from agentic.core.process.domain.stage0_rotation import (
    REEXEC_MARKER,
    Heartbeat,
    heartbeat_key,
    rollback_due,
)
from agentic.shared import stage0 as stage0_paths
from agentic.shared.configuration import Configuration
from tests.fakes import FakeLauncher, MemoryRunRegistry, MemoryTracker, memory_ports

EPOCH0 = 1_800_000_000.0
T0 = datetime.fromtimestamp(EPOCH0, UTC)
INTERVAL = 60.0
RESET_IN = timedelta(seconds=90)
SHA = "b" * 40


class Stop(Exception):
    pass


class Execd(BaseException):
    pass


class Clock:
    def __init__(self):
        self.t = EPOCH0


class LockDouble:
    def acquire(self, task_id, command):
        return None

    def release(self, task_id):
        return None

    def read(self, task_id):
        return None

    def refusal(self, task_id):
        return None


class Beats:
    def __init__(self, events):
        self.events = events
        self.written: list[tuple[str, Path]] = []

    def write(self, key, checkout, at, phase, interval_s):
        self.events.append(phase)
        self.written.append((phase, checkout))


class Gh:
    """Everything that would call `gh` in a round. `forbidden` is set while the loop is in a
    turn that must run no round; any call then fails the test."""

    def __init__(self, events):
        self.events = events
        self.forbidden = False

    def call(self, name):
        assert not self.forbidden, f"{name} was called while the poller waits"
        self.events.append(name)


class SpyTracker(MemoryTracker):
    def __init__(self, gh):
        super().__init__()
        self.gh = gh

    def queue(self):
        self.gh.call("queue")
        return [entry.number for entry in super().queue_entries()]

    def queue_entries(self):
        self.gh.call("queue")
        return super().queue_entries()


class Watch:
    """A `RateLimitWatch`: `marked` is the latch, `reading_value` what `reading()` returns (an
    exception instance is raised), `takes` how many times the loop took it."""

    def __init__(self):
        self.marked = False
        self.reading_value: RateLimitReading | Exception | None = None
        self.takes = 0
        self.readings = 0

    def take(self) -> bool:
        self.takes += 1
        marked, self.marked = self.marked, False
        return marked

    def reading(self) -> RateLimitReading | None:
        self.readings += 1
        if isinstance(self.reading_value, Exception):
            raise self.reading_value
        return self.reading_value


class Scenario:
    """One `cli._poll` over `rounds` sleeps. `outcomes[n]` is what the n-th round that really
    ran does (the stub `run_once` calls it). `waiting` holds the sleeps after which the next
    turn must make no call."""

    def __init__(self, tmp_path: Path, monkeypatch, rounds: int, real_round: bool = False):
        self.tmp_path = tmp_path
        self.rounds = rounds
        self.sleeps = 0
        self.events: list[str] = []
        self.gh = Gh(self.events)
        self.clock = Clock()
        self.outcomes: list[Any] = []
        self.ran = 0
        self.waiting: set[int] = set()
        self.ports = memory_ports(tracker=SpyTracker(self.gh))
        self.sleep_error: BaseException = Stop()
        self.raised: BaseException | None = None
        self.watch = Watch()
        self.launcher = FakeLauncher()
        self.beats = Beats(self.events)
        self.during_sleep: dict[int, Any] = {}
        if not real_round:
            monkeypatch.setattr(cli.pollmod, "run_once", self.run_once)
        original = self.ports.workspace.upstream

        def upstream():
            self.gh.call("upstream")
            return original()

        monkeypatch.setattr(self.ports.workspace, "upstream", upstream)

    def run_once(self, *args, **kwargs):
        self.gh.call("run_once")
        outcome = self.outcomes[self.ran] if self.ran < len(self.outcomes) else None
        self.ran += 1
        return list(outcome()) if outcome is not None else []

    def read_budget(self):
        self.gh.call("budget_step")
        return None

    async def sleep(self, seconds):
        assert seconds == INTERVAL
        self.events.append("sleep")
        self.sleeps += 1
        self.clock.t += seconds
        if self.sleeps in self.during_sleep:
            self.during_sleep[self.sleeps]()
        if self.sleeps == self.rounds:
            raise self.sleep_error
        self.gh.forbidden = self.sleeps in self.waiting

    async def run(self, **kwargs):
        kwargs.setdefault("watch", self.watch)
        with pytest.raises((Stop, RuntimeError, Execd, anyio.get_cancelled_exc_class())) as raised:
            await cli._poll(
                Configuration(product_dir=self.tmp_path),
                self.ports,
                INTERVAL,
                run_lock=LockDouble(),
                registry=MemoryRunRegistry(),
                launcher=self.launcher,
                argv0=kwargs.pop("argv0", "agentic"),
                sleep=self.sleep,
                heartbeats=self.beats,
                budget_read=self.read_budget,
                gh_calls=InProcessGhCallLog(),
                budget_telemetry=NoTelemetry(),
                now=lambda: self.clock.t,
                **kwargs,
            )
        self.raised = raised.value

    def offset(self) -> float:
        return reset_offset(product_name(self.ports)).total_seconds()


def limited_at_first_round(reset_in: timedelta | None = RESET_IN):
    def rate_limited():
        resets_at = T0 + reset_in if reset_in is not None else None
        raise TrackerRateLimited("met the GitHub rate limit", resets_at=resets_at)

    return rate_limited


ROUND = ["start", "upstream", "run_once", "end", "budget_step", "sleep"]
WAITING = ["start", "end", "sleep"]


def wait_lines(out: str) -> list[str]:
    return [line for line in out.splitlines() if "GitHub rate limit; waiting" in line]


# --- the spawn-env guard (invariant 3) ---------------------------------------------------


class EnvLauncher(FakeLauncher):
    """A `Launcher` whose every spawn records whether the wait variable is in `os.environ`."""

    def __init__(self) -> None:
        super().__init__()
        self.saw_variable: list[bool] = []

    def spawn(self, argv: list[str]) -> int:
        self.saw_variable.append(RATE_WAIT_ENV in os.environ)
        return super().spawn(argv)


@pytest.mark.anyio
async def test_a_spawn_made_by_the_round_observes_no_wait_variable_in_the_environment(
    tmp_path, monkeypatch
):
    scenario = Scenario(tmp_path, monkeypatch, 1)
    launcher = EnvLauncher()
    scenario.launcher = launcher

    def spawning() -> list[str]:
        launcher.spawn(["agentic", "run", "GH-1"])
        return []

    scenario.outcomes = [spawning]
    monkeypatch.setenv(RATE_WAIT_ENV, f"{EPOCH0 + 10}:0")
    scenario.clock.t = EPOCH0 + 20  # the carried wait is over: this turn runs a round

    await scenario.run()

    assert launcher.saw_variable == [False]
    assert RATE_WAIT_ENV not in os.environ


@pytest.mark.anyio
async def test_a_carried_wait_still_on_runs_no_round_and_no_spawn_and_leaves_no_variable(
    tmp_path, monkeypatch
):
    scenario = Scenario(tmp_path, monkeypatch, 1)
    monkeypatch.setenv(RATE_WAIT_ENV, f"{EPOCH0 + 3000}:0")  # still on: no round, no spawn
    await scenario.run()
    assert RATE_WAIT_ENV not in os.environ
    assert scenario.launcher.spawned == []
    assert scenario.events == WAITING


# --- a limited round puts the poller in a wait ------------------------------------------


@pytest.mark.anyio
async def test_a_raised_limit_waits_until_the_reset_and_the_next_round_runs_in_the_same_process(
    tmp_path, monkeypatch, capsys
):
    scenario = Scenario(tmp_path, monkeypatch, 3)
    scenario.outcomes = [limited_at_first_round(), None]
    scenario.waiting = {1}

    await scenario.run()

    assert scenario.events == [*ROUND, *WAITING, *ROUND]
    assert isinstance(scenario.raised, Stop)  # the test ended it; the loop never exited itself
    out = capsys.readouterr().out
    assert "round ended early: met the GitHub rate limit" in out
    seconds = round(RESET_IN.total_seconds() + scenario.offset())
    assert wait_lines(out) == [
        f"agentic: poll: GitHub rate limit; waiting {seconds} s until the reset"
    ]


@pytest.mark.anyio
async def test_a_swallowed_limit_waits_on_the_reading(tmp_path, monkeypatch, capsys):
    def swallowed():
        scenario.watch.marked = True  # the tracker absorbed a limited call and went on
        return []

    scenario = Scenario(tmp_path, monkeypatch, 3)
    scenario.outcomes = [swallowed, None]
    scenario.waiting = {1}
    scenario.watch.reading_value = RateLimitReading(
        {"core": (0, EPOCH0 + 100), "graphql": (4000, EPOCH0 + 5)}
    )

    await scenario.run()

    assert scenario.events == [*ROUND, *WAITING, *ROUND]
    assert wait_lines(capsys.readouterr().out) == [
        "agentic: poll: GitHub rate limit; waiting "
        f"{round(100 + scenario.offset())} s until the reset"
    ]


@pytest.mark.anyio
async def test_a_failing_reading_waits_60_seconds(tmp_path, monkeypatch, capsys):
    def swallowed():
        scenario.watch.marked = True
        return []

    scenario = Scenario(tmp_path, monkeypatch, 2)
    scenario.outcomes = [swallowed, None]
    scenario.waiting = set()
    scenario.watch.reading_value = ValueError("not a rate limit document")

    await scenario.run()

    # 60 s wait, INTERVAL 60: the very next turn is already the first wake at or after it.
    assert wait_lines(capsys.readouterr().out) == [
        "agentic: poll: GitHub rate limit; waiting 60 s until the reset"
    ]
    assert scenario.events == [*ROUND, *ROUND]


@pytest.mark.anyio
async def test_a_limit_without_a_reset_or_a_reading_waits_on_the_backoff(
    tmp_path, monkeypatch, capsys
):
    scenario = Scenario(tmp_path, monkeypatch, 2)
    scenario.outcomes = [limited_at_first_round(None), None]

    await scenario.run()

    assert wait_lines(capsys.readouterr().out) == [
        "agentic: poll: GitHub rate limit; waiting 60 s until the reset"
    ]


@pytest.mark.anyio
async def test_without_a_watch_a_raised_limit_still_waits(tmp_path, monkeypatch, capsys):
    scenario = Scenario(tmp_path, monkeypatch, 3)
    scenario.outcomes = [limited_at_first_round(), None]
    scenario.waiting = {1}

    await scenario.run(watch=None)

    assert scenario.events == [*ROUND, *WAITING, *ROUND]
    assert len(wait_lines(capsys.readouterr().out)) == 1


@pytest.mark.anyio
async def test_a_far_reset_waits_no_longer_than_3600_seconds(tmp_path, monkeypatch, capsys):
    scenario = Scenario(tmp_path, monkeypatch, 2)
    scenario.outcomes = [limited_at_first_round(timedelta(days=3)), None]
    scenario.waiting = {1}

    await scenario.run()

    assert scenario.events == [*ROUND, *WAITING]
    assert wait_lines(capsys.readouterr().out) == [
        "agentic: poll: GitHub rate limit; waiting 3600 s until the reset"
    ]


@pytest.mark.anyio
async def test_the_queue_read_of_the_real_round_starts_the_wait(tmp_path, monkeypatch, capsys):
    scenario = Scenario(tmp_path, monkeypatch, 3, real_round=True)
    scenario.ports.tracker.queue_error = TrackerRateLimited(
        "met the GitHub rate limit", resets_at=T0 + RESET_IN
    )
    scenario.waiting = {1}

    await scenario.run()

    # Round 1 reached the queue (twice: eval set, round) and ended early; turn 2 made no call;
    # turn 3 reached it again.
    queue = ["start", "upstream", "queue", "queue", "end", "budget_step", "sleep"]
    assert scenario.events == [*queue, *WAITING, *queue]
    assert len(wait_lines(capsys.readouterr().out)) == 2  # the queue stays limited at turn 3


# --- during the wait ---------------------------------------------------------------------


@pytest.mark.anyio
async def test_a_waiting_turn_runs_no_upstream_no_round_no_step_and_no_spawn(tmp_path, monkeypatch):
    scenario = Scenario(tmp_path, monkeypatch, 4)
    scenario.outcomes = [limited_at_first_round(timedelta(seconds=150))]
    scenario.waiting = {1, 2}

    await scenario.run()

    # Turns 2 and 3 are inside the wait (it ends at 150 s + offset): `Gh.forbidden` would fail
    # the test on any upstream, run_once, queue or budget_step there.
    assert scenario.events == [*ROUND, *WAITING, *WAITING, *ROUND]
    assert scenario.launcher.spawned == []


@pytest.mark.anyio
async def test_a_waiting_turn_still_calls_reexec(tmp_path, monkeypatch):
    scenario = Scenario(tmp_path, monkeypatch, 3)
    scenario.outcomes = [limited_at_first_round(), None]
    scenario.waiting = {1}
    waits: list[RateWait | None] = []

    def reexec(*args):
        scenario.events.append("reexec")
        waits.append(args[-1])
        return True

    monkeypatch.setattr(cli, "_reexec", reexec)

    await scenario.run(stage0=object())

    assert scenario.events == ["reexec", *ROUND, "reexec", *WAITING, "reexec", *ROUND]
    assert waits[0] is None and waits[1] is not None and waits[2] is None


@pytest.mark.anyio
async def test_the_first_round_runs_at_the_first_wake_at_or_after_until(tmp_path, monkeypatch):
    scenario = Scenario(tmp_path, monkeypatch, 4)
    scenario.outcomes = [limited_at_first_round(), None]
    scenario.waiting = {1}
    started: list[float] = []
    original = scenario.run_once

    def run_once(*args, **kwargs):
        started.append(scenario.clock.t)
        return original(*args, **kwargs)

    monkeypatch.setattr(cli.pollmod, "run_once", run_once)

    await scenario.run()

    until = EPOCH0 + RESET_IN.total_seconds() + scenario.offset()
    assert started[1] >= until
    assert started[1] - INTERVAL < until  # the wake before it was still inside the wait


@pytest.mark.anyio
async def test_a_mark_during_the_wait_is_discarded_before_the_first_round_after_it(
    tmp_path, monkeypatch, capsys
):
    scenario = Scenario(tmp_path, monkeypatch, 4)
    scenario.outcomes = [limited_at_first_round(), None, None]
    scenario.waiting = {1}
    scenario.during_sleep = {2: lambda: setattr(scenario.watch, "marked", True)}

    await scenario.run()

    # The mark of the wait is not the round's: round 2 is clean, round 3 runs on its own turn.
    assert scenario.events == [*ROUND, *WAITING, *ROUND, *ROUND]
    assert len(wait_lines(capsys.readouterr().out)) == 1


@pytest.mark.anyio
async def test_a_mark_during_the_wait_neither_extends_it_nor_raises_consecutive(
    tmp_path, monkeypatch, capsys
):
    scenario = Scenario(tmp_path, monkeypatch, 6)
    # Round 1: backoff 60 s (consecutive 1). A mark lands in the wait. Round 2 is limited again:
    # the backoff is 120 s, not 240.
    scenario.outcomes = [limited_at_first_round(None), limited_at_first_round(None), None]
    scenario.waiting = set()
    scenario.during_sleep = {1: lambda: setattr(scenario.watch, "marked", True)}

    await scenario.run()

    assert wait_lines(capsys.readouterr().out) == [
        "agentic: poll: GitHub rate limit; waiting 60 s until the reset",
        "agentic: poll: GitHub rate limit; waiting 120 s until the reset",
    ]


@pytest.mark.anyio
async def test_a_clean_round_resets_the_backoff(tmp_path, monkeypatch, capsys):
    scenario = Scenario(tmp_path, monkeypatch, 8)
    scenario.outcomes = [
        limited_at_first_round(None),
        limited_at_first_round(None),
        None,
        limited_at_first_round(None),
    ]

    await scenario.run()

    assert wait_lines(capsys.readouterr().out)[:3] == [
        "agentic: poll: GitHub rate limit; waiting 60 s until the reset",
        "agentic: poll: GitHub rate limit; waiting 120 s until the reset",
        "agentic: poll: GitHub rate limit; waiting 60 s until the reset",
    ]


@pytest.mark.anyio
async def test_a_round_that_raises_a_runtime_error_still_runs_the_step(tmp_path, monkeypatch):
    def broken():
        raise RuntimeError("a bug")

    scenario = Scenario(tmp_path, monkeypatch, 2)
    scenario.outcomes = [broken]

    await scenario.run()

    assert isinstance(scenario.raised, RuntimeError)
    assert scenario.events == ["start", "upstream", "run_once", "budget_step"]


@pytest.mark.anyio
async def test_a_round_without_a_limit_prints_no_wait_line(tmp_path, monkeypatch, capsys):
    scenario = Scenario(tmp_path, monkeypatch, 3)
    scenario.outcomes = [None, None]

    await scenario.run()

    assert scenario.events == [*ROUND, *ROUND, *ROUND]
    assert wait_lines(capsys.readouterr().out) == []


@pytest.mark.anyio
async def test_cancelling_during_a_waiting_turns_sleep_writes_stop(tmp_path, monkeypatch):
    scenario = Scenario(tmp_path, monkeypatch, 2)
    scenario.outcomes = [limited_at_first_round()]
    scenario.waiting = {1}
    scenario.sleep_error = anyio.get_cancelled_exc_class()()

    await scenario.run()

    assert scenario.events == [*ROUND, *WAITING, "stop"]


# --- the wait survives a stage0 re-exec -----------------------------------------------------


class StoreDouble:
    def __init__(self, sha: str | None) -> None:
        self.sha = sha

    def current(self) -> str | None:
        return self.sha


def make_stage(root: Path, sha: str = SHA) -> Path:
    stage = root / sha
    exe = stage / ".venv" / "bin" / "agentic"
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    return stage.resolve()


@pytest.mark.anyio
async def test_a_waiting_poller_whose_stage0_current_changes_re_execs_within_the_wait(
    tmp_path, monkeypatch
):
    make_stage(stage0_paths.DEFAULT_ROOT)
    store = StoreDouble(None)
    scenario = Scenario(tmp_path, monkeypatch, 4)
    scenario.outcomes = [limited_at_first_round(timedelta(seconds=300))]
    scenario.waiting = {1}
    scenario.during_sleep = {1: lambda: setattr(store, "sha", SHA)}
    calls: list[tuple[str, list[str], dict[str, str]]] = []

    def execve(path, argv, env):
        calls.append((path, argv, env))
        raise Execd

    await scenario.run(
        stage0=store,
        execve=execve,
        argv0=str(stage0_paths.CHECKOUT / ".venv" / "bin" / "agentic"),
    )

    assert isinstance(scenario.raised, Execd)
    # Round 1 ran, turn 2 was the waiting turn that re-exec'ed: no second round.
    assert scenario.ran == 1
    (_, _, env) = calls[0]
    carried = decode(env[RATE_WAIT_ENV], scenario.clock.t)
    assert carried is not None
    assert carried.until == EPOCH0 + 300 + scenario.offset()
    assert env[REEXEC_MARKER] == str(stage0_paths.DEFAULT_ROOT / SHA)
    assert RATE_WAIT_ENV not in os.environ


@pytest.mark.anyio
async def test_a_waiting_poller_beats_through_the_wait_so_no_rollback_is_due(tmp_path, monkeypatch):
    scenario = Scenario(tmp_path, monkeypatch, 4)
    scenario.outcomes = [limited_at_first_round(timedelta(seconds=300))]
    scenario.waiting = {1, 2, 3}

    await scenario.run(stage0=StoreDouble(None), argv0=str(stage0_paths.CHECKOUT / "agentic"))

    key = heartbeat_key(product_name(scenario.ports), cli.pollmod.LOCK_KEY)
    assert key is not None
    assert scenario.beats.written[-1][1] == stage0_paths.CHECKOUT
    last = Heartbeat(key, scenario.beats.written[-1][1], T0, INTERVAL)
    switched = datetime.fromtimestamp(EPOCH0, UTC)
    assert not rollback_due(
        switched,
        stage0_paths.CHECKOUT,
        frozenset({key}),
        {key: last},
        switched + timedelta(hours=1),
    )


@pytest.mark.anyio
async def test_a_poller_not_waiting_re_execs_without_the_wait_variable(tmp_path, monkeypatch):
    make_stage(stage0_paths.DEFAULT_ROOT)
    scenario = Scenario(tmp_path, monkeypatch, 2)
    scenario.outcomes = [None]
    calls: list[dict[str, str]] = []

    def execve(path, argv, env):
        calls.append(env)
        raise Execd

    monkeypatch.setenv(RATE_WAIT_ENV, "stale")  # popped at start, never carried
    await scenario.run(
        stage0=StoreDouble(SHA),
        execve=execve,
        argv0=str(stage0_paths.CHECKOUT / ".venv" / "bin" / "agentic"),
    )

    assert RATE_WAIT_ENV not in calls[0]
