"""What to do with the branch `agentic/playbook` before a reflection (ADR-0043). Pure: no I/O,
no clock. The caller gathers the facts, these tables decide, and every `Stop` carries a reason
it can print.

The default branch is known only when `upstream()` answered `ref != "HEAD"`, with a sha, and
`fetch_failed` is false; otherwise the sha is only a stand-in called HEAD. The start point is
that sha either way. A `Containment` of `unknown` means the fact could not be read or fetched:
it is never read as `no`. A row reads its fact only when it is reached, and a row that needs
the unread head of a finished pull request answers `needs_head`.

Two things the caller must do:

- Fetch a sha before testing its ancestry: `is_ancestor` returns `False` for a missing object.
- Compute the facts of `remote_verdict` and `delivery` after `local_verdict`'s answer has been
  acted on: they take the local tip as it is once the branch has moved."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Literal

from . import playbook_candidates as pc
from .ci import Containment

# The branch's newest pull request: `finished` is merged or closed, `never` there was none,
# `unknown` it cannot be determined.
PullState = Literal["open", "never", "finished", "unknown"]
LocalAction = Literal["fast_forward", "keep", "replace", "keep_and_deliver", "needs_head"]
RemoteAction = Literal["push", "fast_forward_then_push", "merge_then_push", "needs_head"]


@dataclass(frozen=True)
class Stop:
    """Do nothing to the branch; `reason` names the fact that stops the run."""

    reason: str


@dataclass(frozen=True)
class Lease:
    """Push with a lease on exactly `sha`: what the remote holds there is disposable."""

    sha: str


@dataclass(frozen=True)
class HeadUnreadable:
    """The finished pull request's head could not be read or fetched."""


@dataclass(frozen=True)
class HeadFacts:
    """The finished pull request's head, for `local_verdict`: whether the tip is in it, and
    whether the merge base of the tip and it is in the start point."""

    tip_in_head: Containment
    base_in_start: Containment


@dataclass(frozen=True)
class Delivery:
    """Whether to push the branch, and what to do with its pull request."""

    push: bool
    pull_request: Literal["open", "update_body", "nothing"]


_NO_PULL = Stop("the branch's pull request cannot be determined")
_NO_HEAD = Stop("the finished pull request's head cannot be read or fetched")


def _default_known(ref: str, sha: str | None, fetch_failed: bool) -> bool:
    return ref != "HEAD" and bool(sha) and not fetch_failed


def local_verdict(
    *,
    tip: str,
    ref: str,
    sha: str | None,
    fetch_failed: bool,
    tip_in_start: Containment,
    pull: PullState,
    head: HeadFacts | HeadUnreadable | None,
) -> LocalAction | Stop:
    """Tables 1 and 1b: what to do with the local branch at `tip`. `ref`, `sha` and
    `fetch_failed` are `upstream()`'s answer; `tip_in_start` is whether the tip is in `sha`;
    `head` is `None` while it has not been read.

    Default known (table 1), the first row that applies:

    1. the tip in default: `fast_forward`, whatever the pull request;
    2. the pull request cannot be determined, or its head is needed and unreadable: stop;
    3. open, or never one: `keep`;
    4. finished, the tip in its head: `replace`;
    5. finished, the merge base of tip and head not in default: `replace`;
    6. finished, that merge base in default: `keep_and_deliver`.

    Default unknown (table 1b): an undetermined pull request stops, an open or absent one
    keeps, and for a finished one, the first row that applies:

    1. the fetch failed, or there is no sha to start a replacement from: stop;
    2. its head unread: `needs_head`; unreadable: stop;
    3. the tip equals HEAD: `keep`;
    4. the tip in its head: `replace`;
    5. the tip in HEAD: `replace`;
    6. the merge base of tip and head not in HEAD: `replace`;
    7. that merge base in HEAD: `keep_and_deliver`."""
    known = _default_known(ref, sha, fetch_failed)
    if known:
        if tip == sha or tip_in_start == "yes":
            return "fast_forward"
        if tip_in_start == "unknown":
            return Stop("it cannot be told whether the branch tip is in the default branch")
    if pull == "unknown":
        return _NO_PULL
    if pull != "finished":
        return "keep"
    if not known:
        if fetch_failed:
            return Stop("the fetch of the upstream failed")
        if not sha:
            return Stop("the upstream has no sha to start a replacement from")
    if head is None:
        return "needs_head"
    if isinstance(head, HeadUnreadable):
        return _NO_HEAD
    if not known and tip == sha:
        return "keep"
    if head.tip_in_head == "yes":
        return "replace"
    if head.tip_in_head == "unknown":
        return Stop("it cannot be told whether the branch tip is in the pull request's head")
    if not known:
        if tip_in_start == "yes":
            return "replace"
        if tip_in_start == "unknown":
            return Stop("it cannot be told whether the branch tip is in HEAD")
    if head.base_in_start == "no":
        return "replace"
    if head.base_in_start == "unknown":
        return Stop(
            "it cannot be told whether the merge base of tip and head is in the start point"
        )
    return "keep_and_deliver"


def remote_verdict(
    *,
    remote: str | None,
    ref: str,
    sha: str | None,
    fetch_failed: bool,
    remote_in_tip: Containment,
    remote_in_default: Containment,
    tip_in_remote: Containment,
    pull: PullState,
    remote_in_head: Containment | HeadUnreadable | None,
) -> RemoteAction | Lease | Stop:
    """Table 2: what to do with the remote tip `remote`, `None` when the remote has no such
    branch. `remote_in_tip` is whether it is in the local tip, `tip_in_remote` the reverse,
    and `remote_in_head` whether it is in the finished pull request's head. The first row that
    applies:

    1. absent, or in the local tip: `push`;
    2. it cannot be fetched: stop;
    3. in default (only when default is known) or in the finished pull request's head: a
       `Lease` on it. Any `yes` gives the lease; else an unread head is asked for; else an
       `unknown` or an unreadable head stops;
    4. ahead of the tip, pull request open: `fast_forward_then_push`;
    5. diverged, pull request open: `merge_then_push`;
    6. ahead or diverged, no open pull request: stop."""
    if remote is None or remote_in_tip == "yes":
        return "push"
    if remote_in_tip == "unknown":
        return Stop("the remote tip of the branch cannot be fetched or compared")
    in_default = remote_in_default if _default_known(ref, sha, fetch_failed) else "no"
    if in_default == "yes":
        return Lease(remote)
    in_head = remote_in_head if pull == "finished" else "no"
    if in_head == "yes":
        return Lease(remote)
    if in_head is None:
        return "needs_head"
    if in_default == "unknown":
        return Stop("it cannot be told whether the remote tip is in the default branch")
    if isinstance(in_head, HeadUnreadable):
        return _NO_HEAD
    if in_head == "unknown":
        return Stop("it cannot be told whether the remote tip is in the pull request's head")
    if pull == "unknown":
        return _NO_PULL
    if pull != "open":
        return Stop("the remote branch holds commits and it has no open pull request")
    if tip_in_remote == "unknown":
        return Stop("it cannot be told whether the remote tip is ahead of the local tip")
    return "fast_forward_then_push" if tip_in_remote == "yes" else "merge_then_push"


def delivery(
    *,
    tip: str,
    remote: str | None,
    pull: PullState,
    sha: str | None,
    tip_in_start: Containment,
) -> Delivery | Stop:
    """Table 3: whether to push the local tip and what to do with the pull request.
    `tip_in_start` is whether the tip is in the start point `sha`; with no `sha` it counts as
    not contained. It never chooses the lease: that is `remote_verdict`'s, and a `Stop` from
    it wins over this answer.

    | facts                                  | push | pull request |
    |----------------------------------------|------|--------------|
    | open, tips differ                      | yes  | update_body  |
    | open, tips equal                       | no   | nothing      |
    | not open, contained                    | no   | nothing      |
    | not open, not contained, tips differ   | yes  | open         |
    | not open, not contained, tips equal    | no   | open         |

    An undetermined pull request stops."""
    if pull == "unknown":
        return _NO_PULL
    differ = remote != tip
    if pull == "open":
        return Delivery(differ, "update_body" if differ else "nothing")
    contained = tip_in_start if sha else "no"
    if contained == "yes":
        return Delivery(False, "nothing")
    if contained == "unknown":
        return Stop("it cannot be told whether the branch tip is in the start point")
    return Delivery(differ, "open")


def rebuild_ledger(
    *,
    new_tip: pc.Ledger,
    finished_head: pc.Ledger,
    main_head: pc.Ledger,
    candidates: Sequence[pc.Candidate],
    archived: pc.Ledger,
) -> tuple[pc.Ledger, tuple[str, ...]]:
    """The ledger to write after a replacement, and the keys it omits.

    The base is what the published sources say (`merge_ledgers`: the new tip, the finished
    pull request's head, the main HEAD, then the PR blocks). From the archived local
    branch's ledger, per key:

    1. in a published ledger and done in the base: the base wins;
    2. known only from a PR block: a done local entry is taken whole;
    3. local waiting for a retry and not done in the base: carried with its cost and
       attempts, but the base's `decisions` and `applied`, so that a decision read only on
       the archived branch is read again;
    4. anything else is not carried.

    Omitted: done locally and not done in the result, or more decisions read locally than the
    result records. A carried waiting key can also be omitted. The counters and `started_at`
    are the base's."""
    published = (new_tip, finished_head, main_head)
    base = pc.merge_ledgers(published, candidates)
    in_files = {pc.normal_key(key) for source in published for key in source.tasks}
    local = {pc.normal_key(key): entry for key, entry in archived.tasks.items()}
    tasks = dict(base.tasks)
    for key, entry in local.items():
        held = tasks.get(key)
        if held is not None and key not in in_files:
            if not entry.waits_retry:
                tasks[key] = entry
        elif entry.waits_retry and (held is None or held.waits_retry):
            seen = held or pc.Entry()
            tasks[key] = replace(entry, decisions=seen.decisions, applied=seen.applied)
    result = replace(base, tasks=tasks)
    done, read = result.done_keys, result.decisions_read
    omitted = tuple(
        key
        for key, entry in local.items()
        if (not entry.waits_retry and key not in done) or entry.decisions > read.get(key, 0)
    )
    return result, omitted


def keys_still_due(batch: Sequence[tuple[str, int]], ledger: pc.Ledger) -> list[str]:
    """The keys of `batch`, pairs of `(key, decision count of its document)`, that the synced
    `ledger` leaves to reflect, as passed and in order. A review key drops when it is done; a
    decision key only when it is done and the ledger read at least that many decisions."""
    done, read = ledger.done_keys, ledger.decisions_read
    due: list[str] = []
    for key, decisions in batch:
        normal = pc.normal_key(key)
        gate = pc.split_key(key)[1]
        if normal not in done or (gate == "decision" and read[normal] < decisions):
            due.append(key)
    return due
