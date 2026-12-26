"""GH-1623: `run`, `resume`, `merge` and `land` lower their CPU priority before they take the
lock. The seam is the four entry points with a fake placement: the real one would move and
renice pytest's own process."""

from __future__ import annotations

import pytest

from agentic import cli
from agentic.core.process.application.landing import LandResult
from agentic.core.process.application.ports import LockRecord
from agentic.core.process.domain import rules
from agentic.shared.configuration import Configuration
from tests.fakes import MemoryRunRegistry, memory_ports
from tests.test_cli import Delivers, FakeLock, FakeSpawn, in_memory

NOTICE = "agentic: low CPU priority unavailable: no user manager"


class Placement:
    """A `CpuPlacement` that records its call among the lock's and the registry's."""

    def __init__(self, events: list[str], reason: str | None) -> None:
        self.events = events
        self.reason = reason

    def lower(self) -> str | None:
        self.events.append("lower")
        return self.reason


class Lock(FakeLock):
    def __init__(self, events: list[str]) -> None:
        super().__init__()
        self.events = events

    def acquire(self, task_id: str, command: str) -> LockRecord | None:
        self.events.append("lock")
        return super().acquire(task_id, command)


class Registry(MemoryRunRegistry):
    def __init__(self, events: list[str]) -> None:
        super().__init__()
        self.events = events

    def register(self, product: str, task_id: str, kind: rules.RunKind = "role") -> None:
        self.events.append("register")
        super().register(product, task_id, kind)


class World:
    """One command over doubles, with the order of placement, lock and registration."""

    def __init__(self, tmp_path, monkeypatch, reason: str | None = None) -> None:
        self.events: list[str] = []
        self.cfg = Configuration(product_dir=tmp_path)
        self.ports = memory_ports(cpu_placement=Placement(self.events, reason))
        self.lock = Lock(self.events)
        self.registry = Registry(self.events)
        self.spawn = FakeSpawn()
        monkeypatch.setattr(cli, "graph", Delivers())
        monkeypatch.setattr(cli, "_lock_for", lambda cfg: self.lock)
        monkeypatch.setattr(cli, "_registry_for", lambda cfg: self.registry)
        monkeypatch.setattr(
            cli, "merge_task", lambda *args, **kwargs: LandResult("skipped", "no_head")
        )
        monkeypatch.setattr(cli, "land", lambda *args, **kwargs: LandResult("skipped", "no_head"))

    async def run(self, detach: bool = False) -> None:
        task = {"id": "T-9", "title": "t", "description": "d"}
        await cli._run(
            task,
            self.cfg,
            self.ports,
            checkpointer=in_memory,
            log_file="x.log",
            detach=detach,
            child_argv=["agentic", "run"],
            spawn=self.spawn,
        )

    async def resume(self, detach: bool = False, dry_run: bool = False) -> None:
        self.ports.documents.save(
            {
                "id": "GH-1",
                "title": "t",
                "description": "d",
                "type": "bug",
                "status": "waiting_on_human",
                "escalated": "Developer stopped by the task cap",
                "cost_usd": 1.0,
            }
        )
        self.ports.tracker.earlier = ["Escalated: Developer stopped by the task cap"]
        await cli._resume(
            "GH-1",
            self.cfg,
            self.ports,
            from_document=True,
            yes=True,
            dry_run=dry_run,
            checkpointer=in_memory,
            log_file="x.log",
            detach=detach,
            child_argv=["agentic", "resume"],
            spawn=self.spawn,
        )

    async def merge(self) -> None:
        self.ports.documents.save({"id": "GH-9", "pull_request": {"number": 1}})
        await cli._merge("GH-9", 9, self.cfg, self.ports)

    async def land(self) -> None:
        await cli._land("GH-9", self.cfg, self.ports)


# `land` takes its lock inside the use case, faked here: its registration is what it precedes.
ORDER = {
    "run": ["lower", "lock", "register"],
    "resume": ["lower", "lock", "register"],
    "merge": ["lower", "lock", "register"],
    "land": ["lower", "register"],
}
LAST_LINE = {
    "run": "status:",
    "resume": "status:",
    "merge": "agentic: merge: GH-9 -> skipped: no_head",
    "land": "agentic: land: GH-9 -> skipped: no_head",
}


@pytest.mark.anyio
@pytest.mark.parametrize("command", list(ORDER))
async def test_a_command_that_cannot_be_placed_says_so_once_and_goes_on(
    command, tmp_path, monkeypatch, capsys
):
    world = World(tmp_path, monkeypatch, reason="no user manager")

    await getattr(world, command)()

    out, err = capsys.readouterr()
    assert world.events == ORDER[command]
    assert err.splitlines().count(NOTICE) == 1
    assert err.count("low CPU priority") == 1
    assert LAST_LINE[command] in out


@pytest.mark.anyio
@pytest.mark.parametrize("command", list(ORDER))
async def test_a_placed_command_says_nothing_about_priority(command, tmp_path, monkeypatch, capsys):
    world = World(tmp_path, monkeypatch)

    await getattr(world, command)()

    out, err = capsys.readouterr()
    assert world.events == ORDER[command]
    assert "low CPU priority" not in out + err
    assert LAST_LINE[command] in out


@pytest.mark.anyio
@pytest.mark.parametrize("command", ["run", "resume"])
async def test_the_detach_parent_is_never_placed(command, tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch, reason="no user manager")

    await getattr(world, command)(detach=True)

    assert len(world.spawn.calls) == 1
    assert world.events == []


@pytest.mark.anyio
async def test_a_dry_run_resume_is_never_placed(tmp_path, monkeypatch, capsys):
    world = World(tmp_path, monkeypatch, reason="no user manager")

    await world.resume(dry_run=True)

    assert world.events == []
    assert "low CPU priority" not in capsys.readouterr().err
