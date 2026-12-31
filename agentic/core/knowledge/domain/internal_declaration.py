"""The product's `internal_paths` declaration (GH-1457): the paths a task on the internal path
may touch, as `{tests: [globs], other: [globs]}`."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from agentic.core.process.domain import master_gain

SUB_KEYS = ("tests", "other")

Key = Literal["internal_paths", "internal_paths.tests", "internal_paths.other"]
Reason = (
    master_gain.FootprintGlobRefusal
    | master_gain.GlobRefusal
    | Literal["not_a_mapping", "empty_declaration", "unknown_key", "not_a_list", "duplicate"]
)


class InvalidInternalPaths(ValueError):
    """A present `internal_paths` that cannot be trusted: which key, and one closed reason."""

    def __init__(self, source: object, key: Key, reason: Reason):
        super().__init__(f"{source}: `{key}` is refused: {reason}")
        self.key = key
        self.reason = reason


@dataclass(frozen=True)
class InternalDeclaration:
    tests: tuple[str, ...]
    other: tuple[str, ...]


# A product that declares nothing lets the internal path touch nothing.
CLOSED = InternalDeclaration((), ())


def internal_paths(data: object, source: object) -> InternalDeclaration:
    """The declared globs of each list, stripped. An absent key reads `CLOSED`; a present one
    that is not a mapping of `tests` and `other` to lists of safe, distinct globs raises
    `InvalidInternalPaths`, and nothing else."""
    if not isinstance(data, dict) or "internal_paths" not in data:
        return CLOSED
    value = data["internal_paths"]
    if not isinstance(value, dict):
        raise InvalidInternalPaths(source, "internal_paths", "not_a_mapping")
    if not value:
        raise InvalidInternalPaths(source, "internal_paths", "empty_declaration")
    if any(name not in SUB_KEYS for name in value):
        raise InvalidInternalPaths(source, "internal_paths", "unknown_key")
    seen: set[str] = set()
    return InternalDeclaration(
        _globs(value, "tests", "internal_paths.tests", source, seen),
        _globs(value, "other", "internal_paths.other", source, seen),
    )


def _globs(
    declared: dict[object, object], name: str, key: Key, source: object, seen: set[str]
) -> tuple[str, ...]:
    """The list under `name`, `()` when it is not there; `seen` holds the globs of both lists."""
    if name not in declared:
        return ()
    entries = declared[name]
    if not isinstance(entries, list) or not entries:
        raise InvalidInternalPaths(source, key, "not_a_list")
    found: list[str] = []
    for entry in entries:
        if not isinstance(entry, str):
            raise InvalidInternalPaths(source, key, "not_a_list")
        glob = entry.strip()
        if reason := master_gain.footprint_glob_refusal(glob) or master_gain.glob_refusal(glob):
            raise InvalidInternalPaths(source, key, reason)
        if glob in seen:
            raise InvalidInternalPaths(source, key, "duplicate")
        seen.add(glob)
        found.append(glob)
    return tuple(found)
