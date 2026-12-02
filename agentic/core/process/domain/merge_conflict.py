"""The conflict git found merging a head with master, kept as a fact (GH-492, ADR-0080).

For a product that declares `ci:` the merge gate builds the head merged with master with git.
When that merge leaves unmerged paths, the conflict is a fact about exactly that head and
that master, and it is recorded as one row, `merge_conflict: {head, master, at}`, that each
write replaces. This module is the pure side: the row (`record`) and the one question it
answers (`applies`), with full commit ids compared by `rules.same_commit` and never by text.
It reads no file and calls no port; `rules.merge_conflicts_from` turns the answer into
`MergeFacts.conflicts`.

A row may also name the conflicting `paths` (GH-1229): an optional, bounded list that only a
reader of the row's detail uses. `paths_of` is its one reader and `record` its one writer, and
both judge it by the same rule (`_paths_ok`): a list that does not pass is left out whole,
never cut to a prefix and never filtered, so the row says "unknown paths", not "some paths".
`applies` never reads it."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

# The module, not the name: `rules` imports this one too, and reads it at call time.
from . import rules
from .presubmit import ID_FORBIDDEN
from .task import MergeConflictRecord

PATHS_MAX = 50
PATH_MAX_CHARS = 300
# C0, DEL, C1 and the Unicode line and paragraph separators, all written as escapes: a plain
# space must stay accepted, and an invisible literal in the source would hide what is rejected.
_UNSAFE_PATH = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def _path_ok(item: object) -> bool:
    """The rule for one path: non-empty text of at most `PATH_MAX_CHARS`, with no control
    character, no line or paragraph separator and no `presubmit.ID_FORBIDDEN` token."""
    return (
        isinstance(item, str)
        and 0 < len(item) <= PATH_MAX_CHARS
        and not any(bad in item for bad in ID_FORBIDDEN)
        and _UNSAFE_PATH.search(item) is None
    )


def _paths_ok(paths: Sequence[object]) -> bool:
    """The one rule for a list of paths, shared by `record` and `paths_of`: one to
    `PATHS_MAX` items, none repeated, each passing `_path_ok`."""
    return (
        0 < len(paths) <= PATHS_MAX
        and all(_path_ok(item) for item in paths)
        and len(set(paths)) == len(paths)
    )


def record(
    head: str, master: str, at: str, paths: Sequence[str] | None = None
) -> MergeConflictRecord:
    """The row a merge that left unmerged paths writes, for the pair it was read on. Without
    `paths` it is the three-key row it always was. A caller defect in `paths` (empty, a
    repeat, a non-text or empty item) raises `ValueError`; a list git output made unsafe to
    keep (too many, too long, control text) is left out whole."""
    row: MergeConflictRecord = {"head": head, "master": master, "at": at}
    if paths is None:
        return row
    if isinstance(paths, str) or not paths:
        raise ValueError("paths must be a non-empty sequence of strings")
    if any(not isinstance(item, str) or not item for item in paths):
        raise ValueError("a path must be non-empty text")
    if len(set(paths)) != len(paths):
        raise ValueError("paths must not repeat")
    if _paths_ok(paths):
        row["paths"] = list(paths)
    return row


def paths_of(record: object) -> tuple[str, ...] | None:
    """The conflicting paths a row names, the only reader of the key: `None` for a row that
    is not a mapping, has no `paths`, holds anything but a list, an empty one, or any item
    `_paths_ok` rejects. An empty list never means "no paths": it means unknown."""
    if not isinstance(record, Mapping):
        return None
    paths = record.get("paths")
    if not isinstance(paths, list) or not _paths_ok(paths):
        return None
    return tuple(paths)


def applies(record: Mapping[str, object] | None, head: str | None, master: str | None) -> bool:
    """Whether a recorded conflict is the one of `head` merged with `master`: the record is
    well formed (`head`, `master` and `at` all non-empty text) and both of its shas name the
    commits asked about, under `rules.same_commit`. Once either sha moved, a missing,
    malformed or `None` record, it is `False`: a record is never read for another pair."""
    if not isinstance(record, Mapping):
        return False
    recorded_head, recorded_master, at = record.get("head"), record.get("master"), record.get("at")
    if not (isinstance(recorded_head, str) and isinstance(recorded_master, str)):
        return False
    if not (isinstance(at, str) and at):
        return False
    return rules.same_commit(recorded_head, head) and rules.same_commit(recorded_master, master)
