"""What the poller remembers between rounds of the screens-due read (GH-1400).

For an empty `drawing_checks` record whose head moved, `rules.drawing_probe_wanted` asks for
one fact: how many screens the pull request head's own change owes
(`application.drawing_probe.screens_due_since`, an `int`, or `None` when it could not be
read). `DrawingMemo` keeps that answer per exact `(pr_head, master)` pair so a pair already
read is not read again while neither moves. An unread pair is never served as a count and is
due again after `UNREAD_TTL_ROUNDS`. Pure: no I/O, no clock; a round is a counter the caller
advances with `next_round`, and every function returns a new memo. Keys are exact text:
production passes full commit ids, and this module never compares by prefix."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace

UNREAD_TTL_ROUNDS = 5


@dataclass(frozen=True)
class Unread:
    """The read could not tell, at round `at_round`; it is due again after the TTL."""

    at_round: int


Entry = int | Unread
Pair = tuple[str, str]


@dataclass(frozen=True)
class DrawingMemo:
    """`entries` by `(pr_head, master)`; `round` the counter `next_round` advances."""

    round: int = 0
    entries: Mapping[Pair, Entry] = field(default_factory=dict)


def _check_id(sha: str) -> None:
    if not sha or sha != sha.strip():
        raise ValueError(f"a commit id is non-empty text without surrounding whitespace: {sha!r}")


def observe(memo: DrawingMemo, pair: Pair, value: int | None) -> DrawingMemo:
    """The only write: a count (the screens due) or `None`, unread at this round."""
    _check_id(pair[0])
    _check_id(pair[1])
    entry: Entry = Unread(memo.round) if value is None else value
    return replace(memo, entries={**memo.entries, pair: entry})


def served(memo: DrawingMemo, pair: Pair) -> int | None:
    """The count the memo holds for the exact pair; `None` for a pair that is absent or
    `Unread`, never a zero."""
    entry = memo.entries.get(pair)
    return None if entry is None or isinstance(entry, Unread) else entry


def due(memo: DrawingMemo, pair: Pair) -> bool:
    """Whether the pair is to be read: not in the memo, or unread with its TTL spent. A count
    never expires; only `prune` drops it."""
    entry = memo.entries.get(pair)
    if entry is None:
        return True
    return isinstance(entry, Unread) and memo.round - entry.at_round >= UNREAD_TTL_ROUNDS


def prune(memo: DrawingMemo, master: str) -> DrawingMemo:
    """Drop every entry whose master is not exactly `master`."""
    return replace(memo, entries={pair: e for pair, e in memo.entries.items() if pair[1] == master})


def next_round(memo: DrawingMemo) -> DrawingMemo:
    """The memo one round later."""
    return replace(memo, round=memo.round + 1)
