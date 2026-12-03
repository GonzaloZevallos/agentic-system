"""The poller's record of the conflicts git finds on every master move (GH-1229, part 1b-ii).

A delivered pull request learns it conflicts with master minutes after the move, not when it
becomes the head of the landing order. This module is the only place the poller writes the
`merge_conflict` fact, in the style of `landing_lane.py`: one entry point, `record_conflicts`,
called once per round from `poll.run_once` inside `registry.exclusive()`, after the decision
passes and before `execute`.

What it keeps and what it reads:

- `ConflictCarry` is the poll loop's memory (in process only, never a file or a document key):
  the `ConflictMemo` of probed `(head, master)` pairs, like `TerminalMemo`.
- `ConflictRound` is one round's view of it: the carried memo, the probes made this round with
  the paths they found, and the delivered order members (`heads`). `poll.read_conflicts` serves
  a verdict from it, or probes and observes into it; this use case probes the due pairs the
  decision passes did not.
- The write is a fact about a pair, not a step: a waiting member is not integrated, reviewed or
  landed because of it, and `landing_order` never reads it. A decision reads the record only
  through `rules.merge_conflicts_from`.

The guard (no lock is taken; a dead lock of a new command would read as an interrupted run):
a task is never written when `at_work` (a live child, or any lock record, live or dead) or when
it is in this round's `busy` set (an action of the round); the document is reloaded right before
the write and a record that already applies to the pair is left alone, except to add `paths` it
lacks. The exclusion is best effort against a concurrent manual `run` or `merge`: the worst case
is one write lost, which the next round repeats.

Cost: up to `CONFLICT_PROBES_MAX` probes (a fetch of the shas that are missing, then
`merge-tree`) and as many `record_closure` per round; no `gh` call."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime

from ..domain import conflict_memo, merge_conflict
from ..domain.conflict_memo import CONFLICT_PROBES_MAX, Conflict, ConflictMemo, Pair
from ..domain.merge_probe import MergeProbe
from .ports import Ports


@dataclass
class ConflictCarry:
    """What the poll loop keeps between rounds: the memo of probed pairs."""

    memo: ConflictMemo = field(default_factory=ConflictMemo)


def _exact(sha: str | None) -> bool:
    """Whether `sha` can be a memo key: non-empty text with no surrounding whitespace."""
    return bool(sha) and sha == sha.strip()


class ConflictRound:
    """One round's reads of the conflict probes. `memo` starts as the carry's memo, pruned for
    this master and one round older; `probes` holds what this round's probes found (a `None`
    probe is never kept); `heads` is `issue -> (task_id, pr_head)` of every delivered order
    member the round assessed, filled by `poll.evaluate_landing_order`."""

    def __init__(self, memo: ConflictMemo) -> None:
        self.memo = memo
        self.probes: dict[Pair, MergeProbe] = {}
        self.heads: dict[int, tuple[str, str]] = {}

    def served(self, head: str, master: str) -> bool | None:
        """The verdict the memo holds for the exact pair: `True` a conflict, `False` clean,
        `None` for a pair that is absent or `Unread`. An unread pair is never served as clean."""
        entry = self.memo.entries.get((head, master))
        if isinstance(entry, Conflict):
            return True
        if isinstance(entry, conflict_memo.Clean):
            return False
        return None

    def observe(self, head: str, master: str, probe: MergeProbe | None) -> None:
        """Memoize what a probe of the pair read; `None` is `Unread`, never clean."""
        if not (_exact(head) and _exact(master)):
            return
        verdict = None if probe is None else probe.conflicts
        self.memo = conflict_memo.observe(self.memo, (head, master), verdict)
        if probe is not None:
            self.probes[(head, master)] = probe


def begin_round(carry: ConflictCarry, master: str | None) -> ConflictRound:
    """The round's view of the carry: the memo advanced one round, pruned for `master`, and
    nothing else read. Without a master (the round did not ask for one) nothing is pruned."""
    memo = conflict_memo.next_round(carry.memo)
    if master is not None:
        memo = conflict_memo.prune(memo, master)
    return ConflictRound(memo)


def _line(label: str, probed: int, conflicts: int, written: int, skipped: int) -> str:
    return (
        f"agentic: poll: conflicts: {label}probed={probed} conflicts={conflicts} "
        f"written={written} skipped={skipped}"
    )


def record_conflicts(
    ports: Ports,
    round_: ConflictRound,
    master: str,
    *,
    at_work: Callable[[str], bool],
    busy: Collection[str],
    held: bool,
    dry_run: bool,
    now: datetime,
    out: list[str],
) -> ConflictMemo:
    """Probe the due pairs of the round's delivered members and write the conflicts found; return
    the memo for the carry. A held or dry round prunes and nothing else: no probe, no observe,
    no write. Otherwise at most `CONFLICT_PROBES_MAX` pairs are probed (a pair `read_conflicts`
    read this round is not due), and each pair that conflicts is written for a task that is not
    `at_work` and not in `busy`, with the paths the probe found. A clean or unread pair is
    never written."""
    round_.memo = conflict_memo.prune(round_.memo, master)
    if held or dry_run:
        out.append(_line("dry " if dry_run else "held ", 0, 0, 0, 0))
        return round_.memo
    heads = {n: head for n, (_, head) in round_.heads.items() if _exact(head)}
    chosen, round_.memo = conflict_memo.select(round_.memo, heads, master)
    probed = 0
    for _, head in chosen:
        round_.observe(head, master, ports.workspace.merge_conflicts(head, master))
        probed += 1
    conflicts = written = skipped = 0
    for issue in sorted(heads):
        task_id, head = round_.heads[issue]
        if not isinstance(round_.memo.entries.get((head, master)), Conflict):
            continue
        if at_work(task_id) or task_id in busy:
            skipped += 1
            continue
        existing = (ports.documents.load(task_id) or {}).get("merge_conflict")
        recorded = merge_conflict.applies(existing, head, master)
        probe = round_.probes.get((head, master))
        if probe is None:
            # A conflict an earlier round read, never written (its task was at work): the
            # paths are read again, within the same cap, only when no record applies.
            if recorded or probed >= CONFLICT_PROBES_MAX:
                continue
            probe = ports.workspace.merge_conflicts(head, master)
            probed += 1
            round_.observe(head, master, probe)
            if probe is None or not probe.conflicts:
                continue
        conflicts += 1
        if recorded and (merge_conflict.paths_of(existing) is not None or probe.paths is None):
            continue
        if _write(ports, task_id, head, master, existing, recorded, probe, now, out):
            written += 1
        else:
            skipped += 1
    out.append(_line("", probed, conflicts, written, skipped))
    return round_.memo


def _write(
    ports: Ports,
    task_id: str,
    head: str,
    master: str,
    existing: object,
    recorded: bool,
    probe: MergeProbe,
    now: datetime,
    out: list[str],
) -> bool:
    """The one `merge_conflict` write of the poller: through `merge_conflict.record`, for the pair
    the probe read. A record that already applies keeps its `at` and gains the paths."""
    at = now.isoformat()
    if recorded and isinstance(existing, Mapping) and isinstance(existing.get("at"), str):
        at = str(existing["at"])
    try:
        row = merge_conflict.record(head, master, at, probe.paths)
        ports.documents.record_closure(task_id, {"merge_conflict": row})
    except (ValueError, OSError) as error:
        out.append(f"agentic: poll: conflicts: {task_id} not recorded: {error}")
        return False
    return True
