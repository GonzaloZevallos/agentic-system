"""The mechanical resolution of a conflict confined to the generated docs (GH-1229, part 2a).

`regenerate` re-probes the exact `(head, upstream)` pair with `Workspace.merge_conflicts` and
decides from that probe alone, never from a recorded conflict. A conflict whose every path is
owned by the product's `docs` block (`regenerable`) is settled with no role: the upstream is
merged in the landing checkout, the conflicted paths are taken from the upstream, `docs.generate`
rewrites the generated files, the system's regeneration commit holds what changed under
`docs.paths`, the fast tier checks the result and the branch is pushed with a lease on `head`.

Every attempt ends in one closed outcome and one `reintegrations` row (mode `mechanical`), whose
only writer is `write_reintegration`: the row of a `regenerated` attempt carries the
regeneration commit, which `review_scope` then reads as `regeneration`. That row is written
BEFORE the push, so a pushed regeneration commit is always recorded; it says the commit was made
and green, not that it was pushed. Any attempt that did not push leaves the landing checkout at
`head`, with no merge open. It spends no model pass and no conflicting-sync budget."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from agentic.shared.configuration import Configuration

from ..domain import landing, rules
from ..domain.gate_priority import gate_priority
from ..domain.regenerate import regenerable
from ..domain.task import INTEGRATION, ReintegrationCause, TaskState, add_reintegrations
from . import landing_sync
from . import resume as resuming
from .checkouts import SetupFailed, task_base
from .landing_gate import run_landing_gate
from .landing_plan import LandingContext, all_entries
from .ports import GitError, Ports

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
class RegenerationAttempt:
    """How one attempt ended: the outcome, how long `docs.generate` ran (`None` when it did not),
    the regeneration commit (`None` when none was made) and `recorded`, whether the writer
    already ran for it (see `attempt_regeneration`)."""

    outcome: RegenerateOutcome
    generate_s: float | None = None
    regeneration: str | None = None
    recorded: bool = False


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

    def record(attempt: RegenerationAttempt) -> bool:
        return write_reintegration(
            ports,
            state["id"],
            attempt,
            upstream,
            at=clock(),
            attempt_s=round(monotonic() - started, 1),
        )

    attempt = attempt_regeneration(
        ports, cfg, state, head, upstream, before_push=record, monotonic=monotonic
    )
    if not attempt.recorded:
        record(attempt)
    return attempt.outcome


def attempt_regeneration(
    ports: Ports,
    cfg: Configuration,
    state: TaskState,
    head: str,
    upstream: str,
    *,
    before_push: Callable[[RegenerationAttempt], bool],
    monotonic: Callable[[], float] = time.monotonic,
) -> RegenerationAttempt:
    """One regeneration of `head` over `upstream`, which writes no row of its own.

    `before_push` is called before every push, with or without a regeneration commit, with the
    attempt as made and green; it writes the row and answers whether there was a document to
    write it on. On `False`, or when it raises, nothing is pushed.

    `recorded` of the result: `True` means the writer already ran for this attempt, so nobody
    writes again (pushed, a lost lease, which is `unknown` and keeps the `regenerated` row, or no
    document); `False` means the caller writes the single row."""
    task = state["id"]
    base = task_base(state, ports)
    docs = ports.stack.docs(base)
    probe = ports.workspace.merge_conflicts(head, upstream)
    verdict = regenerable(probe, docs)
    if verdict != "all_regenerable" or docs is None or probe is None or probe.paths is None:
        return RegenerationAttempt("mixed" if verdict == "mixed" else "unknown")
    try:
        checkout = landing_sync.landing_checkout(state, cfg, ports)
    except SetupFailed as failed:
        _LOG.info("agentic: land: %s: regenerate: %s", task, type(failed).__name__)
        return RegenerationAttempt("unknown")
    path, workspace = checkout.path, ports.workspace
    pushed = recorded = False
    generate_s: float | None = None
    regeneration: str | None = None
    try:
        with landing_sync.merges_cleared(workspace, path, _owned(state, head, upstream)) as merges:
            if workspace.full_head(path) != head or not workspace.is_clean(path):
                # Not the checkout this attempt was asked about (another merge open, work that
                # is not committed, a branch elsewhere): nothing is merged onto it, and the
                # reset below puts it at `head`.
                return RegenerationAttempt("unknown")
            if set(merges.merge_in(upstream).conflicted) != set(probe.paths):
                return RegenerationAttempt("unknown")
            workspace.settle_owned(path, probe.paths, upstream)
            if workspace.commit_all(path, f"Merge {upstream} into the task branch") is None:
                return RegenerationAttempt("unknown")
            wall = ports.stack.check_timeouts(base).get("docs", landing_sync.GENERATE_WALL_S)
            began = monotonic()
            run = ports.commands.run(path, docs.generate, wall)
            generate_s = round(monotonic() - began, 1)
            if not run.passed:
                return RegenerationAttempt("generate_failed", generate_s)
            try:
                made = workspace.commit_paths(path, docs.paths, _MESSAGE)
                # `commit_paths` answers the abbreviated sha; the row records the full one.
                regeneration = workspace.full_head(path) if made is not None else None
            except GitError as failed:
                _LOG.info("agentic: land: %s: regenerate: %s", task, type(failed).__name__)
                return RegenerationAttempt("generate_failed", generate_s)
            # What generate wrote outside `docs.paths` never reaches a commit.
            workspace.restore_clean(path)
            priority = gate_priority(INTEGRATION, True, rules.lane_last(state))
            if not run_landing_gate(ports, cfg, path, head, base, priority=priority).green:
                return RegenerationAttempt("checks_red", generate_s, regeneration)
            green = RegenerationAttempt("regenerated", generate_s, regeneration)
            if not before_push(green):
                return RegenerationAttempt("unknown", generate_s, recorded=True)
            recorded = True
            workspace.push(checkout.branch, lease=head)
            pushed = True
            return replace(green, recorded=True)
    except GitError as failed:
        _LOG.info("agentic: land: %s: regenerate: %s", task, type(failed).__name__)
        return RegenerationAttempt("unknown", generate_s, regeneration, recorded)
    finally:
        if not pushed:
            _reset(ports, task, path, head)


_MESSAGE = "Regenerate the generated docs after merging the upstream"


def _owned(state: TaskState, head: str, upstream: str) -> Callable[[str], bool]:
    """Whether a `MERGE_HEAD` is one this task's landing merged (`landing.merge_owner`)."""
    entries = all_entries(state)
    return lambda sha: landing.merge_owner(sha, upstream, head, entries) == "system"


def _reset(ports: Ports, task: str, path: Path, head: str) -> None:
    """The checkout back at `head`, with no merge open; a failure is logged by class only."""
    try:
        ports.workspace.reset_hard(path, head)
    except GitError as failed:
        _LOG.info("agentic: land: %s: regenerate: reset %s", task, type(failed).__name__)


def write_reintegration(
    ports: Ports,
    task: str,
    attempt: RegenerationAttempt,
    upstream: str,
    *,
    at: str,
    attempt_s: float,
) -> bool:
    """The only writer of `reintegrations`: one `mechanical` row, added to the document as it is
    now (never the state the attempt began with, so a write made meanwhile survives) and never
    inside a `landing` entry. A `regenerated` row means `made and green`, not `pushed`: it is
    written before the push, which may still lose its lease. `False` when there is no document
    to write on."""
    raw = ports.documents.load(task)
    if raw is None:
        _LOG.info("agentic: land: %s: regenerate: no document to record on", task)
        return False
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
    return True


def regenerate_master(context: LandingContext) -> None:
    """The `regenerate_master` step (GH-1273): `regenerate` over the exact `(head, upstream)` the
    context holds, read once and used for the call and the entry `land` wrote for it. No model
    runs and nothing is spawned. A `regenerated` outcome is settled by
    `landing_sync.settle_regeneration`; any other closes the entry with `landing.close_failed`
    (its cause stays in the row `regenerate` wrote). A pushed head this step cannot read is left
    to the next turn: `land` settles an entry cut after the push before anything else."""
    head, upstream = context.head, context.upstream.sha
    ports, task = context.ports, context.task_id
    raw = ports.documents.load(task)
    state = resuming.state_from(raw) if raw is not None else None
    if state is None or upstream is None or rules.reviewed_unit(state) is None:
        context.log(f"agentic: land: {task}: regenerate_master: nothing to regenerate")
        return
    outcome = regenerate(ports, context.cfg, state, head, upstream)
    if outcome == "regenerated":
        try:
            path = landing_sync.landing_checkout(state, context.cfg, ports).path
            pushed = ports.workspace.full_head(path)
        except (SetupFailed, GitError) as failed:
            context.log(f"agentic: land: {task}: regenerate_master: {type(failed).__name__}")
            return
        landing_sync.settle_regeneration(context, state, pushed)
        return
    fresh = ports.documents.load(task)
    current = resuming.state_from(fresh) if fresh is not None else state
    closed = landing.close_failed(
        all_entries(current), _now(), current.get("cost_usd", 0.0), lane=context.lane
    )
    ports.documents.save({**current, "landing": closed})
    landing_sync.record_landing(context, closed)
    context.log(f"agentic: land: {task}: {head} regenerate_master: {outcome}, closed")
