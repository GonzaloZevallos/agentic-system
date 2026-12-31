"""GH-1555: what `agentic land` answers about the resume it spawned. Through `cli._land`, with
the real `FilesystemRunLock` under a temporary directory and a small script as the CLI's own
executable, so the child is a real process with a real log. The wait's sleep is patched: by
default it waits for the child to end."""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
from contextlib import suppress
from types import SimpleNamespace

import pytest

from agentic import cli
from agentic.core.process.adapters.filesystem.lock import FilesystemRunLock
from agentic.core.process.application.ports import RunRegistration, Upstream
from tests.core.process.application.test_land import _stuck
from tests.core.process.application.test_poll import _cfg
from tests.core.process.application.test_poll_merge import MASTER
from tests.fakes import MemoryRunRegistry

REFUSAL = "agentic: cannot start: GH-5 is already running: pid 7 on here since t (land)"


class _Land:
    """One product under `tmp_path` whose task 5 is owed a resume, and the child that stands
    for `agentic resume`: a shell script running `body`."""

    def __init__(self, tmp_path, monkeypatch, body: str) -> None:
        self.cfg = _cfg(tmp_path)
        self.ports = _stuck()
        self.ports.workspace.upstream_answer = Upstream("origin/master", MASTER, None)
        self.argv = tmp_path / "argv"
        script = tmp_path / "agentic"
        script.write_text(f'#!/bin/sh\necho "$@" >> "{self.argv}"\n{body}\n', encoding="utf-8")
        script.chmod(0o755)
        monkeypatch.setattr("sys.argv", [str(script), "land"])
        children: list[subprocess.Popen[bytes]] = []
        spawn = cli._spawn_child

        def spawn_and_keep(*args):
            children.append(spawn(*args))
            return children[-1]

        monkeypatch.setattr(cli, "_spawn_child", spawn_and_keep)
        self.registry = MemoryRunRegistry()
        monkeypatch.setattr(cli, "_registry_for", lambda cfg: self.registry)
        self.naps: list[float] = []
        self.on_nap = lambda: children[-1].wait(timeout=30)  # until the script has ended
        monkeypatch.setattr(
            cli, "time", SimpleNamespace(sleep=self._nap, monotonic=time.monotonic, time=time.time)
        )

    def _nap(self, seconds: float) -> None:
        self.naps.append(seconds)
        self.on_nap()

    def registers(self) -> None:
        """The child shows up in the registry on the first nap."""
        entry = RunRegistration(
            pid=1, host="h", product=self.ports.stack.product(), task_id="GH-5", kind="role"
        )
        self.on_nap = lambda: self.registry.entries.append(entry)

    def lock(self) -> FilesystemRunLock:
        return FilesystemRunLock(self.cfg.agentic_dir / "runs")

    def document(self) -> dict:
        return self.ports.documents.load("GH-5")

    def spawns(self) -> list[str]:
        return self.argv.read_text(encoding="utf-8").splitlines()


def _kill_child(out: str) -> None:
    """Ends the script a test left running, found by the pid `land` printed."""
    pid = int(out.split("resume -> pid ")[1].split()[0])
    with suppress(ProcessLookupError):
        os.kill(pid, signal.SIGKILL)


async def _run(land: _Land, capsys) -> str:
    await cli._land("GH-5", land.cfg, land.ports)
    return capsys.readouterr().out


@pytest.mark.anyio
async def test_a_resume_that_dies_is_stopped_with_the_last_line_of_its_log_and_spawned_again(
    tmp_path, monkeypatch, capsys
):
    land = _Land(tmp_path, monkeypatch, f"echo starting\necho '{REFUSAL}' >&2\necho\nexit 2")
    units = land.document()["subtasks"]

    out = await _run(land, capsys)

    assert out.splitlines()[-1] == f"agentic: land: GH-5 -> stopped: resume_not_started: {REFUSAL}"
    assert len(land.naps) < 60
    assert land.document()["subtasks"] == units
    assert "resume_spawns" not in land.document()["landing"][-1]
    assert land.lock().read("GH-5") is None

    await _run(land, capsys)

    assert len(land.spawns()) == 2


@pytest.mark.anyio
async def test_the_refusal_of_a_python_resume_is_read_after_the_summary_it_printed_first(
    tmp_path, monkeypatch, capsys
):
    """`agentic resume` prints its summary on stdout and only then is refused on stderr. A
    Python child buffers a redirected stdout, so the summary would reach the log after it."""
    monkeypatch.delenv("PYTHONUNBUFFERED", raising=False)
    child = tmp_path / "resume.py"
    child.write_text(
        "import sys\n"
        "print('task:      GH-5')\n"
        "print('from:      checkpoint')\n"
        "print('worktree:  /somewhere')\n"
        f"print({REFUSAL!r}, file=sys.stderr)\n"
        "sys.exit(2)\n",
        encoding="utf-8",
    )
    land = _Land(tmp_path, monkeypatch, f"exec '{sys.executable}' '{child}'")

    out = await _run(land, capsys)

    assert out.splitlines()[-1] == f"agentic: land: GH-5 -> stopped: resume_not_started: {REFUSAL}"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("exit 3", "exit code 3"),
        ("printf '%0400d\\n' 0\nexit 1", "0" * 300),
    ],
    ids=["silent_child", "long_line"],
)
async def test_the_reason_falls_back_to_the_exit_code_and_is_bounded(
    tmp_path, monkeypatch, capsys, body, reason
):
    land = _Land(tmp_path, monkeypatch, body)

    out = await _run(land, capsys)

    assert out.splitlines()[-1] == f"agentic: land: GH-5 -> stopped: resume_not_started: {reason}"


@pytest.mark.anyio
async def test_the_resume_is_spawned_without_detaching_again(tmp_path, monkeypatch, capsys):
    land = _Land(tmp_path, monkeypatch, "exit 0")

    out = await _run(land, capsys)

    product_dir = land.cfg.product_dir
    assert land.spawns() == [f"resume --issue 5 --from-document --yes --product-dir {product_dir}"]
    # It ended well before it was ever seen: a resume with only settling to do.
    assert out.splitlines()[-1] == "agentic: land: GH-5 -> dispatched"
    assert land.document()["landing"][-1]["resume_spawns"] == 1


@pytest.mark.anyio
async def test_a_resume_that_registers_is_dispatched_even_with_the_run_cap_full(
    tmp_path, monkeypatch, capsys
):
    """The cap is the poller's alone: `land` does not read it. The child is a stand-in, so this
    says nothing about `resume`."""
    land = _Land(tmp_path, monkeypatch, "exec sleep 30")
    land.cfg = _cfg(tmp_path, max_concurrent_runs=1)
    land.registers()
    product = land.ports.stack.product()
    other = RunRegistration(pid=2, host="h", product=product, task_id="GH-9", kind="role")
    land.registry.entries.append(other)

    out = await _run(land, capsys)
    _kill_child(out)

    assert out.splitlines()[-1] == "agentic: land: GH-5 -> dispatched"
    assert "reopened, resume -> pid " in out


@pytest.mark.anyio
async def test_a_live_resume_that_never_registers_is_stopped_and_not_spawned_twice(
    tmp_path, monkeypatch, capsys
):
    land = _Land(tmp_path, monkeypatch, "exec sleep 30")
    land.on_nap = lambda: None

    out = await _run(land, capsys)
    try:
        last = out.splitlines()[-1]
        pid = out.split("resume -> pid ")[1].split()[0]
        prefix = f"agentic: land: GH-5 -> stopped: resume_not_registered: pid {pid}, log "
        assert last.startswith(prefix) and last.endswith(".log")
        assert land.document()["landing"][-1]["resume_spawns"] == 1

        again = await _run(land, capsys)

        assert "resume -> pid" not in again
        assert land.document()["landing"][-1]["resume_spawns"] == 1
    finally:
        _kill_child(out)


@pytest.mark.anyio
async def test_a_crashed_runs_lock_record_keeps_the_document_and_the_record(
    tmp_path, monkeypatch, capsys
):
    record = tmp_path / "record.json"
    dead = {"pid": 999_999_999, "host": socket.gethostname(), "started_at": "t", "command": "r"}
    record.write_text(json.dumps(dead), encoding="utf-8")
    runs = tmp_path / ".agentic" / "runs"
    land = _Land(tmp_path, monkeypatch, f"cp '{record}' '{runs}/GH-5.lock'\nexit 1")

    out = await _run(land, capsys)

    assert "resume not started, document left alone" in out
    assert land.document()["landing"][-1]["resume_spawns"] == 1
    kept = land.lock().read("GH-5")
    assert kept is not None and kept.pid == 999_999_999
