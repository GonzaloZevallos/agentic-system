"""`landing_batch`: the pure decisions of a landing batch. Property checks over seeded random and
exhaustive small cases; records and facts in, decisions out."""

from __future__ import annotations

import random
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Literal

import pytest

from agentic.core.process.domain.landing_batch import (
    BATCH_MAX,
    Base,
    Batch,
    BatchFacts,
    BatchSpent,
    Candidate,
    InFlight,
    MemberNow,
    MergeBatch,
    MergedTree,
    ParentUnmerged,
    Probe,
    candidates,
    compose,
    health_for_compose,
    in_flight,
    next_probe,
    parse_batch_spent,
    parse_merge_batch,
    spent,
)
from agentic.core.process.domain.landing_order import Member, Order, queues_before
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


@pytest.mark.parametrize(
    ("raw", "green_at"),
    [
        (_raw_batch(), None),
        (_raw_batch(green_at=None), None),
        (_raw_batch(green_at="2026-12-22T11:00:00+00:00"), datetime(2026, 12, 22, 11, tzinfo=UTC)),
    ],
    ids=["absent", "null", "recorded"],
)
def test_green_at_is_optional(raw: dict[str, object], green_at: datetime | None) -> None:
    record = parse_merge_batch(raw)
    assert record is not None and record.green_at == green_at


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
        {"members": [_member(1, _sha(201)), _member(2, "abc"), _member(3, _sha(203))]},
        {"members": [_member(1, _sha(201)), _member(2, "A" * 40), _member(3, _sha(203))]},
        {
            "members": [
                _member(1, _sha(201)),
                {**_member(2, _sha(202)), "extra": 1},
                _member(3, _sha(203)),
            ]
        },
        {"base": {"sha": BASE_SHA, "tree": BASE_TREE, "extra": 1}},
        {"base": {"sha": BASE_SHA + "0" * 24, "tree": BASE_TREE}},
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
        {"green_at": "2026-12-22T11:00:00"},
        {"green_at": "soon"},
        {"green_at": 5},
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
    [
        {"head": "abc"},
        {"head": _sha(5) + "0"},
        {"head": None},
        {"batch_id": ""},
        {"cause": 3},
        {"cause": "flaky"},
        {"cause": ["red"]},
        {"extra": 1},
    ],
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
        (_health("pending", MASTER), MASTER, TREE, None, False),
        (_health("red", MASTER, OTHER), MASTER, TREE, None, False),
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


BASE = Base(BASE_SHA, BASE_TREE)
_Failure = Literal["conflict", "unread"]
_Merged = dict[tuple[tuple[int, ...], int], MergedTree | _Failure]


@dataclass
class _Row:
    """A queue and the git world behind it: member i adds change i, one in `reverts` takes
    another's back (so a tree repeats), one in `failures` does not merge."""

    members: list[Member]
    facts: dict[int, BatchFacts]
    head: int
    reverts: dict[int, int] = field(default_factory=dict)
    failures: dict[int, _Failure] = field(default_factory=dict)

    def order(self) -> Order:
        return Order(self.head, ())

    def row(self, key: bool = True) -> tuple[Candidate, ...]:
        return candidates(self.order(), self.members, self.facts, key)

    def merge(self, prefix: tuple[int, ...], issue: int) -> MergedTree | _Failure:
        if issue in self.failures:
            return self.failures[issue]
        changes: set[int] = set()
        for n in (*prefix, issue):
            if n in self.reverts:
                changes.discard(self.reverts[n])
            else:
                changes.add(n)
        return MergedTree(_sha(100 + sum(1 << n for n in changes)))

    def probed(self) -> _Merged:
        row = self.row()
        merged: _Merged = {}
        for _ in range(len(row) + 1):
            probe = next_probe(row, BASE, merged)
            if probe is None:
                return merged
            assert (probe.prefix, probe.issue) not in merged
            merged[probe.prefix, probe.issue] = self.merge(probe.prefix, probe.issue)
        raise AssertionError("next_probe never ends")

    def batch(self) -> Batch | None:
        return compose(self.row(), BASE, self.probed(), True)


def _facts(issue: int) -> BatchFacts:
    return BatchFacts(_sha(200 + issue), frozenset({f"f{issue}"}), False, None, "merge", "upstream")


def _queued(issue: int, minutes: int) -> Member:
    return Member(issue, datetime(2026, 12, 22, tzinfo=UTC) + timedelta(minutes), False, False)


def _plain(size: int) -> _Row:
    """`size` members that all batch: 1 is the Cabeza, the rest queue by issue."""
    issues = range(1, size + 1)
    return _Row([_queued(i, i) for i in issues], {i: _facts(i) for i in issues}, 1)


def _issues(batch: Batch | None) -> list[int]:
    return [] if batch is None else [m.issue for m in batch.members]


_MEMBER_EXCLUSIONS: dict[str, dict[str, object]] = {
    name: {name: True}
    for name in (
        "waits_on_human",
        "not_ready",
        "busy",
        "live_pass",
        "lane_open",
        "account_paused",
        "waits_on_ci",
        "backed_off",
    )
} | {
    "not_merge_ready": {"not_candidate": "not_merge_ready"},
    "lane_backed_off": {"not_candidate": "backed_off"},
}

_FACT_EXCLUSIONS: dict[str, dict[str, object]] = {
    "head_unread": {"head": None},
    "paths_unread": {"paths": None},
    "ci_definition": {"paths": frozenset({"a", ".github/workflows/check.yml"})},
    "regeneration_unsettled": {"regeneration_unsettled": True},
    "no_decision": {"decision": None},
    "stack_unread": {"stack": "unread"},
}


def _excluded(world: _Row, issue: int, name: str) -> _Row:
    if name in _MEMBER_EXCLUSIONS:
        changes = _MEMBER_EXCLUSIONS[name]
        world.members = [replace(m, **changes) if m.issue == issue else m for m in world.members]
    elif name == "no_facts":
        del world.facts[issue]
    elif name == "spent":
        used = BatchSpent(_sha(200 + issue), "b0", "red")
        world.facts[issue] = replace(world.facts[issue], spent=used)
    else:
        world.facts[issue] = replace(world.facts[issue], **_FACT_EXCLUSIONS[name])
    return world


_EXCLUSIONS = [*_MEMBER_EXCLUSIONS, *_FACT_EXCLUSIONS, "spent", "no_facts"]


@pytest.mark.parametrize("name", _EXCLUSIONS)
def test_each_exclusion_removes_a_follower_and_on_the_cabeza_empties_the_row(name: str) -> None:
    follower = _excluded(_plain(3), 2, name)
    assert [c.issue for c in follower.row()] == [1, 3]
    assert _issues(follower.batch()) == [1, 3]
    cabeza = _excluded(_plain(3), 1, name)
    assert cabeza.row() == ()
    assert cabeza.batch() is None


def test_what_does_not_exclude() -> None:
    world = _plain(3)
    world.members[1] = replace(
        world.members[1], stack_held=True, yielded_at=datetime(2026, 12, 22, tzinfo=UTC), yields=1
    )
    world.facts[3] = replace(world.facts[3], spent=BatchSpent(_sha(9), "b0", "red"))
    assert _issues(world.batch()) == [1, 2, 3]


def test_no_row_without_the_key_or_a_cabeza() -> None:
    world = _plain(3)
    assert world.row(key=False) == ()
    assert candidates(Order(None, ()), world.members, world.facts, True) == ()
    assert candidates(Order(9, ()), world.members, world.facts, True) == ()


def test_the_row_is_the_cabeza_then_the_queue_and_the_batch_stops_at_its_size() -> None:
    world = _plain(7)
    world.head = 5
    assert [c.issue for c in world.row()] == [5, 1, 2, 3, 4, 6, 7]
    batch = world.batch()
    assert BATCH_MAX == 4
    assert _issues(batch) == [5, 1, 2, 3]
    assert batch is not None and batch.base == BASE
    assert [m.head for m in batch.members] == [_sha(205), _sha(201), _sha(202), _sha(203)]


@pytest.mark.parametrize("failure", ["conflict", "unread"])
def test_a_member_that_does_not_merge_is_skipped_without_advancing(failure: str) -> None:
    world = _plain(3)
    world.failures = {2: failure}
    assert _issues(world.batch()) == [1, 3]
    assert ((1,), 3) in world.probed()
    world.failures = {1: failure}
    assert world.batch() is None
    assert list(world.probed()) == [((), 1)]


@pytest.mark.parametrize(
    ("reverts", "batched"),
    [({2: 1}, [1, 3, 4]), ({3: 2}, [1, 2, 4])],
    ids=["back_to_the_base_tree", "back_to_an_earlier_prefix_tree"],
)
def test_a_member_that_reverts_another_is_skipped_when_a_tree_repeats(
    reverts: dict[int, int], batched: list[int]
) -> None:
    world = _plain(4)
    world.reverts = reverts
    assert _issues(world.batch()) == batched


def test_any_earlier_prefix_tree_counts_as_repeated_not_only_the_last() -> None:
    row = _plain(4).row()
    first, second, third = (MergedTree(_sha(n)) for n in (101, 102, 103))
    merged: _Merged = {
        ((), 1): first,
        ((1,), 2): second,
        ((1, 2), 3): third,
        ((1, 2, 3), 4): first,
    }
    assert _issues(compose(row, BASE, merged, True)) == [1, 2, 3]


def test_a_result_for_another_prefix_is_never_used() -> None:
    world = _plain(3)
    row = world.row()
    merged = {key: world.merge(*key) for key in [((), 1), ((1,), 2), ((1,), 3)]}
    assert next_probe(row, BASE, merged) == Probe((1, 2), 3)
    assert compose(row, BASE, merged, True) is None


def test_no_batch_without_a_green_master_a_read_base_or_two_members() -> None:
    world = _plain(3)
    merged = world.probed()
    assert compose(world.row(), BASE, merged, False) is None
    assert compose(world.row(), None, merged, True) is None
    assert next_probe(world.row(), None, merged) is None
    assert _plain(1).batch() is None


@pytest.mark.parametrize("parent_skipped", [False, True])
def test_a_stacked_child_enters_only_behind_its_parent(parent_skipped: bool) -> None:
    world = _plain(4)
    world.facts[3] = replace(world.facts[3], stack=ParentUnmerged(2))
    world.failures = {2: "conflict"} if parent_skipped else {}
    assert _issues(world.batch()) == ([1, 4] if parent_skipped else [1, 2, 3, 4])
    world.facts[3] = replace(world.facts[3], stack=ParentUnmerged(4))
    assert 3 not in _issues(world.batch())
    world.facts[1] = replace(world.facts[1], stack=ParentUnmerged(2))
    assert world.batch() is None
    assert world.probed() == {}


def _random_row(rng: random.Random) -> tuple[_Row, set[int]]:
    """A queue of 1..8 members in any queue order, with exclusions, conflicts, unread merges,
    reverts and stacks; and the issues it excluded."""
    size = rng.randint(1, 8)
    world = _plain(size)
    world.members = [_queued(i, rng.randrange(4)) for i in range(1, size + 1)]
    rng.shuffle(world.members)
    world.head = rng.randint(1, size)
    excluded: set[int] = set()
    for issue in range(1, size + 1):
        others = [n for n in range(1, size + 1) if n != issue]
        roll = rng.random()
        if roll < 0.1:
            _excluded(world, issue, rng.choice(_EXCLUSIONS))
            excluded.add(issue)
        elif roll < 0.2:
            world.failures[issue] = rng.choice(["conflict", "unread"])
        elif roll < 0.35 and others:
            world.reverts[issue] = rng.choice(others)
        elif roll < 0.5 and others:
            world.facts[issue] = replace(
                world.facts[issue], stack=ParentUnmerged(rng.choice(others))
            )
    return world, excluded


@pytest.mark.parametrize("seed", range(500))
def test_every_composed_batch_holds_the_rules(seed: int) -> None:
    world, excluded = _random_row(random.Random(seed))
    merged = world.probed()
    assert next_probe(world.row(), BASE, merged) is None
    batch = world.batch()
    every = dict(merged)
    for prefix, issue in list(merged):
        for other in range(1, len(world.members) + 1):
            every.setdefault((prefix, other), world.merge(prefix, other))
    assert compose(world.row(), BASE, every, True) == batch
    if batch is None:
        return
    issues = _issues(batch)
    assert 2 <= len(issues) <= BATCH_MAX
    assert issues[0] == world.head
    assert not excluded & set(issues)
    queued = {m.issue: m for m in world.members}
    assert all(queues_before(queued[a], queued[b]) for a, b in pairwise(issues[1:]))
    assert len({BASE_TREE, *batch.prefix_trees}) == len(issues) + 1
    for k, issue in enumerate(issues):
        assert world.merge(tuple(issues[:k]), issue) == MergedTree(batch.prefix_trees[k])
        stack = world.facts[issue].stack
        assert not isinstance(stack, ParentUnmerged) or stack.parent in issues[:k]
