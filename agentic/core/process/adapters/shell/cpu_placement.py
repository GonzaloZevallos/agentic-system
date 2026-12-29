"""Low CPU priority for this process and everything it starts (GH-1623).

The process moves itself into a transient scope of its own inside a user slice whose
`cpu.weight` is low, and sets its threads to a high nice; its children inherit both. The
user manager is asked through `busctl --user`.

The scope only carries priority: reaping still goes by mark (ADR-0052). Best effort, like
the inhibitor: `lower` answers `None` when the process is placed and the reason when it is
not; it never raises and never takes longer than its deadline, whatever systemd does."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

BINARY = "busctl"
_MANAGER = (
    "org.freedesktop.systemd1",
    "/org/freedesktop/systemd1",
    "org.freedesktop.systemd1.Manager",
)
_TRANSIENT = "ssa(sv)a(sa(sv))"
_POLL_S = 0.05


@dataclass(frozen=True)
class SystemdCpuPlacement:
    """`CpuPlacement` on the systemd user manager. Building one has no side effect."""

    slice_name: str = "agentic.slice"
    weight: int = 10
    nice: int = 10
    # `proc` serves only the cgroup read: the threads reniced are always this process's own.
    proc: Path = Path("/proc")
    cgroup_root: Path = Path("/sys/fs/cgroup")
    deadline_s: float = 10.0

    def lower(self) -> str | None:
        end = time.monotonic() + self.deadline_s
        reasons = [self._place(end), self._renice()]
        return "; ".join(r for r in reasons if r is not None) or None

    def _place(self, end: float) -> str | None:
        busctl = shutil.which(BINARY)
        if busctl is None:
            return f"{BINARY} not found"
        weight = ("CPUWeight", "t", str(self.weight))
        start = (self.slice_name, "fail", "1", *weight, "0")
        configure = (self.slice_name, "true", "1", *weight)
        # A slice that already exists refuses to be started again: configure it instead.
        if not self._call(busctl, end, "StartTransientUnit", _TRANSIENT, *start) and not (
            self._call(busctl, end, "SetUnitProperties", "sba(sv)", *configure)
        ):
            return self._unanswered(f"could not set CPUWeight on {self.slice_name}", end)
        scope = f"agentic-run-{os.getpid()}-{uuid4().hex[:8]}.scope"
        properties = (
            *("PIDs", "au", "1", str(os.getpid())),
            *("Slice", "s", self.slice_name),
            *("CollectMode", "s", "inactive-or-failed"),
        )
        if not self._call(
            busctl, end, "StartTransientUnit", _TRANSIENT, scope, "fail", "3", *properties, "0"
        ):
            return self._unanswered(f"could not start {scope}", end)
        return self._wait_until_placed(scope, end)

    def _call(self, busctl: str, end: float, method: str, *arguments: str) -> bool:
        """Whether the user manager accepted the call. Its error text is never read."""
        remaining = end - time.monotonic()
        if remaining <= 0:
            return False
        try:
            done = subprocess.run(
                [busctl, "--user", "call", *_MANAGER, method, *arguments],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=remaining,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return done.returncode == 0

    def _unanswered(self, what: str, end: float) -> str:
        if time.monotonic() < end:
            return what
        return f"{what}: no answer within the {self.deadline_s:g} s deadline"

    def _wait_until_placed(self, scope: str, end: float) -> str | None:
        """Re-reads until both conditions hold or the deadline passes: the start of a unit
        is a job, so nothing is settled when `busctl` returns."""
        while True:
            reason = self._not_placed(scope)
            if reason is None:
                return None
            remaining = end - time.monotonic()
            if remaining <= 0:
                return f"{reason} after {self.deadline_s:g} s"
            time.sleep(min(_POLL_S, remaining))

    def _not_placed(self, scope: str) -> str | None:
        suffix = f"/{self.slice_name}/{scope}"
        try:
            lines = (self.proc / "self" / "cgroup").read_text().splitlines()
        except (OSError, UnicodeError):
            lines = []
        path = next((line[3:] for line in lines if line.startswith("0::")), "")
        if not path.endswith(suffix):
            return f"this process is not in {self.slice_name}/{scope}"
        weight_file = self.cgroup_root / path.lstrip("/").rpartition("/")[0] / "cpu.weight"
        try:
            found = weight_file.read_text().strip()
        except FileNotFoundError:
            return f"no CPU control: {self.slice_name} has no cpu.weight"
        except (OSError, UnicodeError):
            return f"cannot read the cpu.weight of {self.slice_name}"
        if found != str(self.weight):
            return f"the cpu.weight of {self.slice_name} is not {self.weight}"
        return None

    def _renice(self) -> str | None:
        """Sets every thread below the target to it. A thread born during a pass takes its
        parent's nice, so the threads are listed again until a pass changes nothing."""
        failure: str | None = None
        for _ in range(3):
            changed = False
            try:
                threads = os.listdir("/proc/self/task")
            except OSError as exc:
                return f"nice {self.nice} not applied: {exc.strerror}"
            for name in threads:
                tid = int(name)
                try:
                    if os.getpriority(os.PRIO_PROCESS, tid) >= self.nice:
                        continue
                    os.setpriority(os.PRIO_PROCESS, tid, self.nice)
                    changed = True
                except ProcessLookupError:
                    continue
                except OSError as exc:
                    failure = f"nice {self.nice} not applied: {exc.strerror}"
            if not changed:
                break
        return failure
