"""Which security areas a unit touches. Pure, and the one place that decides what doubt means:
an unreadable diff, an invalid glob or a malformed declaration is every area. Nothing here
raises."""

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Final

from .security_surface import SECURITY_AREAS, SECURITY_GLOBS, SecurityArea
from .task_path import RiskHit, RiskUnreadable, risk_hits

_NO_EXTRA: Final[Mapping[SecurityArea, Sequence[str]]] = MappingProxyType({})


def union(stored: object, declared: object) -> list[SecurityArea]:
    """Both declarations joined, without repeats, in the order of `SECURITY_AREAS`: a stored area
    is never lost."""
    return _in_order(_declared(stored) | _declared(declared))


def derive(
    declared: object,
    paths: Sequence[str] | None,
    extra: Mapping[SecurityArea, Sequence[str]] = _NO_EXTRA,
) -> list[SecurityArea]:
    """The declaration joined with the areas the paths hit, in the order of `SECURITY_AREAS`.
    `paths` is `None` when the diff could not be read; `extra` adds globs to an area's built-in
    ones. A caller with no stored declaration passes `[]`."""
    found = _declared(declared)
    for area in SECURITY_AREAS:
        # One call per area: `risk_hits` returns only the first hit.
        verdict = risk_hits([(area, (*SECURITY_GLOBS[area], *extra.get(area, ())))], paths)
        if isinstance(verdict, RiskUnreadable):
            return list(SECURITY_AREAS)
        if isinstance(verdict, RiskHit):
            found.add(area)
    return _in_order(found)


def _declared(value: object) -> set[SecurityArea]:
    """The areas a declaration names: every one when it is not a list of known ids."""
    if isinstance(value, list) and all(item in SECURITY_AREAS for item in value):
        return {area for area in SECURITY_AREAS if area in value}
    return set(SECURITY_AREAS)


def _in_order(areas: set[SecurityArea]) -> list[SecurityArea]:
    return [area for area in SECURITY_AREAS if area in areas]
