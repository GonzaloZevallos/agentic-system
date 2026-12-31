"""The worktree sweep (GH-824): removes the checkouts under `.agentic/worktrees` of tasks that
are split or whose issue is CLOSED. The decisions are `domain/worktree_sweep.py`'s; this reads
the task document, the tracker and the disk and removes. The poller calls `sweep` from
`poll.run_once`; `sweep_all` is the full pass over every task, which no command calls yet.
A split task keeps its issue open until its parts land, so its document's
status alone takes it, with no `gh` call.

`_task` sweeps one task and reports a `VerdictOutcome`; it fills a fresh `_Facts` as things
happen, so a removal that raises halfway still leaves what was done. `_exception_outcome` turns
what it raised into an outcome, and the loop builds the `Verdict` from both. The lines said once
and the memory are the poller's, kept beside the verdict (`_Voice`, `VERDICT_OUTCOMES`).
`sweep_all` has neither, and its dry run takes no lock and stops before removing.

Per task, under the task's own run lock (`merge` and `land` hold it too, so a live one is
`LockHeld` and the task is left): eligibility is read again and the task's checkouts are listed
again, so what is judged is what is there while nobody else can add to it. Every name is judged
first, and one kept checkout keeps the whole task. Then the checkouts git no longer knows (no
`.git`) go first, which is what keeps `Workspace.cleanup` from raising on them; `release_task`
runs unchanged; whatever judged name is still on disk is removed last. A final listing says what
is really gone: one stderr line each with its reason, even when the removal failed halfway.
Branches are never deleted."""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from ..domain.worktree_sweep import (
    POLLER_LIMITS,
    VERDICT_OUTCOMES,
    CheckoutVerdict,
    Fate,
    Reason,
    SweepLimits,
    SweepMemory,
    Verdict,
    VerdictOutcome,
    checkout_fate,
    due,
    eligibility,
    full_pass_order,
    is_scratch,
    remember,
    rewind,
    say,
    space_outcome,
    task_of,
)
from .ports import (
    GitError,
    LockHeld,
    LockRecord,
    Ports,
    RunLock,
    RunRegistry,
    TrackerCallFailed,
)
from .release import release_checkout, release_task


@dataclass
class SweepCarry:
    """What the poller keeps between rounds: the latest memory and whether the held-round line
    was said. `held_said` is not a `SweepMemory` pair: `due` drops the pairs of tasks it is not
    listed, and nothing resets this flag."""

    memory: SweepMemory = field(default_factory=SweepMemory)
    held_said: bool = False


# What a kept checkout is said as: fate -> (the `say` cause, the line's text).
_KEPT: dict[Fate, tuple[str, str]] = {
    "changes": ("dirty", "kept, {} has changes"),
    "unreadable": ("unreadable", "kept, cannot read the state of {}"),
    "off_ref": ("off_ref", "kept, HEAD of {} is on no ref"),
}


def _listed(ports: Ports) -> dict[str, list[str]]:
    """The names on disk by task, from ONE listing: a prefix would take GH-8 for GH-82."""
    tasks: dict[str, list[str]] = {}
    for name in ports.workspace.checkout_names(""):
        if (task := task_of(name)) is not None:
            tasks.setdefault(task, []).append(name)
    return tasks


def busy_tasks(ports: Ports, registry: RunRegistry, issues: Iterable[int]) -> frozenset[str]:
    """The tasks a round's sweep leaves alone (GH-824), as `GH-N`: this product's registered
    runs, read fresh here (after the round's `execute`), and the task of each issue in `issues`
    (one per action of the round, a close included). A land is registered before it takes the
    task's lock and a child just spawned may not hold it yet, so the lock alone is not enough."""
    product = ports.stack.product()
    running = {r.task_id for r in registry.live() if r.product == product}
    return frozenset(running | {ports.inbox.task_id(issue) for issue in issues})


def _to_stderr(line: str) -> None:
    print(line, file=sys.stderr)


@dataclass
class _Facts:
    """What is known about one task's sweep so far, filled as it happens."""

    reason: Reason | None = None
    fates: dict[str, Fate] = field(default_factory=dict)
    sizes: dict[str, int | None] = field(default_factory=dict)
    gone: set[str] = field(default_factory=set)

    def verdict(self, task: str, outcome: VerdictOutcome, error: str | None) -> Verdict:
        checkouts = tuple(
            CheckoutVerdict(name, fate, self.sizes.get(name), name in self.gone)
            for name, fate in self.fates.items()
        )
        return Verdict(task, outcome, self.reason, error, checkouts)


def sweep(
    ports: Ports,
    lock: RunLock,
    memory: SweepMemory,
    monotonic: Callable[[], float],
    *,
    busy: frozenset[str] = frozenset(),
    limits: SweepLimits = POLLER_LIMITS,
) -> tuple[list[str], SweepMemory]:
    """One round: at most `limits.tasks` tasks, none started after `limits.wall_s`. Returns
    the lines to say (each cause once per process) and the next memory. A `TrackerCallFailed`
    stops only the GitHub reads of the round: split tasks are still swept, and the ones that
    would need GitHub are skipped with no memo. Any exception outside the ones a task's own try
    names propagates. A task in `busy` (a live process of this product, or one the round just
    ordered) is skipped before any read and with no memo, so the next round looks at it again.
    An `OSError` of `ENOSPC`/`EDQUOT` memoises `no_space`, rewinds the cursor to its task and
    stops the round; every other one is `removal_failed`."""
    started = monotonic()
    names = _listed(ports)
    ids, memory = due(names, memory, limits)
    ids = [task for task in ids if task not in busy]
    lines: list[str] = []
    removed: list[str] = []
    tracker_failed = False
    for task in ids:
        if limits.wall_s is not None and monotonic() - started >= limits.wall_s:
            break
        facts = _Facts()
        voice = _Voice(task, facts, lines, memory)
        try:
            outcome, error = _task(
                ports, lock, task, facts, tracker_failed, voice.took_over, voice.judged
            )
            memory = voice.memory
        except (TrackerCallFailed, LockHeld, GitError, OSError, ValueError) as exc:
            outcome, error = _exception_outcome(exc)
            tracker_failed = tracker_failed or isinstance(exc, TrackerCallFailed)
            if outcome == "no_space":
                # A full disk fails every task the same way: say it, look at this task first
                # next round, and stop reading issues now (GH-865).
                memory = _said(memory, lines, task, "no_space", f"no space: {error}")
            elif outcome == "removal_failed":
                memory = _said(memory, lines, task, "removal_failed", f"removal failed: {error}")
        verdict = facts.verdict(task, outcome, error)
        removed.extend(checkout.name for checkout in verdict.checkouts if checkout.gone)
        if (memo := VERDICT_OUTCOMES[verdict.outcome][0]) is not None:
            memory = remember(memory, task, memo)
        if verdict.outcome == "no_space":
            memory = rewind(memory, task)
            break
    if removed:
        took = monotonic() - started
        lines.append(f"agentic: sweep: removed {len(removed)} worktrees in {took:.1f}s")
    return lines, memory


def sweep_all(
    ports: Ports,
    lock: RunLock,
    monotonic: Callable[[], float],
    *,
    limits: SweepLimits,
    dry_run: bool,
    busy: Callable[[], frozenset[str]],
    on_verdict: Callable[[Verdict], None],
    on_dead: Callable[[str, LockRecord], None],
    measure: Callable[[Path], int] | None = None,
    log: Callable[[str], None] = _to_stderr,
) -> list[Verdict]:
    """The full pass: one `Verdict` for every task with a checkout, in `full_pass_order`, with
    no memory, TTL or cursor. A task `limits` leaves out is `not_reached`; one in `busy()`,
    asked just before each task, is `busy` and not read. A `dry_run` judges and removes
    nothing. `measure` reads the size of each checkout that goes, before it does; a size it
    cannot read is None. A `TrackerCallFailed` stops only the GitHub reads (`not_read`) and a
    full disk stops nothing. `log` (one line per checkout removed) and `on_dead` run under
    the task's lock, so their errors count against it. `on_verdict` gets each verdict after
    that lock is released, and what it raises propagates."""
    started = monotonic()
    names = _listed(ports)
    ordered = full_pass_order({task: ports.documents.status(task) for task in names})
    verdicts: list[Verdict] = []
    tracker_failed = False
    for position, task in enumerate(ordered):
        facts = _Facts()
        outcome: VerdictOutcome
        error: str | None = None
        if (limits.tasks is not None and position >= limits.tasks) or (
            limits.wall_s is not None and monotonic() - started >= limits.wall_s
        ):
            outcome = "not_reached"
        else:
            try:
                if task in busy():
                    outcome = "busy"
                else:
                    outcome, error = _task(
                        ports,
                        lock,
                        task,
                        facts,
                        tracker_failed,
                        partial(on_dead, task),
                        lambda _outcome, _error: None,
                        log=log,
                        dry_run=dry_run,
                        measure=measure,
                    )
            except (TrackerCallFailed, LockHeld, GitError, OSError, ValueError) as exc:
                outcome, error = _exception_outcome(exc)
                tracker_failed = tracker_failed or isinstance(exc, TrackerCallFailed)
        verdict = facts.verdict(task, outcome, error)
        verdicts.append(verdict)
        on_verdict(verdict)
    return verdicts


def _exception_outcome(
    exc: LockHeld | GitError | OSError | ValueError,
) -> tuple[VerdictOutcome, str]:
    """The outcome and the text of what sweeping a task raised."""
    if isinstance(exc, TrackerCallFailed):
        return "read_failed", str(exc)
    if isinstance(exc, LockHeld):
        return "held", str(exc)
    space = space_outcome(exc.errno if isinstance(exc, OSError) else None)
    return ("no_space" if space == "no_space" else "removal_failed"), str(exc)


def _said(memory: SweepMemory, lines: list[str], task: str, cause: str, text: str) -> SweepMemory:
    """`text` as a line, only the first time `cause` is said for `task`."""
    first, memory = say(memory, task, cause)
    if first:
        lines.append(f"agentic: sweep: {task}: {text}")
    return memory


@dataclass
class _Voice:
    """The poller's lines about one task, said while its lock is held. `memory` collects the
    said pairs; the round keeps it only if the task ends without an exception."""

    task: str
    facts: _Facts
    lines: list[str]
    memory: SweepMemory

    def took_over(self, dead: LockRecord) -> None:
        self._say(
            "dead_lock_taken",
            f"took over the lock left by pid {dead.pid} on {dead.host} "
            f"({dead.started_at}), no longer running",
        )

    def judged(self, outcome: VerdictOutcome, error: str | None) -> None:
        if outcome == "kept":
            for fate, (cause, text) in _KEPT.items():
                if held := ", ".join(n for n, found in self.facts.fates.items() if found == fate):
                    self._say(cause, text.format(held))
        elif outcome == "removal_failed":
            self._say("removal_failed", f"removal failed: {error}")

    def _say(self, cause: str, text: str) -> None:
        self.memory = _said(self.memory, self.lines, self.task, cause, text)


def _task(
    ports: Ports,
    lock: RunLock,
    task: str,
    facts: _Facts,
    tracker_failed: bool,
    on_dead: Callable[[LockRecord], None],
    on_result: Callable[[VerdictOutcome, str | None], None],
    log: Callable[[str], None] = _to_stderr,
    dry_run: bool = False,
    measure: Callable[[Path], int] | None = None,
) -> tuple[VerdictOutcome, str | None]:
    """Sweeps one task: its outcome and the error text, when there is one. `tracker_failed`
    says an earlier issue read failed this round: nothing more is asked. `on_dead` gets the
    record of a dead lock as soon as it is taken over, `on_result` what was done, both under
    the lock. A `dry_run` asks `RunLock.refusal` instead of taking the lock, judges the same
    way and stops there: `removed` then means it would be. Raises what `_exception_outcome`
    takes."""
    state: str | None = None
    status = ports.documents.status(task)
    if eligibility(status, None) is None:
        if tracker_failed:
            return "not_read", None
        try:
            with ports.gh_calls.caller("worktree_sweep"):
                state = ports.tracker.issue_state(int(task.removeprefix("GH-"))).state
        except TrackerCallFailed:
            raise
        except ValueError as exc:
            return "read_failed", str(exc)
        if eligibility(status, state) is None:
            return "open", None
    if dry_run:
        if (refused := lock.refusal(task)) is not None:
            return "held", refused
        return _judge_task(ports, task, state, facts, measure), None
    dead = lock.acquire(task, "sweep")
    try:
        if dead is not None:
            on_dead(dead)
        # A closed issue needs no second `gh` call.
        outcome: VerdictOutcome = _judge_task(ports, task, state, facts, measure)
        error: str | None = None
        if outcome == "removed" and (left := _remove(ports, task, facts, log)):
            outcome, error = "removal_failed", f"{', '.join(left)} still on disk"
        on_result(outcome, error)
        return outcome, error
    finally:
        lock.release(task)


def _judge_task(
    ports: Ports,
    task: str,
    state: str | None,
    facts: _Facts,
    measure: Callable[[Path], int] | None,
) -> VerdictOutcome:
    """What is to be done with a task's checkouts, `removed` meaning every one may go. Reads
    eligibility and lists again, fills `facts`, takes no lock and removes nothing. A real
    sweep calls it under the task's lock, a dry run after `RunLock.refusal` answered None."""
    # Read again: a split task may have moved on since.
    if (reason := eligibility(ports.documents.status(task), state)) is None:
        return "moved_on"
    # Listed again: the round's first listing was made before the lock was held.
    if not (names := _listed(ports).get(task, [])):
        return "moved_on"
    facts.reason = reason
    facts.fates = _judge(ports, names)
    if any(fate in _KEPT for fate in facts.fates.values()):
        return "kept"
    if measure is not None:
        _measure(ports, facts, measure)
    return "removed"


def _measure(ports: Ports, facts: _Facts, measure: Callable[[Path], int]) -> None:
    """The size of each judged checkout, read while it is still there. A read that fails
    leaves that one unknown and changes nothing else."""
    for name in facts.fates:
        with suppress(GitError, OSError, ValueError):
            facts.sizes[name] = measure(ports.workspace.checkout_path(name))


def _judge(ports: Ports, names: list[str]) -> dict[str, Fate]:
    """The fate of each checkout. The ref is read only where the domain would use it."""
    fates: dict[str, Fate] = {}
    for name in names:
        path = ports.workspace.checkout_path(name)
        scratch = is_scratch(name)
        is_checkout = ports.workspace.is_checkout(path)
        clean = _read(ports.workspace.is_clean, path) if is_checkout else None
        on_ref = _read(ports.workspace.head_on_a_ref, path) if clean and not scratch else None
        fates[name] = checkout_fate(is_checkout, clean, on_ref, scratch)
    return fates


def _read(question: Callable[[Path], bool], path: Path) -> bool | None:
    """The answer of a git read about a checkout, None when it cannot be given."""
    try:
        return question(path)
    except (GitError, OSError):
        return None


def _remove(
    ports: Ports,
    task: str,
    facts: _Facts,
    log: Callable[[str], None] = _to_stderr,
) -> list[str]:
    """Removes the judged checkouts and returns the names still on disk. Whatever is gone,
    also after a failure halfway, is recorded in `facts` and then logged."""
    try:
        for name, fate in facts.fates.items():
            if fate == "empty":
                release_checkout(ports, ports.workspace.checkout_path(name))
                ports.workspace.remove_checkout(name)
        release_task(ports, task)
        for name in ports.workspace.checkout_names(""):
            if name in facts.fates:
                ports.workspace.remove_checkout(name)
    except BaseException:
        # The removal's own error is the one that travels: nothing here may replace it.
        with suppress(Exception):
            _record(ports, task, facts, log)
        raise
    return _record(ports, task, facts, log)


def _record(
    ports: Ports,
    task: str,
    facts: _Facts,
    log: Callable[[str], None] = _to_stderr,
) -> list[str]:
    """Lists again, records every judged name that is gone and only then logs each (a print
    can fail on a full disk). Returns the judged names still on disk."""
    on_disk = set(ports.workspace.checkout_names(""))
    gone = [name for name in facts.fates if name not in on_disk]
    facts.gone.update(gone)
    for name in gone:
        log(f"agentic: sweep: {task}: removed {name} ({facts.reason})")
    return [name for name in facts.fates if name in on_disk]
