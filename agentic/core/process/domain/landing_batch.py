"""Landing batches: 2 to `BATCH_MAX` approved pull requests that land in queue order on one shared
CI run over their cumulative merge. The only place that says who is in a batch, in which order and
when it dissolves. Pure: no clock, disk, git or env reads; the caller reads the facts.

The Cabeza is `Order.head`; prefix k is the base with the first k members merged on it, in order.

Composing is a loop. `candidates` applies the cheap exclusions and gives the row; `next_probe`
names the next merge to compute (an exact prefix and an issue); the caller runs that git merge,
stores the result under `(prefix, issue)` and asks again until `None`; `compose` then builds the
batch. A fact that could not be read excludes its member or yields no batch.

Two records live in task documents: `merge_batch`, in the document of the batch's original first
member (`members[0]`), where it stays even once that member has merged, and `batch_spent`, in a
member's own document. `in_flight` and `spent` are their only readers; `key` is the stack switch
`merge_batch`, and with it off there is no batch and nothing is spent.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import TypeGuard

from .instant import parse_instant
from .merge_trust import MasterHealth

BATCH_MAX = 4
"""The most members of a batch, the Cabeza included: the only batch size constant."""

_SHA = re.compile(r"[0-9a-f]{40}")
_BATCH_KEYS = frozenset({"id", "base", "members", "prefix_trees", "ci_ref", "runs", "at"})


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
    them and `base.tree` are pairwise distinct. `runs` counts the CI runs spent."""

    id: str
    base: Base
    members: tuple[BatchMember, ...]
    prefix_trees: tuple[str, ...]
    ci_ref: str
    run_id: str | None
    runs: int
    at: datetime


@dataclass(frozen=True)
class BatchSpent:
    """The stored `batch_spent` of a member: a batch already used up this pull request head."""

    head: str
    batch_id: str
    cause: str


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


def _is_sha(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def _is_text(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and value != ""


def _is_count(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _parse_member(raw: object) -> BatchMember | None:
    if not isinstance(raw, Mapping) or set(raw) != {"issue", "head"}:
        return None
    issue, head = raw["issue"], raw["head"]
    return BatchMember(issue, head) if _is_count(issue) and _is_sha(head) else None


def parse_merge_batch(raw: object) -> MergeBatch | None:
    """The one parser of a stored `merge_batch`: exactly its keys (`run_id` optional), every one
    readable. Anything else is an absent record, never a partly trusted one."""
    if not isinstance(raw, Mapping) or set(raw) - {"run_id"} != _BATCH_KEYS:
        return None
    batch_id, base, ci_ref, run_id = raw["id"], raw["base"], raw["ci_ref"], raw.get("run_id")
    runs, at = raw["runs"], parse_instant(raw["at"])
    listed, trees = raw["members"], raw["prefix_trees"]
    if not (_is_text(batch_id) and _is_text(ci_ref) and _is_count(runs) and at is not None):
        return None
    if run_id is not None and not _is_text(run_id):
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
    return MergeBatch(batch_id, Base(sha, tree), members, prefixes, ci_ref, run_id, runs, at)


def parse_batch_spent(raw: object) -> BatchSpent | None:
    """The one parser of a stored `batch_spent`; anything unreadable is `None`."""
    if not isinstance(raw, Mapping) or set(raw) != {"head", "batch_id", "cause"}:
        return None
    head, batch_id, cause = raw["head"], raw["batch_id"], raw["cause"]
    if not (_is_sha(head) and _is_text(batch_id) and _is_text(cause)):
        return None
    return BatchSpent(head, batch_id, cause)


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
    """The batch still running, or `None`: the only reader of `merge_batch`. Judged by tree, not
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
