"""What the poller remembers of the pull requests it read, validated against the round's
listing of open pull requests (GH-1322). Pure: no I/O, no clock; a round is a counter the caller
advances with `advanced`, and the memo lives in the poller's process only (like `ConflictMemo`).

An entry is keyed by the exact reference (the URL a document stores) and holds only what depends
on the pull request's head: `state`, `created_at`, `merged_at`, `merge_commit`, `head_oid` and
`commits`, with the `updated_at` the listing row had when it was stored and the round it was read
in. It never holds `mergeable` nor `base_oid`: GitHub computes both lazily and moves them without
touching `updated_at`, so `served` takes them from the listing row of the same round, never from
the past.

`served` answers a full `PullRequest`, or `None`, which means "read live"; a failed or unserved
read is never absent, never a closed pull request:

- OPEN is served only from a row of the round's listing with the same URL, the same `updated_at`
  and the same `head_oid` as the entry; with no listing (cut or unreadable), no such row or any
  other row, it is read live.
- MERGED is served with no age bound while the listing is complete and names no such pull
  request. CLOSED is served under the same condition, and only for `CLOSED_TTL_ROUNDS` rounds.
- A row names a reference by its URL or by its number; a row that names it drops its terminal
  entry (the pull request was reopened). A reference whose number cannot be parsed is never
  stored nor served.

`store` records a read the caller made live: never a failed read (`None`), and never an OPEN read
whose `head_oid` differs from the row's (a push between the listing and the read).

Three declared differences from reading every pull request live (the Spanish docs of #1343 take
them from here):

1. A CLOSED pull request reopened between the listing read and `assess_merge` is judged closed
   for less than one round: the next round's listing names it and drops the entry.
2. A CLOSED pull request reopened and merged without any listing ever seeing it open is judged
   closed for at most `CLOSED_TTL_ROUNDS` rounds, then read live.
3. A push between the listing read and `assess_merge` gives that round's decision the old
   `head_oid` and the old `mergeable`. It is safe: the merge verb reads the pull request live
   again (merge.py:244) and `Tracker.merge` is pinned to the `head_oid` the decision saw, so
   nothing merges on a head it has not seen live, and the next round agrees with a live read."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

from .task import PullRequest, PullRequestCommit
from .tracker_refs import pull_request_number

CLOSED_TTL_ROUNDS = 10


class ListingRow(Protocol):
    """The part of one open pull request's row that the memo reads."""

    @property
    def number(self) -> int: ...

    @property
    def url(self) -> str: ...

    @property
    def updated_at(self) -> str: ...

    @property
    def head_oid(self) -> str: ...

    @property
    def mergeable(self) -> Literal["MERGEABLE", "CONFLICTING", "UNKNOWN"] | None: ...

    @property
    def base_oid(self) -> str: ...


class Listing(Protocol):
    """A complete listing of the open pull requests; an unreadable one is `None`, never this."""

    @property
    def rows(self) -> Sequence[ListingRow]: ...


@dataclass(frozen=True)
class Entry:
    """One remembered read: the head-dependent fields of `PullRequest` and when they were read.
    `updated_at` is the row's, `None` for a terminal read, which no row backs."""

    updated_at: str | None
    at_round: int
    state: Literal["OPEN", "MERGED", "CLOSED"]
    created_at: str
    merged_at: str | None
    merge_commit: str | None
    head_oid: str | None
    commits: tuple[PullRequestCommit, ...]


@dataclass
class PullMemo:
    """`entries` by exact reference; `round` the counter `advanced` moves once per poller round."""

    round: int = 0
    entries: dict[str, Entry] = field(default_factory=dict)


def advanced(memo: PullMemo) -> None:
    """One round later; called once per `run_once`, a held round included."""
    memo.round += 1


def _number(reference: str) -> int | None:
    try:
        return pull_request_number(reference)
    except ValueError:
        return None


def row_of(listing: Listing | None, reference: str) -> ListingRow | None:
    """The row of `listing` whose URL is exactly `reference`, `None` when none or no listing."""
    if listing is None:
        return None
    return next((row for row in listing.rows if row.url == reference), None)


def _names(listing: Listing, reference: str, number: int) -> bool:
    return any(row.url == reference or row.number == number for row in listing.rows)


def served(memo: PullMemo, reference: str, listing: Listing | None) -> PullRequest | None:
    """The pull request at `reference` from the memo, or `None` to read it live. See the module
    docstring for the rules. A terminal entry that the listing names is dropped here."""
    entry = memo.entries.get(reference)
    number = _number(reference)
    if entry is None or number is None or listing is None:
        return None
    if entry.state == "OPEN":
        row = row_of(listing, reference)
        if row is None or row.updated_at != entry.updated_at or row.head_oid != entry.head_oid:
            return None
        return _pull_request(entry, row.mergeable, row.base_oid)
    if _names(listing, reference, number):
        del memo.entries[reference]  # reopened: whatever it was, it is not terminal now
        return None
    if entry.state == "CLOSED" and memo.round - entry.at_round >= CLOSED_TTL_ROUNDS:
        return None
    return _pull_request(entry, None, None)


def _pull_request(
    entry: Entry,
    mergeable: Literal["MERGEABLE", "CONFLICTING", "UNKNOWN"] | None,
    base_oid: str | None,
) -> PullRequest:
    return PullRequest(
        state=entry.state,
        created_at=entry.created_at,
        merged_at=entry.merged_at,
        commits=entry.commits,
        merge_commit=entry.merge_commit,
        head_oid=entry.head_oid,
        mergeable=mergeable,
        base_oid=base_oid,
    )


def store(
    memo: PullMemo, reference: str, live: PullRequest | None, row: ListingRow | None
) -> None:
    """Records a live read of `reference`. `row` is the round's listing row of that URL, `None`
    when there is none. Nothing is stored for a failed read (`None`), for a reference that does
    not parse, or for an OPEN read without a row or whose `head_oid` is not the row's."""
    if live is None or _number(reference) is None:
        return
    if live.state == "OPEN":
        if row is None or live.head_oid is None or live.head_oid != row.head_oid:
            return
        updated_at: str | None = row.updated_at
    else:
        updated_at = None
    memo.entries[reference] = Entry(
        updated_at=updated_at,
        at_round=memo.round,
        state=live.state,
        created_at=live.created_at,
        merged_at=live.merged_at,
        merge_commit=live.merge_commit,
        head_oid=live.head_oid,
        commits=live.commits,
    )


def prune(memo: PullMemo, seen: Iterable[str]) -> None:
    """Keeps only the references seen in the round."""
    keep = set(seen)
    memo.entries = {ref: entry for ref, entry in memo.entries.items() if ref in keep}
