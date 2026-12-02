"""What the poller remembers between rounds of the conflict probes (GH-1229, part 1b-i).

A probe merges one pull request head with the master tip and says `True` (conflict), `False`
(clean) or `None` (could not read). `ConflictMemo` keeps that answer per `(pr_head, master)`
so a pair already read is not probed again, and picks at most `CONFLICT_PROBES_MAX` pairs a
round with a cursor that moves whatever the outcome, so one pair that never reads cannot
starve the rest. Pure: no I/O, no clock; a round is a counter the caller advances with
`next_round`, and every function returns a new memo.

Keys are exact text. Production passes full commit ids, as GitHub and `rev-parse` give them:
a short sha costs one extra probe, never a wrong answer. This module never uses
`rules.same_commit` or a prefix comparison, so lookup and `prune` share one equality.
`None` is never memoized as clean: `observe` is the only write and maps it to `Unread`.
Nothing in production calls this module yet (part 1b-ii writes the poller side)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace

UNREAD_TTL_ROUNDS = 5
CONFLICT_PROBES_MAX = 10


@dataclass(frozen=True)
class Clean:
    """The probe merged without conflict."""


@dataclass(frozen=True)
class Conflict:
    """The probe left unmerged paths."""


@dataclass(frozen=True)
class Unread:
    """The probe could not tell, at round `at_round`; it is due again after the TTL."""

    at_round: int


Entry = Clean | Conflict | Unread
Pair = tuple[str, str]


@dataclass(frozen=True)
class ConflictMemo:
    """`entries` by `(pr_head, master)`; `round` the counter `next_round` advances; `cursor` an
    issue NUMBER, never a position, so an issue that vanishes moves nobody."""

    round: int = 0
    entries: Mapping[Pair, Entry] = field(default_factory=dict)
    cursor: int = 0


def _check_id(sha: str) -> None:
    if not sha or sha != sha.strip():
        raise ValueError(f"a commit id is non-empty text without surrounding whitespace: {sha!r}")


def observe(memo: ConflictMemo, pair: Pair, result: bool | None) -> ConflictMemo:
    """The only write: `True` is a conflict, `False` clean, `None` unread at this round."""
    _check_id(pair[0])
    _check_id(pair[1])
    entry: Entry
    if result is None:
        entry = Unread(memo.round)
    elif result:
        entry = Conflict()
    else:
        entry = Clean()
    return replace(memo, entries={**memo.entries, pair: entry})


def prune(memo: ConflictMemo, master: str) -> ConflictMemo:
    """Drop every entry whose master is not exactly `master`."""
    return replace(memo, entries={pair: e for pair, e in memo.entries.items() if pair[1] == master})


def due(memo: ConflictMemo, pair: Pair) -> bool:
    """Whether the pair is to be probed: not in the memo, or unread with its TTL spent. A
    clean or conflicting pair never expires; only `prune` drops it."""
    entry = memo.entries.get(pair)
    if entry is None:
        return True
    return isinstance(entry, Unread) and memo.round - entry.at_round >= UNREAD_TTL_ROUNDS


def select(
    memo: ConflictMemo, heads: Mapping[int, str], master: str
) -> tuple[list[tuple[int, str]], ConflictMemo]:
    """The `(issue, head)` pairs to probe this round: those due with `master`, by issue number,
    starting strictly after the cursor and wrapping, at most `CONFLICT_PROBES_MAX`. The cursor
    becomes the last issue chosen whatever the probe says, and stays when none is due."""
    _check_id(master)
    for head in heads.values():
        _check_id(head)
    ready = sorted(number for number, head in heads.items() if due(memo, (head, master)))
    after = [n for n in ready if n > memo.cursor]
    before = [n for n in ready if n <= memo.cursor]
    chosen = (after + before)[:CONFLICT_PROBES_MAX]
    if not chosen:
        return [], memo
    return [(n, heads[n]) for n in chosen], replace(memo, cursor=chosen[-1])


def next_round(memo: ConflictMemo) -> ConflictMemo:
    """The memo one round later."""
    return replace(memo, round=memo.round + 1)
