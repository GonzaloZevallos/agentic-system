"""The closed vocabulary of security findings and the one text the system may publish about
one. Pure. Imports nothing from the domain: `task` imports from here."""

from collections.abc import Iterable, Mapping
from typing import Final, Literal, get_args

SecurityArea = Literal[
    "sign-in",
    "permissions",
    "tenant-data",
    "route-or-input",
    "external-content",
    "secrets",
    "dependencies",
    "ci-permissions",
]
SECURITY_AREAS: tuple[SecurityArea, ...] = get_args(SecurityArea)
# The finding category of a security row, and what prints when its area is not one of the eight.
SECURITY_CATEGORY: Final = "security"
UNKNOWN_AREA: Final = "unknown area"


def _area(row: Mapping[str, object]) -> str:
    """The row's area, or the placeholder: the stored value itself is never returned."""
    stored = row.get("security_area")
    return next((area for area in SECURITY_AREAS if area == stored), UNKNOWN_AREA)


def public_text(row: Mapping[str, object], task_id: str) -> str | None:
    """The only text publishable about a security row: its area and where the detail is.
    `None` for a row of another category."""
    if not _is_security(row):
        return None
    return f"security ({_area(row)}): detail in the task document of {task_id}"


def _is_security(row: Mapping[str, object]) -> bool:
    return row.get("category") == SECURITY_CATEGORY


def has_security(rows: Iterable[Mapping[str, object]]) -> bool:
    return any(_is_security(row) for row in rows)


def security_reason(rows: Iterable[Mapping[str, object]]) -> str | None:
    """The one fixed reason for the security rows: their distinct areas, in vocabulary
    order with the placeholder last. `None` when there is no security row."""
    found = {_area(row) for row in rows if _is_security(row)}
    if not found:
        return None
    ordered = [area for area in (*SECURITY_AREAS, UNKNOWN_AREA) if area in found]
    return f"security findings in: {', '.join(ordered)}"
