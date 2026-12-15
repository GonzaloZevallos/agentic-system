"""Design sizes: how long a touched module and each touched function are, measured by the
system so no reviewer measures on its own and only a measured crossing can block.

A module is measured in physical lines and a function by `qualname`, from its `def` line to
its last line (decorators excluded, a nested function a figure of its own). What the Tech
Lead is handed is the net growth of the diff, never the standing size: a module or function
that crosses its cap, or that was already over it and grew, is a flag; one that was over it
and did not grow is nothing. A flag the same crossing at the reviewed head already showed
carries `REVIEWED_MARK`, and the review does not raise it again. The two caps live here and
nowhere else."""

from __future__ import annotations

import ast
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

MODULE_LINES_MAX = 1000
FUNCTION_LINES_MAX = 80

HEADING = "Design sizes"
REVIEWED_MARK = "already at reviewed head"
MODULE = "module"
CROSSING = "crossing"
GROWTH = "growth"


@dataclass(frozen=True)
class Texts:
    """One touched file's source at the base, at the head and at the reviewed head; `None` is
    a file the commit does not have (new, deleted, or no reviewed head yet)."""

    path: str
    base: str | None
    head: str | None
    reviewed: str | None


@dataclass(frozen=True)
class Sizes:
    """`lines` of the source and the length of each function by `qualname`; `functions` is
    `None` when the source does not parse, so the functions are unmeasured."""

    lines: int
    functions: Mapping[str, int] | None


@dataclass(frozen=True)
class Flag:
    """A cap a touched file crosses, or a figure already over a cap that grew. `before` is
    `None` for a file or function the base does not have."""

    path: str
    subject: str
    kind: str
    before: int | None
    after: int
    cap: int
    reviewed: bool = False


def measure(text: str | None) -> Sizes | None:
    """The sizes of `text`, or `None` when there is no such file."""
    if text is None:
        return None
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return Sizes(len(text.splitlines()), None)
    found: dict[str, int] = {}
    _collect(tree, "", found)
    return Sizes(len(text.splitlines()), found)


def _collect(node: ast.AST, prefix: str, found: dict[str, int]) -> None:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
            name = prefix + child.name
            length = (child.end_lineno or child.lineno) - child.lineno + 1
            found[name] = max(found.get(name, 0), length)
            _collect(child, f"{name}.<locals>.", found)
        elif isinstance(child, ast.ClassDef):
            _collect(child, f"{prefix}{child.name}.", found)
        elif isinstance(child, ast.stmt | ast.excepthandler | ast.match_case):
            _collect(child, prefix, found)


def _kind(before: int | None, after: int, cap: int) -> str | None:
    if after <= cap:
        return None
    if before is None or before <= cap:
        return CROSSING
    return GROWTH if after > before else None


def _between(path: str, base: Sizes | None, head: Sizes | None) -> list[Flag]:
    """The flags of `head` against `base`; functions only when both sides parse."""
    if head is None:
        return []
    before = base.lines if base else None
    found = [(MODULE, before, head.lines, MODULE_LINES_MAX)]
    if head.functions is not None and (base is None or base.functions is not None):
        old = (base.functions or {}) if base else {}
        found += [
            (name, old.get(name), length, FUNCTION_LINES_MAX)
            for name, length in head.functions.items()
        ]
    return [
        Flag(path, subject, kind, was, now, cap)
        for subject, was, now, cap in found
        if (kind := _kind(was, now, cap))
    ]


def flags(files: Sequence[Texts]) -> tuple[Flag, ...]:
    """Every flag of the diff, each marked when the reviewed text shows the same crossing (a
    growth only when nothing grew since: the same figure)."""
    out: list[Flag] = []
    for file in files:
        base = measure(file.base)
        seen = {
            flag.subject: flag
            for flag in _between(file.path, base, measure(file.reviewed))
            if file.reviewed is not None
        }
        for flag in _between(file.path, base, measure(file.head)):
            out.append(replace(flag, reviewed=_same(seen.get(flag.subject), flag)))
    return tuple(out)


def _same(earlier: Flag | None, flag: Flag) -> bool:
    if earlier is None or earlier.kind != flag.kind:
        return False
    return flag.kind == CROSSING or earlier.after == flag.after


def unparseable(files: Sequence[Texts]) -> tuple[str, ...]:
    """The paths whose head or base source does not parse: their functions are unmeasured."""
    return tuple(
        file.path
        for file in files
        if any(
            (sizes := measure(text)) is not None and sizes.functions is None
            for text in (file.base, file.head)
        )
    )


def _line(flag: Flag) -> str:
    where = "module" if flag.subject == MODULE else f"function `{flag.subject}`"
    was = "new" if flag.before is None else f"{flag.before}"
    verb = "crosses the cap" if flag.kind == CROSSING else "was over the cap and grew"
    mark = f" ({REVIEWED_MARK})" if flag.reviewed else ""
    return f"- `{flag.path}` {where} {verb} of {flag.cap} lines: {was} -> {flag.after}{mark}"


def block(files: Sequence[Texts], skipped: Sequence[str] = ()) -> str:
    """The `Design sizes` block the review is handed: the caps, what the diff takes over one
    with its before and after, and what could not be measured. `skipped` are the paths the
    system did not read (past its file limit)."""
    caps = f"{MODULE_LINES_MAX} lines for a module and {FUNCTION_LINES_MAX} for a function"
    found = flags(files)
    lines = [f"## {HEADING}", ""]
    if found:
        lines += [f"Caps: {caps}. Only what the diff takes over a cap is listed.", ""]
        lines += [_line(flag) for flag in found]
    else:
        lines.append(f"No touched module or function is over a cap of {caps}.")
    notes = [f"`{path}` (does not parse)" for path in unparseable(files)]
    notes += [f"`{path}` (past the file limit, not read)" for path in skipped]
    if notes:
        lines += ["", "Not measured: " + ", ".join(notes) + "."]
    return "\n".join(lines)


def unavailable() -> str:
    """The block when the touched files could not be listed: nothing is claimed."""
    return f"## {HEADING}\n\nNot measured: the system could not list the files the diff touches."
