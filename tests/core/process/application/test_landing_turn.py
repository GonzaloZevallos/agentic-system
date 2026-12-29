"""GH-1347, subtask `lane-writers`: `land --turn` and the writers that tell a conflict lane's
entries from the head's. Inert until GH-1335: with the turn left at `head` nothing is marked or
stamped. Over the memory ports, with `landing._dispatch` replaced where the dispatch is not the
subject."""

from __future__ import annotations

import dataclasses
from typing import get_args

import anyio
import pytest

from agentic import cli
from agentic.core.process.adapters.filesystem.lock import FilesystemRunLock
from agentic.core.process.adapters.github.gh_call_log import InProcessGhCallLog
from agentic.core.process.application import landing, landing_plan, landing_sync
from agentic.core.process.application.ports import GitError, LockHeld, LockRecord, Upstream
from agentic.core.process.domain import conflict_lane, rules
from agentic.core.process.domain import landing as landing_rules
from agentic.core.process.domain.landing_order import Turn
from agentic.shared.configuration import Configuration
from tests.core.process.application.test_landing_sync import (
    HEAD,
    LIVE,
    MASTER,
    MASTER_CLEAN,
    _behind,
    _chain,
    _diffs,
    _document,
)
from tests.core.process.application.test_poll import _cfg
from tests.core.process.application.test_poll_merge import _HeldLocks, _ports
from tests.fakes import MemoryDocuments, MemoryRunRegistry, memory_ports
from tests.test_cli import FakeLock

OTHER_HEAD = "9" * 40
NOW = "2026-10-14T00:00:00+00:00"


def _land(
    ports, tmp_path, *, turn: Turn = "head", live=LIVE, master: str | None = MASTER, lock=None
):
    return landing.land(
        "GH-5",
        _cfg(tmp_path),
        ports,
        lock or _HeldLocks(),
        Upstream("origin/master", master, None),
        frozenset(),
        lambda line: None,
        clock=lambda: NOW,
        live=live,
        resume=lambda number: 777,
        turn=turn,
    )


def _head_entry(**more) -> dict[str, object]:
    return {"head": OTHER_HEAD, "step": "re_review", "refusal": "x", "at": "t", **more}


def _lane_entry(**more) -> dict[str, object]:
    return conflict_lane.conflict_lane_entry(
        {"head": HEAD, "step": "sync_master", "refusal": "merge_conflict", "at": "t", **more}
    )


CONFLICTING = {"head": HEAD, "master": MASTER, "passed": False, "failed_step": "conflict"}


def _sync_world(tmp_path, *entries):
    """Task 5 refused for `merge_conflict` over a master a clean sync brings in."""
    ports = _ports(5, checks=False, merge_checks=CONFLICTING, landing=list(entries))
    ports.workspace.upstream_merges[MASTER] = MASTER_CLEAN
    _chain(ports)
    _diffs(ports, merged=("upstream.py",), own=("feature.py",))
    return ports


def _landing(ports) -> list[dict[str, object]]:
    return _document(ports)["landing"]


# ---- the head turn is today's -------------------------------------------------------------


def test_the_head_turn_writes_the_entry_it_always_wrote_and_marks_nothing(tmp_path):
    ports = _sync_world(tmp_path)

    result = _land(ports, tmp_path, turn="head")

    assert (result.kind, result.step) == ("dispatched", "sync_master")
    [entry] = _landing(ports)
    assert entry == {
        "head": HEAD,
        "step": "sync_master",
        "refusal": "checks_failed",
        "at": NOW,
        "upstream": MASTER,
        "resolved_at": entry["resolved_at"],
        "cost_usd": entry["cost_usd"],
    }
    assert not conflict_lane.is_conflict_lane(entry) and "lanes_seen" not in entry


def test_no_domain_writer_gets_lane_true_on_a_head_turn(tmp_path, monkeypatch):
    seen: list[bool] = []
    for name in ("with_cost_base", "resolve_open", "close_unsynced"):
        real = getattr(landing_rules, name)

        def spy(*args, _real=real, **kwargs):
            seen.append(kwargs.get("lane", False))
            return _real(*args, **kwargs)

        monkeypatch.setattr(landing_rules, name, spy)
    ports = _sync_world(tmp_path)

    _land(ports, tmp_path, turn="head")

    assert seen and not any(seen)


# ---- the lane turn writes the lane's entry -------------------------------------------------


def test_a_clean_sync_resolves_the_lane_entry_and_leaves_the_head_entry(tmp_path):
    head = _head_entry()
    ports = _sync_world(tmp_path, head)

    result = _land(ports, tmp_path, turn="conflict_lane")

    assert (result.kind, result.step) == ("dispatched", "sync_master")
    first, lane = _landing(ports)
    assert first == head
    assert conflict_lane.is_conflict_lane(lane) and lane["resolved_at"]
    assert lane["upstream"] == MASTER


def test_an_unsynced_close_closes_the_lane_entry_and_leaves_the_head_entry(tmp_path):
    head = _head_entry()
    ports = _sync_world(tmp_path, head)
    ports.workspace.merge_brings_nothing = True

    _land(ports, tmp_path, turn="conflict_lane")

    first, lane = _landing(ports)
    assert first == head
    assert conflict_lane.is_conflict_lane(lane)
    assert lane["lacks"] == MASTER and lane["closed_at"] and "resolved_at" not in lane


def test_a_lane_turn_with_no_conflict_to_sync_writes_nothing(tmp_path):
    ports, _ = _behind(tmp_path)  # `attempts_exhausted`: the lane's table answers `wait`
    before = _document(ports)

    result = _land(ports, tmp_path, turn="conflict_lane")

    assert (result.kind, result.reason, result.step) == ("skipped", "lane_no_sync", "wait")
    assert _document(ports) == before
    assert ports.documents.saved == [before]


def test_a_lane_turn_never_recovers_the_heads_reopened_pass(tmp_path, monkeypatch):
    ports = _sync_world(tmp_path)
    recovered: list[object] = []
    monkeypatch.setattr(landing, "_recover", lambda *a, **k: recovered.append(a) or None)

    _land(ports, tmp_path, turn="conflict_lane")
    _land(_sync_world(tmp_path), tmp_path, turn="head")

    assert len(recovered) == 1  # the head turn's only


def test_a_lane_turn_never_asks_for_a_release_and_a_head_turn_waiting_on_a_human_does_not_stamp(
    tmp_path, dispatched, monkeypatch
):
    asked: list[str] = []

    def release_asked(*args, **kwargs):
        asked.append("asked")
        return True

    monkeypatch.setattr(landing_plan, "release_asked", release_asked)
    monkeypatch.setattr(
        landing_plan, "release", lambda *a, **k: landing_plan.Release(None, "waiting_on_human")
    )
    ports = _sync_world(tmp_path, *_reusing("unstarted"))
    before = _landing(ports)

    lane = _land(ports, tmp_path, turn="conflict_lane")
    assert asked == [] and lane.kind == "dispatched"
    head = _land(ports, tmp_path, turn="head")

    assert asked == ["asked"] and head.kind == "skipped"
    assert (
        _landing(ports)[:2] == before
        and ports.documents.closures.get("GH-5", {}).get("landing") is not None
    )
    assert [e.get("lanes_seen") for e in _landing(ports)[:2]] == [None, None]
    assert dispatched == [("sync_master", _landing(ports))]  # the lane's own, none for the head


def test_with_the_task_lock_held_a_lane_turn_writes_nothing(tmp_path):
    ports = _sync_world(tmp_path)
    saved = len(ports.documents.saved)

    class Busy(_HeldLocks):
        def acquire(self, task_id, command):
            raise LockHeld(LockRecord(1, "host", "t", "land"), f"{task_id} is held")

    with pytest.raises(LockHeld):
        _land(ports, tmp_path, turn="conflict_lane", lock=Busy())

    assert len(ports.documents.saved) == saved and ports.documents.closures == {}


# ---- the head turn that reuses its entry stamps the lane count ------------------------------


def _reusing(kind: str) -> list[dict[str, object]]:
    """The head's last entry a head turn reuses, then a lane entry written after it."""
    reused: dict[str, object] = {"head": HEAD, "step": "land_slice", "at": "t", "slice_units": []}
    if kind == "unstarted":
        reused = {"head": HEAD, "step": "sync_master", "upstream": MASTER, "at": "t"}
    return [reused, _lane_entry(head=OTHER_HEAD)]


@pytest.fixture
def dispatched(monkeypatch):
    """`_dispatch` replaced by a recorder of the `landing` list it finds."""
    calls: list[tuple[str, list[dict[str, object]]]] = []

    def record(context):
        calls.append(
            (context.step.kind, landing_plan.all_entries(context.ports.documents.load("GH-5")))
        )

    monkeypatch.setattr(landing, "_dispatch", record)
    return calls


@pytest.mark.parametrize("kind", ["land_slice", "unstarted"])
def test_a_head_turn_after_a_lane_entry_that_reuses_its_entry_leaves_lane_last_false(
    tmp_path, dispatched, kind
):
    ports = _sync_world(tmp_path, *_reusing(kind))
    assert rules.lane_last(_document(ports))

    result = _land(ports, tmp_path, turn="head", live=LIVE | {"land_slice"})

    assert result.kind == "dispatched"
    document = _document(ports)
    assert not rules.lane_last(document)
    reused, lane = _landing(ports)
    assert reused["lanes_seen"] == 1 and "lanes_seen" not in lane
    # the stamp is written before the dispatch, and no entry is appended
    assert [(step, [e.get("lanes_seen") for e in entries]) for step, entries in dispatched] == [
        (reused["step"], [1, None])
    ]


@pytest.mark.parametrize(
    ("upstream", "live", "reason"),
    [(None, LIVE, "no_upstream"), (MASTER, frozenset(), "not_live")],
)
def test_a_head_turn_that_stops_or_skips_leaves_the_lane_last_and_writes_nothing(
    tmp_path, dispatched, upstream, live, reason
):
    ports = _sync_world(tmp_path, *_reusing("unstarted"))
    before = _landing(ports)

    result = _land(ports, tmp_path, turn="head", master=upstream, live=live)

    assert result.reason == reason
    assert _landing(ports) == before and rules.lane_last(_document(ports))
    assert ports.documents.closures == {} and dispatched == []


def test_a_dispatch_that_fails_keeps_the_stamp_and_the_next_turn_does_not_stamp_again(
    tmp_path, monkeypatch
):
    ports = _sync_world(tmp_path, *_reusing("unstarted"))
    steps: list[str] = []
    failing = [True]

    def dispatch(context):
        steps.append(context.step.kind)
        if failing[0]:
            raise GitError("merge not cleared")

    monkeypatch.setattr(landing, "_dispatch", dispatch)

    first = _land(ports, tmp_path)
    stamped = _landing(ports)
    failing[0] = False
    closures = dict(ports.documents.closures)
    second = _land(ports, tmp_path)

    assert first.kind == "stopped" and second.kind == "dispatched"
    assert stamped[0]["lanes_seen"] == 1 and not rules.lane_last(_document(ports))
    assert steps == ["sync_master", "sync_master"]
    assert _landing(ports) == stamped and ports.documents.closures == closures
    assert len(_landing(ports)) == 2  # the same entry, no new one


def test_stamping_twice_is_the_same_as_stamping_once():
    entries = [_head_entry(), _lane_entry(), _head_entry(head=HEAD), _lane_entry()]

    once = landing_rules.stamp_head_turn(entries)

    assert landing_rules.stamp_head_turn(once) == once
    assert once[2]["lanes_seen"] == 2


class _Racing(MemoryDocuments):
    """A document store where a lane entry is written right after the verb's first read."""

    def __init__(self) -> None:
        super().__init__()
        self.raced = False

    def load(self, task_id):
        document = super().load(task_id)
        if document is not None and not self.raced:
            self.raced = True
            self.closures[task_id] = {
                **self.closures.get(task_id, {}),
                "landing": [*document["landing"], _lane_entry(head=OTHER_HEAD, upstream=MASTER)],
            }
        return document


def test_a_lane_entry_written_after_the_verbs_read_survives_the_stamp(tmp_path, dispatched):
    source = _sync_world(tmp_path, _reusing("unstarted")[0])
    ports = dataclasses.replace(source, documents=_Racing())
    ports.documents.save(_document(source))

    _land(ports, tmp_path, turn="head")

    reused, lane = _landing(ports)
    assert conflict_lane.is_conflict_lane(lane)
    assert reused["lanes_seen"] == 1
    sessions = landing_rules.conflict_lane_sessions(_landing(ports), MASTER)
    assert (sessions.total, sessions.on_sha) == (1, 1)


def _reopen(ports, status):
    """Every unit of task 5 at `status`: a reopened pass for `returned`, none for `approved`."""
    doc = _document(ports)
    ports.documents.save(
        {**doc, "subtasks": {k: {**v, "status": status} for k, v in doc["subtasks"].items()}}
    )


def test_a_lane_turn_on_an_open_lane_entry_with_a_reopened_unit_relaunches_its_resume(tmp_path):
    """GH-1430: the lane's retake continues the entry through `spawn_and_mark`, never answers
    `lane_no_sync`, never writes a new entry and never rewrites the recorded upstream."""
    lane = _lane_entry(upstream=MASTER)
    ports = _sync_world(tmp_path, _head_entry(resolved_at="t"), lane)
    _reopen(ports, "returned")
    before = _landing(ports)

    result = _land(ports, tmp_path, turn="conflict_lane")

    assert (result.kind, result.reason) == ("dispatched", None)
    after = _landing(ports)
    assert len(after) == len(before)
    assert after[-1]["resume_spawns"] == 1 and after[-1]["upstream"] == MASTER
    assert conflict_lane.is_conflict_lane(after[-1]) and after[0] == before[0]


def test_a_lane_recovery_spawns_with_the_lock_free_and_a_failed_start_is_put_back(tmp_path):
    ports = _sync_world(tmp_path, _head_entry(resolved_at="t"), _lane_entry(upstream=MASTER))
    _reopen(ports, "returned")
    before = _landing(ports)
    lock = FilesystemRunLock(tmp_path / "runs")
    at_spawn: list[tuple[str | None, object]] = []
    pids: list[int | None] = [None, 777]

    def resume(number: int) -> int | None:
        entry = _landing(ports)[-1]
        at_spawn.append((lock.refusal(f"GH-{number}"), entry.get("resume_spawns")))
        return pids.pop(0)

    def land() -> landing.LandResult:
        return landing.land(
            "GH-5",
            _cfg(tmp_path),
            ports,
            lock,
            Upstream("origin/master", MASTER, None),
            frozenset(),
            lambda line: None,
            clock=lambda: NOW,
            live=LIVE,
            resume=resume,
            turn="conflict_lane",
        )

    failed = land()

    assert failed.kind == "stopped" and str(failed.reason).startswith("resume_not_started")
    assert _landing(ports) == before
    assert lock.read("GH-5") is None
    assert land().kind == "dispatched"
    assert at_spawn == [(None, 1), (None, 1)]
    assert _landing(ports)[-1]["resume_spawns"] == 1


def test_a_lane_turn_with_nothing_reopened_still_answers_lane_no_sync(tmp_path):
    ports, _ = _behind(tmp_path, landing=[_lane_entry(upstream=MASTER)])  # every unit approved
    before = _document(ports)

    result = _land(ports, tmp_path, turn="conflict_lane")

    assert (result.kind, result.reason) == ("skipped", "lane_no_sync")
    assert _document(ports) == before  # no mark, no entry


# ---- the seams ---------------------------------------------------------------------------


def test_dispatch_maps_sync_master_only_to_landing_sync_sync_master(monkeypatch):
    called: list[str] = []
    for name in ("sync_master", "re_review", "renumber_adr"):
        monkeypatch.setattr(landing_sync, name, lambda context, _n=name: called.append(_n))
    step = landing_rules.LandingStep("sync_master", "merge_conflict")
    context = landing_plan.LandingContext(
        "GH-5", None, None, step, HEAD, Upstream("o/m", MASTER, None), None, lambda line: None
    )

    landing._dispatch(context)

    assert called == ["sync_master"]


def test_the_land_turn_choices_are_every_turn_but_waiting_and_the_default_is_head():
    land = cli.build_parser().commands[("land",)]
    turn = next(a for a in land._actions if a.dest == "turn")

    assert set(turn.choices) <= set(get_args(Turn))
    assert set(get_args(Turn)) - set(turn.choices) == {"waiting"}
    assert turn.default == "head"
    assert cli.build_parser().root.parse_args(["land", "--issue", "5"]).turn == "head"
    assert (
        cli.build_parser().root.parse_args(["land", "--issue", "5", "--turn", "conflict_lane"]).turn
        == "conflict_lane"
    )
    with pytest.raises(SystemExit):
        cli.build_parser().root.parse_args(["land", "--issue", "5", "--turn", "waiting"])


def test_the_cli_passes_the_turn_and_prints_the_lane_no_sync_skip(monkeypatch, capsys, tmp_path):
    turns: list[Turn] = []

    def land(*args, turn: Turn, **kwargs):
        turns.append(turn)
        return landing.LandResult("skipped", "lane_no_sync", "wait")

    monkeypatch.setattr(cli, "land", land)
    monkeypatch.setattr(cli, "_registry_for", lambda cfg: MemoryRunRegistry())
    monkeypatch.setattr(cli, "_lock_for", lambda cfg: FakeLock())
    log = InProcessGhCallLog()

    anyio.run(
        lambda: cli._land(
            "GH-9",
            Configuration(product_dir=tmp_path),
            memory_ports(),
            gh_calls=log,
            turn="conflict_lane",
        )
    )

    assert turns == ["conflict_lane"]
    assert "agentic: land: GH-9 -> skipped: lane_no_sync" in capsys.readouterr().out.splitlines()
