"""The typed reading of `git merge-tree --write-tree --name-only -z` (GH-1229, part 1a).

This module is the only place where the bytes git prints become text, and the only one that
reads merge-tree's structure: `parse_merge_tree` for the verdict and the conflicting files,
`merged_tree` for the tree of a clean merge. `conflicts` comes from the exit code alone (0 clean,
1 a conflict, anything else is unread and gives `None`). `paths` is a second, stricter fact:
the files whose contents conflict, filled only when the whole output is recognised, and
`None` ("unknown") otherwise. A conflict never gets `()`: an empty tuple would say "a conflict
with no file", which no caller could tell from a clean merge that was read badly.

The grammar of a `-z` output (git 2.38 and later; older git rejects `--write-tree` with exit
129, which is `None`):

    <oid> NUL (<conflicted path> NUL)* NUL (<n> NUL <path> NUL x n <type> NUL <message> NUL)*

The type token of a content conflict is `CONFLICT (contents)` while the message text reads
`Merge conflict in`: only the token is read, never the prose. `paths` is filled only when
every message has exactly one path and a type of `Auto-merging` or `CONFLICT (contents)`,
the conflicted path list equals the paths of the `CONFLICT (contents)` messages, no path
repeats and nothing trails the last message. Every other conflict (modify/delete, add/add,
rename/rename, file/directory, binary) and any malformed output gives `paths=None`; the
caller resolves nothing for an unknown path set.

A later part that persists `paths` must cap them and store `None` above the cap, never a
truncated tuple: a cut list would read as the whole set.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_OID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_CLEAN, _CONFLICT = 0, 1
_AUTO_MERGING = "Auto-merging"
_CONTENTS = "CONFLICT (contents)"


@dataclass(frozen=True)
class MergeProbe:
    """What merging two commits in the object database showed: `conflicts` is the verdict;
    `paths` the conflicting files when all of them are plain content conflicts, `()` for a
    clean merge read in full, and `None` when they are not known."""

    conflicts: bool
    paths: tuple[str, ...] | None


def parse_merge_tree(stdout: bytes, exit_code: int) -> MergeProbe | None:
    """`MergeProbe` for the bytes `git merge-tree --write-tree --name-only -z` printed and
    its exit code, `None` when the exit is neither 0 nor 1. Never raises: output it does not
    recognise gives the verdict of the exit code with `paths=None`."""
    if exit_code not in (_CLEAN, _CONFLICT):
        return None
    conflicts = exit_code == _CONFLICT
    try:
        text = stdout.decode("utf-8")
    except UnicodeDecodeError:
        return MergeProbe(conflicts, None)
    return MergeProbe(conflicts, _paths(text, conflicts))


def merged_tree(stdout: bytes, exit_code: int) -> str | None:
    """The tree oid of a clean merge: exit 0 and output that is exactly one oid and a NUL.
    A conflict prints an oid too, so the exit code is part of the reading; anything else is
    `None`."""
    if exit_code != _CLEAN or not stdout.endswith(b"\0"):
        return None
    oid = stdout[:-1].decode("ascii", errors="replace")
    return oid if _OID.fullmatch(oid) else None


def _paths(text: str, conflicts: bool) -> tuple[str, ...] | None:
    fields = text.split("\0")
    if len(fields) < 2 or fields.pop() != "" or not _OID.fullmatch(fields[0]):
        return None
    if not conflicts:
        return () if len(fields) == 1 else None
    rest = fields[1:]
    if "" not in rest:
        return None
    boundary = rest.index("")
    listed, messages = rest[:boundary], rest[boundary + 1 :]
    if not listed or len(set(listed)) != len(listed):
        return None
    contents = _content_conflicts(messages)
    if contents is None or sorted(contents) != sorted(listed):
        return None
    return tuple(listed)


def _content_conflicts(messages: list[str]) -> list[str] | None:
    """The path of every `CONFLICT (contents)` message, `None` when any message is another
    type or has another shape than `1 NUL path NUL type NUL text`."""
    contents: list[str] = []
    if len(messages) % 4 != 0:
        return None
    for count, path, kind, _text in zip(*(iter(messages),) * 4, strict=True):
        if count != "1" or not path:
            return None
        if kind == _CONTENTS:
            contents.append(path)
        elif kind != _AUTO_MERGING:
            return None
    return contents
