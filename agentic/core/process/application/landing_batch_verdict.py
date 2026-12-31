"""What the landing batch round reads before the registry lock (ADR-0121, GH-1690): the stored
record, master's tree and the one verdict of the batch's dispatched CI run.

It may use the network and writes no document. It reports facts: who dissolves a batch and why is
`domain/landing_batch`'s."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import assert_never

from agentic.shared.configuration import Configuration

from ..domain import ci
from ..domain.landing_batch import BatchVerdict, MergeBatch, parse_merge_batch
from ..domain.presubmit import CiDispatch
from .ports import BatchGit, LiveSnapshot, Ports


@dataclass(frozen=True)
class StoredBatch:
    """The `merge_batch` found in the corpus; `unreadable`: a possible owner did not load."""

    record: MergeBatch | None
    unreadable: bool


@dataclass(frozen=True)
class BatchRead:
    """What was read before the lock. `master_sha` and `master_tree` are both `None` when master
    was not read. `verdict` and `merge_ended` speak only for the record of `owner` and
    `record_id`. `ci_names` and `dispatch` are the stack's at `master_sha`."""

    master_sha: str | None
    master_tree: str | None
    owner: int | None
    record_id: str | None
    verdict: BatchVerdict
    merge_ended: bool
    key: bool
    unreadable_owner: bool
    ci_names: tuple[str, ...]
    dispatch: CiDispatch | None


def stored_batch(ports: Ports, snapshot: LiveSnapshot) -> StoredBatch:
    """The first record by task id, closed documents included. A value `parse_merge_batch`
    rejects is an absent record."""
    found: MergeBatch | None = None
    unreadable = False
    for task_id in snapshot.ids_with("merge_batch"):
        try:
            loaded = ports.documents.load(task_id) or {}
        except (OSError, ValueError):
            unreadable = True
            continue
        found = found or parse_merge_batch(loaded.get("merge_batch"))
    return StoredBatch(found, unreadable)


def _master(ports: Ports, git: BatchGit) -> tuple[str, str] | None:
    """Master's sha and tree from this call's own fetch, `None` when unread. A failed fetch can
    still answer a local sha, so `ref` is checked beside `fetch_failed`."""
    tip = ports.workspace.upstream()
    if tip.sha is None or tip.fetch_failed or tip.ref == "HEAD":
        return None
    tree = git.tree_of(tip.sha)
    if tree is None:
        git.fetch_commit(tip.sha)
        tree = git.tree_of(tip.sha)
    return None if tree is None else (tip.sha, tree)


def _declared_ci(ports: Ports, revision: str) -> tuple[tuple[str, ...], CiDispatch | None]:
    """The `ci` names and `ci_dispatch` of `revision`; both empty when the stack is unreadable."""
    try:
        return ports.stack.ci(revision), ports.stack.ci_dispatch(revision)
    except ValueError:
        return (), None


def _verdict(
    ports: Ports,
    cfg: Configuration,
    record: MergeBatch,
    names: tuple[str, ...],
    dispatch: CiDispatch | None,
) -> BatchVerdict:
    """One read of the batch's run. An unreadable listing is pending until the record expires."""
    # First: `ci.dispatch_verdict` with no names calls a completed run green.
    if not names or dispatch is None:
        return "pending"
    since = (record.at - timedelta(seconds=ci.CI_DISPATCH_SKEW_S)).astimezone(UTC)
    runs = ports.tracker.dispatched_ci(dispatch.workflow, since.strftime("%Y-%m-%dT%H:%M:%SZ"))
    if isinstance(runs, ci.CiUnreadable):
        return "pending"
    elapsed = (datetime.fromisoformat(ports.now()) - record.at).total_seconds()
    judged = ci.dispatch_verdict(
        runs, record.id, names, elapsed, cfg.ci_start_grace_s, cfg.check_timeout_s
    )
    match judged.state:
        case "waiting":
            return "pending"
        case "green":
            return "green"
        case "red":
            return "red"
        case "cancelled" | "timed_out" | "unreachable":
            return "cancelled"
        case _ as unreachable:
            assert_never(unreachable)


def read_batch(
    *,
    ports: Ports,
    git: BatchGit,
    cfg: Configuration,
    snapshot: LiveSnapshot,
    key: bool,
    dry: bool,
    ended_owners: Collection[int],
) -> BatchRead:
    """See `landing_batch_round.read`."""
    stored = stored_batch(ports, snapshot)
    record = stored.record
    owner = None if record is None else record.members[0].issue
    master = None if record is None and not key else _master(ports, git)
    names, dispatch = ((), None) if master is None else _declared_ci(ports, master[0])
    verdict: BatchVerdict = "pending"
    if master is not None and record is not None and record.green_at is None and not dry:
        verdict = _verdict(ports, cfg, record, names, dispatch)
    return BatchRead(
        master_sha=None if master is None else master[0],
        master_tree=None if master is None else master[1],
        owner=owner,
        record_id=None if record is None else record.id,
        verdict=verdict,
        merge_ended=owner in ended_owners,
        key=key,
        unreadable_owner=stored.unreadable,
        ci_names=names,
        dispatch=dispatch,
    )
