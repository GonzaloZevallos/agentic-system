"""Whether a task's diff stays on the internal path (GH-1457): the third path of a feature or
bug task that changes no screen, copy or product rule. Pure: no file and no clock, the caller
hands in the diff. Nothing calls it yet."""

from __future__ import annotations

import glob
import posixpath
from collections.abc import Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Literal

from agentic.core.process.domain import master_gain
from agentic.core.process.domain.design import Capture

# The design direction file and the moodboard live under `docs/product/`, so they are covered.
FIXED_VETO = ("docs/product/**", "DESIGN_STANDARDS.md", "WRITING_STANDARDS.md")


@dataclass(frozen=True)
class InternalAllow:
    tests: tuple[str, ...]
    other: tuple[str, ...]


@dataclass(frozen=True)
class Internal:
    pass


@dataclass(frozen=True)
class Unreadable:
    pass


@dataclass(frozen=True)
class Visible:
    path: str
    reason: Literal["veto", "unlisted", "tests_rewritten"]


@dataclass(frozen=True)
class Veto:
    """The vetoes the product's design block adds, in the two kinds of glob they are matched as:
    `globs` segment by segment, `capture_globs` as the drawing check reads them."""

    globs: tuple[str, ...] = ()
    capture_globs: tuple[str, ...] = ()
    everything: bool = False


def design_veto(prototype: str, captures: Sequence[Capture], visual_globs: Sequence[str]) -> Veto:
    """The veto of a design block: the prototype and each capture image, literally (escaped, so
    a name with `[` matches itself), each capture's `paths` as written, and `visual_globs` as
    globs. A capture with no `paths` vetoes everything: `drawing.screens_due` holds it always due.

    The caller passes `(*visual.paths, *visual.harness)` of the `design.visual` block (GH-1527),
    or `()` when there is none: `harness` too, because a change to what takes the pictures must
    not skip the design roles. `criteria`, `examples` and `calibration` are not vetoed by this
    argument: a product that wants them vetoed keeps them under `docs/product/` or off its
    allow-list."""
    directory = glob.escape(prototype)
    return Veto(
        globs=(
            directory,
            f"{directory}/**",
            *(glob.escape(c.image) for c in captures),
            *visual_globs,
        ),
        capture_globs=tuple(pattern for c in captures for pattern in c.paths),
        everything=any(not c.paths for c in captures),
    )


def _vetoed(path: str, veto: Veto) -> bool:
    if veto.everything:
        return True
    if _any_matches((*FIXED_VETO, *veto.globs), path):
        return True
    # Not `master_gain.matches`: `drawing.screens_due` reads `Capture.paths` with `fnmatchcase`
    # on the whole path, so `*` crosses `/` and a narrower match here would let a drawing through.
    normal = posixpath.normpath(path)
    return any(fnmatchcase(normal, posixpath.normpath(p)) for p in veto.capture_globs)


def verdict(
    allow: InternalAllow,
    veto: Veto,
    touched: Sequence[str] | None,
    preexisting_changed: Sequence[str] | None,
) -> Internal | Visible | Unreadable:
    """The first rule that applies to the diff, its paths walked in sorted order.

    The caller reads the diff with `git diff --name-status --no-renames`: `touched` holds every
    path and `preexisting_changed` the M, T and D paths, so a rename is a delete plus an add.
    Anything missing or a glob that cannot be trusted is `Unreadable`, never `Internal`. A
    veto wins over the allow-list. Changing or deleting a test that existed, in a diff that
    also changes something else, is `tests_rewritten`; a pure test refactor is `Internal`."""
    if not touched or preexisting_changed is None or not set(preexisting_changed) <= set(touched):
        return Unreadable()
    if _refused(allow, veto):
        return Unreadable()
    paths = sorted(touched)
    listed = (*allow.tests, *allow.other)
    if not listed:
        return Visible(paths[0], "unlisted")
    for path in paths:
        if _vetoed(path, veto):
            return Visible(path, "veto")
    for path in paths:
        if not _any_matches(listed, path):
            return Visible(path, "unlisted")
    rewritten = [p for p in sorted(preexisting_changed) if _any_matches(allow.tests, p)]
    if rewritten and not all(_any_matches(allow.tests, path) for path in paths):
        return Visible(rewritten[0], "tests_rewritten")
    return Internal()


def _refused(allow: InternalAllow, veto: Veto) -> bool:
    footprint = master_gain.footprint_glob_refusal
    if any(footprint(g) or master_gain.glob_refusal(g) for g in (*allow.tests, *allow.other)):
        return True
    return any(footprint(g) for g in veto.globs)


def _any_matches(globs: Sequence[str], path: str) -> bool:
    return any(master_gain.matches(pattern, path) for pattern in globs)
