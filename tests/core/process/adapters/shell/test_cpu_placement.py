"""The CPU placement adapter. `lower()` moves and renices the process that calls it, so
every test runs it in a child process that reports what happened as JSON; pytest's own
priority and cgroup are never touched. `busctl` is a stub on a tmp PATH and `/proc` and the
cgroup tree are fake directories, except in the one test against the real user manager."""

import json
import os
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import pytest

from agentic import composition
from agentic.core.process.adapters.shell.cpu_placement import SystemdCpuPlacement
from agentic.shared.configuration import Configuration

# What `composition` imports, taken before the autouse fixture replaces it.
REAL_ADAPTER = composition.SystemdCpuPlacement
REPO = Path(__file__).resolve().parents[5]
# Above the nice a test process inherits, so that reaching it is the adapter's doing.
TARGET = 15
SLICE = "faketest.slice"
# A suite that already runs at the target or above leaves the kernel no raise to show (an
# unprivileged process cannot lower its nice): the child then keeps its own priority table,
# every thread at 0, and only what it starts keeps the real, inherited nice.
INHERITED = os.getpriority(os.PRIO_PROCESS, 0)
VIRTUAL = INHERITED >= TARGET
GRANDCHILD = INHERITED if VIRTUAL else TARGET
VIRTUAL_PRIORITIES = """
import os, threading
table = {}
os.getpriority = lambda which, tid: table.get(tid or threading.get_native_id(), 0)
os.setpriority = lambda which, tid, nice: table.update({tid or threading.get_native_id(): nice})
"""

CHILD = """
import json, os, subprocess, sys, time
from pathlib import Path

from agentic.core.process.adapters.shell.cpu_placement import SystemdCpuPlacement

options = json.loads(sys.argv[1])
for name in ("proc", "cgroup_root"):
    if name in options:
        options[name] = Path(options[name])
if "nice" in options:
    assert os.getpriority(os.PRIO_PROCESS, 0) < options["nice"], "already at the target"
placement = SystemdCpuPlacement(**options)
started = time.monotonic()
result = placement.lower()
elapsed = time.monotonic() - started
grandchild = subprocess.run(
    [sys.executable, "-c", "import os; print(os.getpriority(os.PRIO_PROCESS, 0))"],
    capture_output=True, text=True, check=True,
)
print(json.dumps({
    "result": result,
    "elapsed": elapsed,
    "cgroup": Path("/proc/self/cgroup").read_text(),
    "nice": os.getpriority(os.PRIO_PROCESS, 0),
    "grandchild_nice": int(grandchild.stdout),
}))
"""


@dataclass
class Machine:
    """A fake machine: the stub `busctl`'s directory, `/proc` and the cgroup tree. The
    process starts in `user.slice/start.scope`."""

    root: Path

    def __post_init__(self) -> None:
        self.bin = self.root / "bin"
        self.proc = self.root / "proc"
        self.cgroup = self.root / "cgroup"
        self.calls = self.root / "calls"
        self.bin.mkdir()
        (self.proc / "self").mkdir(parents=True)
        (self.proc / "self" / "cgroup").write_text("0::/user.slice/start.scope\n")
        self.cgroup.mkdir()

    def weight(self, value: int, slice_name: str = SLICE) -> None:
        directory = self.cgroup / "user.slice" / slice_name
        directory.mkdir(parents=True)
        (directory / "cpu.weight").write_text(f"{value}\n")

    def busctl(self, body: str) -> None:
        """A stub that logs its arguments, then runs `body`: `$6` is the bus method and
        `$8` the unit it names."""
        path = self.bin / "busctl"
        path.write_text(f'#!/bin/sh\necho "$@" >> {self.calls}\n{body}')
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def moves(self, slice_name: str = SLICE) -> str:
        """Stub lines that move the process into its scope only after `busctl` returned,
        as `StartTransientUnit` does: it answers with a job, not a result."""
        cgroup = self.proc / "self" / "cgroup"
        return (
            'case "$8" in *.scope)\n'
            f'  (sleep 0.3; echo "0::/user.slice/{slice_name}/$8" > {cgroup}) '
            ">/dev/null 2>&1 &\n"
            "esac\n"
        )

    def lower(self, prelude: str = "", **options: object) -> dict:
        options = {
            "slice_name": SLICE,
            "proc": str(self.proc),
            "cgroup_root": str(self.cgroup),
            "nice": TARGET,
            **options,
        }
        options = {name: value for name, value in options.items() if value is not None}
        return run_child(prelude + CHILD, options, path=f"{self.bin}:/usr/bin:/bin")


def run_child(script: str, options: dict, *, path: str | None = None) -> dict:
    if VIRTUAL:
        script = VIRTUAL_PRIORITIES + script  # first: a test's own stub still wins
    env = dict(os.environ)
    if path is not None:
        env["PATH"] = path
    done = subprocess.run(
        [sys.executable, "-c", script, json.dumps(options)],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_placed_when_the_cgroup_changes_only_after_busctl_returned(tmp_path):
    machine = Machine(tmp_path)
    machine.weight(10)
    machine.busctl(machine.moves())

    report = machine.lower()

    assert report["result"] is None
    assert report["nice"] == TARGET
    assert report["grandchild_nice"] == GRANDCHILD
    slice_call, scope_call = machine.calls.read_text().splitlines()
    assert slice_call.startswith("--user call org.freedesktop.systemd1 ")
    assert f"StartTransientUnit ssa(sv)a(sa(sv)) {SLICE} fail 1 CPUWeight t 10 0" in slice_call
    assert " agentic-run-" in scope_call
    assert f"Slice s {SLICE}" in scope_call
    assert "CollectMode s inactive-or-failed" in scope_call


def one_line(reason: object) -> bool:
    return isinstance(reason, str) and bool(reason.strip()) and "\n" not in reason


def test_a_cgroup_that_never_changes_is_a_reason_at_the_deadline(tmp_path):
    machine = Machine(tmp_path)
    machine.weight(10)
    machine.busctl("exit 0\n")

    report = machine.lower(deadline_s=0.5)

    assert one_line(report["result"])
    assert f"not in {SLICE}/agentic-run-" in report["result"]
    assert 0.5 <= report["elapsed"] < 5
    assert report["nice"] == TARGET


def test_without_busctl_it_says_why_and_still_renices(tmp_path):
    machine = Machine(tmp_path)  # its bin directory stays empty

    report = run_child(
        CHILD,
        {"proc": str(machine.proc), "cgroup_root": str(machine.cgroup), "nice": TARGET},
        path=str(machine.bin),
    )

    assert one_line(report["result"])
    assert "busctl" in report["result"]
    assert report["nice"] == TARGET
    assert report["grandchild_nice"] == GRANDCHILD


def test_a_busctl_that_hangs_is_cut_at_the_deadline(tmp_path):
    machine = Machine(tmp_path)
    machine.busctl("exec sleep 30\n")

    report = machine.lower(deadline_s=0.5)

    assert one_line(report["result"])
    assert "deadline" in report["result"]
    assert report["elapsed"] < 5
    assert report["nice"] == TARGET
    assert len(machine.calls.read_text().splitlines()) == 1  # no time left for another


def test_a_busctl_that_cannot_be_executed_is_a_reason(tmp_path):
    machine = Machine(tmp_path)
    broken = machine.bin / "busctl"
    broken.write_text("#!/nonexistent/interpreter\n")
    broken.chmod(0o755)

    report = machine.lower()

    assert one_line(report["result"])
    assert report["nice"] == TARGET


def test_a_slice_that_already_exists_is_configured_in_place(tmp_path):
    machine = Machine(tmp_path)
    machine.weight(10)
    machine.busctl(
        f'[ "$6" = StartTransientUnit ] && [ "$8" = {SLICE} ] && exit 1\n' + machine.moves()
    )

    report = machine.lower()

    assert report["result"] is None
    _, configured, _ = machine.calls.read_text().splitlines()
    assert f"SetUnitProperties sba(sv) {SLICE} true 1 CPUWeight t 10" in configured


def test_a_slice_that_cannot_be_configured_is_a_reason_and_nice_still_applies(tmp_path):
    machine = Machine(tmp_path)
    machine.busctl("echo 'Access denied by the bus' >&2; exit 1\n")

    report = machine.lower()

    assert one_line(report["result"])
    assert SLICE in report["result"]
    assert "Access denied" not in report["result"]
    assert report["nice"] == TARGET
    assert report["grandchild_nice"] == GRANDCHILD


def test_a_scope_the_user_manager_refuses_is_a_reason_without_waiting(tmp_path):
    machine = Machine(tmp_path)
    machine.busctl('case "$8" in *.scope) exit 1;; esac\n')

    report = machine.lower()

    assert one_line(report["result"])
    assert "could not start agentic-run-" in report["result"]
    assert report["elapsed"] < 5


def test_a_slice_without_cpu_weight_has_no_cpu_control(tmp_path):
    machine = Machine(tmp_path)
    machine.busctl(machine.moves())  # the cgroup moves, but the slice has no cpu.weight

    report = machine.lower(deadline_s=1.0)

    assert one_line(report["result"])
    assert f"no CPU control: {SLICE}" in report["result"]


def test_a_slice_with_another_weight_is_not_a_success(tmp_path):
    machine = Machine(tmp_path)
    machine.weight(100)
    machine.busctl(machine.moves())

    report = machine.lower(deadline_s=1.0)

    assert one_line(report["result"])
    assert "is not 10" in report["result"]


THREADS = """
import os, threading

ready, done = threading.Barrier(3), threading.Event()
threads = {}

def stay(name, nice):
    tid = threading.get_native_id()
    if nice is not None:
        os.setpriority(os.PRIO_PROCESS, tid, nice)
    threads[name] = tid
    ready.wait()
    done.wait()

for name, nice in (("higher", 17), ("plain", None)):
    threading.Thread(target=stay, args=(name, nice), daemon=True).start()
ready.wait()

from agentic.core.process.adapters.shell.cpu_placement import SystemdCpuPlacement

assert os.getpriority(os.PRIO_PROCESS, 0) < 15, "already at the target"
result = SystemdCpuPlacement(nice=15).lower()

import json
nices = {name: os.getpriority(os.PRIO_PROCESS, tid) for name, tid in threads.items()}
print(json.dumps({"result": result, "nice": nices}))
done.set()
"""


def test_every_thread_is_reniced_and_one_already_higher_is_left_alone(tmp_path):
    report = run_child(THREADS, {}, path=str(tmp_path))  # no busctl: the nice step alone

    # The result tells a skipped thread from a refused one: an unprivileged process cannot
    # lower a nice, so without the skip 17 stays 17 and only the reason changes.
    assert report == {"result": "busctl not found", "nice": {"higher": 17, "plain": TARGET}}


def test_when_both_steps_fail_one_line_holds_both_reasons(tmp_path):
    refused = (
        "import os\n"
        "def refuse(*args):\n"
        "    raise PermissionError(1, 'Operation not permitted')\n"
        "os.setpriority = refuse\n"
    )
    machine = Machine(tmp_path)

    report = run_child(refused + CHILD, {"nice": TARGET}, path=str(machine.bin))

    assert one_line(report["result"])
    assert "busctl not found" in report["result"]
    assert "nice 15 not applied: Operation not permitted" in report["result"]


def test_a_thread_that_vanished_is_ignored(tmp_path):
    vanished = (
        "import os\n"
        "def gone(*args):\n"
        "    raise ProcessLookupError(3, 'No such process')\n"
        "os.setpriority = gone\n"
    )
    machine = Machine(tmp_path)
    machine.weight(10)
    machine.busctl(machine.moves())

    report = machine.lower(prelude=vanished)

    assert report["result"] is None


def test_the_defaults_are_agentic_slice_weight_10_and_nice_10(tmp_path):
    # `setpriority` only records and `getpriority` answers 0, so the default target is seen
    # whatever nice the suite itself runs at.
    recorded = tmp_path / "targets"
    spy = (
        "import os\n"
        f"os.setpriority = lambda which, tid, nice: open({str(recorded)!r}, 'a')"
        ".write(f'{nice}\\n')\n"
        "os.getpriority = lambda which, tid: 0\n"
    )
    machine = Machine(tmp_path)
    machine.weight(10, "agentic.slice")
    machine.busctl(machine.moves("agentic.slice"))

    report = machine.lower(prelude=spy, slice_name=None, nice=None)

    assert report["result"] is None
    slice_call, scope_call = machine.calls.read_text().splitlines()
    assert "StartTransientUnit ssa(sv)a(sa(sv)) agentic.slice fail 1 CPUWeight t 10 0" in slice_call
    assert "Slice s agentic.slice" in scope_call
    assert set(recorded.read_text().split()) == {"10"}


def test_composition_wires_the_systemd_adapter_with_its_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr("agentic.composition.SystemdCpuPlacement", REAL_ADAPTER)

    ports = composition.default_ports(Configuration(product_dir=tmp_path))

    assert ports.cpu_placement == SystemdCpuPlacement(
        slice_name="agentic.slice",
        weight=10,
        nice=10,
        proc=Path("/proc"),
        cgroup_root=Path("/sys/fs/cgroup"),
        deadline_s=10.0,
    )


def test_the_suite_composes_a_placement_that_changes_nothing(tmp_path):
    ports = composition.default_ports(Configuration(product_dir=tmp_path))

    assert not isinstance(ports.cpu_placement, SystemdCpuPlacement)
    assert ports.cpu_placement.lower() is None


def user_manager_missing() -> str | None:
    """Why no test can reach a user manager that controls CPU here, or `None`."""
    busctl = shutil.which("busctl")
    if busctl is None:
        return "no busctl on PATH"
    ping = [busctl, "--user", "call", "org.freedesktop.systemd1", "/org/freedesktop/systemd1"]
    try:
        done = subprocess.run(
            [*ping, "org.freedesktop.DBus.Peer", "Ping"],
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"no user manager: {exc}"
    if done.returncode != 0:
        return "no user manager answers busctl --user"
    uid = os.getuid()
    service = Path(f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service")
    try:
        controllers = (service / "cgroup.controllers").read_text().split()
    except OSError:
        return "no user manager cgroup (not a cgroup v2 login)"
    return None if "cpu" in controllers else "the user manager has no cpu controller delegated"


def stop_unit(name: str) -> None:
    subprocess.run(
        ["busctl", "--user", "call", "org.freedesktop.systemd1", "/org/freedesktop/systemd1"]
        + ["org.freedesktop.systemd1.Manager", "StopUnit", "ss", name, "fail"],
        capture_output=True,
        timeout=10,
        check=False,
    )


# `CHILD`, plus what only the real machine can show: the slice's weight and the cgroup a
# grandchild is born in.
REAL_MANAGER_CHILD = """
import json, os, subprocess, sys
from pathlib import Path

from agentic.core.process.adapters.shell.cpu_placement import SystemdCpuPlacement

options = json.loads(sys.argv[1])
assert os.getpriority(os.PRIO_PROCESS, 0) < options["nice"], "already at the target"
result = SystemdCpuPlacement(**options).lower()
cgroup = Path("/proc/self/cgroup").read_text()
weight = Path("/sys/fs/cgroup" + cgroup.strip().rpartition("::")[2]).parent / "cpu.weight"
grandchild = subprocess.run(
    [sys.executable, "-c",
     "import os; print(os.getpriority(os.PRIO_PROCESS, 0)); "
     "print(open('/proc/self/cgroup').read(), end='')"],
    capture_output=True, text=True, check=True,
).stdout.split("\\n", 1)
print(json.dumps({
    "result": result,
    "cgroup": cgroup,
    "weight": weight.read_text().strip() if weight.exists() else None,
    "nice": os.getpriority(os.PRIO_PROCESS, 0),
    "grandchild_nice": int(grandchild[0]),
    "grandchild_cgroup": grandchild[1],
}))
"""


def test_against_the_real_user_manager_the_child_lands_in_its_slice():
    missing = user_manager_missing()
    if missing is not None:
        pytest.skip(missing)
    # No dash: `a-b.slice` would nest under `a.slice`, a unit this test did not create.
    name = f"agentictest{os.getpid()}x{uuid4().hex[:8]}.slice"
    try:
        report = run_child(REAL_MANAGER_CHILD, {"slice_name": name, "nice": TARGET})
    finally:
        stop_unit(name)  # stops its scopes with it

    assert report["result"] is None
    assert f"/{name}/agentic-run-" in report["cgroup"]
    assert report["cgroup"].strip().endswith(".scope")
    assert report["grandchild_cgroup"] == report["cgroup"]
    assert report["weight"] == "10"
    assert report["nice"] == TARGET
    assert report["grandchild_nice"] == GRANDCHILD
