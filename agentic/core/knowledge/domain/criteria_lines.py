"""How a criteria document's lines are counted, and the cap on them (ADR-0055).

A leaf module: `knowledge` and `design_direction` both need the count and neither may import
the other.
"""

# A criteria document never grows silently: past this many lines it is reported, never
# refused or rewritten.
CRITERIA_MAX_LINES = 300


def line_count(text: str) -> int:
    """The one place a criteria document's lines are counted."""
    return len(text.splitlines())
