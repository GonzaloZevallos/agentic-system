"""Ambient reads: the clock and environment reads a diff adds to the code that must reach them
through ports (a plan invariant), decided by AST so a docstring, a comment, a bare import or a
moved read never counts.

Only real nodes count, with import aliases resolved: a call to one of `CALLS` and a read of
`os.environ`. Only the paths `counts` accepts are looked at (`domain/` and `application/`
under `agentic/`; adapters, the composition root and tests read the world on purpose).
What is new is a per-symbol multiset over every touched counting file, base against head: a
symbol whose total did not grow yields nothing, so a read moved inside a file or between two
touched files is not new. This module owns the symbols and the paths; no prompt or other
module lists them."""

from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from .design_size import REVIEWED_MARK, Texts

# What a call is counted under, by the dotted name an alias resolves to.
CALLS: Mapping[str, str] = {
    "datetime.datetime.now": "datetime.now",
    "datetime.datetime.utcnow": "datetime.utcnow",
    "datetime.datetime.today": "datetime.today",
    "datetime.date.today": "date.today",
    "time.time": "time.time",
    "time.monotonic": "time.monotonic",
    "os.getenv": "os.getenv",
}
ENVIRON = "os.environ"

HEADING = "New clock and environment reads"
ROOT = "agentic"
COUNTED_DIRECTORIES = ("domain", "application")
EXCLUDED_DIRECTORIES = ("adapters", "tests")
EXCLUDED_FILES = ("composition.py",)


@dataclass(frozen=True)
class Read:
    path: str
    line: int
    symbol: str
    reviewed: bool = False


def counts(path: str) -> bool:
    """Whether `path` is a file whose reads are counted."""
    parts = path.split("/")
    directories = parts[1:-1]
    return (
        parts[0] == ROOT
        and parts[-1] not in EXCLUDED_FILES
        and any(name in COUNTED_DIRECTORIES for name in directories)
        and not any(name in EXCLUDED_DIRECTORIES for name in directories)
    )


def _aliases(tree: ast.AST) -> dict[str, str]:
    """The dotted name each imported name stands for, from every import in the file."""
    names: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    names[alias.asname] = alias.name
                else:
                    root = alias.name.partition(".")[0]
                    names[root] = root
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                names[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return names


def _dotted(node: ast.expr, names: Mapping[str, str]) -> str | None:
    if isinstance(node, ast.Name):
        return names.get(node.id)
    if isinstance(node, ast.Attribute):
        inner = _dotted(node.value, names)
        return f"{inner}.{node.attr}" if inner else None
    return None


def reads_in(text: str) -> list[Read] | None:
    """Every counted read in `text`, in source order; `None` when it does not parse."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    names = _aliases(tree)
    found: list[Read] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            symbol = CALLS.get(_dotted(node.func, names) or "")
        elif isinstance(node, ast.Attribute | ast.Name) and isinstance(node.ctx, ast.Load):
            symbol = ENVIRON if _dotted(node, names) == ENVIRON else None
        else:
            symbol = None
        if symbol:
            found.append(Read("", node.lineno, symbol))
    return sorted(found, key=lambda read: (read.line, read.symbol))


def _counted(text: str | None) -> tuple[Counter[str], list[Read]] | None:
    """The reads of `text` per symbol, nothing for a missing file, `None` when unparseable."""
    reads = [] if text is None else reads_in(text)
    if reads is None:
        return None
    return Counter(read.symbol for read in reads), reads


@dataclass(frozen=True)
class _Measured:
    file: Texts
    base: Counter[str]
    head: Counter[str]
    reads: list[Read]


def new_reads(files: Sequence[Texts]) -> tuple[Read, ...]:
    """The head's occurrences of every symbol whose total grew over the counting files, in the
    files where it grew, each marked when the reviewed text has the same count there."""
    measured = []
    for file in files:
        base = _counted(file.base) if counts(file.path) else None
        head = _counted(file.head) if counts(file.path) else None
        if base is not None and head is not None:
            measured.append(_Measured(file, base[0], head[0], head[1]))
    grew = {
        symbol
        for symbol in {s for item in measured for s in item.head}
        if sum(item.head[symbol] for item in measured) > sum(item.base[symbol] for item in measured)
    }
    out: list[Read] = []
    for item in measured:
        reviewed = _counted(item.file.reviewed) if item.file.reviewed is not None else None
        for symbol in sorted(grew):
            if item.head[symbol] <= item.base[symbol]:
                continue
            same = reviewed is not None and reviewed[0][symbol] == item.head[symbol]
            out += [
                Read(item.file.path, read.line, symbol, same)
                for read in item.reads
                if read.symbol == symbol
            ]
    return tuple(out)


def unparseable(files: Sequence[Texts]) -> tuple[str, ...]:
    """The counting paths whose base or head does not parse."""
    return tuple(
        file.path
        for file in files
        if counts(file.path) and None in (_counted(file.base), _counted(file.head))
    )


def section(files: Sequence[Texts]) -> str:
    """The block's section on new reads: each one with file, line and symbol, or one fixed
    line when there is none."""
    symbols = ", ".join(f"`{name}`" for name in (*dict.fromkeys(CALLS.values()), ENVIRON))
    lines = [f"### {HEADING}", ""]
    found = new_reads(files)
    if found:
        lines.append(f"Read through ports, never directly ({symbols}); these are new in the diff:")
        lines.append("")
        for read in found:
            mark = f" ({REVIEWED_MARK})" if read.reviewed else ""
            lines.append(f"- `{read.path}:{read.line}` reads `{read.symbol}`{mark}")
    else:
        lines.append(f"The diff adds no read of {symbols} under `domain/` or `application/`.")
    if broken := unparseable(files):
        listed = ", ".join(f"`{path}`" for path in broken)
        lines += ["", f"Not measured (does not parse): {listed}."]
    return "\n".join(lines)
