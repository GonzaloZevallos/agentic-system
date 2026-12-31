"""`landing_batch`: may a batch run be spent, does a green batch cover a merge and what the next
round writes. Exhaustive small scenarios and seeded random ones; facts in, decisions out."""

from __future__ import annotations

import random
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import combinations, product
from typing import get_args

import pytest

from agentic.core.process.domain.ci import CI_WAIT_MAX_S
from agentic.core.process.domain.landing_batch import (
    Base,
    BatchCause,
    BatchGreen,
    BatchMember,
    BatchPatch,
    BatchSpent,
    BatchVerdict,
    Dissolved,
    HeldAction,
    InFlight,
    MemberNow,
    Merge,
    MergeBatch,
    RoundFacts,
    Running,
    batch_covers,
    holds_slice,
    latest_green_tree,
    may_spend,
    next_record,
    parse_batch_green,
    parse_batch_spent,
    parse_merge_batch,
    poller_may_launch,
    serialize_batch_green,
    serialize_merge_batch,
    spent,
    stored_records,
    within_deadline,
)

AT = datetime(2026, 12, 22, 10, tzinfo=UTC)


def _sha(n: int) -> str:
    return f"{n:040x}"


def _record(size: int = 3, runs: int = 1, green_at: datetime | None = None) -> MergeBatch:
    """A batch of issues 1..size: base tree 100, prefix trees 101.."""
    return MergeBatch(
        "b1",
        Base(_sha(1), _sha(100)),
        tuple(BatchMember(i, _sha(200 + i)) for i in range(1, size + 1)),
        tuple(_sha(100 + i) for i in range(1, size + 1)),
        "refs/agentic/batch/b1",
        None,
        runs,
        AT,
        green_at,
    )


@pytest.mark.parametrize("green_at", [None, AT + timedelta(minutes=5)])
def test_a_record_is_within_its_deadline_until_exactly_the_ci_wait(
    green_at: datetime | None,
) -> None:
    record = _record(green_at=green_at)
    deadline = (green_at or AT) + timedelta(seconds=CI_WAIT_MAX_S)
    assert within_deadline(record, deadline - timedelta(seconds=1))
    assert not within_deadline(record, deadline)


def test_a_slice_is_held_while_the_key_is_on_and_some_record_is_within_its_deadline() -> None:
    late = AT + timedelta(seconds=CI_WAIT_MAX_S)
    expired, live = _record(), replace(_record(), at=late)
    assert holds_slice((expired, live), True, late)
    assert not holds_slice((expired, live), False, late)
    assert not holds_slice((expired,), True, late)
    assert not holds_slice((), True, late)


@pytest.mark.parametrize(
    ("action", "member", "other"),
    [("merge", False, False), ("land", False, True), ("conflict_lane", False, True)],
)
def test_a_batch_holds_every_merge_and_only_its_members_other_actions(
    action: HeldAction, member: bool, other: bool
) -> None:
    assert poller_may_launch((1, 2), 2, action) is member
    assert poller_may_launch((1, 2), 3, action) is other
    assert poller_may_launch((), 2, action)


def test_may_spend_only_while_the_fall_back_to_singletons_still_fits() -> None:
    for used, unresolved, n in product(range(7), range(7), range(2, 5)):
        assert may_spend(used, unresolved, n) is (used + unresolved <= n)


@pytest.mark.parametrize("run_id", [None, "77"])
@pytest.mark.parametrize("green_at", [None, AT + timedelta(minutes=5)])
def test_a_merge_batch_reads_back_unchanged(run_id: str | None, green_at: datetime | None) -> None:
    record = replace(_record(), run_id=run_id, green_at=green_at)
    assert parse_merge_batch(serialize_merge_batch(record)) == record


_GREEN = {"tree": _sha(103), "at": "2026-12-22T10:00:00+00:00"}


def test_a_batch_green_reads_back_unchanged() -> None:
    record = parse_batch_green(_GREEN)
    assert record == BatchGreen(_sha(103), AT)
    assert serialize_batch_green(record) == _GREEN


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "green",
        {},
        {"tree": _sha(103)},
        {**_GREEN, "extra": 1},
        {**_GREEN, "tree": "abc"},
        {**_GREEN, "tree": _sha(103) + "0"},
        {**_GREEN, "at": "2026-12-22T10:00:00"},
        {**_GREEN, "at": None},
    ],
)
def test_an_unreadable_batch_green_is_absent(raw: object) -> None:
    assert parse_batch_green(raw) is None


def test_the_latest_batch_green_gives_the_last_green_tree() -> None:
    older, newer = BatchGreen(_sha(101), AT), BatchGreen(_sha(102), AT + timedelta(seconds=1))
    for records in ([older, None, newer], [newer, older]):
        assert latest_green_tree(records) == _sha(102)
    for nothing in ([], [None, None]):
        assert latest_green_tree(nothing) is None


GREEN_AT = AT + timedelta(minutes=5)


@pytest.mark.parametrize("size", [2, 3, 4])
def test_a_green_batch_covers_each_position_and_nothing_that_differs(size: int) -> None:
    record = _record(size, green_at=GREEN_AT)
    trees = (record.base.tree, *record.prefix_trees)
    for position, member in enumerate(record.members):
        flight = InFlight(record, position)
        datum = (member.issue, member.head, trees[position], trees[position + 1])
        assert batch_covers(flight, *datum)
        for index, other in [(0, 99), (1, _sha(9)), (2, _sha(9)), (3, _sha(9))]:
            changed = (*datum[:index], other, *datum[index + 1 :])
            assert not batch_covers(flight, *changed)
        for unread in (
            (member.issue, None, trees[position], trees[position + 1]),
            (member.issue, member.head, None, trees[position + 1]),
            (member.issue, member.head, trees[position], None),
        ):
            assert not batch_covers(flight, *unread)
        assert not batch_covers(InFlight(replace(record, green_at=None), position), *datum)
        assert not batch_covers(None, *datum)


def _facts(record: MergeBatch, **changes: object) -> RoundFacts:
    """A quiet round: CI pending, key on, master on the base, every member as recorded."""
    now = {m.issue: MemberNow(m.head, False) for m in record.members}
    quiet = RoundFacts("pending", True, record.base.tree, now, False, AT)
    return replace(quiet, **changes)


def _but(record: MergeBatch, issue: int, now: MemberNow | None) -> dict[int, MemberNow]:
    """Every member as recorded except `issue`: `now`, or absent."""
    members = dict(_facts(record).members)
    del members[issue]
    return members if now is None else {**members, issue: now}


def _dissolution(
    record: MergeBatch, cause: BatchCause, spent_on: tuple[int, ...]
) -> dict[int, BatchPatch]:
    patches: dict[int, BatchPatch] = {1: {"merge_batch": None}}
    for member in record.members:
        if member.issue in spent_on:
            used: dict[str, object] = {"head": member.head, "batch_id": "b1", "cause": cause}
            patches.setdefault(member.issue, {})["batch_spent"] = used
    return patches


TIMEOUT = timedelta(seconds=CI_WAIT_MAX_S)
PLAIN, GREEN = _record(), _record(green_at=GREEN_AT)
LATE, GREEN_LATE = AT + TIMEOUT, GREEN_AT + TIMEOUT
MOVED, ONE_IN, ALL_IN = _sha(999), _sha(101), _sha(103)
ALL = (1, 2, 3)
STALE = _but(PLAIN, 2, MemberNow(_sha(9), False))

_CAUSES: dict[str, tuple[MergeBatch, dict[str, object], BatchCause, tuple[int, ...]]] = {
    "merged": (PLAIN, {"master_tree": ALL_IN}, "merged", ()),
    "key_off": (PLAIN, {"key": False}, "key_off", ALL),
    "key_off_after_one_landed": (PLAIN, {"key": False, "master_tree": ONE_IN}, "key_off", (2, 3)),
    "master_moved": (PLAIN, {"master_tree": MOVED}, "master_moved", ALL),
    "master_moved_spares_the_absent": (
        PLAIN,
        {"master_tree": MOVED, "members": _but(PLAIN, 1, None)},
        "master_moved",
        (2, 3),
    ),
    "member_absent": (PLAIN, {"members": _but(PLAIN, 2, None)}, "stale_record", ALL),
    "other_head": (PLAIN, {"members": STALE}, "stale_record", ALL),
    "waits_on_human": (
        PLAIN,
        {"members": _but(PLAIN, 3, MemberNow(_sha(203), True))},
        "stale_record",
        ALL,
    ),
    "unread_head_waiting_on_human": (
        PLAIN,
        {"members": _but(PLAIN, 3, MemberNow(None, True))},
        "stale_record",
        ALL,
    ),
    "red": (PLAIN, {"verdict": "red"}, "red", ALL),
    "cancelled": (PLAIN, {"verdict": "cancelled"}, "cancelled", ALL),
    "merge_stopped": (
        GREEN,
        {"merge_ended": True, "master_tree": ONE_IN},
        "merge_stopped",
        (2, 3),
    ),
    "expired_before_green": (PLAIN, {"now": LATE}, "expired", ALL),
    "expired_after_green": (GREEN, {"now": GREEN_LATE}, "expired", ALL),
    "merged_beats_key_off": (PLAIN, {"master_tree": ALL_IN, "key": False}, "merged", ()),
    "key_off_beats_master_moved": (PLAIN, {"key": False, "master_tree": MOVED}, "key_off", ALL),
    "master_moved_beats_stale": (
        PLAIN,
        {"master_tree": MOVED, "members": STALE},
        "master_moved",
        ALL,
    ),
    "stale_beats_red": (PLAIN, {"members": STALE, "verdict": "red"}, "stale_record", ALL),
    "red_beats_expired": (PLAIN, {"verdict": "red", "now": LATE}, "red", ALL),
    "merge_stopped_beats_expired": (
        GREEN,
        {"merge_ended": True, "now": GREEN_LATE},
        "merge_stopped",
        ALL,
    ),
    "expired_beats_a_late_green": (PLAIN, {"verdict": "green", "now": LATE}, "expired", ALL),
}


@pytest.mark.parametrize("name", _CAUSES)
def test_each_dissolution_names_its_cause_and_spends_who_is_pending(name: str) -> None:
    record, changes, cause, spent_on = _CAUSES[name]
    result = next_record(record, _facts(record, **changes))
    assert isinstance(result, Dissolved) and result.cause == cause
    patches = {
        i: {k: v for k, v in p.items() if k != "batch_green"} for i, p in result.patches.items()
    }
    assert patches == _dissolution(record, cause, spent_on)
    unspent = replace(record, runs=0)
    free = next_record(unspent, _facts(unspent, **changes))
    assert all("batch_spent" not in p for p in free.patches.values())


def test_the_cases_name_every_cause() -> None:
    assert {cause for _, _, cause, _ in _CAUSES.values()} == set(get_args(BatchCause))


@pytest.mark.parametrize(("record", "start"), [(PLAIN, AT), (GREEN, GREEN_AT)])
def test_a_phase_expires_exactly_at_its_deadline(record: MergeBatch, start: datetime) -> None:
    before = next_record(record, _facts(record, now=start + TIMEOUT - timedelta(microseconds=1)))
    at = next_record(record, _facts(record, now=start + TIMEOUT))
    assert not isinstance(before, Dissolved)
    assert isinstance(at, Dissolved) and at.cause == "expired"


def test_an_unread_master_tree_waits_whatever_else_is_true() -> None:
    facts = _facts(PLAIN, master_tree=None, key=False, verdict="red", now=LATE, members={})
    assert next_record(PLAIN, facts) == Running({})


def test_a_pending_batch_runs_and_writes_nothing() -> None:
    assert next_record(PLAIN, _facts(PLAIN)) == Running({})
    unread = _but(PLAIN, 2, MemberNow(None, False))
    assert next_record(PLAIN, _facts(PLAIN, members=unread)) == Running({})


@pytest.mark.parametrize("green_at", [None, GREEN_AT])
@pytest.mark.parametrize("verdict", ["pending", "green", "red", "cancelled"])
def test_batch_green_is_written_only_when_a_merged_batch_passed_green(
    green_at: datetime | None, verdict: str
) -> None:
    record = _record(green_at=green_at)
    result = next_record(record, _facts(record, master_tree=ALL_IN, verdict=verdict, now=LATE))
    expected: BatchPatch = {"merge_batch": None}
    if green_at is not None or verdict == "green":
        expected["batch_green"] = {"tree": ALL_IN, "at": LATE.isoformat()}
    assert result == Dissolved("merged", {1: expected})


@pytest.mark.parametrize("size", [2, 3, 4])
def test_the_first_green_is_recorded_on_the_owner_and_merge_repeats(size: int) -> None:
    record = _record(size)
    seen_at = AT + timedelta(minutes=7)
    first = next_record(record, _facts(record, verdict="green", now=seen_at))
    assert isinstance(first, Merge) and first.members == record.members
    assert set(first.patches) == {1} and set(first.patches[1]) == {"merge_batch"}
    stored = parse_merge_batch(first.patches[1].get("merge_batch"))
    assert stored == replace(record, green_at=seen_at)
    assert next_record(stored, _facts(stored, now=seen_at)) == Merge(record.members, {})


@pytest.mark.parametrize("size", [2, 3, 4])
def test_the_pending_members_are_merged_as_the_others_land_one_by_one(size: int) -> None:
    record = _record(size, green_at=GREEN_AT)
    for landed, tree in enumerate((record.base.tree, *record.prefix_trees[:-1])):
        gone = {i: m for i, m in _facts(record).members.items() if i > landed}
        facts = _facts(record, master_tree=tree, members=gone)
        assert next_record(record, facts) == Merge(record.members[landed:], {})
    done = next_record(record, _facts(record, master_tree=record.prefix_trees[-1], members={}))
    assert isinstance(done, Dissolved) and done.cause == "merged"


_UNREAD = _but(PLAIN, 2, MemberNow(None, False))


@pytest.mark.parametrize(
    ("record", "changes", "cause"),
    [
        (PLAIN, {"verdict": "red"}, "red"),
        (PLAIN, {"verdict": "cancelled"}, "cancelled"),
        (GREEN, {"merge_ended": True}, "merge_stopped"),
        (PLAIN, {"now": LATE}, "expired"),
        (GREEN, {"now": GREEN_LATE}, "expired"),
    ],
)
def test_an_unread_head_does_not_keep_a_batch_from_dissolving(
    record: MergeBatch, changes: dict[str, object], cause: BatchCause
) -> None:
    result = next_record(record, _facts(record, members=_UNREAD, **changes))
    assert result == Dissolved(cause, _dissolution(record, cause, ALL))


def test_an_unread_head_holds_back_the_merge_but_not_the_record_of_the_green() -> None:
    first = next_record(PLAIN, _facts(PLAIN, members=_UNREAD, verdict="green"))
    green = serialize_merge_batch(replace(PLAIN, green_at=AT))
    assert first == Running({1: {"merge_batch": green}})
    assert next_record(GREEN, _facts(GREEN, members=_UNREAD)) == Running({})


def _runs_to_land(size: int, culprits: tuple[int, ...]) -> int:
    """CI runs until every member has had its answer, with master still: the batch run and, if it
    is not green, one singleton run each, a culprit's red one included."""
    assert may_spend(0, size, size)
    record = _record(size, runs=1)
    result = next_record(record, _facts(record, verdict="red" if culprits else "green"))
    used = record.runs
    if isinstance(result, Merge):
        return used
    assert isinstance(result, Dissolved) and result.cause == "red"
    pending = list(record.members)
    while pending:
        assert not may_spend(used, len(pending), size)
        member = pending.pop(0)
        stored = parse_batch_spent(result.patches[member.issue].get("batch_spent"))
        assert spent(stored, member.head, True)
        used += 1
    return used


@pytest.mark.parametrize("size", [2, 3, 4])
def test_a_batch_never_costs_more_than_one_run_over_its_size(size: int) -> None:
    for count in range(size + 1):
        for culprits in combinations(range(1, size + 1), count):
            assert _runs_to_land(size, culprits) == (size + 1 if culprits else 1)


def _scenarios() -> Iterator[tuple[MergeBatch, RoundFacts]]:
    """Every record and round over master's tree, key, verdict, merge child and clock, each with
    members drawn from a seeded source: as recorded, moved, unread, waiting or absent."""
    rng = random.Random(121)
    verdicts: tuple[BatchVerdict, ...] = get_args(BatchVerdict)
    clocks = (AT, LATE, GREEN_LATE)
    for size, runs, green_at in product((2, 3, 4), (0, 1), (None, GREEN_AT)):
        record = _record(size, runs, green_at)
        trees = (record.base.tree, *record.prefix_trees, MOVED, None)
        rounds = product(trees, (True, False), verdicts, (True, False), clocks)
        for tree, key, verdict, ended, now in rounds:
            members: dict[int, MemberNow] = {}
            for member in record.members:
                states = (
                    MemberNow(member.head, False),
                    MemberNow(_sha(9), False),
                    MemberNow(None, False),
                    MemberNow(member.head, True),
                    None,
                )
                state = rng.choices(states, (12, 1, 1, 1, 1))[0]
                if state is not None:
                    members[member.issue] = state
            yield record, RoundFacts(verdict, key, tree, members, ended, now)


def test_every_round_writes_only_what_it_may() -> None:
    seen: set[str] = set()
    for record, facts in _scenarios():
        result = next_record(record, facts)
        seen.add(type(result).__name__)
        trees = (record.base.tree, *record.prefix_trees)
        heads = {m.issue: m.head for m in record.members}
        passed = record.green_at is not None or facts.verdict == "green"
        for issue, patch in result.patches.items():
            assert patch and set(patch) <= {"merge_batch", "batch_spent", "batch_green"}
            if (written := patch.get("merge_batch")) is not None:
                assert issue == 1 and record.green_at is None
                assert parse_merge_batch(written) == replace(record, green_at=facts.now)
            if "batch_spent" in patch:
                assert isinstance(result, Dissolved) and result.cause != "merged"
                assert record.runs >= 1
                used = BatchSpent(heads[issue], record.id, result.cause)
                assert parse_batch_spent(patch["batch_spent"]) == used
                if facts.master_tree in trees:
                    assert issue > trees.index(facts.master_tree)
                else:
                    assert issue in facts.members
            if "batch_green" in patch:
                assert issue == 1 and passed
                assert isinstance(result, Dissolved) and result.cause == "merged"
                green = BatchGreen(record.prefix_trees[-1], facts.now)
                assert parse_batch_green(patch["batch_green"]) == green
        if isinstance(result, Dissolved):
            assert result.cause in get_args(BatchCause)
            assert result.patches[1].get("merge_batch", "untouched") is None
        if record.green_at is not None:
            for verdict in get_args(BatchVerdict):
                assert next_record(record, replace(facts, verdict=verdict)) == result
    assert seen == {"Merge", "Dissolved", "Running"}


def test_the_stored_records_are_the_readable_ones() -> None:
    documents = {
        "GH-1": {"merge_batch": serialize_merge_batch(_record())},
        "GH-2": {"merge_batch": {"id": "half a record"}},
    }

    def load(task_id: str) -> dict[str, object] | None:
        if task_id == "GH-3":
            raise ValueError("opaque")
        return documents.get(task_id)

    assert stored_records(["GH-1", "GH-2", "GH-3", "GH-4"], load, True) == (_record(),)


def test_with_the_key_off_no_document_is_loaded() -> None:
    def refused(task_id: str) -> None:
        raise AssertionError(f"loaded {task_id}")

    assert stored_records(["GH-1"], refused, False) == ()
