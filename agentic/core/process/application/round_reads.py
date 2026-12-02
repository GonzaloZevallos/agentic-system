"""The round's one read of each issue (GH-1238) and the labels the queue read carried (GH-1277).

`RoundReads` is the poller's per-round reader of `Tracker.issue_state`: the first read of a
number in the round is the snapshot every later caller of that round sees, a failed one
included. It is built once per `run_once`, under `registry.exclusive()`, after every tracker
write of the round, and dropped with it: single-threaded by construction (the gatherers under
the lock run one after another), one round, one thread, never shared or kept past the round.

`QueueLabels` is what the round's queue read said about each issue's labels, and `LabelWrites`
is the round's tracker once that read is done: every label write the round makes through it
raises that issue's generation in `QueueLabels` *before* the write is delegated, whatever its
result, so a label the round itself may have changed is never served from the queue read nor
from a snapshot taken before the write. `RoundReads.labels(number)` is the one place the round
asks for an issue's labels: the queue's when it knows them and nothing wrote since, a read of
the issue otherwise.

Only the round's own writes are seen. A write by another process (a `land` or `resume` child, a
person's command) after the queue read is seen by the next round, as the snapshot already was.

It is not a cache across rounds and takes the tracker as given: whatever the tracker's own
composition does to serve a read is not its business.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from .ports import IssueState, QueueEntry, Tracker, TrackerFailure

_CACHED_FAILURES = (ValueError, OSError, KeyError)
"""The failures that stand for the round: `gh`'s own failure shape (`TrackerCallFailed` is a
`ValueError`), an `OSError` and a `KeyError`. Anything else propagates and is read again."""

NOT_LABELS = frozenset(
    {
        "branch_ci",
        "changed_files",
        "ci_report",
        "ci_reports",
        "close_issue",
        "close_pull_request",
        "comment",
        "comment_on_issue",
        "dispatch_ci",
        "dispatched_ci",
        "ensure_label",
        "held_issues",
        "issue_comments",
        "issue_created_at",
        "issue_state",
        "list_pull_requests",
        "merge",
        "note",
        "open_issue",
        "open_pull_request",
        "open_pull_requests",
        "pull_request",
        "pull_request_body",
        "pull_requests_on",
        "queue",
        "queue_entries",
        "rerun_ci_run",
        "rerun_failed_ci",
        "reopen_pull_request",
        "timestamped_comments",
        "update_issue_body",
        "update_pull_request_body",
        "watched_branch_ci",
    }
)
"""The `Tracker` members that are not a write of an issue's labels and pass through
`LabelWrites` untouched. `ensure_label` creates a label of the repository and `open_issue`
makes an issue the queue read never listed: neither changes the labels of a number the round
read. The four label writes are `LabelWrites`' own methods."""

LABEL_WRITES = frozenset({"label", "unlabel", "put_label", "drop_label"})


class QueueLabels:
    """What the round's queue read said of each issue's labels, and which numbers the round has
    written a label of since (GH-1277). `known(number)` is `None` for a number the queue did
    not list and for one whose labels GitHub did not say: both read live. `generation(number)`
    is how many label writes the round made on it, `0` for none. `issue_of` is the inbox's
    `issue_of`: the number a task id stands for."""

    def __init__(
        self, entries: Iterable[QueueEntry], issue_of: Callable[[str], int | None]
    ) -> None:
        self._labels = {entry.number: entry.labels for entry in entries}
        self._issue_of = issue_of
        self._generations: dict[int, int] = {}

    def known(self, number: int) -> tuple[str, ...] | None:
        return self._labels.get(number)

    def generation(self, number: int) -> int:
        return self._generations.get(number, 0)

    def wrote(self, task_id: str) -> None:
        """A label write on the issue of `task_id` is about to happen, or happened."""
        number = self._issue_of(task_id)
        if number is not None:
            self._generations[number] = self.generation(number) + 1


class LabelWrites:
    """The round's `Tracker` (GH-1277): a decorator that raises the generation of the issue in
    `QueueLabels` before each of the four label writes is delegated, whatever the write's
    result -- a failed `put_label` may still have landed. Every other member is forwarded only
    when `NOT_LABELS` names it; any other name is an `AttributeError`, so a write added to the
    port tomorrow and left unclassified cannot slip past the invalidation."""

    def __init__(self, inner: Tracker, queue_labels: QueueLabels) -> None:
        self._inner = inner
        self._queue_labels = queue_labels

    def label(self, task_id: str, label: str) -> None:
        self._queue_labels.wrote(task_id)
        return self._inner.label(task_id, label)

    def unlabel(self, task_id: str, label: str) -> None:
        self._queue_labels.wrote(task_id)
        return self._inner.unlabel(task_id, label)

    def put_label(self, task_id: str, label: str) -> TrackerFailure | None:
        self._queue_labels.wrote(task_id)
        return self._inner.put_label(task_id, label)

    def drop_label(self, task_id: str, label: str) -> TrackerFailure | None:
        self._queue_labels.wrote(task_id)
        return self._inner.drop_label(task_id, label)

    def __getattr__(self, name: str) -> Any:
        if name in NOT_LABELS:
            return getattr(self._inner, name)
        raise AttributeError(name)


class RoundReads:
    """`state(number)` asks the tracker at most once per number; later callers get the same
    `IssueState`, or the stored exception raised again with its traceback reset. A label write
    of the round on that number (`QueueLabels.generation`) ends the snapshot, the failure
    included: the next call reads again."""

    def __init__(self, tracker: Tracker, queue_labels: QueueLabels | None = None) -> None:
        self._tracker = tracker
        self._queue_labels = queue_labels
        self._states: dict[int, tuple[int, IssueState]] = {}
        self._failures: dict[int, tuple[int, ValueError | OSError | KeyError]] = {}

    def _generation(self, number: int) -> int:
        return self._queue_labels.generation(number) if self._queue_labels is not None else 0

    def state(self, number: int) -> IssueState:
        generation = self._generation(number)
        known = self._states.get(number)
        if known is not None and known[0] == generation:
            return known[1]
        failure = self._failures.get(number)
        if failure is not None and failure[0] == generation:
            raise failure[1].with_traceback(None)
        try:
            state = self._tracker.issue_state(number)
        except _CACHED_FAILURES as exc:
            self._failures[number] = (generation, exc)
            raise
        self._states[number] = (generation, state)
        return state

    def labels(self, number: int) -> tuple[str, ...] | None:
        """The labels of issue `number` (GH-1277): the queue read's when it said them and the
        round wrote none on the number since, the snapshot of the issue otherwise (which reads
        it, and raises what that read raises). `None` is "unknown", never `()`."""
        if self._queue_labels is not None and self._generation(number) == 0:
            known = self._queue_labels.known(number)
            if known is not None:
                return known
        return self.state(number).labels

    def failed(self, number: int) -> bool:
        """Whether the round's read of `number` failed and that failure stands."""
        failure = self._failures.get(number)
        return failure is not None and failure[0] == self._generation(number)
