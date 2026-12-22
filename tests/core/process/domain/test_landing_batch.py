"""`landing_batch`: the pure decisions of a landing batch. Property checks over seeded random and
exhaustive small cases; records and facts in, decisions out."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from agentic.core.process.domain.landing_batch import (
    BatchSpent,
    InFlight,
    MemberNow,
    MergeBatch,
    health_for_compose,
    in_flight,
    parse_batch_spent,
    parse_merge_batch,
    spent,
)
from agentic.core.process.domain.merge_trust import HealthState, MasterHealth


def _sha(n: int) -> str:
    return f"{n:040x}"


BASE_SHA, BASE_TREE = _sha(1), _sha(100)


def _raw_batch(size: int = 3, **changes: object) -> dict[str, object]:
    raw: dict[str, object] = {
        "id": "b1",
        "base": {"sha": BASE_SHA, "tree": BASE_TREE},
        "members": [{"issue": i, "head": _sha(200 + i)} for i in range(1, size + 1)],
        "prefix_trees": [_sha(100 + i) for i in range(1, size + 1)],
        "ci_ref": "refs/agentic/batch/b1",
        "runs": 0,
        "at": "2026-12-22T10:00:00+00:00",
    }
    return {**raw, **changes}


@pytest.mark.parametrize("size", [2, 3, 4])
def test_a_readable_merge_batch_parses(size: int) -> None:
    record = parse_merge_batch(_raw_batch(size, run_id="77", runs=2))
    assert record is not None
    assert [m.issue for m in record.members] == list(range(1, size + 1))
    assert (record.base.sha, record.base.tree) == (BASE_SHA, BASE_TREE)
    assert len(record.prefix_trees) == size
    assert (record.run_id, record.runs) == ("77", 2)
    assert record.at == datetime(2026, 12, 22, 10, tzinfo=UTC)


def test_run_id_is_optional() -> None:
    for raw in (_raw_batch(), _raw_batch(run_id=None)):
        record = parse_merge_batch(raw)
        assert record is not None and record.run_id is None


def _member(issue: object, head: object) -> dict[str, object]:
    return {"issue": issue, "head": head}


@pytest.mark.parametrize(
    "broken",
    [
        {"id": ""},
        {"id": 3},
        {"base": None},
        {"base": {"sha": BASE_SHA}},
        {"base": {"sha": "abc", "tree": BASE_TREE}},
        {"base": {"sha": BASE_SHA, "tree": BASE_TREE.upper().replace("0", "A")}},
        {"members": None},
        {"members": [_member(1, _sha(201))], "prefix_trees": [_sha(101)]},
        {
            "members": [_member(i, _sha(200 + i)) for i in range(1, 6)],
            "prefix_trees": [_sha(100 + i) for i in range(1, 6)],
        },
        {"members": [_member(1, _sha(201))] * 3},
        {"members": [_member(1, _sha(201)), _member(True, _sha(202)), _member(3, _sha(203))]},
        {"members": [_member(1, _sha(201)), _member("2", _sha(202)), _member(3, _sha(203))]},
        {"members": [_member(1, _sha(201)), _member(2, None), _member(3, _sha(203))]},
        {"members": [_member(1, _sha(201)), "2", _member(3, _sha(203))]},
        {"prefix_trees": [_sha(101), _sha(102)]},
        {"prefix_trees": [_sha(101), _sha(102), "x"]},
        {"prefix_trees": [_sha(101), _sha(102), _sha(101)]},
        {"prefix_trees": [_sha(101), BASE_TREE, _sha(103)]},
        {"ci_ref": ""},
        {"ci_ref": None},
        {"run_id": ""},
        {"run_id": 5},
        {"runs": -1},
        {"runs": True},
        {"runs": 1.0},
        {"at": "2026-12-22T10:00:00"},
        {"at": None},
        {"extra": 1},
    ],
)
def test_any_broken_field_makes_the_record_absent(broken: dict[str, object]) -> None:
    assert parse_merge_batch(_raw_batch(**broken)) is None


@pytest.mark.parametrize("key", sorted(_raw_batch()))
def test_a_missing_field_makes_the_record_absent(key: str) -> None:
    raw = _raw_batch()
    del raw[key]
    assert parse_merge_batch(raw) is None


@pytest.mark.parametrize("raw", [None, "batch", [], {}])
def test_what_is_not_a_record_is_absent(raw: object) -> None:
    assert parse_merge_batch(raw) is None
    assert parse_batch_spent(raw) is None


_SPENT = {"head": _sha(5), "batch_id": "b1", "cause": "red"}


@pytest.mark.parametrize(
    "broken",
    [{"head": "abc"}, {"head": None}, {"batch_id": ""}, {"cause": 3}, {"extra": 1}],
)
def test_a_broken_batch_spent_is_absent(broken: dict[str, object]) -> None:
    assert parse_batch_spent({**_SPENT, **broken}) is None


def test_spent_needs_the_key_a_record_and_the_same_head() -> None:
    record = parse_batch_spent(_SPENT)
    assert record == BatchSpent(_sha(5), "b1", "red")
    assert spent(record, _sha(5), True)
    assert not spent(record, _sha(5), False)
    assert not spent(record, _sha(6), True)
    assert not spent(None, _sha(5), True)


def _record(size: int) -> MergeBatch:
    record = parse_merge_batch(_raw_batch(size))
    assert record is not None
    return record


def _now(record: MergeBatch) -> dict[int, MemberNow]:
    return {m.issue: MemberNow(m.head, False) for m in record.members}


@pytest.mark.parametrize("size", [2, 3, 4])
def test_a_batch_stays_in_flight_while_its_members_land(size: int) -> None:
    record = _record(size)
    for landed, tree in enumerate((record.base.tree, *record.prefix_trees[:-1])):
        now = _now(record)
        for member in record.members[:landed]:
            del now[member.issue]
        now[99] = MemberNow(_sha(9), True)
        reordered = dict(reversed(now.items()))
        for seen in (now, reordered):
            assert in_flight(record, seen, tree, True) == InFlight(record, landed)


@pytest.mark.parametrize("size", [2, 3, 4])
def test_a_batch_is_dissolved_by_anything_that_changes_what_it_covers(size: int) -> None:
    record = _record(size)
    for tree in (record.prefix_trees[-1], _sha(999), None):
        assert in_flight(record, _now(record), tree, True) is None
    assert in_flight(record, _now(record), record.base.tree, False) is None
    assert in_flight(None, _now(record), record.base.tree, True) is None
    for landed, tree in enumerate((record.base.tree, *record.prefix_trees[:-1])):
        for member in record.members[landed:]:
            for changed in (MemberNow(_sha(9), False), MemberNow(None, False)):
                now = {**_now(record), member.issue: changed}
                assert in_flight(record, now, tree, True) is None
            human = {**_now(record), member.issue: MemberNow(member.head, True)}
            assert in_flight(record, human, tree, True) is None
            gone = _now(record)
            del gone[member.issue]
            assert in_flight(record, gone, tree, True) is None


def _health(state: HealthState, last_green: str | None, red: str | None = None) -> MasterHealth:
    return MasterHealth(last_green, datetime(2026, 12, 22, tzinfo=UTC), state, red)


MASTER, OTHER, TREE = _sha(1), _sha(2), _sha(100)


@pytest.mark.parametrize(
    ("health", "master", "tree", "green_tree", "green"),
    [
        (None, MASTER, TREE, TREE, False),
        (_health("red", MASTER, MASTER), MASTER, TREE, TREE, False),
        (_health("green", MASTER), MASTER, TREE, None, True),
        (_health("green", OTHER), MASTER, TREE, TREE, True),
        (_health("pending", None), MASTER, TREE, TREE, True),
        (_health("red", None, OTHER), MASTER, TREE, TREE, True),
        (_health("green", OTHER), MASTER, TREE, _sha(101), False),
        (_health("green", OTHER), MASTER, None, None, False),
        (_health("pending", None), MASTER, TREE, None, False),
        (_health("green", MASTER), None, TREE, TREE, False),
    ],
)
def test_master_health_for_compose(
    health: MasterHealth | None,
    master: str | None,
    tree: str | None,
    green_tree: str | None,
    green: bool,
) -> None:
    assert health_for_compose(health, master, tree, green_tree) is green
