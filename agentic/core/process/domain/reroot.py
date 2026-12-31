"""The rules of re-rooting. A part at the split depth cap (depth 2) whose plan does not fit
the size budget cannot split again: re-rooting replaces that leaf by a new root issue, a task of
its own. Lineage is how many times the work behind a body has been re-rooted, written as an HTML
comment in the body because the issue body is the one record every descendant reads.

Pure: texts and mappings in, texts, lists and verdicts out. Imports neither `rules` nor `task`,
so the markers it removes are its own copies of theirs, held in step by a test."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Literal

REROOT_MAX = 1
Refusal = Literal["not_a_part", "not_at_depth_cap", "not_fit_question", "reroot_capped"]
_LINEAGE = re.compile(r"<!-- agentic-reroot: #(\d+) count (\d+) -->")
# Copies of the markers `rules.split_marker` and `pull_request.closes_marker` write; the part
# and the depth are optional so every form ever written is removed.
_SPLIT = re.compile(r"<!-- agentic-split: \S+(?: part \d+)?(?: depth \d+)? -->")
_CLOSES = re.compile(r"<!-- agentic-closes: #\d+ -->")


def _marker(issue: int, count: int) -> str:
    return f"<!-- agentic-reroot: #{issue} count {count} -->"


def _lineage(body: str) -> tuple[int, int] | None:
    """The `(issue, count)` of the body's marker with the highest count, so a hand-edited body
    holding several never regains a re-root; `None` when it has none."""
    found = [(int(m.group(1)), int(m.group(2))) for m in _LINEAGE.finditer(body)]
    return max(found, key=lambda lineage: lineage[1]) if found else None


def count(body: str) -> int:
    """How many re-roots the body's lineage records, 0 without a marker."""
    lineage = _lineage(body)
    return lineage[1] if lineage else 0


def carry(source_body: str) -> str:
    """The lineage marker a body made from `source_body` must hold, or `""` for none."""
    lineage = _lineage(source_body)
    return _marker(*lineage) if lineage else ""


def root_body(l_body: str, l_issue: int, origin: tuple[str, int, int]) -> str:
    """The body of the new root issue made from leaf `l_issue`, whose split marker names
    `origin` as `(task id, part, depth)`. The leaf's split, closes and lineage markers are
    removed wherever they sit, fences included, because `rules.split_part_of` reads them there
    too; the lineage marker written counts this re-root."""
    kept = l_body
    for marker in (_SPLIT, _CLOSES, _LINEAGE):
        kept = marker.sub("", kept)
    task_id, part, depth = origin
    context = (
        f"Re-rooted from #{l_issue} (part {part} of {task_id} at split depth {depth}). "
        f"The plan and its interview are in `.agentic/tasks/GH-{l_issue}.md`"
    )
    return "\n\n".join([kept.rstrip(), context, _marker(l_issue, count(l_body) + 1)])


def refusal(
    part_of: tuple[str, int, int] | None, body: str, max_depth: int, fit_question: bool
) -> Refusal | None:
    """Why the leaf cannot be re-rooted, or `None` when it is eligible. `part_of` is what its
    split marker names and `max_depth` the split depth cap; the causes are checked in the order
    `Refusal` lists them."""
    if part_of is None:
        return "not_a_part"
    if part_of[2] < max_depth:
        return "not_at_depth_cap"
    if not fit_question:
        return "not_fit_question"
    if count(body) >= REROOT_MAX:
        return "reroot_capped"
    return None


def substituted(numbers: Sequence[int], replaced: Sequence[Mapping[str, object]]) -> list[int]:
    """`numbers` with each replaced part's successor in its place: a record's `issue` becomes
    its `by`, in one pass. A record that is not a map with an int `issue` and `by` is ignored,
    and a `replaced` that is not a sequence reads as none: it never raises. Of the records kept,
    the first per `issue` wins. The document reader is stricter about which entries it keeps."""
    successors: dict[int, int] = {}
    for record in replaced if isinstance(replaced, Sequence) else ():
        if not isinstance(record, Mapping):
            continue
        issue, by = record.get("issue"), record.get("by")
        # `type(...) is int`: a bool is an int to `isinstance` and is not an issue number.
        if type(issue) is int and type(by) is int:
            successors.setdefault(issue, by)
    return [successors.get(number, number) for number in numbers]
