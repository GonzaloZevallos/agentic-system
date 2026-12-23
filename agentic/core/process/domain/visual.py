"""Which screens a diff makes due from the `design.visual` declarations (GH-1526, ADR-0124).
Pure: no git, no file and no clock, nothing is parsed, the caller hands in the diff, both
declarations and the files at base. Nothing calls it yet."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from agentic.core.process.domain import master_gain
from agentic.core.process.domain.design import Visual, VisualSize

Status = Literal["added", "modified", "type_changed", "deleted"]


@dataclass(frozen=True)
class DueScreen:
    """One screen to look at, and the states to look at it in."""

    screen: str
    states: tuple[str, ...]


@dataclass(frozen=True)
class Due:
    """`full` are the screens to look at in all their states, `sample` in one state each;
    `unclaimed` the added UI files no screen claims, `harness` the changed files of what takes
    the pictures; `sizes` and `themes` come from base."""

    full: tuple[DueScreen, ...] = ()
    sample: tuple[DueScreen, ...] = ()
    unclaimed: tuple[str, ...] = ()
    harness: tuple[str, ...] = ()
    sizes: tuple[VisualSize, ...] = ()
    themes: tuple[str, ...] = ()


def due(
    changes: Mapping[str, Status],
    base: Visual | None,
    head: Visual | None,
    base_files: Collection[str],
) -> Due:
    """What the diff makes due: `changes` is every changed path with its status (a rename is a
    delete plus an add) and `base_files` every path at base. A head declaration adds screens,
    states and claims on added files, and takes none of base's away: a screen or state it lacks
    stays, unless every file the screen claimed at base is deleted. Screens come in base order,
    then head's new ones; so do states; paths are sorted."""
    if base is None:
        return Due()
    harness = tuple(sorted(path for path in changes if _any_matches(base.harness, path)))
    counted = [path for path in changes if path not in harness and _any_matches(base.paths, path)]
    declared = base.screens
    at_head = head.screens if head is not None else ()
    claimed: set[str] = set()
    unclaimed: list[str] = []
    shared = False
    for path in counted:
        added = changes[path] == "added"
        claimers = {
            screen.screen
            for screen in (*declared, *(at_head if added else ()))
            if _any_matches(screen.paths, path)
        }
        claimed |= claimers
        if claimers:
            continue
        if added:
            unclaimed.append(path)
        else:
            shared = True
    states: dict[str, tuple[str, ...]] = {}
    for screen in (*declared, *at_head):
        states[screen.screen] = tuple(
            dict.fromkeys((*states.get(screen.screen, ()), *screen.states))
        )
    at_head_states = {screen.screen: screen.states for screen in at_head}
    for name in _gone(base, changes, base_files):
        if name not in at_head_states:
            del states[name]
        else:
            states[name] = tuple(s for s in states[name] if s in at_head_states[name])
    full = tuple(DueScreen(name, found) for name, found in states.items() if name in claimed)
    sample = tuple(
        DueScreen(name, found[:1])
        for name, found in states.items()
        if shared and name not in claimed
    )
    return Due(
        full=full,
        sample=sample,
        unclaimed=tuple(sorted(unclaimed)),
        harness=harness,
        sizes=base.sizes,
        themes=base.themes,
    )


def _gone(base: Visual, changes: Mapping[str, Status], base_files: Collection[str]) -> list[str]:
    """The base screens that claimed at least one file at base and whose claimed files are all
    deleted."""
    drawn = [
        path
        for path in base_files
        if _any_matches(base.paths, path) and not _any_matches(base.harness, path)
    ]
    gone = []
    for screen in base.screens:
        claimed = [path for path in drawn if _any_matches(screen.paths, path)]
        if claimed and all(changes.get(path) == "deleted" for path in claimed):
            gone.append(screen.screen)
    return gone


def _any_matches(globs: Sequence[str], path: str) -> bool:
    return any(master_gain.matches(pattern, path) for pattern in globs)
