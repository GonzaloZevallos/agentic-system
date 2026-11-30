"""Whether a pass on a pull request may stand when master's gain since that pass is path-disjoint
from the PR (glossary: Veredicto del delta, ADR-0045 amendment).

Pure: no git, no file, no clock, no env. The paths and shas come from the caller; this module
only decides. `delta_verdict` is the one place the verdict is computed, and every path check
goes through the matcher of the module that owns the list: `master_gain.never_inert`,
`presubmit.fallback_hit` (the stack's `affected_fallback`) and `docs.owned_path` (`docs.paths`).
It defines no path list and no matcher of its own."""

from __future__ import annotations

import posixpath
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from agentic.core.process.domain import docs, master_gain, presubmit

DeltaMode = Literal["trust", "affected", "full"]
DeltaCause = Literal[
    "disjoint",
    "overlap",
    "input_touched",
    "unreadable",
    "not_ancestor",
    "empty_gain",
    "not_declared",
    "stacked",
]

# The mode each cause permits: the one table `DeltaVerdict.mode` reads.
_MODE_OF: Mapping[DeltaCause, DeltaMode] = {
    "disjoint": "trust",
    "overlap": "affected",
    "input_touched": "full",
    "unreadable": "full",
    "not_ancestor": "full",
    "empty_gain": "full",
    "not_declared": "full",
    "stacked": "full",
}


@dataclass(frozen=True)
class DeltaVerdict:
    """What the rule decided, as its `cause`. `mode` is derived from the cause by `_MODE_OF`,
    so a verdict whose mode disagrees with its cause cannot be built. It is the mode the rule
    PERMITS, never what a merge ran: a merge record carries its own field for that."""

    cause: DeltaCause

    @property
    def mode(self) -> DeltaMode:
        return _MODE_OF[self.cause]


def delta_verdict(
    pr_paths: Sequence[str] | None,
    gain_paths: Sequence[str] | None,
    green_master: str,
    current_master: str,
    is_ancestor: bool,
    stacked: bool,
    declared: bool,
    fallback_globs: Sequence[str],
    docs_paths: Sequence[str],
    setup_commands: Sequence[str],
) -> DeltaVerdict:
    """Whether the pass recorded on a head merged with `green_master` may stand now that master
    is at `current_master`, given the paths the PR touches (`pr_paths`) and the paths master
    gained since (`gain_paths`). `None` for either list means it could not be read.

    The first step that holds decides:

    1. not `declared` -> `not_declared`.
    2. `stacked` -> `stacked`, without reading any delta input.
    3. -> `unreadable` when `pr_paths` is None, `gain_paths` is None, `pr_paths` is empty, or a
       PR path normalises outside the repository (starts with `/` or `../`, or is `.` or `..`).
    4. a normalised PR path is the stack file -> `input_touched`.
    5. `green_master` is not an ancestor of `current_master` -> `not_ancestor`.
    6. the shas are equal but the gain is not empty -> `unreadable`.
    7. an empty gain between different shas -> `empty_gain`.
    8. a normalised gain path is never inert (`master_gain.never_inert`), hits a fallback glob
       (`presubmit.fallback_hit`) or is under `docs_paths` (`docs.owned_path`) ->
       `input_touched`.
    9. a normalised gain path is one of the normalised PR paths -> `overlap`.
    10. otherwise -> `disjoint`, which includes equal shas with an empty gain.

    Callers build both path lists from a diff taken without rename detection (`--no-renames`),
    so a rename contributes both its old and its new name; the rule cannot see renames.
    Path-disjoint is not semantic disjointness: the caller decides what it does with `trust`.
    Declared globs are matched as written; only paths are normalised."""
    if not declared:
        return DeltaVerdict("not_declared")
    if stacked:
        return DeltaVerdict("stacked")
    if pr_paths is None or gain_paths is None or not pr_paths:
        return DeltaVerdict("unreadable")
    pr_normal = {_normal(path) for path in pr_paths}
    if any(_outside_repo(path) for path in pr_normal):
        return DeltaVerdict("unreadable")
    if master_gain.STACK_FILE in pr_normal:
        return DeltaVerdict("input_touched")
    if not is_ancestor:
        return DeltaVerdict("not_ancestor")
    if green_master == current_master and gain_paths:
        return DeltaVerdict("unreadable")
    if not gain_paths:
        return (
            DeltaVerdict("disjoint")
            if green_master == current_master
            else DeltaVerdict("empty_gain")
        )
    gain_normal = [_normal(path) for path in gain_paths]
    if any(_voids_trust(path, fallback_globs, docs_paths, setup_commands) for path in gain_normal):
        return DeltaVerdict("input_touched")
    if pr_normal.intersection(gain_normal):
        return DeltaVerdict("overlap")
    return DeltaVerdict("disjoint")


def _normal(path: str) -> str:
    return posixpath.normpath(path)


def _outside_repo(normal: str) -> bool:
    return normal.startswith(("/", "../")) or normal in (".", "..")


def _voids_trust(
    path: str,
    fallback_globs: Sequence[str],
    docs_paths: Sequence[str],
    setup_commands: Sequence[str],
) -> bool:
    return (
        master_gain.never_inert(path, setup_commands)
        or any(presubmit.fallback_hit(glob, path) for glob in fallback_globs)
        or docs.owned_path(docs_paths, path)
    )
