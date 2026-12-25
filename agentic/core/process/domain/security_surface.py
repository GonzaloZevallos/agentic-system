"""The closed vocabulary of security areas, the paths that reveal each one, and the one text the
system may publish about a security finding. Pure. Imports nothing from the domain: `task`
imports from here."""

from collections.abc import Iterable, Mapping
from types import MappingProxyType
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


def _anywhere(*globs: str) -> tuple[str, ...]:
    """Each glob at the repository root and nested: `*` crosses `/`, but `*/x` misses the root."""
    return tuple(form for glob in globs for form in (glob, f"*/{glob}"))


# The paths that reveal each area, in the order of `SECURITY_AREAS`, matched case-sensitively by
# `task_path.risk_hits`. `*/roles.py`, `*/prompts/*` and `*/api/*` are left out: too broad.
SECURITY_GLOBS: Final[Mapping[SecurityArea, tuple[str, ...]]] = MappingProxyType(
    {
        "sign-in": _anywhere(
            "auth/*",
            "auth.*",
            "[Ll]ogin.*",
            "login/*",
            "oauth*",
            "session.*",
            "sessions.*",
            "sessions/*",
        ),
        "permissions": _anywhere(
            "permissions/*", "permissions.*", "policies/*", "rbac*", "authorization.*"
        ),
        "tenant-data": _anywhere("tenants/*", "tenant.*", "tenants.*", "tenancy*", "migrations/*"),
        "route-or-input": _anywhere(
            "routes/*",
            "routes.*",
            "routers/*",
            "controllers/*",
            "webhooks/*",
            "pages/api/*",
            "app/api/*",
            "cli.py",
        ),
        "external-content": (*_anywhere("templates/*", "sanitize*"), "*.jinja", "*.jinja2", "*.j2"),
        "secrets": (
            *_anywhere(".env*", "secrets/*", "secrets.*", "credentials*"),
            "*.pem",
            "*.key",
        ),
        "dependencies": _anywhere(
            "pyproject.toml",
            "uv.lock",
            "poetry.lock",
            "requirements*.txt",
            "package.json",
            "package-lock.json",
            "pnpm-lock.yaml",
            "yarn.lock",
            "Dockerfile*",
            ".gitmodules",
        ),
        "ci-permissions": (
            ".github/workflows/*",
            ".github/actions/*",
            ".github/dependabot.yml",
            ".agentic/stack.yaml",
            *_anywhere("action.yml"),
        ),
    }
)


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
