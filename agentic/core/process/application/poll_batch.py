"""The landing batch steps of one poller round (ADR-0121, GH-1691): `read` before the registry
lock, `decide` inside it and, on leaving the context, `launch` after it.

Enter it before `registry.exclusive()`, so it is left with the lock released. With the stack key
`merge_batch` off every step does nothing and the key is the only read."""

from __future__ import annotations

import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from types import TracebackType

from agentic.shared.configuration import Configuration

from ..domain.landing_batch import stored_records, within_deadline
from ..domain.merge_trust import MasterHealth
from . import landing_batch_facts, landing_batch_round
from .landing_batch_verdict import BatchRead, stored_batch
from .ports import (
    BatchGit,
    GitError,
    LiveSnapshot,
    LiveTasks,
    Ports,
    RunLock,
    RunRegistration,
    Upstream,
)


def batch_owners(snapshot: LiveSnapshot | None) -> frozenset[str]:
    """The documents that hold a `merge_batch` record, closed ones included: their batch ref
    stays while the record does. An opaque document is not one of them."""
    documents = () if snapshot is None else snapshot.documents
    return frozenset(
        d.task_id for d in documents if not d.summary.opaque and "merge_batch" in d.summary.keys
    )


def _err(line: str) -> None:
    print(line, file=sys.stderr)


@dataclass
class BatchStep:
    """`lines` takes what the round prints. On a stop or an exception the round's result is
    already built, so what `launch` says goes to stderr."""

    cfg: Configuration
    ports: Ports
    lock: RunLock
    lines: list[str]
    now: datetime
    dry: bool
    stop: Callable[[], bool] | None
    sleep: Callable[[float], None]
    _collector: landing_batch_facts.Collector = field(default_factory=landing_batch_facts.Collector)
    _read: tuple[BatchRead, BatchGit, LiveTasks] | None = None
    _decision: landing_batch_round.Decision | None = None
    _unread: LiveTasks | None = None
    _held: tuple[int, ...] = ()

    @property
    def holds(self) -> tuple[int, ...]:
        """The members of the live batch, after `decide`: what the poller's launches wait on."""
        return self._held if self._decision is None else self._decision.holds

    @property
    def collector(self) -> landing_batch_facts.Collector | None:
        """Where the merge pass leaves its readings; `None` when no batch step runs."""
        return None if self._read is None else self._collector

    def read(self, sha: str | None, snapshot: LiveSnapshot | None) -> bool:
        """Before the registry lock. Returns the key `merge_batch` at `sha`."""
        git, live = self.ports.batch_git, self.ports.live
        if git is None or live is None or snapshot is None or sha is None:
            return False
        try:
            key = self.ports.stack.merge_batch(sha)
        except (ValueError, OSError):
            return False
        if not key:
            return False
        try:
            seen = landing_batch_round.read(
                ports=self.ports,
                git=git,
                cfg=self.cfg,
                snapshot=snapshot,
                key=key,
                dry=self.dry,
                # The part that launches the batch merge child supplies the real value.
                ended_owners=(),
            )
        except (ValueError, OSError, GitError):
            self.lines.append("agentic: poll: batch: read failed")
            self._unread = live
        else:
            self._read = (seen, git, live)
        return key

    def decide(
        self,
        running: Sequence[RunRegistration],
        product: str,
        upstream: Callable[[], Upstream],
        starts_nothing: bool,
    ) -> None:
        """The caller holds `registry.exclusive()`: local git and documents only."""
        if self._unread is not None:
            self._held = self._stored_holds(self._unread)
        if self._read is None:
            return
        seen, git, live = self._read
        ports, readings = self.ports, self._collector.readings
        snapshot = live.snapshot()
        record = stored_batch(ports, snapshot).record
        members = {} if record is None else landing_batch_facts.members_now(record, readings, ports)
        facts = (
            {}
            if seen.master_sha is None
            else landing_batch_facts.batch_facts(
                readings, ports.workspace, seen.master_sha, self.now
            )
        )
        merging = any(r.product == product and r.kind == "merge" for r in running)
        composing = landing_batch_round.ComposeFacts(
            allowed=not merging and seen.master_sha == upstream().sha,
            order=self._collector.order,
            queue=self._collector.queue,
            facts=facts,
            health=self._health(),
        )
        self._decision = landing_batch_round.decide(
            seen,
            ports=ports,
            git=git,
            lock=self.lock,
            snapshot=snapshot,
            members=members,
            composing=composing,
            dry=self.dry,
            starts_nothing=starts_nothing,
        )
        dissolved = self._decision.dissolved
        if dissolved is not None:
            self.lines.append(
                f"agentic: poll: batch #{dissolved.owner}: dissolved ({dissolved.cause})"
            )

    def _stored_holds(self, live: LiveTasks) -> tuple[int, ...]:
        """The members of the stored batches within their deadline: a failed read lifts no
        hold."""
        ids = live.snapshot().ids_with("merge_batch")
        records = stored_records(ids, self.ports.documents.load, True)
        return tuple(
            member.issue
            for record in records
            if within_deadline(record, self.now)
            for member in record.members
        )

    def _health(self) -> MasterHealth | None:
        if self.ports.master_health is None:
            return None
        try:
            return self.ports.master_health.load()
        except (ValueError, OSError):
            return None

    def __enter__(self) -> None:
        return None

    def __exit__(
        self,
        kind: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._read is None or self._decision is None:
            return
        _, git, _ = self._read
        stopped = exc is not None or (self.stop is not None and self.stop())
        decision = replace(self._decision, missing=()) if stopped else self._decision
        say = _err if stopped else self.lines.append
        batch = decision.launch
        named = "batch" if batch is None else f"batch #{batch.record.members[0].issue}"
        try:
            launched = landing_batch_round.launch(
                decision,
                ports=self.ports,
                git=git,
                lock=self.lock,
                log=_err,
                sleep=self.sleep,
            )
        except Exception:  # whatever broke, the round's own exception must stay the one raised
            say(f"agentic: poll: {named}: launch failed")
            return
        if batch is None:
            return
        outcome = (
            "not started"
            if launched.failed
            else f"started with {len(batch.record.members)} members"
        )
        say(f"agentic: poll: {named}: {outcome}")
