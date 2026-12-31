"""The poller's master-health step (landing trust 5b, GH-1244 part 2; ADR-0045 amendment, cited).

`observe` is called once per round from `poll.run_once`, after the upstream is known and before
`registry.exclusive()`. It reads the watched branch's CI on the fetched tip, folds it into the
product's `MasterHealth` through the closed table below, saves it, and while master is red opens
one bounded fix issue. It is the only caller of `MasterHealthStore.save`, under the poll lock.

The gate (`due`): the round is not a dry run, the volume is not held (`held` is the volume hold
only: a failed agentic-hold read still runs the step), the port exists, the tip is 40-hex, the
fetch worked, no local commit is left out, the ref is not `HEAD`, and the stack declares
`merge_disjoint` or `merge_batch` at the tip. Otherwise nothing is read, loaded, saved or asked of
the tracker. The `trust held` line and the fix issue need `merge_disjoint`.

The table (the verdict comes only from `ci.ci_state` and `runs_completed`): a completed green is
`green` at the tip; a completed red is `red` at the tip with the previous `last_green`; anything
else keeps a red `red` with its `red_sha`, and otherwise is `pending` with the previous
`last_green`. `last_seen` is `now` in every written case; a round that did not read saves nothing.

The issue (while red): its body is only `merge_trust.fix_issue_body`, its title a fixed phrase and
the first 12 characters of the validated sha, so no commit, log or `gh` text enters it. One open
issue per product (`master_red_open` over a list read fresh, after the round's save), one attempt
per sha while the process lives (`MasterRedCarry.opened`), one list read per
`MASTER_RED_RETRY_S` while the list is cut or the tracker fails.

The flake cover (landing trust 5c, #1344): once no issue is open, and only with `master_ci_logs`,
the logs of the red jobs and each job's `agentic-flakes:` block of the red sha are read (under the
`master_health` caller, each read bounded by the adapter, the lot by `MASTER_COVER_BUDGET_S`) and
`merge_trust.flake_covered` alone decides. A covered red opens no issue and stays red (the freeze
holds) for `MASTER_RED_COVER_S`; after it the issue opens. The cover is read at `last_green`'s
declared checks and rerun forms, records no flake and writes nothing. Any read that failed or ran
out of its budget is not covered and is never memoised; with no `master_ci_logs` every new red
opens its issue, as in GH-1340.

Every failure is one closed line, `agentic: poll: master health: <word>`; nothing raises into the
round. Cost: one GraphQL read per `MASTER_HEALTH_REFRESH_S` while green, one per round while not,
at most `FIRST_PARENT_LIMIT + 1` commits of history, no work that grows with the queue."""

from __future__ import annotations

import functools
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..domain import ci, merge_trust, rules
from ..domain.ci import CiReport, CiUnreadable
from ..domain.landing import CI_LOG_JOBS
from ..domain.merge_trust import Ledger, MasterHealth
from ..domain.presubmit import FlakeGate
from .ports import GitError, ListMayBeCut, MasterHealthStore, Ports, Upstream

MASTER_HEALTH_WALL_S = 60.0
MASTER_HEALTH_REFRESH_S = merge_trust.HEALTH_MAX_AGE_S // 3
MASTER_RED_RETRY_S = 900
FIRST_PARENT_LIMIT = 200
ISSUE_LABELS = ("agentic", "needs-triage")
# The wait of one log read of the cover (set on the adapter by `poll_wiring`) and what the reads
# of one cover may take altogether: the two reports, at most `CI_LOG_JOBS` `--log-failed` reads,
# as many `--log` reads of a cut job, and one block read per check. Declared, not measured.
MASTER_COVER_READ_S = 10.0
MASTER_COVER_BUDGET_S = (2 * CI_LOG_JOBS + 1) * MASTER_COVER_READ_S
# What `parse_flake_blocks` is told; the records it gives are read for their ids and dropped.
_COVER_GATE: FlakeGate = "full_checks"

_SHA = re.compile(r"[0-9a-f]{40}")

Documents = Callable[[], Iterable[tuple[int, Mapping[str, object]]]]


@dataclass
class MasterRedCarry:
    """What the poll loop keeps between rounds (in process only): the red shas an issue was
    handled for, and when the list read of a sha may be repeated after a cut or a failure."""

    opened: set[str] = field(default_factory=set)
    retry_after: dict[str, datetime] = field(default_factory=dict)
    # The shas judged flake-covered on complete evidence and when; the shas judged not covered
    # on complete evidence (or whose cover ran out), so their logs are not read again. Neither
    # holds a verdict from a read that failed or ran out of time.
    cover: dict[str, datetime] = field(default_factory=dict)
    judged: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class _Read:
    """What a round read: the health it saved, the CI report of the tip and the declared names."""

    health: MasterHealth
    report: CiReport
    names: tuple[str, ...]


def _line(word: str) -> str:
    return f"agentic: poll: master health: {word}"


def due(
    *,
    has_store: bool,
    upstream: Upstream,
    merge_disjoint: Callable[[], bool],
    dry_run: bool,
    held: bool,
) -> bool:
    """Whether the step runs this round. The stack is asked last, so a round that fails any
    other condition never reads the stack's file."""
    if dry_run or held or not has_store:
        return False
    if upstream.sha is None or _SHA.fullmatch(upstream.sha) is None:
        return False
    if upstream.fetch_failed or upstream.left_out or upstream.ref == "HEAD":
        return False
    return merge_disjoint()


def branch_of(ref: str) -> str:
    """The branch of an upstream ref: everything through the first `/` removed."""
    return ref.partition("/")[2] if "/" in ref else ref


def _disjoint(ports: Ports, sha: str | None) -> bool:
    if sha is None:
        return False
    try:
        return ports.stack.merge_disjoint(sha)
    except (ValueError, OSError):
        return False  # a stack that cannot be read leaves the step inert


def _verdict(
    prev: MasterHealth, report: CiReport, names: tuple[str, ...], tip: str, now: datetime
) -> MasterHealth:
    state = ci.ci_state(report, names).state
    if report.runs_completed is True and state == "green":
        return MasterHealth(tip, now, "green", None)
    if report.runs_completed is True and state == "red":
        return MasterHealth(prev.last_green, now, "red", tip)
    if prev.state == "red":
        return MasterHealth(prev.last_green, now, "red", prev.red_sha)
    return MasterHealth(prev.last_green, now, "pending", None)


def _fresh_green(prev: MasterHealth, tip: str, now: datetime) -> bool:
    age = (now - prev.last_seen).total_seconds()
    return (
        prev.state == "green"
        and rules.same_commit(prev.last_green, tip)
        and 0 <= age < MASTER_HEALTH_REFRESH_S
    )


def observe(
    *,
    ports: Ports,
    upstream: Upstream,
    product: str,
    now: datetime,
    carry: MasterRedCarry,
    dry_run: bool,
    held: bool,
    documents: Documents,
    monotonic: Callable[[], float] = time.monotonic,
    merge_batch: bool = False,
) -> list[str]:
    """One round of the step; the lines to print. Never raises. `merge_batch` is that stack key
    at the tip, read by the caller."""
    store = ports.master_health
    tip = upstream.sha
    if store is None or tip is None:
        return []
    disjoint = functools.cache(lambda: _disjoint(ports, tip))
    if not due(
        has_store=True,
        upstream=upstream,
        merge_disjoint=lambda: merge_batch or disjoint(),
        dry_run=dry_run,
        held=held,
    ):
        return []
    started = monotonic()
    lines: list[str] = []
    try:
        read = _read_and_save(ports, store, upstream, tip, now, started, monotonic, lines)
        health = None if read is None else read.health
        if read is not None and health is not None and health.state == "red" and disjoint():
            lines.append(
                "agentic: poll: trust held: master red at "
                f"{health.red_sha}, last green {health.last_green or 'unknown'}"
            )
            _open_issue(
                ports, read, product, upstream, now, carry, documents, started, monotonic, lines
            )
    except (ValueError, OSError, GitError):
        lines.append(_line("tracker_unread"))  # a stage that forgot its own word
    return lines


def _read_and_save(
    ports: Ports,
    store: MasterHealthStore,
    upstream: Upstream,
    tip: str,
    now: datetime,
    started: float,
    monotonic: Callable[[], float],
    lines: list[str],
) -> _Read | None:
    """What this round read and saved, or None when nothing was written."""
    try:
        prev = store.load()
    except (ValueError, OSError):
        prev = None
    prev = prev if prev is not None else MasterHealth(None, now, "pending", None)
    if _fresh_green(prev, tip, now):
        return None
    try:
        names = ports.stack.ci(tip)
        with ports.gh_calls.caller("master_health"):
            report = ports.tracker.watched_branch_ci(branch_of(upstream.ref))
    except (ValueError, OSError):
        lines.append(_line("ci_unread"))
        return None
    if isinstance(report, CiUnreadable) or not names:
        lines.append(_line("ci_unread"))
        return None
    if monotonic() - started > MASTER_HEALTH_WALL_S:
        return None
    if not rules.same_commit(report.head_sha, tip):
        return None
    health = _verdict(prev, report, names, tip, now)
    try:
        store.save(health)
    except (ValueError, OSError):
        lines.append(_line("save_failed"))
        return None
    return _Read(health, report, names)


def _ledger(
    ports: Ports, health: MasterHealth, red_sha: str, documents: Documents, lines: list[str]
) -> Ledger | None:
    last_green = health.last_green
    if last_green is None or _SHA.fullmatch(last_green) is None:
        return None
    try:
        chain = ports.workspace.first_parent_since(last_green, red_sha, FIRST_PARENT_LIMIT)
        if chain is None:
            return None
        entries = merge_trust.ledger_entries(documents())
    except (GitError, OSError, ValueError):
        lines.append(_line("git_unread"))
        return None
    return merge_trust.ledger(chain, entries, last_green)


def _open_issue(
    ports: Ports,
    read: _Read,
    product: str,
    upstream: Upstream,
    now: datetime,
    carry: MasterRedCarry,
    documents: Documents,
    started: float,
    monotonic: Callable[[], float],
    lines: list[str],
) -> None:
    health = read.health
    red_sha = health.red_sha
    if red_sha is None or red_sha in carry.opened:
        return
    if _cover_in_force(carry, red_sha, now):
        return
    retry = carry.retry_after.get(red_sha)
    if retry is not None and now < retry:
        return
    if monotonic() - started > MASTER_HEALTH_WALL_S:
        return
    ledger = _ledger(ports, health, red_sha, documents, lines)

    def spaced(word: str) -> None:
        lines.append(_line(word))
        carry.retry_after[red_sha] = now + timedelta(seconds=MASTER_RED_RETRY_S)

    try:
        with ports.gh_calls.caller("master_health"):
            refs = ports.inbox.open_issue_refs()
    except ListMayBeCut:
        spaced("issues_cut")
        return
    except (ValueError, OSError):
        spaced("tracker_unread")
        return
    if any(merge_trust.master_red_open(ref.body, product) for ref in refs):
        carry.opened.add(red_sha)
        return
    # The wall of the opening is measured from the end of the cover's reads, which have their own.
    clock = started
    if _covered(ports, read, red_sha, upstream, now, carry, monotonic):
        lines.append(_line("flake_covered"))
        return
    if red_sha not in carry.judged and ports.master_ci_logs is not None:
        clock = monotonic()
    body = merge_trust.fix_issue_body(ledger, health, product)
    if body is None or monotonic() - clock > MASTER_HEALTH_WALL_S:
        spaced("tracker_unread") if body is None else None
        return
    try:
        with ports.gh_calls.caller("master_health"):
            ports.tracker.open_issue(f"Master is red at {red_sha[:12]}", body, labels=ISSUE_LABELS)
    except (ValueError, OSError):
        spaced("tracker_unread")
        return
    carry.opened.add(red_sha)


def _cover_in_force(carry: MasterRedCarry, red_sha: str, now: datetime) -> bool:
    """Whether `red_sha` was judged covered and the cover still stands. One that ran out is
    forgotten and the sha judged, so its issue opens and the cover is never read again."""
    at = carry.cover.get(red_sha)
    if at is None:
        return False
    if merge_trust.cover_in_force(at, now):
        return True
    del carry.cover[red_sha]
    carry.judged.add(red_sha)
    return False


def _covered(
    ports: Ports,
    read: _Read,
    red_sha: str,
    upstream: Upstream,
    now: datetime,
    carry: MasterRedCarry,
    monotonic: Callable[[], float],
) -> bool:
    """Whether the red is flake-covered, memoised in `carry` when the evidence was complete. A
    failed read or an exhausted budget is not covered and is never memoised (it is read again
    the next round, within `MASTER_RED_RETRY_S` of nothing: the list read spaced the issue)."""
    logs = ports.master_ci_logs
    if logs is None or red_sha in carry.judged:
        return False
    last_green = read.health.last_green
    if last_green is None or _SHA.fullmatch(last_green) is None:
        return False
    if not rules.same_commit(read.report.head_sha, red_sha):
        return False
    red = ci.ci_state(read.report, read.names).failing
    if not red:
        return False
    try:
        declared = frozenset(ports.stack.checks(last_green))
        forms = ports.stack.rerun_checks(last_green)
    except (ValueError, OSError):
        return False
    branch = branch_of(upstream.ref)
    began = monotonic()
    try:
        with ports.gh_calls.caller("master_health"):
            job_logs = logs.failed_job_logs(branch, red_sha)
            answer = (
                logs.flake_block(branch, red_sha, read.names)
                if monotonic() - began <= MASTER_COVER_BUDGET_S
                else CiUnreadable("gh_unreadable")
            )
    except (ValueError, OSError):
        return False
    if isinstance(answer, CiUnreadable) or monotonic() - began > MASTER_COVER_BUDGET_S:
        return False
    if any(log.cause != "read" for log in job_logs):
        return False  # a log that was not read says nothing: asked again next round
    covered = merge_trust.flake_covered(
        red=red, logs=job_logs, blocks=_blocks(answer, declared, red_sha), forms=forms
    )
    if covered:
        carry.cover[red_sha] = now
    else:
        carry.judged.add(red_sha)
    return covered


def _blocks(
    answer: list[tuple[str, list[str]]], declared: frozenset[str], red_sha: str
) -> dict[str, dict[str, list[str]]]:
    """Job -> check -> ids of each job's flake block. The records are read for their ids and
    dropped. A job name that appears twice has no block, so nothing of it is covered."""
    names = [job for job, _ in answer]
    blocks: dict[str, dict[str, list[str]]] = {}
    for job, job_lines in answer:
        if names.count(job) > 1:
            continue
        records = ci.parse_flake_blocks({job: job_lines}, declared, red_sha, _COVER_GATE)
        blocks[job] = {record["check"]: record["tests"] for record in records}
    return blocks
