"""The mechanical resolution of a conflict confined to the generated docs (GH-1229, part 2a).

`regenerate` re-probes the exact `(head, upstream)` pair with `Workspace.merge_conflicts` and
decides from that probe alone, never from a recorded conflict. A conflict whose every path is
owned by the product's `docs` block (`regenerable`) is settled with no role: the upstream is
merged in the landing checkout, the conflicted paths are taken from the upstream, `docs.generate`
rewrites the generated files, the system's regeneration commit holds what changed under
`docs.paths`, the fast tier checks the result and the branch is pushed with a lease on `head`.

Every attempt ends in one closed outcome and writes one `reintegrations` row (mode `mechanical`,
through `landing.reintegration_row` and `add_reintegrations`, on the document read again just
before the write): the row of a `regenerated` attempt carries the regeneration commit, which
`review_scope` then reads as `regeneration`. Any outcome but `regenerated` leaves the landing
checkout at `head`, with no merge open and nothing pushed. It spends no model pass and no
conflicting-sync budget. A crash between the push and the row leaves the commit unrecorded, so
it reads as a Developer's own commit and the head gets a full review: costly, never unsafe."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from agentic.shared.configuration import Configuration

from ..domain import landing, rules
from ..domain.gate_priority import gate_priority
from ..domain.presubmit import gate_verdict
from ..domain.regenerate import regenerable
from ..domain.task import INTEGRATION, ReintegrationCause, TaskState, add_reintegrations
from . import landing_sync
from . import resume as resuming
from .checkouts import SetupFailed, task_base
from .landing_plan import all_entries
from .ports import GitError, Ports
from .presubmit import CheckoutPresubmit, fast_tier, readiness_of, reuse_of

_LOG = logging.getLogger(__name__)

RegenerateOutcome = Literal["regenerated", "generate_failed", "checks_red", "mixed", "unknown"]

_CAUSES: dict[RegenerateOutcome, ReintegrationCause] = {
    "regenerated": "regenerated",
    "generate_failed": "generate_failed",
    "checks_red": "checks_red",
    "mixed": "foreign_conflict",
    "unknown": "unknown",
}


@dataclass(frozen=True)
class _Attempt:
    """How one attempt ended: the outcome, how long `docs.generate` ran (`None` when it did not)
    and the regeneration commit (`None` when none was made)."""

    outcome: RegenerateOutcome
    generate_s: float | None = None
    regeneration: str | None = None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def regenerate(
    ports: Ports,
    cfg: Configuration,
    state: TaskState,
    head: str,
    upstream: str,
    *,
    clock: Callable[[], str] = _now,
    monotonic: Callable[[], float] = time.monotonic,
) -> RegenerateOutcome:
    """Settle the conflict of `head` with `upstream` by regenerating the docs, when that is all
    it is, and record the attempt. Raises only what a failed document write raises."""
    started = monotonic()
    attempt = _attempt(ports, cfg, state, head, upstream, monotonic)
    _record(ports, state["id"], attempt, upstream, clock(), round(monotonic() - started, 1))
    return attempt.outcome


def _attempt(
    ports: Ports,
    cfg: Configuration,
    state: TaskState,
    head: str,
    upstream: str,
    monotonic: Callable[[], float],
) -> _Attempt:
    task = state["id"]
    base = task_base(state, ports)
    docs = ports.stack.docs(base)
    probe = ports.workspace.merge_conflicts(head, upstream)
    verdict = regenerable(probe, docs)
    if verdict != "all_regenerable" or docs is None or probe is None or probe.paths is None:
        return _Attempt("mixed" if verdict == "mixed" else "unknown")
    try:
        checkout = landing_sync.landing_checkout(state, cfg, ports)
    except SetupFailed as failed:
        _LOG.info("agentic: land: %s: regenerate: %s", task, type(failed).__name__)
        return _Attempt("unknown")
    path, workspace = checkout.path, ports.workspace
    pushed = False
    generate_s: float | None = None
    try:
        with landing_sync.merges_cleared(workspace, path, _owned(state, head, upstream)) as merges:
            if workspace.full_head(path) != head or not workspace.is_clean(path):
                # Not the checkout this attempt was asked about (another merge open, work that
                # is not committed, a branch elsewhere): nothing is merged onto it, and the
                # reset below puts it at `head`.
                return _Attempt("unknown")
            if set(merges.merge_in(upstream).conflicted) != set(probe.paths):
                return _Attempt("unknown")
            workspace.settle_owned(path, probe.paths, upstream)
            if workspace.commit_all(path, f"Merge {upstream} into the task branch") is None:
                return _Attempt("unknown")
            wall = ports.stack.check_timeouts(base).get("docs", landing_sync.GENERATE_WALL_S)
            began = monotonic()
            run = ports.commands.run(path, docs.generate, wall)
            generate_s = round(monotonic() - began, 1)
            if not run.passed:
                return _Attempt("generate_failed", generate_s)
            try:
                made = workspace.commit_paths(path, docs.paths, _MESSAGE)
                # `commit_paths` answers the abbreviated sha; the row records the full one.
                regeneration = workspace.full_head(path) if made is not None else None
            except GitError as failed:
                _LOG.info("agentic: land: %s: regenerate: %s", task, type(failed).__name__)
                return _Attempt("generate_failed", generate_s)
            # What generate wrote outside `docs.paths` never reaches a commit.
            workspace.restore_clean(path)
            if not _green(ports, cfg, path, head, base, rules.lane_last(state)):
                return _Attempt("checks_red", generate_s, regeneration)
            workspace.push(checkout.branch, lease=head)
            pushed = True
            return _Attempt("regenerated", generate_s, regeneration)
    except GitError as failed:
        _LOG.info("agentic: land: %s: regenerate: %s", task, type(failed).__name__)
        return _Attempt("unknown", generate_s)
    finally:
        if not pushed:
            _reset(ports, task, path, head)


_MESSAGE = "Regenerate the generated docs after merging the upstream"


def _owned(state: TaskState, head: str, upstream: str) -> Callable[[str], bool]:
    """Whether a `MERGE_HEAD` is one this task's landing merged (`landing.merge_owner`)."""
    entries = all_entries(state)
    return lambda sha: landing.merge_owner(sha, upstream, head, entries) == "system"


def _green(ports: Ports, cfg: Configuration, path: Path, head: str, base: str, lane: bool) -> bool:
    """The fast tier over the checkout, built as the ADR step's gate is: green only when the run
    left results, none red or timed out, and the gate refused nothing."""
    gate = CheckoutPresubmit(
        ports,
        path,
        head,
        fast_tier(ports.stack.checks(base), ports.stack.delivery_checks(base)),
        cfg.check_timeout_s,
        priority=gate_priority(INTEGRATION, True, lane),
        wait_max_s=cfg.check_wait_max_s,
        witness=ports.stack.witness(base),
        parallel=ports.stack.parallel_checks(base),
        reuse=reuse_of(ports, base),
        rerun_forms=ports.stack.rerun_checks(base),
        readiness=readiness_of(ports, base, cfg.check_cores),
    )
    refusal = gate()
    results = gate.results
    return results is not None and gate_verdict(results) == "green" and refusal is None


def _reset(ports: Ports, task: str, path: Path, head: str) -> None:
    """The checkout back at `head`, with no merge open; a failure is logged by class only."""
    try:
        ports.workspace.reset_hard(path, head)
    except GitError as failed:
        _LOG.info("agentic: land: %s: regenerate: reset %s", task, type(failed).__name__)


def _record(
    ports: Ports, task: str, attempt: _Attempt, upstream: str, at: str, attempt_s: float
) -> None:
    """One `mechanical` row, added to the document as it is now (never the state the attempt
    began with, so a write made meanwhile survives)."""
    raw = ports.documents.load(task)
    if raw is None:
        _LOG.info("agentic: land: %s: regenerate: no document to record on", task)
        return
    kept = attempt.regeneration if attempt.outcome == "regenerated" else None
    row = landing.reintegration_row(
        at=at,
        upstream=upstream,
        mode="mechanical",
        cause=_CAUSES[attempt.outcome],
        attempt_s=attempt_s,
        resumed=False,
        generate_s=attempt.generate_s,
        regeneration=kept,
    )
    current = resuming.state_from(raw)
    ports.documents.save(
        {**current, "reintegrations": add_reintegrations(current.get("reintegrations", []), [row])}
    )
