"""Which security areas a unit touches. Pure."""

from collections.abc import Sequence

from .security_surface import SECURITY_AREAS, SECURITY_GLOBS, SecurityArea
from .task_path import RiskHit, risk_hits


def derive(declared: object, paths: Sequence[str] | None) -> list[SecurityArea]:
    """The declaration joined with the areas the paths hit, in the order of `SECURITY_AREAS`."""
    found: list[SecurityArea] = []
    for area in SECURITY_AREAS:
        # One call per area: `risk_hits` returns only the first hit.
        verdict = risk_hits([(area, SECURITY_GLOBS[area])], paths)
        if isinstance(verdict, RiskHit) or (isinstance(declared, list) and area in declared):
            found.append(area)
    return found
