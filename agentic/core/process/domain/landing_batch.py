"""Landing batches: 2 to `BATCH_MAX` approved pull requests that land in queue order on one shared
CI run over their cumulative merge. The only place that says who is in a batch, in which order and
when it dissolves. Pure: no clock, disk, git or env reads; the caller reads the facts.

The Cabeza is `Order.head`; prefix k is the base with the first k members merged on it, in order.

Composing is a loop: `candidates` gives the row; `next_probe` names the next merge (an exact
prefix and an issue); the caller runs that git merge, stores the result under `(prefix, issue)`
and asks again until `None`; `compose` builds the batch. A fact that could not be read excludes
its member or yields no batch.

Once composed, the batch run is bounded by `may_spend`, each round's outcome and writes come from
`next_record` and a merge is covered only through `batch_covers`. `next_record` returns
`BatchPatch`es: the writer only applies them.

`merge_batch` lives in the document of the batch's original first member (`members[0]`), where it
stays even once that member has merged; `batch_spent` in a member's own document; `batch_green`
in that first member's document, apart from `merge_batch` because it outlives it. `key` is the
stack switch `merge_batch`: off, there is no batch and nothing is spent.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal, TypedDict, TypeGuard, get_args

from .ci import CI_WAIT_MAX_S
from .instant import parse_instant
from .landing_order import LaneDecision, Member, Order, in_queue_order
from .merge_trust import MasterHealth
from .rules import ci_untrusted

BATCH_MAX = 4
"""The most members of a batch, the Cabeza included: the only batch size constant."""

_SHA = re.compile(r"[0-9a-f]{40}")
_BATCH_KEYS = frozenset({"id", "base", "members", "prefix_trees", "ci_ref", "runs", "at"})
_OPTIONAL_BATCH_KEYS = frozenset({"run_id", "green_at"})

BatchCause = Literal[
    "red",
    "master_moved",
    "cancelled",
    "stale_record",
    "key_off",
    "merged",
    "expired",
    "merge_stopped",
]
"""Why a batch was dissolved: the closed set of ADR-0121."""

HeldAction = Literal["merge", "land", "conflict_lane"]
"""What the poller may launch and a batch may hold: `land` is a landing or a regeneration."""


@dataclass(frozen=True)
class Base:
    """The master a batch is built on: its commit and its tree, both full shas."""

    sha: str
    tree: str


@dataclass(frozen=True)
class BatchMember:
    """A member of a batch and the pull request head it entered with."""

    issue: int
    head: str


@dataclass(frozen=True)
class MergeBatch:
    """The stored `merge_batch`. `prefix_trees[i]` is the tree with members 0..i merged; all of
    them and `base.tree` are pairwise distinct. `runs` counts the CI runs spent; `green_at` is when
    the batch run was seen green."""

    id: str
    base: Base
    members: tuple[BatchMember, ...]
    prefix_trees: tuple[str, ...]
    ci_ref: str
    run_id: str | None
    runs: int
    at: datetime
    green_at: datetime | None = None


@dataclass(frozen=True)
class BatchSpent:
    """The stored `batch_spent` of a member: a batch already used up this pull request head."""

    head: str
    batch_id: str
    cause: BatchCause


@dataclass(frozen=True)
class BatchGreen:
    """The stored `batch_green`: the last prefix tree of a batch that passed green, and when."""

    tree: str
    at: datetime


@dataclass(frozen=True)
class MemberNow:
    """What is true of a member now. The caller passes every member it knows, unfiltered, with
    `waits_on_human` from `landing.waits_on_human`: this module judges. `head` `None`: unread."""

    head: str | None
    waits_on_human: bool


@dataclass(frozen=True)
class InFlight:
    """A live batch: its record and how many of its members, from the first, have landed."""

    record: MergeBatch
    landed: int


BatchVerdict = Literal["pending", "green", "red", "cancelled"]
"""What the batch's one CI run says."""


@dataclass(frozen=True)
class RoundFacts:
    """What the round read about the stored batch: `master_tree` `None` is unread, `members` as in
    `in_flight`, `merge_ended` whether the batch's merge child has ended (waiting for a slot is not
    having ended) and `now` an instant with offset."""

    verdict: BatchVerdict
    key: bool
    master_tree: str | None
    members: Mapping[int, MemberNow]
    merge_ended: bool
    now: datetime


class BatchPatch(TypedDict, total=False):
    """What to write in one task document: each value is the mapping its parser reads, `None`
    clears the key and an absent key is left untouched."""

    merge_batch: dict[str, object] | None
    batch_spent: dict[str, object] | None
    batch_green: dict[str, object] | None


@dataclass(frozen=True)
class Merge:
    """`members`, the pending ones in order, may merge; `patches` by issue. It repeats every round
    while the batch lasts: it is not an order to launch a merge child."""

    members: tuple[BatchMember, ...]
    patches: Mapping[int, BatchPatch]


@dataclass(frozen=True)
class Dissolved:
    """The batch is over, for `cause`; `patches` by issue."""

    cause: BatchCause
    patches: Mapping[int, BatchPatch]


@dataclass(frozen=True)
class Running:
    """The batch goes on and nobody may merge yet; `patches` by issue."""

    patches: Mapping[int, BatchPatch]


@dataclass(frozen=True)
class ParentUnmerged:
    """A stacked task whose parent has not reached the upstream."""

    parent: int


BatchStack = ParentUnmerged | Literal["upstream", "unread"]
"""Where a member stands in a stack; `upstream`: not stacked, or the parent is already there."""


@dataclass(frozen=True)
class BatchFacts:
    """What the caller read of one member; `None` and `"unread"` are reads that failed.

    `decision` is given for every member, the Cabeza included (`landing_lane.lane_facts` does not
    set it for the Cabeza), through `landing_order.lane_decision_of`; `None` in backoff. If the
    refusal is exactly `stack_parent_unmerged`, the caller evaluates it again with `stack=None`;
    any other refusal gives `None`. `stack` must be read, never assumed."""

    head: str | None
    paths: frozenset[str] | None
    regeneration_unsettled: bool
    spent: BatchSpent | None
    decision: LaneDecision | None
    stack: BatchStack


@dataclass(frozen=True)
class Candidate:
    """A member of the row that survived the cheap exclusions; `parent`: its unmerged parent."""

    issue: int
    head: str
    parent: int | None


@dataclass(frozen=True)
class MergedTree:
    """The tree a merge gave."""

    tree: str


MergeResults = Mapping[tuple[tuple[int, ...], int], MergedTree | Literal["conflict", "unread"]]
"""The merges computed so far, keyed by `(issues already included, issue merged on them)`: a
result counts only for that exact prefix."""


@dataclass(frozen=True)
class Probe:
    """The next merge to compute: `issue`'s head on the base with `prefix` merged, in order."""

    prefix: tuple[int, ...]
    issue: int


@dataclass(frozen=True)
class Batch:
    """A composed batch: `prefix_trees[i]` is the tree with `members` 0..i merged on `base`."""

    base: Base
    members: tuple[BatchMember, ...]
    prefix_trees: tuple[str, ...]


def _is_sha(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def _is_text(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and value != ""


def _is_count(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_cause(value: object) -> TypeGuard[BatchCause]:
    return value in get_args(BatchCause)


def _parse_member(raw: object) -> BatchMember | None:
    if not isinstance(raw, Mapping) or set(raw) != {"issue", "head"}:
        return None
    issue, head = raw["issue"], raw["head"]
    return BatchMember(issue, head) if _is_count(issue) and _is_sha(head) else None


def parse_merge_batch(raw: object) -> MergeBatch | None:
    """The one parser of a stored `merge_batch`: exactly its keys (`run_id` and `green_at`
    optional), every one readable. Anything else is an absent record, never a partly trusted one."""
    if not isinstance(raw, Mapping) or set(raw) - _OPTIONAL_BATCH_KEYS != _BATCH_KEYS:
        return None
    batch_id, base, ci_ref, run_id = raw["id"], raw["base"], raw["ci_ref"], raw.get("run_id")
    runs, at = raw["runs"], parse_instant(raw["at"])
    listed, trees = raw["members"], raw["prefix_trees"]
    if not (_is_text(batch_id) and _is_text(ci_ref) and _is_count(runs) and at is not None):
        return None
    if run_id is not None and not _is_text(run_id):
        return None
    green_at = parse_instant(raw.get("green_at"))
    if raw.get("green_at") is not None and green_at is None:
        return None
    if not isinstance(base, Mapping) or set(base) != {"sha", "tree"}:
        return None
    sha, tree = base["sha"], base["tree"]
    if not (_is_sha(sha) and _is_sha(tree) and isinstance(listed, list)):
        return None
    members = tuple(m for m in map(_parse_member, listed) if m is not None)
    if len(members) != len(listed) or not 2 <= len(members) <= BATCH_MAX:
        return None
    if len({m.issue for m in members}) != len(members):
        return None
    if not isinstance(trees, list) or len(trees) != len(members):
        return None
    prefixes = tuple(t for t in trees if _is_sha(t))
    if len(prefixes) != len(trees) or len({tree, *prefixes}) != len(prefixes) + 1:
        return None
    base_read = Base(sha, tree)
    return MergeBatch(batch_id, base_read, members, prefixes, ci_ref, run_id, runs, at, green_at)


def serialize_merge_batch(record: MergeBatch) -> dict[str, object]:
    """`record` as `parse_merge_batch` reads it; an unset optional key is left out."""
    raw: dict[str, object] = {
        "id": record.id,
        "base": {"sha": record.base.sha, "tree": record.base.tree},
        "members": [{"issue": m.issue, "head": m.head} for m in record.members],
        "prefix_trees": list(record.prefix_trees),
        "ci_ref": record.ci_ref,
        "runs": record.runs,
        "at": record.at.isoformat(),
    }
    if record.run_id is not None:
        raw["run_id"] = record.run_id
    if record.green_at is not None:
        raw["green_at"] = record.green_at.isoformat()
    return raw


def parse_batch_spent(raw: object) -> BatchSpent | None:
    """The one parser of a stored `batch_spent`; anything unreadable is `None`."""
    if not isinstance(raw, Mapping) or set(raw) != {"head", "batch_id", "cause"}:
        return None
    head, batch_id, cause = raw["head"], raw["batch_id"], raw["cause"]
    if not (_is_sha(head) and _is_text(batch_id) and _is_cause(cause)):
        return None
    return BatchSpent(head, batch_id, cause)


def serialize_batch_spent(record: BatchSpent) -> dict[str, object]:
    """`record` as `parse_batch_spent` reads it."""
    return {"head": record.head, "batch_id": record.batch_id, "cause": record.cause}


def parse_batch_green(raw: object) -> BatchGreen | None:
    """The one parser of a stored `batch_green`; anything unreadable is `None`."""
    if not isinstance(raw, Mapping) or set(raw) != {"tree", "at"}:
        return None
    tree, at = raw["tree"], parse_instant(raw["at"])
    return BatchGreen(tree, at) if _is_sha(tree) and at is not None else None


def serialize_batch_green(record: BatchGreen) -> dict[str, object]:
    """`record` as `parse_batch_green` reads it."""
    return {"tree": record.tree, "at": record.at.isoformat()}


def latest_green_tree(records: Iterable[BatchGreen | None]) -> str | None:
    """The tree of the newest `batch_green` read, the `last_green_tree` of `health_for_compose`;
    `None` when none was read."""
    read = [r for r in records if r is not None]
    return max(read, key=lambda r: r.at).tree if read else None


def may_spend(used: int, unresolved: int, n: int) -> bool:
    """Whether one more batch CI run may start in a batch of `n`, with `used` runs spent and
    `unresolved` members that the fall back to singletons would still have to run: never more
    than N+1 runs."""
    return used + 1 + unresolved <= n + 1


def spent(record: BatchSpent | None, head: str, key: bool) -> bool:
    """Whether the pull request head `head` was already used up by a batch: the only reader of
    `batch_spent`. A new head is not spent."""
    return key and record is not None and record.head == head


def in_flight(
    record: MergeBatch | None,
    now_by_issue: Mapping[int, MemberNow],
    master_tree: str | None,
    key: bool,
) -> InFlight | None:
    """The batch still running, or `None`. `parse_merge_batch` is the only parser of
    `merge_batch`, and only functions of this module judge the record. Judged by tree, not
    by queue position: master's tree is the base's or that of a prefix short of the whole batch,
    which says how many landed, and every pending member keeps its head and waits on no human."""
    if not key or record is None or master_tree is None:
        return None
    covered = (record.base.tree, *record.prefix_trees[:-1])
    if master_tree not in covered:
        return None
    landed = covered.index(master_tree)
    for member in record.members[landed:]:
        now = now_by_issue.get(member.issue)
        if now is None or now.head != member.head or now.waits_on_human:
            return None
    return InFlight(record, landed)


def batch_covers(
    flight: InFlight | None,
    issue: int,
    head: str | None,
    master_tree: str | None,
    merged_tree: str | None,
) -> bool:
    """Whether the green batch run speaks for merging `issue` now: it is a member, at the head it
    entered with, master's tree is the prefix right before it and the merge gives the prefix that
    includes it. An unread value covers nothing. The deadline is `next_record`'s to judge."""
    if flight is None or flight.record.green_at is None:
        return False
    record = flight.record
    trees = (record.base.tree, *record.prefix_trees)
    return any(
        (member.issue, member.head, trees[p], trees[p + 1])
        == (issue, head, master_tree, merged_tree)
        for p, member in enumerate(record.members)
    )


def _dissolution(
    old: MergeBatch, cause: BatchCause, unlanded: Iterable[BatchMember]
) -> dict[int, BatchPatch]:
    """Clear the owner's record and, if a run was spent, mark the head `unlanded` entered with."""
    patches: dict[int, BatchPatch] = {old.members[0].issue: {"merge_batch": None}}
    if old.runs >= 1:
        for member in unlanded:
            used = BatchSpent(member.head, old.id, cause)
            patches.setdefault(member.issue, {})["batch_spent"] = serialize_batch_spent(used)
    return patches


def _is_stale(member: BatchMember, now: MemberNow | None) -> bool:
    """Gone, on another read head or waiting on a human; an unread head is not stale."""
    return now is None or now.waits_on_human or now.head not in (None, member.head)


def within_deadline(record: MergeBatch, now: datetime) -> bool:
    """Whether `record` has not run out: less than `CI_WAIT_MAX_S` since `green_at`, or since `at`
    while its run was not seen green."""
    return (now - (record.green_at or record.at)).total_seconds() < CI_WAIT_MAX_S


def stored_records(
    task_ids: Iterable[str], load: Callable[[str], Mapping[str, object] | None], key: bool
) -> tuple[MergeBatch, ...]:
    """The `merge_batch` records of `task_ids`, read through `load`, for a hold: an unreadable
    record or document is skipped. With the key off nothing is loaded."""
    if not key:
        return ()
    found = []
    for task_id in task_ids:
        try:
            document = load(task_id) or {}
        except (OSError, ValueError):
            continue
        record = parse_merge_batch(document.get("merge_batch"))
        if record is not None:
            found.append(record)
    return tuple(found)


def poller_may_launch(holds: Collection[int], issue: int, action: HeldAction) -> bool:
    """Whether the poller may launch `action` on `issue` while the members `holds` are in a batch.
    No merge goes, a member's or not, since it would move master. Landings and conflict lanes,
    which end in a push, stop only for members."""
    return not holds or (action != "merge" and issue not in holds)


def holds_slice(records: Iterable[MergeBatch], key: bool, now: datetime) -> bool:
    """Whether a slice of any task waits: the key is on and some stored record is within its
    deadline."""
    return key and any(within_deadline(record, now) for record in records)


def next_record(old: MergeBatch, facts: RoundFacts) -> Merge | Dissolved | Running:
    """What the round does with the stored batch `old`; the writer only applies the patches. The
    first rule that holds wins. Pending members are those after the ones master's tree shows as
    landed; when the tree shows nothing, those still in the facts."""
    if facts.master_tree is None:
        return Running({})
    owner = old.members[0].issue
    if facts.master_tree == old.prefix_trees[-1]:
        patches = _dissolution(old, "merged", ())
        if old.green_at is not None or facts.verdict == "green":
            green = BatchGreen(old.prefix_trees[-1], facts.now)
            patches[owner]["batch_green"] = serialize_batch_green(green)
        return Dissolved("merged", patches)
    covered = (old.base.tree, *old.prefix_trees[:-1])
    if facts.master_tree in covered:
        pending = old.members[covered.index(facts.master_tree) :]
        known = True
    else:
        pending = tuple(m for m in old.members if m.issue in facts.members)
        known = False
    cause: BatchCause | None = None
    if not facts.key:
        cause = "key_off"
    elif not known:
        cause = "master_moved"
    elif any(_is_stale(m, facts.members.get(m.issue)) for m in pending):
        cause = "stale_record"
    elif old.green_at is None and facts.verdict in ("red", "cancelled"):
        cause = facts.verdict
    elif old.green_at is not None and facts.merge_ended:
        cause = "merge_stopped"
    elif not within_deadline(old, facts.now):
        cause = "expired"
    if cause is not None:
        return Dissolved(cause, _dissolution(old, cause, pending))
    if old.green_at is None and facts.verdict != "green":
        return Running({})
    patches = {}
    if old.green_at is None:
        record = serialize_merge_batch(replace(old, green_at=facts.now))
        patches[owner] = BatchPatch(merge_batch=record)
    if any(facts.members[m.issue].head is None for m in pending):
        return Running(patches)
    return Merge(pending, patches)


def health_for_compose(
    health: MasterHealth | None,
    master_sha: str | None,
    master_tree: str | None,
    last_green_tree: str | None,
) -> bool:
    """Whether master counts as green for composing a batch: the only source of `compose`'s
    `master_green`. Green when the read health says so for the exact `master_sha`, or when master's
    tree is `last_green_tree`, the last prefix tree of a batch that passed green; never when
    health or the sha is unread, or health is red for that sha."""
    if health is None or master_sha is None:
        return False
    if health.state == "red" and health.red_sha == master_sha:
        return False
    if health.state == "green" and health.last_green == master_sha:
        return True
    return master_tree is not None and master_tree == last_green_tree


def _candidate(member: Member, facts: BatchFacts | None, key: bool) -> Candidate | None:
    """`member` as a candidate, `None` when something excludes it. `yielded_at` and `stack_held`
    do not: a stack is judged by the walk."""
    if (
        member.waits_on_human
        or member.not_ready
        or member.busy
        or member.live_pass
        or member.lane_open
        or member.account_paused
        or member.waits_on_ci
        or member.backed_off
        or member.not_candidate is not None
    ):
        return None
    if facts is None or facts.head is None or facts.paths is None:
        return None
    if facts.decision is None or facts.stack == "unread" or facts.regeneration_unsettled:
        return None
    if ci_untrusted(tuple(facts.paths)):
        return None
    if spent(facts.spent, facts.head, key):
        return None
    parent = facts.stack.parent if isinstance(facts.stack, ParentUnmerged) else None
    return Candidate(member.issue, facts.head, parent)


def candidates(
    order: Order, members: Iterable[Member], facts: Mapping[int, BatchFacts], key: bool
) -> tuple[Candidate, ...]:
    """The row a batch is walked along: the Cabeza, then the rest in queue order, not cut at
    `BATCH_MAX`. Empty when `key` is off or there is no Cabeza or it is excluded: a follower is
    never promoted."""
    by_issue = {m.issue: m for m in members}
    cabeza = by_issue.pop(order.head, None) if key and order.head is not None else None
    if cabeza is None:
        return ()
    first = _candidate(cabeza, facts.get(cabeza.issue), key)
    if first is None:
        return ()
    rest = (_candidate(m, facts.get(m.issue), key) for m in in_queue_order(by_issue.values()))
    return (first, *(c for c in rest if c is not None))


def _walk(
    row: Sequence[Candidate], base: Base, merged: MergeResults
) -> tuple[tuple[BatchMember, ...], tuple[str, ...], Probe | None]:
    """The members, their prefix trees and the merge still missing. Along `row`, the prefix grows
    by each member whose merge on it is a tree not seen yet and whose unmerged parent, if any, is
    in it. Stops at `BATCH_MAX`, at a merge not computed, or when the Cabeza is skipped."""
    members: list[BatchMember] = []
    trees: list[str] = []
    for candidate in row:
        if len(members) == BATCH_MAX:
            break
        included = tuple(m.issue for m in members)
        if candidate.parent is None or candidate.parent in included:
            result = merged.get((included, candidate.issue))
            if result is None:
                return (), (), Probe(included, candidate.issue)
            if isinstance(result, MergedTree) and result.tree not in (base.tree, *trees):
                members.append(BatchMember(candidate.issue, candidate.head))
                trees.append(result.tree)
                continue
        if not members:
            break
    return tuple(members), tuple(trees), None


def next_probe(row: Sequence[Candidate], base: Base | None, merged: MergeResults) -> Probe | None:
    """The next merge the caller must compute to compose `row`, `None` when none is left."""
    return None if base is None else _walk(row, base, merged)[2]


def compose(
    row: Sequence[Candidate], base: Base | None, merged: MergeResults, master_green: bool
) -> Batch | None:
    """The batch of `row`, or `None` (today's path): master not green (`master_green` comes from
    `health_for_compose`, never from another inference), base unread, a merge not computed or
    fewer than 2 members."""
    if not master_green or base is None:
        return None
    members, trees, pending = _walk(row, base, merged)
    if pending is not None or len(members) < 2:
        return None
    return Batch(base, members, trees)
