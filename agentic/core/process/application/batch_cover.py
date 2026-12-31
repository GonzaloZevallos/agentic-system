"""The merge verb's landing-batch cover (GH-1481; ADR-0121, cited): whether a green batch run
speaks for merging one member now.

One `BatchCover` is built per `merge_task` call. It only reads: the stack key, the batch record,
what is true of each member and two trees from git. `landing_batch.in_flight` and
`landing_batch.batch_covers` judge them. Whatever cannot be read covers nothing and costs one log
line; a key that is off costs that one stack read and says nothing."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..domain import board, landing, landing_batch
from ..domain.task import TaskState
from . import landing_plan
from .ports import BatchGit, GitError, LiveTasks, MergeStepClean, Ports
from .resume import state_from

# The type errors are a document that parses and holds a value of the wrong type.
_DOUBT = (ValueError, OSError, KeyError, TypeError, AttributeError, GitError)


class BatchCover:
    """The batch question of one merge call: `covering` answers it."""

    def __init__(
        self,
        ports: Ports,
        number: int,
        document: TaskState,
        head: str | None,
        master: str,
        log: Callable[[str], None],
    ) -> None:
        self._ports = ports
        self._number = number
        self._document = document
        self._head = head
        self._master = master
        self._log = log
        self._unread: list[str] = []

    def covering(self) -> landing_batch.MergeBatch | None:
        """The green batch record that covers merging this member on `master`, or `None`."""
        self._unread = []
        try:
            if not self._ports.stack.merge_batch(self._master):
                return None
            found = self._covering()
        except _DOUBT as exc:
            self._unread.append(f"{type(exc).__name__}: {exc}")
            found = None
        if found is None and self._unread:
            why = " ".join("; ".join(self._unread).split())  # a parser's message has lines
            self._log(f"batch cover of #{self._number} not read, today's path: {why}")
        return found

    def _covering(self) -> landing_batch.MergeBatch | None:
        live, git, head = self._ports.live, self._ports.batch_git, self._head
        if live is None or git is None or head is None:
            return None
        record = self._record(live)
        if record is None:
            return None
        facts: dict[int, landing_batch.MemberNow] = {}
        for member in record.members:
            now = self._member(member.issue)
            if now is not None:
                facts[member.issue] = now
        master_tree = self._master_tree(git)
        flight = landing_batch.in_flight(record, facts, master_tree, True)
        if flight is None:
            return None
        step = git.merge_step(self._master, head)
        if not isinstance(step, MergeStepClean):
            self._unread.append(f"merge of {head} onto {self._master}: {type(step).__name__}")
            return None
        covered = landing_batch.batch_covers(flight, self._number, head, master_tree, step.tree)
        return record if covered else None

    def _master_tree(self, git: BatchGit) -> str | None:
        tree = git.tree_of(self._master)
        if tree is None:
            self._unread.append(f"tree of {self._master}")
        return tree

    def _load(self, task_id: str) -> dict[str, Any] | None:
        """`documents.load`, with any failure of it as a `ValueError`: a broken document raises
        what its parser does, YAML's errors among them, which this layer may not name."""
        try:
            return self._ports.documents.load(task_id)
        except Exception as exc:
            raise ValueError(f"document {task_id}: {type(exc).__name__}: {exc}") from exc

    def _record(self, live: LiveTasks) -> landing_batch.MergeBatch | None:
        """The one record that lists this issue; zero or several is `None`, and so is a listed
        document that cannot be read, which could hold another."""
        found: list[landing_batch.MergeBatch] = []
        for task_id in live.snapshot().ids_with("merge_batch"):
            document = self._load(task_id)
            if document is None:
                self._unread.append(f"document {task_id}")
                return None
            record = landing_batch.parse_merge_batch(document.get("merge_batch"))
            if record is not None and any(m.issue == self._number for m in record.members):
                found.append(record)
        if len(found) > 1:
            ids = ", ".join(r.id for r in found)
            self._unread.append(f"several batches list #{self._number}: {ids}")
        return found[0] if len(found) == 1 else None

    def _member(self, issue: int) -> landing_batch.MemberNow | None:
        """What is true of member `issue` now; `None` when a fact of it could not be read. The
        member being merged answers with the document and head already held."""
        try:
            document, head = self._held(issue)
            if document is None or head is None:
                self._unread.append(f"member #{issue}")
                return None
            with self._ports.gh_calls.caller("landing"):
                labels = self._ports.tracker.issue_state(issue).labels
        except _DOUBT as exc:
            self._unread.append(f"member #{issue}: {type(exc).__name__}: {exc}")
            return None
        if labels is None:
            self._unread.append(f"labels of #{issue}")
            return None
        waits = landing.waits_on_human(
            document,
            head,
            None,
            spent=landing_plan.spent(document, head, None),
            stopped=False,
            needs_human=board.NEEDS_HUMAN_LABEL in labels,
            stranded=False,
        )
        return landing_batch.MemberNow(head, waits)

    def _held(self, issue: int) -> tuple[TaskState | None, str | None]:
        if issue == self._number:
            return self._document, self._head
        raw = self._load(self._ports.inbox.task_id(issue))
        reference = raw.get("pull_request") if raw else None
        if raw is None or not reference:
            return None, None
        with self._ports.gh_calls.caller("landing"):
            pull_request = self._ports.tracker.pull_request(reference)
        return state_from(raw), None if pull_request is None else pull_request.head_oid
