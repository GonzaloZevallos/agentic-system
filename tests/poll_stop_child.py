"""The child process `tests/test_poll_stop.py` signals (GH-1500): not a test, a script.

It runs a real `cli._poll` under `cli._signal_guarded` the way `agentic poll` does, over a real
`FilesystemRunLock` and in-memory ports, with one double that blocks while the parent sends the
real signal: `gather` blocks a `TaskDocuments` read of a gatherer, `execute` the first spawn and
`sleep` blocks nothing, the loop just sleeps between rounds. The scenario `free` is the same
world with nothing blocked and no signal: the control that the round does act, two launches and a
reflect.

Invoked as `python -m tests.poll_stop_child <scenario> <workdir>`.
"""

from __future__ import annotations

import json
import os
import sys
import time
from functools import partial
from pathlib import Path

import anyio

from agentic import cli
from agentic.core.process.application.ports import IssueState, RunRegistration
from agentic.core.process.domain import playbook_candidates
from agentic.core.process.domain.task import TaskState
from agentic.shared.configuration import Configuration
from tests.fakes import FakeLauncher, MemoryDocuments, MemoryRunRegistry, memory_ports

BLOCK_CAP_S = 10.0
BLOCK_TIMED_OUT = 77
ISSUES = (1, 2)


def block(workdir: Path) -> None:
    """Says `ready`, then waits for the parent's `release`, which it writes only after it sent
    the signal; one more slice, so the handler has run."""
    (workdir / "ready").write_text("1")
    end = time.monotonic() + BLOCK_CAP_S
    while not (workdir / "release").exists():
        if time.monotonic() > end:
            os._exit(BLOCK_TIMED_OUT)
        time.sleep(0.05)
    time.sleep(0.05)


class BlockingDocuments(MemoryDocuments):
    def __init__(self, workdir: Path) -> None:
        super().__init__()
        self.workdir = workdir
        self.armed = False

    def load(self, task_id: str) -> TaskState | None:
        if self.armed:
            self.armed = False
            block(self.workdir)
        return super().load(task_id)


class Launcher(FakeLauncher):
    """Registers the child it spawns, so no wait for registration is left; with `blocking`, the
    first spawn waits for the signal."""

    def __init__(self, registry: MemoryRunRegistry, workdir: Path, blocking: bool) -> None:
        super().__init__()
        self.registry = registry
        self.workdir = workdir
        self.blocking = blocking

    def spawn(self, argv: list[str]) -> int:
        pid = super().spawn(argv)
        if "--issue" in argv:
            task_id = f"GH-{argv[argv.index('--issue') + 1]}"
            self.registry.entries.append(RunRegistration(pid, "host", "product", task_id))
        if self.blocking and len(self.spawned) == 1:
            block(self.workdir)
        return pid


def run(scenario: str, workdir: Path) -> None:
    cfg = Configuration(product_dir=workdir, max_concurrent_runs=4)
    documents = BlockingDocuments(workdir) if scenario == "gather" else MemoryDocuments()
    ports = memory_ports(documents=documents)
    for number in ISSUES:
        ports.tracker._queue.append(number)
        ports.tracker.states[number] = IssueState("OPEN", "", None, None)
        ports.inbox.issues[str(number)] = {
            "id": f"GH-{number}",
            "title": "t",
            "description": "no blockers",
        }
    # A closed task nobody reflected on: the round would also launch `reflect`.
    ledger = playbook_candidates.Ledger(started_at="2026-10-05T00:00:00+00:00")
    ports.workspace.files[("HEAD", playbook_candidates.LEDGER_FILE)] = (
        playbook_candidates.render_ledger(ledger)
    )
    documents.save({"id": "GH-9", "title": "t", "description": "d"})
    documents.record_closure(
        "GH-9", {"closed_at": "2026-10-06T09:00:00.000+00:00", "delivery_outcome": "merged"}
    )
    if isinstance(documents, BlockingDocuments):
        documents.armed = True
    registry = MemoryRunRegistry()
    launcher = Launcher(registry, workdir, scenario == "execute")

    async def sleep(seconds: float) -> None:
        if scenario == "free":
            raise SystemExit(0)
        if scenario == "sleep":
            (workdir / "ready").write_text("1")
        await anyio.sleep(seconds)

    request = cli._StopRequest()
    work = partial(
        cli._poll,
        cfg,
        ports,
        60.0,
        run_lock=cli._lock_for(cfg),
        registry=registry,
        launcher=launcher,
        argv0="agentic",
        sleep=sleep,
        stop=request.asked,
    )
    try:
        anyio.run(partial(cli._signal_guarded, work, on_stop=request.ask))
    finally:
        report = {
            "spawns": [argv[1:4] for argv in launcher.spawned],
            "charged": [n for n in ISSUES if registry.launch_attempts("product", n) is not None],
        }
        (workdir / "report.json").write_text(json.dumps(report))


if __name__ == "__main__":
    run(sys.argv[1], Path(sys.argv[2]))
