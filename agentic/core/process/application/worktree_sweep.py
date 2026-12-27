"""The worktree sweep (GH-824): removes the checkouts under `.agentic/worktrees` of tasks that
are split or whose issue is CLOSED. The decisions are `domain/worktree_sweep.py`'s; this reads
the task document, the tracker and the disk and removes, and the poller calls `sweep` from
`poll.run_once`. A split task keeps its issue open until its parts land, so its document's
status alone takes it, with no `gh` call.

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
from pathlib import Path

from ..domain.worktree_sweep import (
    SWEEP_WALL_S,
    Fate,
    Reason,
    SweepMemory,
    checkout_fate,
    due,
    eligibility,
    is_scratch,
    remember,
    rewind,
    say,
    space_outcome,
    task_of,
)
from .ports import GitError, LockHeld, Ports, RunLock, RunRegistry, TrackerCallFailed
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


def sweep(
    ports: Ports,
    lock: RunLock,
    memory: SweepMemory,
    monotonic: Callable[[], float],
    *,
    busy: frozenset[str] = frozenset(),
) -> tuple[list[str], SweepMemory]:
    """One round: at most `SWEEP_READS_MAX` tasks, none started after `SWEEP_WALL_S`. Returns
    the lines to say (each cause once per process) and the next memory. A `TrackerCallFailed`
    stops only the GitHub reads of the round: split tasks are still swept, and the ones that
    would need GitHub are skipped with no memo. Any exception outside the ones a task's own try
    names propagates. A task in `busy` (a live process of this product, or one the round just
    ordered) is skipped before any read and with no memo, so the next round looks at it again.
    An `OSError` of `ENOSPC`/`EDQUOT` memoises `no_space`, rewinds the cursor to its task and
    stops the round; every other one is `removal_failed`."""
    started = monotonic()
    names = _listed(ports)
    ids, memory = due(names, memory)
    ids = [task for task in ids if task not in busy]
    lines: list[str] = []
    removed: list[str] = []
    tracker_failed = False
    for task in ids:
        if monotonic() - started >= SWEEP_WALL_S:
            break
        try:
            memory = _task(ports, lock, task, memory, lines, removed, tracker_failed)
        except TrackerCallFailed:
            memory = remember(memory, task, "read_failed")
            tracker_failed = True
        except LockHeld:
            memory = remember(memory, task, "held")
        except (GitError, OSError, ValueError) as exc:
            if space_outcome(exc.errno if isinstance(exc, OSError) else None) == "no_space":
                # A full disk fails every task the same way: say it, look at this task first
                # next round, and stop reading issues now (GH-865).
                full = remember(memory, task, "no_space")
                memory = rewind(_said(full, lines, task, "no_space", f"no space: {exc}"), task)
                break
            failed = remember(memory, task, "removal_failed")
            memory = _said(failed, lines, task, "removal_failed", f"removal failed: {exc}")
    if removed:
        took = monotonic() - started
        lines.append(f"agentic: sweep: removed {len(removed)} worktrees in {took:.1f}s")
    return lines, memory


def _said(memory: SweepMemory, lines: list[str], task: str, cause: str, text: str) -> SweepMemory:
    """`text` as a line, only the first time `cause` is said for `task`."""
    first, memory = say(memory, task, cause)
    if first:
        lines.append(f"agentic: sweep: {task}: {text}")
    return memory


def _task(
    ports: Ports,
    lock: RunLock,
    task: str,
    memory: SweepMemory,
    lines: list[str],
    removed: list[str],
    tracker_failed: bool,
) -> SweepMemory:
    """Sweeps one task and returns the memory; what it removed is appended to `removed`.
    `tracker_failed` says an earlier issue read failed this round: nothing more is asked.
    Raises what `sweep` names."""
    state: str | None = None
    status = ports.documents.status(task)
    if eligibility(status, None) is None:
        if tracker_failed:
            return memory
        try:
            with ports.gh_calls.caller("worktree_sweep"):
                state = ports.tracker.issue_state(int(task.removeprefix("GH-"))).state
        except TrackerCallFailed:
            raise
        except ValueError:
            return remember(memory, task, "read_failed")
        if eligibility(status, state) is None:
            return remember(memory, task, "open")
    dead = lock.acquire(task, "sweep")
    try:
        if dead is not None:
            memory = _said(
                memory,
                lines,
                task,
                "dead_lock_taken",
                f"took over the lock left by pid {dead.pid} on {dead.host} "
                f"({dead.started_at}), no longer running",
            )
        # Read again under the lock: a split task may have moved on since. A closed one needs
        # no second `gh` call.
        if (reason := eligibility(ports.documents.status(task), state)) is None:
            return memory
        # Listed again: the round's first listing was made before the lock was held.
        if not (names := _listed(ports).get(task, [])):
            return memory
        fates = _judge(ports, names)
        if kept := {name: fate for name, fate in fates.items() if fate in _KEPT}:
            memory = remember(memory, task, "dirty")
            for fate, (cause, text) in _KEPT.items():
                if held := ", ".join(name for name, found in kept.items() if found == fate):
                    memory = _said(memory, lines, task, cause, text.format(held))
            return memory
        if left := _remove(ports, task, reason, fates, removed):
            text = f"removal failed: {', '.join(left)} still on disk"
            failed = remember(memory, task, "removal_failed")
            return _said(failed, lines, task, "removal_failed", text)
        return remember(memory, task, "removed")
    finally:
        lock.release(task)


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
    ports: Ports, task: str, reason: Reason, fates: dict[str, Fate], removed: list[str]
) -> list[str]:
    """Removes the judged checkouts and returns the names still on disk. Whatever is gone,
    also after a failure halfway, is appended to `removed` and then logged."""
    try:
        for name, fate in fates.items():
            if fate == "empty":
                release_checkout(ports, ports.workspace.checkout_path(name))
                ports.workspace.remove_checkout(name)
        release_task(ports, task)
        for name in ports.workspace.checkout_names(""):
            if name in fates:
                ports.workspace.remove_checkout(name)
    except BaseException:
        # The removal's own error is the one that travels: nothing here may replace it.
        with suppress(Exception):
            _record(ports, task, reason, fates, removed)
        raise
    return _record(ports, task, reason, fates, removed)


def _record(
    ports: Ports, task: str, reason: Reason, fates: dict[str, Fate], removed: list[str]
) -> list[str]:
    """Lists again, records every judged name that is gone and only then logs each (a print
    can fail on a full disk). Returns the judged names still on disk."""
    on_disk = set(ports.workspace.checkout_names(""))
    gone = [name for name in fates if name not in on_disk]
    removed.extend(gone)
    for name in gone:
        print(f"agentic: sweep: {task}: removed {name} ({reason})", file=sys.stderr)
    return [name for name in fates if name in on_disk]
