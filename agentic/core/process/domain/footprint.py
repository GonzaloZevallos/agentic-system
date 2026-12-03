"""The footprint of a task: the set of repo paths it is expected to touch (glossary: Huella
de tarea).

Admission uses it to hold back a candidate whose paths overlap a task already in flight.
`None` means *unknown*, and an unknown footprint is always admitted and blocks nobody;
`frozenset()` is never a footprint. Every path that enters a footprint, or is compared,
comes out of the single `_clean` step. Matching goes through `master_gain.matches` and
`size_budget.classify`: this module has no matcher, glob validator or lockfile list of its
own. It reads no file and no clock."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from agentic.core.process.domain import master_gain
from agentic.core.process.domain.size_budget import classify

Footprint = frozenset[str] | None
Holder = Literal["live", "landing", "external", "human"]

# Strongest holder first: a task live in a worktree outranks one landing, and so on.
_PRECEDENCE: tuple[Holder, ...] = ("live", "landing", "external", "human")

MAX_PATHS = 40
FILE_NAMES = ("Makefile", "Dockerfile", "LICENSE")
ROOT_EXTENSIONS = ("md", "toml", "yaml", "yml", "json", "lock", "cfg", "ini", "txt")

_FORBIDDEN = frozenset("()`:,;=<>{}\"'")
_GLOB_CHARS = frozenset("*?[")
_SPAN = re.compile(r"(?<!`)`([^`\n]+)`(?!`)")
_BULLET = re.compile(r"\s*[-*]\s+(.*)")


@dataclass(frozen=True)
class Blocker:
    """A task in flight whose footprint overlaps the candidate's, and how it holds it."""

    issue: int
    holder: Holder


@dataclass(frozen=True)
class Row:
    """One task in flight: its strongest holder, its known paths and the hotspots they touch."""

    issue: int
    holder: Holder
    paths: frozenset[str]
    touched: frozenset[int]


@dataclass(frozen=True)
class Candidate:
    """One task waiting to be admitted: its footprint (None when unknown) and its hotspots."""

    issue: int
    paths: Footprint
    touched: frozenset[int]


def ignored(path: str, generated_globs: Sequence[str], ignore_globs: Sequence[str]) -> bool:
    """Whether a path never counts toward a footprint: generated for the size budget
    (lockfiles by basename, and the globs the caller passes: docs and generated) or matched
    by a `footprint_ignore` glob. Test paths, written docs and prompts stay."""
    if classify(path, generated_globs) == "generated":
        return True
    return any(master_gain.matches(glob, path) for glob in ignore_globs)


def normalise(
    paths: Iterable[str], generated_globs: Sequence[str], ignore_globs: Sequence[str]
) -> Footprint:
    """The footprint of `paths`: repo-relative POSIX, deduped, without the ignored ones;
    None when nothing is left. A refused ignore glob raises ValueError, never dropped."""
    for glob in ignore_globs:
        _refuse(glob, "footprint_ignore glob")
    kept = {
        cleaned
        for path in paths
        if (cleaned := _clean(path)) is not None
        and not ignored(cleaned, generated_globs, ignore_globs)
    }
    return frozenset(kept) if kept else None


def parse_body(body: str) -> tuple[str, ...] | None:
    """The file paths an issue body declares, in first-seen order: its `Files` list first
    (read with the listed rule), then the backticked spans of the prose (read with the
    strict rule). None when none are accepted or when more than `MAX_PATHS` are."""
    listed: list[str] = []
    prose: list[str] = []
    fence: str | None = None
    in_list = False
    for line in body.splitlines():
        stripped = line.strip()
        if fence is not None:
            if stripped.startswith(fence):
                fence = None
            continue
        if stripped.startswith(("```", "~~~")):
            fence = stripped[:3]
            in_list = False
            continue
        prose.extend(_SPAN.findall(line))
        if in_list:
            bullet = _BULLET.fullmatch(line)
            if bullet is not None:
                listed.append(_first_candidate(bullet.group(1)))
                continue
            in_list = False
        if _is_files_heading(line):
            in_list = True
    seen: dict[str, None] = {}
    for token, is_listed in [(t, True) for t in listed] + [(t, False) for t in prose]:
        cleaned = _file_token(token, listed=is_listed)
        if cleaned is not None:
            seen[cleaned] = None
    if not seen or len(seen) > MAX_PATHS:
        return None
    return tuple(seen)


def issue_number(url: str) -> int | None:
    """The number an issue URL ends in, or None when its last segment is not all digits (a
    trailing slash is ignored). The one parser of tracker URLs the footprint reads share."""
    tail = url.rstrip("/").rsplit("/", 1)[-1]
    return int(tail) if tail.isdigit() else None


def overlaps(a: Footprint, b: Footprint, hotspots: Sequence[str]) -> bool:
    """Whether two footprints share a path, or each holds a path matched by one hotspot glob.
    Both are meant to be `normalise` output: paths are compared as given, not cleaned here."""
    if a is None or b is None:
        return False
    if a & b:
        return True
    return any(
        any(master_gain.matches(glob, path) for path in a)
        and any(master_gain.matches(glob, path) for path in b)
        for glob in hotspots
    )


class Admission:
    """What one poll round needs to decide admission: the tasks in flight, the candidates,
    each candidate's direct stacked parent and the hotspot globs. A frozen value.

    The hotspot indices each footprint touches are computed once here, so comparing two
    footprints is a path intersection or an index intersection, never a pairwise match."""

    __slots__ = ("candidates", "hotspots", "parents", "rows")

    rows: tuple[Row, ...]
    candidates: tuple[Candidate, ...]
    parents: tuple[tuple[int, int], ...]
    hotspots: tuple[str, ...]

    def __init__(
        self,
        rows: Iterable[tuple[int, Holder, Footprint]] = (),
        candidates: Mapping[int, Footprint] | None = None,
        parents: Mapping[int, int] | None = None,
        hotspots: Iterable[str] = (),
    ) -> None:
        known = dict(candidates or {})
        links = dict(parents or {})
        globs = tuple(dict.fromkeys(hotspots))
        for glob in globs:
            _refuse(glob, "hotspot glob")
        for issue, parent in links.items():
            if issue not in known:
                raise ValueError(f"parent of #{issue} given but #{issue} is not a candidate")
            if parent == issue:
                raise ValueError(f"#{issue} cannot be its own stacked parent")
        grouped: dict[int, tuple[Holder, frozenset[str]]] = {}
        for issue, holder, paths in rows:
            checked = _checked(paths, f"in-flight #{issue}")
            if checked is None:
                continue
            before = grouped.get(issue)
            grouped[issue] = (
                (holder, checked) if before is None else _merged(before, (holder, checked))
            )
        for issue, paths in known.items():
            _checked(paths, f"candidate #{issue}")
        cache: dict[str, frozenset[int]] = {}

        def touched(paths: frozenset[str]) -> frozenset[int]:
            for path in paths:
                if path not in cache:
                    cache[path] = frozenset(
                        index for index, glob in enumerate(globs) if master_gain.matches(glob, path)
                    )
            return frozenset().union(*(cache[path] for path in paths))

        self._fill(
            tuple(
                Row(issue, holder, paths, touched(paths))
                for issue, (holder, paths) in sorted(grouped.items())
            ),
            tuple(
                Candidate(issue, paths, touched(paths) if paths is not None else frozenset())
                for issue, paths in sorted(known.items())
            ),
            tuple(sorted(links.items())),
            globs,
        )

    @classmethod
    def _built(
        cls,
        rows: tuple[Row, ...],
        candidates: tuple[Candidate, ...],
        parents: tuple[tuple[int, int], ...],
        hotspots: tuple[str, ...],
    ) -> Admission:
        """An Admission from data already computed, with no `matches` call."""
        built = object.__new__(cls)
        built._fill(rows, candidates, parents, hotspots)
        return built

    def _fill(
        self,
        rows: tuple[Row, ...],
        candidates: tuple[Candidate, ...],
        parents: tuple[tuple[int, int], ...],
        hotspots: tuple[str, ...],
    ) -> None:
        object.__setattr__(self, "rows", rows)
        object.__setattr__(self, "candidates", candidates)
        object.__setattr__(self, "parents", parents)
        object.__setattr__(self, "hotspots", hotspots)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError(f"Admission is frozen: cannot set {name}")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"Admission is frozen: cannot delete {name}")

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Admission):
            return NotImplemented
        return self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())

    def __repr__(self) -> str:
        return f"Admission(rows={self.rows!r}, candidates={self.candidates!r})"

    def _key(self) -> tuple[object, ...]:
        return (self.rows, self.candidates, self.parents, self.hotspots)

    def candidate(self, issue: int) -> Candidate | None:
        """The candidate for an issue, or None when it is not one."""
        return next((c for c in self.candidates if c.issue == issue), None)

    def parent_of(self, issue: int) -> int | None:
        """The direct stacked parent of a candidate, or None."""
        return next((parent for child, parent in self.parents if child == issue), None)


def blockers(admission: Admission, candidate: int) -> tuple[Blocker, ...]:
    """The tasks in flight that hold a candidate back, sorted by issue. A candidate never
    waits for itself or for its direct stacked parent (a grandparent and a sibling still
    count). An unknown footprint is blocked by nobody."""
    mine = admission.candidate(candidate)
    if mine is None or mine.paths is None:
        return ()
    parent = admission.parent_of(candidate)
    return tuple(
        Blocker(row.issue, row.holder)
        for row in admission.rows
        if row.issue not in (candidate, parent)
        and (mine.paths & row.paths or mine.touched & row.touched)
    )


def blocker(admission: Admission, candidate: int) -> int | None:
    """The first blocker's issue, or None when nothing holds the candidate back."""
    found = blockers(admission, candidate)
    return found[0].issue if found else None


def admitted(admission: Admission, issue: int) -> Admission:
    """The admission after the candidate starts: its footprint joins as `live`. A candidate
    with an unknown footprint adds nothing. No `matches` call: the indices are reused."""
    mine = admission.candidate(issue)
    if mine is None or mine.paths is None:
        return admission
    rows = {row.issue: row for row in admission.rows}
    before = rows.get(issue)
    rows[issue] = Row(
        issue,
        "live",
        mine.paths if before is None else before.paths | mine.paths,
        mine.touched if before is None else before.touched | mine.touched,
    )
    return Admission._built(
        tuple(rows[key] for key in sorted(rows)),
        admission.candidates,
        admission.parents,
        admission.hotspots,
    )


def _clean(path: str) -> str | None:
    """The one cleaning step: repo-relative POSIX with `./` and duplicate slashes removed;
    None for an absolute path, a directory spelling (trailing slash), a `..` segment or
    nothing left."""
    if path.startswith("/") or path.endswith("/"):
        return None
    segments = path.split("/")
    if ".." in segments:
        return None
    return "/".join(part for part in segments if part not in ("", ".")) or None


def _refuse(glob: str, what: str) -> None:
    reason = master_gain.glob_refusal(glob)
    if reason is not None:
        raise ValueError(f"{what} {glob!r} refused: {reason}")


def _checked(paths: Footprint, what: str) -> frozenset[str] | None:
    """The paths when they are a valid footprint; ValueError for an empty set or a path
    `_clean` would change."""
    if paths is None:
        return None
    if not paths:
        raise ValueError(f"{what}: an empty set is not a footprint (use None for unknown)")
    for path in paths:
        if _clean(path) != path:
            raise ValueError(f"{what}: path {path!r} is not clean")
    return paths


def _merged(
    first: tuple[Holder, frozenset[str]], second: tuple[Holder, frozenset[str]]
) -> tuple[Holder, frozenset[str]]:
    holder = min(first[0], second[0], key=_PRECEDENCE.index)
    return holder, first[1] | second[1]


def _is_files_heading(line: str) -> bool:
    if line.startswith(">"):
        return False
    text = line.strip().lstrip("#* ").rstrip("* ")
    return text.removesuffix(":") == "Files"


def _first_candidate(bullet: str) -> str:
    span = _SPAN.search(bullet)
    if span is not None:
        return span.group(1)
    words = bullet.split()
    return words[0] if words else ""


def _file_token(token: str, *, listed: bool) -> str | None:
    """The cleaned path when a token can be a repo-relative file path, else None. A listed
    token needs only that; one found in prose must also look like a file."""
    if any(char.isspace() or char in _FORBIDDEN or char in _GLOB_CHARS for char in token):
        return None
    cleaned = _clean(token)
    if cleaned is None:
        return None
    if listed:
        return cleaned
    name = cleaned.rpartition("/")[2]
    if "/" in cleaned:
        looks_like_file = "." in name[1:] or name in FILE_NAMES
    else:
        looks_like_file = name in FILE_NAMES or (
            "." in name[1:] and name.rpartition(".")[2] in ROOT_EXTENSIONS
        )
    return cleaned if looks_like_file else None
