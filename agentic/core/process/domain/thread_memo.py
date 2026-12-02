"""The memo of issue threads (GH-1212): the comments of a `ready_for_review` task are kept
across poller rounds under the issue's `updatedAt` stamp, so a thread is read again only when
that stamp moved.

Pure: no IO and no clock; `store` takes the read's instant as a parameter. Generic over the
comment, so the domain never imports the application's `IssueComment`. Only `store` writes a
`ThreadMemo` and only `served` reads it; neither hands out the stored object (a tuple goes in,
a tuple comes out, and the caller copies it to a list).

The stamp must be the `updatedAt` read BEFORE the thread read it labels, the round's queue read:
a comment posted after the queue read moves `updatedAt` past the stored stamp, so the next round
misses. A stamp read after the thread could label a read that predates a later change.

Two limits are known. The comparison mixes GitHub's clock (the stamp) with this machine's
(`read_at`); the 60 s margin, and a stamp later than `read_at` never being stored, are the only
guard against skew. And an edited or deleted comment may not move `updatedAt`: a deleted
`Escalated:` fails safe (the task stays refused); a stale `Decision:` line can only delay a hold
until the stamp next changes, it never merges early. Any doubt means read."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .instant import parse_instant

# A stamp this close to the read may still move for a comment GitHub is yet to count.
SETTLE = timedelta(seconds=60)


@dataclass
class ThreadMemo[T]:
    """The threads kept by issue number, as `(stamp, comments)`, for the life of the poller
    process. Written only by `store`, read only by `served`."""

    _reads: dict[int, tuple[str, tuple[T, ...]]] = field(
        default_factory=dict[int, tuple[str, tuple[T, ...]]]
    )


def store[T](
    memo: ThreadMemo[T], number: int, stamp: str, comments: list[T], read_at: datetime
) -> None:
    """Keep a complete read of `number`'s thread under `stamp`, only when `stamp` is non-empty,
    an aware ISO-8601 instant, and at least `SETTLE` older than `read_at`. Anything else
    (empty, unreadable, too recent, later than `read_at`) stores nothing and never raises;
    the entry already kept, if any, stays as it was. The comments are copied into a tuple."""
    stamped = parse_instant(stamp)
    if stamped is None or read_at.tzinfo is None:
        return
    if read_at - stamped < SETTLE:
        return
    memo._reads[number] = (stamp, tuple(comments))


def served[T](memo: ThreadMemo[T], number: int, stamp: str) -> tuple[T, ...] | None:
    """The kept comments of `number` when `stamp` is non-empty and exactly the stored one, else
    `None`: a different stamp means the thread may have changed, so it is read."""
    if not stamp:
        return None
    kept = memo._reads.get(number)
    if kept is None or kept[0] != stamp:
        return None
    return kept[1]
