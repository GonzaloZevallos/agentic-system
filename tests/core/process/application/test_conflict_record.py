"""GH-1229 part 1b-ii: the poller records the conflicts git finds on a master move, and the
lanes read the memo. Through `conflict_record.record_conflicts`, `poll.read_conflicts`,
`poll.run_once` and `landing_order.order`, on the in-memory ports."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from agentic.core.process.adapters.filesystem.documents import FilesystemTaskDocuments
from agentic.core.process.application import conflict_record, poll
from agentic.core.process.application.conflict_record import ConflictCarry, ConflictRound
from agentic.core.process.application.ports import LockRecord, Upstream
from agentic.core.process.application.stack_facts import StackMemo
from agentic.core.process.domain import conflict_memo, landing_order, merge_conflict, rules
from tests.core.process.application.test_poll import _cfg, _Locks
from tests.core.process.application.test_poll import _round as _once
from tests.core.process.application.test_poll_landing_order import _distinct, _head_of, _three
from tests.core.process.application.test_poll_merge import MASTER
from tests.fakes import FakeLauncher, MemoryRunRegistry

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
MOVED = "f" * 40
PATHS = ("a.py", "b.py")


def _world(*, conflicting: int = 5):
    ports = _three()
    _distinct(ports, 5, 6, 7)
    for master in (MASTER, MOVED):
        for number in (5, 6, 7):
            ports.workspace.conflict_answers[(_head_of(number), master)] = number == conflicting
    ports.workspace.conflict_probe_paths[(_head_of(5), MOVED)] = PATHS
    return ports


def _round(ports, memo=None, master=MOVED, locks=None, **more):
    """The poller's reads of the round, then its one write step."""
    carried = memo or ConflictCarry()
    round_ = conflict_record.begin_round(carried, master)
    poll.gather_merges(
        ports, frozenset(), master, locks or _Locks(), [], [], dry_run=False, memo=StackMemo(),
        conflicts_memo=None if more.get("held") or more.get("dry_run") else round_,
    )  # fmt: skip
    out: list[str] = []
    arguments = {
        "at_work": lambda task_id: False, "busy": frozenset(), "held": False, "dry_run": False,
    } | more  # fmt: skip
    carried.memo = conflict_record.record_conflicts(
        ports, round_, master, now=NOW, out=out, **arguments
    )
    return carried, out


def _row(ports, number: int = 5):
    return (ports.documents.load(f"GH-{number}") or {}).get("merge_conflict")


def test_a_master_move_writes_the_conflict_with_its_paths_and_nothing_for_a_clean_pair():
    ports = _world()

    carried, out = _round(ports)

    assert _row(ports) == {
        "head": _head_of(5), "master": MOVED, "at": NOW.isoformat(), "paths": list(PATHS),
    }  # fmt: skip
    assert _row(ports, 6) is None and _row(ports, 7) is None
    assert out == ["agentic: poll: conflicts: probed=0 conflicts=1 written=1 skipped=0"]
    assert isinstance(carried.memo.entries[(_head_of(5), MOVED)], conflict_memo.Conflict)


def test_a_pair_the_decision_pass_probed_is_not_probed_again_by_the_writer_or_the_next_round():
    ports = _world()
    carried, _ = _round(ports)
    probed = list(ports.workspace.conflict_probes)

    assert len(probed) == len(set(probed))  # each pair once in the round: no second probe
    _round(ports, memo=carried)

    assert ports.workspace.conflict_probes == probed  # the next round serves from the memo


def test_the_writer_probes_a_due_pair_the_decision_passes_did_not_read():
    ports = _world()
    round_ = ConflictRound(conflict_record.begin_round(ConflictCarry(), MOVED).memo)
    round_.heads[5] = ("GH-5", _head_of(5))

    conflict_record.record_conflicts(
        ports, round_, MOVED, at_work=lambda t: False, busy=frozenset(), held=False,
        dry_run=False, now=NOW, out=[],
    )  # fmt: skip

    assert ports.workspace.conflict_probes == [(_head_of(5), MOVED)]
    assert _row(ports)["paths"] == list(PATHS)  # type: ignore[index]


def test_a_task_with_a_live_child_a_lock_record_or_an_action_is_never_written():
    for guard in (
        {"at_work": lambda task_id: True},
        {"busy": frozenset({"GH-5"})},
    ):
        ports = _world()
        _round(ports, **guard)
        assert _row(ports) is None
    ports = _world()
    dead = LockRecord(pid=1, host="h", started_at="2026-11-30T00:00:00+00:00", command="merge")
    locks = _Locks({"GH-5": dead})  # a dead record of any command, never taken over
    _round(ports, locks=locks, at_work=lambda task_id: locks.read(task_id) is not None)
    assert _row(ports) is None


def test_the_conflict_a_busy_task_skipped_is_written_once_it_is_free_with_its_paths():
    ports = _world()
    carried, _ = _round(ports, at_work=lambda task_id: True)

    _round(ports, memo=carried)

    assert _row(ports)["paths"] == list(PATHS)  # type: ignore[index]


def test_a_record_that_applies_is_never_replaced_except_to_gain_the_paths_it_lacks():
    ports = _world()
    verb = merge_conflict.record(_head_of(5), MOVED, "2026-11-30T11:00:00+00:00")
    ports.documents.record_closure("GH-5", {"merge_conflict": verb})
    ports.workspace.conflict_probe_paths.clear()  # paths unknown: the verb's row stays as it is
    _round(ports)
    assert _row(ports) == verb

    ports.workspace.conflict_probe_paths[(_head_of(5), MOVED)] = PATHS
    _round(ports)
    assert _row(ports) == {**verb, "paths": list(PATHS)}  # same `at`, paths gained

    again = _row(ports)
    _round(ports)
    assert _row(ports) == again


def test_a_record_of_another_pair_is_replaced():
    ports = _world()
    ports.documents.record_closure(
        "GH-5",
        {"merge_conflict": merge_conflict.record(_head_of(5), MASTER, "2026-11-01T00:00:00+00:00")},
    )

    _round(ports)

    assert _row(ports)["master"] == MOVED  # type: ignore[index]


def test_a_held_or_dry_round_probes_nothing_writes_nothing_and_only_prunes():
    for flag in ("held", "dry_run"):
        ports = _world()
        old = ConflictCarry(
            conflict_memo.observe(conflict_memo.ConflictMemo(), ("x" * 40, MASTER), True)
        )
        probes_before = len(ports.workspace.conflict_probes)
        carried, out = _round(ports, memo=old, **{flag: True})
        # the decision passes of a held round read git as ever; the writer adds no probe
        assert len(ports.workspace.conflict_probes) == probes_before + 3
        assert _row(ports) is None
        assert carried.memo.entries == {}  # pruned: the old master's entry is gone
        assert out[-1].startswith(
            "agentic: poll: conflicts: " + ("held" if flag == "held" else "dry")
        )
        assert out[-1].endswith("probed=0 conflicts=0 written=0 skipped=0")


def test_an_unread_probe_is_never_served_as_clean_and_is_never_written():
    ports = _world()
    ports.workspace.conflict_answers[(_head_of(5), MOVED)] = None
    carried, _ = _round(ports)

    assert isinstance(carried.memo.entries[(_head_of(5), MOVED)], conflict_memo.Unread)
    assert _row(ports) is None
    round_ = ConflictRound(carried.memo)
    assert round_.served(_head_of(5), MOVED) is None
    verdict, source = poll.read_conflicts(
        ports, None, _head_of(5), MOVED, recorded=False, memo=round_
    )
    assert verdict is None and source == "probe"


def test_read_conflicts_serves_a_clean_or_conflict_verdict_as_a_probe_and_without_the_port():
    ports = _world()
    round_ = ConflictRound(
        conflict_memo.observe(conflict_memo.ConflictMemo(), (_head_of(6), MOVED), False)
    )
    ports.workspace.conflict_probes.clear()

    verdict, source = poll.read_conflicts(
        ports, None, _head_of(6), MOVED, recorded=False, memo=round_
    )

    assert (verdict, source) == (False, "probe") and ports.workspace.conflict_probes == []
    assert rules.merge_conflicts_from(None, _head_of(6), MOVED, False, recorded=False) is False


def test_read_conflicts_with_an_empty_or_absent_memo_probes_as_today():
    ports = _world()
    for memo in (None, ConflictRound(conflict_memo.ConflictMemo())):
        ports.workspace.conflict_probes.clear()
        verdict, source = poll.read_conflicts(
            ports, None, _head_of(5), MOVED, recorded=False, memo=memo
        )
        assert (verdict, source) == (True, "probe")
        assert ports.workspace.conflict_probes == [(_head_of(5), MOVED)]


def test_the_landing_order_is_the_same_with_and_without_conflict_records():
    ports = _world()
    before = [(e.number, e.member) for e in poll.evaluate_landing_order(
        ports, frozenset(), MOVED, _Locks(), memo=StackMemo()
    ).entries]  # fmt: skip
    _round(ports)
    assert _row(ports) is not None
    after = [(e.number, e.member) for e in poll.evaluate_landing_order(
        ports, frozenset(), MOVED, _Locks(), memo=StackMemo()
    ).entries]  # fmt: skip
    assert [n for n, _ in before] == [n for n, _ in after]
    assert landing_order.order([m for _, m in before if m], NOW) == landing_order.order(
        [m for _, m in after if m], NOW
    )


def test_the_filesystem_adapter_writes_a_merge_conflict_with_paths_and_touches_nothing_else(
    tmp_path: Path,
):
    documents = FilesystemTaskDocuments(tmp_path)
    documents.save(
        {
            "id": "GH-9",
            "status": "ready_for_review",
            "pull_request": "u",
            "title": "T",
            "description": "d",
        }
    )
    before = documents.text("GH-9") or ""
    row = merge_conflict.record("a" * 40, "b" * 40, "2026-11-30T12:00:00+00:00", PATHS)

    documents.record_closure("GH-9", {"merge_conflict": row})

    after = documents.text("GH-9") or ""
    assert (
        after.replace(
            next(line for line in after.splitlines() if line.startswith("merge_conflict:")) + "\n",
            "",
        )
        == before
    )
    assert (documents.load("GH-9") or {})["merge_conflict"] == row


def _run_once(ports, tmp_path: Path, carry: ConflictCarry, **more) -> list[str]:
    ports.workspace.upstream_answer = Upstream("origin/master", MOVED, None)
    return _once(
        _cfg(tmp_path),
        ports,
        MemoryRunRegistry(),
        FakeLauncher(),
        NOW,
        conflict_carry=carry,
        **more,
    )


def test_run_once_after_a_master_move_writes_the_waiting_conflict_and_takes_no_lock(tmp_path):
    ports = _world(conflicting=6)
    ports.workspace.conflict_probe_paths[(_head_of(6), MOVED)] = PATHS
    carry = ConflictCarry()
    locks = _Locks()

    lines = _run_once(ports, tmp_path, carry, lock=locks)

    row = _row(ports, 6)
    assert row is not None and merge_conflict.paths_of(row) == PATHS
    assert any(line.startswith("agentic: poll: conflicts: probed=") for line in lines)
    assert locks.records == {} and locks.reads  # read, never taken: nothing is left behind
    before = len(ports.workspace.conflict_probes)

    _run_once(ports, tmp_path, carry, lock=locks)  # the next round serves the memo

    assert len(ports.workspace.conflict_probes) == before


def test_run_once_in_a_dry_round_probes_and_writes_nothing_and_says_dry(tmp_path):
    ports = _world(conflicting=6)

    lines = _run_once(ports, tmp_path, ConflictCarry(), dry_run=True)

    # (real dry ports answer every probe `None`; these reads are the decision passes)
    assert _row(ports, 6) is None and len(ports.workspace.conflict_probes) == 3
    assert "agentic: poll: conflicts: dry probed=0 conflicts=0 written=0 skipped=0" in lines


def test_run_once_without_a_carry_is_as_it_was(tmp_path):
    ports = _world(conflicting=6)
    ports.workspace.upstream_answer = Upstream("origin/master", MOVED, None)

    lines = _once(_cfg(tmp_path), ports, MemoryRunRegistry(), FakeLauncher(), NOW)

    assert _row(ports, 6) is None
    assert not any("conflicts: " in line and "probed=" in line for line in lines)
