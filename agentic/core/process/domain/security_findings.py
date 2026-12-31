"""The private detail of the security findings, kept apart from the one publishable text in
`security_surface`: their rows for the findings table and their rendering for the task
document. Pure."""

from dataclasses import dataclass
from typing import Any

from . import rules
from .security_surface import SECURITY_CATEGORY

# What a finding says that its row does not carry: the area goes in as `security_area`.
_NOT_IN_ROW = frozenset({"area", "attacker", "sends", "gets"})


def finding_rows(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The `security_findings` items as finding rows of category `security`, without the
    attack path, which the findings table never holds."""
    return [
        {
            **{key: value for key, value in item.items() if key not in _NOT_IN_ROW},
            "category": SECURITY_CATEGORY,
            "security_area": item["area"],
        }
        for item in items
    ]


@dataclass(frozen=True)
class Settled:
    """A `SecurityReview` after the system's lowering: the rows the verdict counts (ordinary,
    then security), a line per lowering, and the security items as `lower_unattacked` left
    them, in the order of the security rows. A line may name a row's location, so the lines are
    as private as the items."""

    rows: list[dict[str, Any]]
    lowered: list[str]
    items: list[dict[str, Any]]


def settled(data: dict[str, Any]) -> Settled:
    """The one lowering chain of the security review, over the data of a `SecurityReview`."""
    findings, landed = rules.lower_landing_blocks(data["findings"])
    items, unattacked = rules.lower_unattacked(data["security_findings"])
    rows, unbacked = rules.lower_unbacked_blocks([*findings, *finding_rows(items)])
    return Settled(rows, [*landed, *unattacked, *unbacked], items)


_SHOWN = ("location", "claim", "evidence", "attacker", "sends", "gets")


def render_findings(items: list[dict[str, Any]]) -> str:
    """The `security_findings` items, as `rules.lower_unattacked` returns them, as Markdown
    for the review's section of the local task document: empty when there is none. It is
    private to that document and never goes to the tracker or the playbook. Every value is
    folded to one line, so model text cannot open a heading. `rules.lower_unbacked_blocks`
    runs later, on the rows, so a further lowering is not shown here."""
    return "\n".join(_entry(item) for item in items)


def _entry(item: dict[str, Any]) -> str:
    severity = item["severity"]
    if "reported_severity" in item:
        severity = f"{severity} (reported: {item['reported_severity']})"
    head = f"- security ({_folded(item['area'])}) {_folded(severity)}"
    detail = (f"  - {name}: {_folded(item[name])}".rstrip() for name in _SHOWN)
    return "\n".join([head, *detail])


def _folded(value: str) -> str:
    return " ".join(value.split())
