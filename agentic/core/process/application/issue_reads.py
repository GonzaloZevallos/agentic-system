"""The poller's `issue_state` read, served from the issue-read cache (GH-1239).

`CachedIssueStates` is a Decorator over a `Tracker`: it changes one method, `issue_state`, and
delegates every other. It is built once per round and handed only to the first `_blocked` call of
`gather_launches` and `gather_orphans` (through the served ports and reader of `poll.run_once`);
no other reader of the round ever sees it. A queued issue is served only when the stamp of the
round's queue read equals the entry's and the entry is inside its TTL (`issue_cache.served`); any
other read goes live and is stored, an issue that is not OPEN dropping its entry."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal

from ..domain import hold, issue_cache
from ..domain.issue_cache import IssueCacheEntry
from .issue_cache import state_of
from .ports import (
    BranchPullRequest,
    CiReport,
    CiUnreadable,
    DispatchedRun,
    IssueComment,
    IssueState,
    ListedPullRequest,
    OpenPullRequests,
    Ports,
    PullRequest,
    QueueEntry,
    Tracker,
    TrackerFailure,
)
from .round_reads import QueueLabels, RoundReads


class CachedIssueStates:
    def __init__(
        self,
        tracker: Tracker,
        entries: Mapping[int, IssueCacheEntry],
        stamps: Mapping[int, str],
        now: datetime,
    ) -> None:
        self._tracker = tracker
        self._entries = dict(entries)
        self._stamps = stamps
        self._now = now
        self._memo: dict[int, IssueState] = {}
        self._served: set[int] = set()

    @property
    def served_numbers(self) -> frozenset[int]:
        """The numbers this round answered from an entry."""
        return frozenset(self._served)

    @property
    def entries(self) -> dict[int, IssueCacheEntry]:
        """The entries as the round leaves them: the loaded ones, with what it stored or dropped."""
        return dict(self._entries)

    def issue_state(self, number: int) -> IssueState:
        known = self._memo.get(number)
        if known is not None:
            return known
        stamp = self._stamps.get(number, "")  # known before the read: a later change is a miss
        entry = self._entries.get(number)
        if entry is not None and issue_cache.served(entry, stamp, self._now):
            self._served.add(number)
            state = state_of(entry)
        else:
            state = self._tracker.issue_state(number)
            kept = issue_cache.entry_of(number, stamp, state, self._now)
            if kept is None:
                self._entries.pop(number, None)
            else:
                self._entries[number] = kept
        self._memo[number] = state
        return state

    # Every other `Tracker` member is the wrapped tracker's own, one explicit method each so that
    # mypy checks the signatures; a test over the protocol keeps the list complete.
    def open_pull_request(
        self, task_id: str, branch: str, title: str, body: str, *, closes_issue: bool = True
    ) -> str:
        return self._tracker.open_pull_request(
            task_id, branch, title, body, closes_issue=closes_issue
        )

    def close_issue(self, task_id: str, *, comment: str | None = None) -> None:
        return self._tracker.close_issue(task_id, comment=comment)

    def open_issue(
        self, title: str, body: str, *, label: str | None = None, labels: Sequence[str] = ()
    ) -> str:
        return self._tracker.open_issue(title, body, label=label, labels=labels)

    def comment_on_issue(self, reference: str, text: str) -> None:
        return self._tracker.comment_on_issue(reference, text)

    def update_issue_body(self, number: int, body: str) -> None:
        return self._tracker.update_issue_body(number, body)

    def rerun_failed_ci(self, reference: str, head: str) -> list[str]:
        return self._tracker.rerun_failed_ci(reference, head)

    def rerun_ci_run(self, run_id: str) -> CiUnreadable | None:
        return self._tracker.rerun_ci_run(run_id)

    def close_pull_request(self, reference: str) -> None:
        return self._tracker.close_pull_request(reference)

    def reopen_pull_request(self, number: int) -> None:
        return self._tracker.reopen_pull_request(number)

    def changed_files(self, pull_request: str) -> int:
        return self._tracker.changed_files(pull_request)

    def comment(self, task_id: str, text: str) -> None:
        return self._tracker.comment(task_id, text)

    def open_pull_requests(self) -> OpenPullRequests | None:
        return self._tracker.open_pull_requests()

    def label(self, task_id: str, label: str) -> None:
        return self._tracker.label(task_id, label)

    def unlabel(self, task_id: str, label: str) -> None:
        return self._tracker.unlabel(task_id, label)

    def note(self, task_id: str, text: str) -> TrackerFailure | None:
        return self._tracker.note(task_id, text)

    def drop_label(self, task_id: str, label: str) -> TrackerFailure | None:
        return self._tracker.drop_label(task_id, label)

    def put_label(self, task_id: str, label: str) -> TrackerFailure | None:
        return self._tracker.put_label(task_id, label)

    def ensure_label(self, name: str) -> None:
        return self._tracker.ensure_label(name)

    def list_pull_requests(self) -> list[ListedPullRequest]:
        return self._tracker.list_pull_requests()

    def pull_requests_on(self, branch: str) -> list[BranchPullRequest]:
        return self._tracker.pull_requests_on(branch)

    def update_pull_request_body(self, number: int, body: str) -> None:
        return self._tracker.update_pull_request_body(number, body)

    def pull_request_body(self, reference: str) -> str:
        return self._tracker.pull_request_body(reference)

    def issue_comments(self, task_id: str) -> list[str]:
        return self._tracker.issue_comments(task_id)

    def pull_request(self, reference: str) -> PullRequest | None:
        return self._tracker.pull_request(reference)

    def ci_report(self, reference: str) -> CiReport | CiUnreadable:
        return self._tracker.ci_report(reference)

    def ci_reports(self, references: Sequence[str]) -> Mapping[str, CiReport | CiUnreadable]:
        return self._tracker.ci_reports(references)

    def branch_ci(self, branch: str) -> CiReport | CiUnreadable:
        return self._tracker.branch_ci(branch)

    def watched_branch_ci(self, branch: str) -> CiReport | CiUnreadable:
        return self._tracker.watched_branch_ci(branch)

    def dispatch_ci(
        self, workflow: str, ref: str, inputs: Mapping[str, str]
    ) -> CiUnreadable | None:
        return self._tracker.dispatch_ci(workflow, ref, inputs)

    def dispatched_ci(self, workflow: str, since: str) -> tuple[DispatchedRun, ...] | CiUnreadable:
        return self._tracker.dispatched_ci(workflow, since)

    def queue(self) -> list[int]:
        return self._tracker.queue()

    def queue_entries(self) -> list[QueueEntry]:
        return self._tracker.queue_entries()

    def held_issues(self) -> frozenset[int]:
        return self._tracker.held_issues()

    def timestamped_comments(self, task_id: str) -> list[IssueComment]:
        return self._tracker.timestamped_comments(task_id)

    def issue_created_at(self, task_id: str) -> str | None:
        return self._tracker.issue_created_at(task_id)

    def merge(
        self, reference: str, head_sha: str, *, method: Literal["merge"] | None = None
    ) -> str:
        return self._tracker.merge(reference, head_sha, method=method)


@dataclass(frozen=True)
class ServedRound:
    """What the round's first `_blocked` judgement reads through: the `ports` whose tracker is the
    decorator, the `reads` over them, the `states` that know what was served and the round's
    `held` issues. `rejudged` says whether a judgement must be made again from the live ports."""

    ports: Ports
    reads: RoundReads
    states: CachedIssueStates
    held: frozenset[int]

    def rejudged(self, number: int, blockers: Iterable[int]) -> bool:
        """True when `number` or one of its blockers was served from an entry and `number` is not
        held: a held issue cannot launch, so only its weight and its hold line use the entry."""
        served = self.states.served_numbers
        return issue_cache.rejudge_due(
            number in served or any(b in served for b in blockers), hold.held(number, self.held)
        )


def serve_round(
    ports: Ports,
    entries: Mapping[int, IssueCacheEntry],
    stamps: Mapping[int, str],
    now: datetime,
    held: frozenset[int],
    queue_labels: QueueLabels | None = None,
) -> ServedRound:
    """The decorator over `ports.tracker`, with the ports and the reader that carry it."""
    states = CachedIssueStates(ports.tracker, entries, stamps, now)
    served_ports = replace(ports, tracker=states)
    return ServedRound(served_ports, RoundReads(served_ports.tracker, queue_labels), states, held)
