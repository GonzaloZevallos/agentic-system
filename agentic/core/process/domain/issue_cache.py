"""The issue-read cache's policy and codec (GH-1239): pure, no IO and no clock.

Only OPEN issues are cached, so an entry holds no state: a CLOSED can never come from the file.
`served` and `rejudge_due` are the only places that decide whether a cached read is used.
`labels` and `body_blocked_by` (the numbers parsed off the issue body, never its text) are
covered by the `updatedAt` stamp; `blocked_by` (the native dependency) only by the staggered TTL,
so a launch is never decided on a cached `blocked_by` (see `rejudge_due`).
Any change to `IssueCacheEntry` bumps `ISSUE_CACHE_VERSION`."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Protocol

ISSUE_CACHE_VERSION: Final = 2
ISSUE_CACHE_TTL: Final = timedelta(minutes=30)

_TOP_KEYS: Final = frozenset({"version", "entries"})
_ENTRY_KEYS: Final = frozenset(
    {"number", "updated_at", "blocked_by", "labels", "body_blocked_by", "read_at"}
)


@dataclass(frozen=True)
class IssueCacheEntry:
    """What one OPEN issue read said, stamped with its `updatedAt` and when it was read
    (`read_at`, aware UTC)."""

    number: int
    updated_at: str
    blocked_by: tuple[int, ...] | None
    labels: tuple[str, ...] | None
    body_blocked_by: tuple[int, ...] | None
    read_at: datetime


class CachedRead(Protocol):
    """The facts of a read that `entry_of` keeps; the application's `IssueState` has them. A
    protocol, so the domain does not import the application."""

    @property
    def state(self) -> str: ...

    @property
    def blocked_by(self) -> tuple[int, ...] | None: ...

    @property
    def labels(self) -> tuple[str, ...] | None: ...

    @property
    def body_blocked_by(self) -> tuple[int, ...] | None: ...


def ttl_for(number: int) -> timedelta:
    """The issue's own TTL: 30 minutes less `number % 10` minutes, so the entries of a round
    do not all expire in the same round."""
    return ISSUE_CACHE_TTL - timedelta(minutes=number % 10)


def served(entry: IssueCacheEntry, stamp: str, now: datetime) -> bool:
    """True only if `stamp` is non-empty, equals the entry's and the entry is younger than the
    issue's TTL. A `read_at` in the future is a miss. It never looks at `blocked_by`."""
    if not stamp or stamp != entry.updated_at:
        return False
    return timedelta(0) <= now - entry.read_at < ttl_for(entry.number)


def entry_of(number: int, stamp: str, read: CachedRead, now: datetime) -> IssueCacheEntry | None:
    """The entry to keep for `read`; `None` for an empty stamp or a read that is not OPEN."""
    if not stamp or read.state != "OPEN":
        return None
    return IssueCacheEntry(
        number, stamp, read.blocked_by, read.labels, read.body_blocked_by, now
    )


def pruned(
    entries: Mapping[int, IssueCacheEntry], keep: Collection[int]
) -> dict[int, IssueCacheEntry]:
    """The entries whose number is in `keep`."""
    return {number: entry for number, entry in entries.items() if number in keep}


def rejudge_due(served: bool, held: bool) -> bool:
    """True when a cached read was served and the candidate is not held: the hook part 3 uses
    to re-judge a launch or retake candidate live from the undecorated ports, so no launch is
    decided on a cached `blocked_by` (covered only by the TTL; `labels` by the stamp)."""
    return served and not held


def encode(entries: Mapping[int, IssueCacheEntry]) -> dict[str, Any]:
    """The JSON-ready form of `entries`, with `read_at` as an ISO instant at +00:00."""
    return {
        "version": ISSUE_CACHE_VERSION,
        "entries": [
            {
                "number": entry.number,
                "updated_at": entry.updated_at,
                "blocked_by": None if entry.blocked_by is None else list(entry.blocked_by),
                "labels": None if entry.labels is None else list(entry.labels),
                "body_blocked_by": (
                    None if entry.body_blocked_by is None else list(entry.body_blocked_by)
                ),
                "read_at": entry.read_at.astimezone(UTC).isoformat(),
            }
            for entry in entries.values()
        ],
    }


def decode(raw: object) -> dict[int, IssueCacheEntry]:
    """The entries of a decoded JSON value. A value that is not exactly `{version, entries}`
    with the current version is empty as a whole; a bad entry is dropped alone. Never raises."""
    if not isinstance(raw, dict) or set(raw) != _TOP_KEYS:
        return {}
    version, items = raw["version"], raw["entries"]
    if not _is_int(version) or version != ISSUE_CACHE_VERSION or not isinstance(items, list):
        return {}
    entries: dict[int, IssueCacheEntry] = {}
    for item in items:
        entry = _entry(item)
        if entry is not None:
            entries[entry.number] = entry
    return entries


def _entry(raw: object) -> IssueCacheEntry | None:
    if not isinstance(raw, dict) or set(raw) != _ENTRY_KEYS:
        return None
    number, stamp = raw["number"], raw["updated_at"]
    if not _is_int(number) or number <= 0 or not isinstance(stamp, str) or not stamp:
        return None
    blocked_by, labels = raw["blocked_by"], raw["labels"]
    body_blocked_by = raw["body_blocked_by"]
    if not _int_list_or_none(blocked_by) or not _int_list_or_none(body_blocked_by):
        return None
    if labels is not None and not (
        isinstance(labels, list) and all(isinstance(item, str) for item in labels)
    ):
        return None
    read_at = _instant(raw["read_at"])
    if read_at is None:
        return None
    return IssueCacheEntry(
        number,
        stamp,
        None if blocked_by is None else tuple(blocked_by),
        None if labels is None else tuple(labels),
        None if body_blocked_by is None else tuple(body_blocked_by),
        read_at,
    )


def _int_list_or_none(value: object) -> bool:
    return value is None or (isinstance(value, list) and all(_is_int(item) for item in value))


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _instant(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.utcoffset() != timedelta(0):
        return None
    return parsed.astimezone(UTC)
