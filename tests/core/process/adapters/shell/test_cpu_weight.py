"""On a real kernel, a CPU weight of 10 yields to a weight of 100 (GH-1624).

Two throwaway sibling slices are filled with busy processes through the placement adapter,
and the kernel's `cpu.stat` says who got the CPU. Only the child processes are placed and
pinned, never pytest. With `REQUIRE_CPU_DELEGATION` set (CI), every core of the affinity set
is used and a missing facility fails; without it, one core is used and the test skips."""

from __future__ import annotations

import json
import os
import random
import select
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import pytest

from agentic.core.process.adapters.shell.cpu_placement import SystemdCpuPlacement
from tests.core.process.adapters.shell.test_cpu_placement import stop_unit, user_manager_missing

REPO = Path(__file__).resolve().parents[5]
REQUIRED = "REQUIRE_CPU_DELEGATION"
MIN_SHARE = 0.80
# The least of the window that both slices together must use: other work may take part of a
# core, but two slices that barely ran say nothing about their weights.
MIN_BUSY = 0.10
# How long all the children together have to be placed and say so.
READY_S = 30.0
# A child waits this long to be released, then ends by itself.
RELEASE_WAIT_S = SystemdCpuPlacement.deadline_s + READY_S
SPIN_S = 10.0
SETTLE_S = 0.5  # for every released child to reach its spin
WINDOW_S = 3.0

# Places itself, pins itself to one core, reports the adapter's answer, sleeps until
# released, spins for a fixed time and ends. A closed stdin (the test died) ends it too.
CHILD = """
import json, os, select, sys, time

from agentic.core.process.adapters.shell.cpu_placement import SystemdCpuPlacement

slice_name, weight, core, wait_s, spin_s = json.loads(sys.argv[1])
reason = SystemdCpuPlacement(slice_name=slice_name, weight=weight).lower()
os.sched_setaffinity(0, {core})
print(json.dumps(reason), flush=True)
if not select.select([sys.stdin], [], [], wait_s)[0] or sys.stdin.readline() != "go\\n":
    sys.exit()
end = time.monotonic() + spin_s
while time.monotonic() < end:
    pass
"""


@dataclass(frozen=True)
class Usage:
    """The CPU time each slice got within the window."""

    high_us: int
    low_us: int
    cores: int

    @property
    def share(self) -> float:
        total = self.high_us + self.low_us
        return self.high_us / total if total else 0.0

    def figures(self) -> str:
        return (
            f"high {self.high_us} us, low {self.low_us} us, "
            f"high share {self.share:.1%}, {self.cores} core(s)"
        )


def start_child(slice_name: str, weight: int, core: int) -> subprocess.Popen[str]:
    arguments = json.dumps([slice_name, weight, core, RELEASE_WAIT_S, SPIN_S])
    return subprocess.Popen(
        [sys.executable, "-c", CHILD, arguments],
        cwd=REPO,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def await_placed(children: list[subprocess.Popen[str]]) -> None:
    deadline = time.monotonic() + READY_S
    for child in children:
        assert child.stdout is not None
        remaining = max(0.0, deadline - time.monotonic())
        if not select.select([child.stdout], [], [], remaining)[0]:
            pytest.fail(f"placement failed: a child did not report within {READY_S:g} s")
        line = child.stdout.readline()
        if not line:
            pytest.fail(f"placement failed: a child died: {child.communicate(timeout=10)[1]}")
        reason = json.loads(line)
        if reason is not None:
            pytest.fail(f"placement failed: {reason}")


def usage_usec(slice_dir: Path) -> int:
    stat = dict(line.split() for line in (slice_dir / "cpu.stat").read_text().splitlines())
    return int(stat["usage_usec"])


def measure(high_weight: int, low_weight: int) -> Usage:
    """Fills two new sibling slices with one busy child per core each, and reads what the
    kernel gave each one. Skips, or fails under `REQUIRE_CPU_DELEGATION`, without a user
    manager that controls CPU."""
    missing = user_manager_missing()
    if missing is not None:
        if REQUIRED in os.environ:
            pytest.fail(missing)
        pytest.skip(missing)
    affinity = sorted(os.sched_getaffinity(0))
    # A random core, so that runs of this test at the same time seldom share one.
    cores = affinity if REQUIRED in os.environ else [random.choice(affinity)]
    uid = os.getuid()
    manager = Path(f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service")
    # No dash: `a-b.slice` would nest under `a.slice`, and the two would not be siblings.
    stem = f"agentictest{os.getpid()}x{uuid4().hex[:8]}"
    weights = {f"{stem}high.slice": high_weight, f"{stem}low.slice": low_weight}
    children: dict[str, list[subprocess.Popen[str]]] = {name: [] for name in weights}
    every: list[subprocess.Popen[str]] = []
    try:
        for name, weight in weights.items():
            for core in cores:
                children[name].append(start_child(name, weight, core))
                every.append(children[name][-1])
        await_placed(every)
        for name, weight in weights.items():
            scoped = {
                int(pid)
                for procs in (manager / name).glob("*.scope/cgroup.procs")
                for pid in procs.read_text().split()
            }
            outside = {child.pid for child in children[name]} - scoped
            assert not outside, f"placement failed: {outside} are in no scope of {name}"
            found = (manager / name / "cpu.weight").read_text().strip()
            assert found == str(weight), f"placement failed: {name} has cpu.weight {found}"

        for child in every:
            assert child.stdin is not None
            child.stdin.write("go\n")
            child.stdin.flush()
        time.sleep(SETTLE_S)
        started = time.monotonic()
        before = [usage_usec(manager / name) for name in weights]
        time.sleep(WINDOW_S)
        window = time.monotonic() - started
        after = [usage_usec(manager / name) for name in weights]
        ended = sum(child.poll() is not None for child in every)
    finally:
        for child in every:
            child.kill()
        for child in every:
            child.communicate(timeout=10)
        for name in weights:
            stop_unit(name)

    usage = Usage(after[0] - before[0], after[1] - before[1], len(cores))
    print(f"cpu weight {high_weight} against {low_weight}: {usage.figures()}")
    assert not ended, (
        f"measurement invalid: {ended} children ended within the window; {usage.figures()}"
    )
    floor = MIN_BUSY * window * len(cores) * 1_000_000
    assert usage.high_us + usage.low_us >= floor, (
        f"measurement invalid: the slices used less than {floor:.0f} us; {usage.figures()}"
    )
    return usage


def assert_high_side_wins(usage: Usage) -> None:
    assert usage.share >= MIN_SHARE, f"share under 80%: {usage.figures()}"


def test_a_weight_of_10_yields_to_a_weight_of_100():
    assert_high_side_wins(measure(100, 10))


def test_two_slices_of_equal_weight_are_rejected():
    # What the check must refuse: a weight that yields nothing, about half of the CPU each.
    # 100 each, not 10: light slices could miss the busy floor on a loaded core.
    usage = measure(100, 100)

    with pytest.raises(AssertionError, match="share under 80%"):
        assert_high_side_wins(usage)
