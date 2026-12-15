"""The landing-trust gate (landing trust 6a, GH-1245; ADR-0045 addendum GH-1241, cited).

`trust_gate` reads the facts of one merge (the delta, the master health, the ledger) and decides
the verdict and the opening; nothing calls it until part 6b wires it into the merge verb. It
imports only from the domain and the ports, never from `poll.py`."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from ..domain import merge_trust, rules, stacking
from ..domain.docs import Docs
from ..domain.task import PullRequest, TaskState
from .ports import GitError, Inbox, Ports, TaskDocuments, TrackerCallFailed

UNCLOSED_READS_MAX = 5

_READ_FAILURES = (TrackerCallFailed, ValueError, OSError)
_STACK_FAILURES = (ValueError, OSError, KeyError, GitError)

Pairs = Sequence[tuple[int, Mapping[str, object]]]


def ledger_documents(
    documents: TaskDocuments, inbox: Inbox
) -> list[tuple[int, Mapping[str, object]]]:
    """The `(issue, frontmatter)` pairs `merge_trust.ledger_entries` reads."""
    pairs: list[tuple[int, Mapping[str, object]]] = []
    for task_id in documents.ids():
        number = inbox.issue_of(task_id)
        if number is not None:
            pairs.append((number, documents.load(task_id) or {}))
    return pairs


@dataclass(frozen=True)
class TrustDecision:
    """What the gate decided: the delta verdict, the opening read (None when none was made)
    and the master the pass rests on. `mode` is the effective mode, from `effective_mode`."""

    verdict: merge_trust.DeltaVerdict
    opened: tuple[bool, merge_trust.TrustCause] | None
    green_master: str

    @property
    def mode(self) -> merge_trust.DeltaMode:
        return merge_trust.effective_mode(self.verdict, self.opened)


@dataclass(frozen=True)
class HeldResult:
    """The document that holds trust shut: `merged` for a trust merge without a merge commit,
    `over_cap` when the pull request reads ran out before the walk ended."""

    issue: int
    cause: Literal["merged", "over_cap"]


def held_by(
    pairs: Pairs, number: int, read_pull: Callable[[str], PullRequest | None]
) -> HeldResult | None:
    """The first unclosed trust merge among `pairs` other than issue `number`, or None. A
    `read` document costs one pull request read, at most `UNCLOSED_READS_MAX` per call; a read
    that fails, or a reference that cannot be read, holds."""
    reads = 0
    for issue, frontmatter in pairs:
        if issue == number:
            continue
        match merge_trust.unclosed_trust(frontmatter):
            case "held":
                return HeldResult(issue, "merged")
            case "read":
                if reads >= UNCLOSED_READS_MAX:
                    return HeldResult(issue, "over_cap")
                reads += 1
                if _merged(frontmatter.get("pull_request"), read_pull):
                    return HeldResult(issue, "merged")
    return None


def _merged(reference: object, read_pull: Callable[[str], PullRequest | None]) -> bool:
    if not isinstance(reference, str) or reference == "":
        return True
    try:
        pull_request = read_pull(reference)
    except _READ_FAILURES:
        return True
    return pull_request is None or pull_request.state == "MERGED"


def _declared(ports: Ports, revision: str) -> bool:
    try:
        return ports.stack.merge_disjoint(revision) is True
    except _STACK_FAILURES:
        return False


def _gain(
    ports: Ports,
    recorded: str,
    current: str,
    gains: dict[str, tuple[str, ...] | None],
) -> tuple[str, ...] | None:
    if recorded in gains:
        return gains[recorded]
    try:
        return ports.workspace.gain_paths(recorded, current)
    except GitError:
        return None


@dataclass(frozen=True)
class _Inputs:
    fallback: tuple[str, ...]
    docs: tuple[str, ...]
    setup: tuple[str, ...]


def _inputs(ports: Ports, head: str) -> _Inputs | None:
    """The stack's own lists `delta_verdict` matches a gain against; None when one is unreadable."""
    try:
        block: Docs | None = ports.stack.docs(head)
        return _Inputs(
            tuple(ports.stack.affected_fallback(head)),
            tuple(block.paths) if block is not None else (),
            tuple(ports.stack.setup(head).values()),
        )
    except _STACK_FAILURES:
        return None


def _verdict(
    ports: Ports,
    document: TaskState,
    head: str,
    recorded: str,
    current: str,
    touched: Sequence[str] | None,
    gains: dict[str, tuple[str, ...] | None],
    declared: bool,
) -> merge_trust.DeltaVerdict:
    stacked = stacking.stacked(document)
    if rules.same_commit(recorded, current):
        return merge_trust.delta_verdict(
            touched, (), current, current, True, stacked, declared, (), (), ()
        )
    contains = ports.workspace.contains(current, recorded)
    gain: tuple[str, ...] | None = None
    inputs = _Inputs((), (), ())
    if contains == "no":
        gain = ()
    elif contains == "yes":
        read = _inputs(ports, head)
        if read is not None:
            inputs = read
            gain = _gain(ports, recorded, current, gains)
    return merge_trust.delta_verdict(
        touched,
        gain,
        recorded,
        current,
        contains == "yes",
        stacked,
        declared,
        inputs.fallback,
        inputs.docs,
        inputs.setup,
    )


def _opening(
    ports: Ports, number: int, current: str, now: datetime, log: Callable[[str], None]
) -> tuple[bool, merge_trust.TrustCause]:
    health = _load_health(ports)
    ledger: merge_trust.Ledger | None = None
    if health is not None and health.last_green is not None:
        ledger = _ledger(ports, number, health.last_green, current, log)
    return merge_trust.trust_open(health, now, ledger)


def _load_health(ports: Ports) -> merge_trust.MasterHealth | None:
    if ports.master_health is None:
        return None
    try:
        return ports.master_health.load()
    except (ValueError, OSError):
        return None


def _ledger(
    ports: Ports, number: int, last_green: str, current: str, log: Callable[[str], None]
) -> merge_trust.Ledger | None:
    try:
        commits = ports.workspace.first_parent_since(
            last_green, current, merge_trust.LEDGER_COMMITS_MAX
        )
        if commits is None:
            return None
        pairs = ledger_documents(ports.documents, ports.inbox)
    except _STACK_FAILURES:
        return None
    held = held_by(pairs, number, ports.tracker.pull_request)
    if held is not None:
        log(_held_line(number, held))
        return None
    return merge_trust.ledger(commits, merge_trust.ledger_entries(pairs), last_green)


def _held_line(number: int, held: HeldResult) -> str:
    prefix = f"agentic: merge: GH-{number}: trust held:"
    if held.cause == "over_cap":
        return f"{prefix} unclosed reads over cap"
    return f"{prefix} GH-{held.issue} merged without merge_commit"


def trust_gate(
    ports: Ports,
    document: TaskState,
    number: int,
    head: str,
    recorded_master: str,
    current_master: str,
    touched: Sequence[str] | None,
    gains: dict[str, tuple[str, ...] | None],
    now: datetime,
    log: Callable[[str], None],
) -> TrustDecision | None:
    """The verdict and the opening for the merge of issue `number`, or None when the product
    does not declare `merge_disjoint` at the upstream tip. The health, the ledger and the gain
    are read only when the masters differ (the health and ledger only for a `trust` verdict);
    anything unreadable becomes an unreadable input, never a raise. Only a naive `now` raises."""
    if not _declared(ports, current_master):
        return None
    verdict = _verdict(
        ports,
        document,
        head,
        recorded_master,
        current_master,
        touched,
        gains,
        _declared(ports, head),
    )
    opened = None
    if verdict.mode == "trust" and not rules.same_commit(recorded_master, current_master):
        opened = _opening(ports, number, current_master, now, log)
    return TrustDecision(verdict, opened, recorded_master)
