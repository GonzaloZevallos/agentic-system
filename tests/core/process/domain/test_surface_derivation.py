"""Which security areas a unit touches: the plan's declaration joined with what the paths hit."""

from agentic.core.process.domain.security_surface import SECURITY_AREAS
from agentic.core.process.domain.surface_derivation import derive

EVERY = list(SECURITY_AREAS)


def test_the_declaration_alone_is_returned_in_the_closed_order_without_repeats():
    declared = ["secrets", "sign-in", "secrets"]

    assert derive(declared, ["docs/readme.md"]) == ["sign-in", "secrets"]
