"""GH-824: the worktree sweep's pure decisions.

Seam: `agentic.core.process.domain.worktree_sweep` (task_of, due, eligibility, checkout_fate,
remember, say, MEMO_TTL_ROUNDS, SweepLimits, VERDICT_OUTCOMES)."""

from __future__ import annotations

import errno
from typing import get_args

import pytest

from agentic.core.process.domain import worktree_sweep as sweep
from agentic.core.process.domain.worktree_sweep import (
    FULL_PASS_LIMITS,
    MEMO_TTL_ROUNDS,
    POLLER_LIMITS,
    SWEEP_READS_MAX,
    VERDICT_OUTCOMES,
    Outcome,
    SweepLimits,
    SweepMemory,
    VerdictOutcome,
    checkout_fate,
    due,
    eligibility,
    remember,
    rewind,
    say,
    space_outcome,
    task_of,
)


def listing(*numbers: int) -> dict[str, list[str]]:
    return {f"GH-{n}": [f"GH-{n}"] for n in numbers}


@pytest.mark.parametrize(
    ("name", "task"),
    [
        ("GH-7", "GH-7"),
        ("GH-7.domain-and-verb", "GH-7"),
        ("GH-7.1", "GH-7"),
        ("merge-GH-7", "GH-7"),
        ("slice-GH-7", "GH-7"),
        ("GH-123", "GH-123"),
        ("integration-ab12cd", None),
        ("perf-GH-7", None),
        ("playbook", None),
        ("GH-", None),
        ("GH-7x", None),
        ("xGH-7", None),
        ("land-GH-7", None),
    ],
)
def test_task_of(name: str, task: str | None) -> None:
    assert task_of(name) == task


def test_due_walks_from_the_cursor_and_wraps_around() -> None:
    names = listing(30, 5, 20, 10)
    first, memory = due(names, SweepMemory(cursor=10))
    assert first == ["GH-20", "GH-30", "GH-5", "GH-10"]
    assert memory.cursor == 10


def test_due_starts_at_the_smallest_and_sorts_by_number_not_by_text() -> None:
    ids, memory = due(listing(100, 9, 20), SweepMemory())
    assert ids == ["GH-9", "GH-20", "GH-100"]
    assert (memory.cursor, memory.round) == (100, 1)


def test_due_caps_the_reads_and_the_next_round_continues_after_the_last() -> None:
    names = listing(*range(1, 26))
    first, memory = due(names, SweepMemory())
    assert first == [f"GH-{n}" for n in range(1, SWEEP_READS_MAX + 1)]
    assert memory.cursor == SWEEP_READS_MAX
    second, memory = due(names, memory)
    assert second[0] == f"GH-{SWEEP_READS_MAX + 1}"
    third, _ = due(names, memory)
    assert third[:5] == [f"GH-{n}" for n in range(21, 26)]
    assert third[5] == "GH-1"


def test_due_without_ids_keeps_the_cursor_and_still_counts_the_round() -> None:
    _, memory = due(listing(4), SweepMemory(cursor=4, round=2))
    again, memory = due({}, memory)
    assert again == []
    assert (memory.cursor, memory.round) == (4, 4)


def test_due_skips_a_memo_within_its_ttl_and_looks_again_after_it() -> None:
    names = listing(1, 2)
    ids, memory = due(names, SweepMemory())
    memory = remember(remember(memory, "GH-1", "open"), "GH-2", "read_failed")
    for _ in range(MEMO_TTL_ROUNDS["read_failed"] - 1):
        ids, memory = due(names, memory)
        assert ids == []
    ids, memory = due(names, memory)
    assert ids == ["GH-2"]
    for _ in range(MEMO_TTL_ROUNDS["open"] - MEMO_TTL_ROUNDS["read_failed"] - 1):
        ids, memory = due(names, memory)
        assert "GH-1" not in ids
    ids, memory = due(names, memory)
    assert "GH-1" in ids


def test_due_never_skips_a_removed_or_dead_lock_taken_task() -> None:
    names = listing(1, 2)
    _, memory = due(names, SweepMemory())
    memory = remember(remember(memory, "GH-1", "removed"), "GH-2", "dead_lock_taken")
    ids, _ = due(names, memory)
    assert ids == ["GH-1", "GH-2"]


def test_due_prunes_memos_and_said_pairs_of_tasks_no_longer_listed() -> None:
    _, memory = due(listing(1, 2), SweepMemory())
    memory = remember(remember(memory, "GH-1", "dirty"), "GH-2", "dirty")
    _, memory = say(memory, "GH-1", "dirty")
    _, memory = say(memory, "GH-2", "dirty")
    _, memory = due(listing(2), memory)
    assert set(memory.memos) == {"GH-2"}
    assert memory.said == {("GH-2", "dirty")}


def test_a_task_gone_between_rounds_does_not_make_the_next_one_skip_a_round() -> None:
    names = listing(*range(1, 16))
    first, memory = due(names, SweepMemory())
    assert first[-1] == "GH-10"
    # GH-10 (the cursor) was removed and GH-11 pruned by the time of the next round.
    names = {task: n for task, n in names.items() if task not in ("GH-10", "GH-11")}
    second, _ = due(names, memory)
    assert second[:3] == ["GH-12", "GH-13", "GH-14"]


def test_ttl_table_has_one_value_per_outcome() -> None:
    assert set(MEMO_TTL_ROUNDS) == set(get_args(Outcome))
    assert MEMO_TTL_ROUNDS == {
        "open": 30,
        "held": 30,
        "dirty": 30,
        "removal_failed": 30,
        "read_failed": 5,
        "removed": 0,
        "dead_lock_taken": 0,
        "no_space": 1,
    }
    assert (sweep.SWEEP_READS_MAX, sweep.SWEEP_WALL_S) == (10, 30)
    assert (sweep.OPEN_TTL_ROUNDS, sweep.HELD_TTL_ROUNDS) == (30, 30)


@pytest.mark.parametrize(
    ("status", "issue_state", "reason"),
    [
        ("split", None, "split"),
        ("split", "OPEN", "split"),
        ("split", "CLOSED", "split"),
        (None, "CLOSED", "closed"),
        ("done", "CLOSED", "closed"),
        (None, None, None),
        ("done", "OPEN", None),
        ("Split", "closed", None),
        ("", "", None),
        (None, "MERGED", None),
    ],
)
def test_eligibility_is_split_by_status_else_closed_by_the_exact_issue_state(
    status: str | None, issue_state: str | None, reason: str | None
) -> None:
    assert eligibility(status, issue_state) == reason


@pytest.mark.parametrize(
    ("is_checkout", "clean", "on_ref", "scratch", "fate"),
    [
        (False, None, None, False, "empty"),
        (False, None, None, True, "empty"),
        (True, True, True, False, "clean"),
        (True, False, True, False, "changes"),
        (True, False, False, False, "changes"),  # changes are said before the ref
        (True, None, True, False, "unreadable"),
        (True, True, None, False, "unreadable"),
        (True, True, False, False, "off_ref"),
        (True, True, None, True, "clean"),  # scratch: exempt from the ref rule only
        (True, True, False, True, "clean"),
        (True, False, None, True, "changes"),
        (True, None, None, True, "unreadable"),
    ],
)
def test_checkout_fate(
    is_checkout: bool, clean: bool | None, on_ref: bool | None, scratch: bool, fate: str
) -> None:
    assert checkout_fate(is_checkout, clean, on_ref, scratch) == fate


@pytest.mark.parametrize(
    ("name", "scratch"),
    [("merge-GH-7", True), ("slice-GH-7", True), ("GH-7", False), ("GH-7.merge-x", False)],
)
def test_is_scratch(name: str, scratch: bool) -> None:
    assert sweep.is_scratch(name) is scratch


def test_say_is_true_only_the_first_time_a_task_and_cause_pair_is_said() -> None:
    memory = SweepMemory()
    first, memory = say(memory, "GH-1", "dirty")
    again, memory = say(memory, "GH-1", "dirty")
    other_cause, memory = say(memory, "GH-1", "unreadable")
    other_task, memory = say(memory, "GH-2", "dirty")
    assert (first, again, other_cause, other_task) == (True, False, True, True)


def test_remember_replaces_the_outcome_with_the_current_round_and_leaves_the_input() -> None:
    _, memory = due(listing(1), SweepMemory())
    after = remember(memory, "GH-1", "open")
    assert after.memos == {"GH-1": (1, "open")}
    assert memory.memos == {}
    assert remember(after, "GH-1", "held").memos == {"GH-1": (1, "held")}


@pytest.mark.parametrize(
    ("code", "outcome"),
    [
        (errno.ENOSPC, "no_space"),
        (errno.EDQUOT, "no_space"),
        (errno.EACCES, "removal_failed"),
        (errno.EIO, "removal_failed"),
        (None, "removal_failed"),
    ],
)
def test_space_outcome_maps_only_enospc_and_edquot_to_no_space(
    code: int | None, outcome: str
) -> None:
    assert space_outcome(code) == outcome


def test_rewind_makes_the_next_due_start_at_the_task_even_past_the_read_cap() -> None:
    names = listing(*range(1, 26))
    ids, memory = due(names, SweepMemory())
    assert ids[-1] == f"GH-{SWEEP_READS_MAX}"
    rewound = rewind(memory, "GH-4")
    assert rewound.cursor == 3 and rewound.round == memory.round
    again, _ = due(names, rewound)
    assert again[0] == "GH-4"
    assert memory.cursor == SWEEP_READS_MAX  # the input is left as it was


def test_a_no_space_memo_is_looked_at_again_the_next_round() -> None:
    names = listing(1, 2)
    _, memory = due(names, SweepMemory())
    memory = rewind(remember(memory, "GH-1", "no_space"), "GH-1")
    ids, _ = due(names, memory)
    assert ids == ["GH-1", "GH-2"]


def test_the_named_limits_are_the_pollers_and_none_at_all() -> None:
    assert POLLER_LIMITS == SweepLimits(tasks=10, wall_s=30)
    assert FULL_PASS_LIMITS == SweepLimits(tasks=None, wall_s=None)


def test_due_honours_the_given_task_limit_and_with_none_returns_every_ready_task() -> None:
    names = listing(*range(1, 26))
    three, memory = due(names, SweepMemory(), SweepLimits(tasks=3, wall_s=None))
    assert three == ["GH-1", "GH-2", "GH-3"] and memory.cursor == 3
    everything, memory = due(names, SweepMemory(), FULL_PASS_LIMITS)
    assert everything == [f"GH-{n}" for n in range(1, 26)] and memory.cursor == 25


def test_the_verdict_table_covers_every_verdict_outcome() -> None:
    assert set(VERDICT_OUTCOMES) == set(get_args(VerdictOutcome))
    assert VERDICT_OUTCOMES == {
        "removed": ("removed", False),
        "kept": ("dirty", False),
        "open": ("open", False),
        "held": ("held", False),
        "busy": (None, False),
        "moved_on": (None, False),
        "not_reached": (None, False),
        "read_failed": ("read_failed", True),
        "not_read": (None, True),
        "removal_failed": ("removal_failed", True),
        "no_space": ("no_space", True),
    }
