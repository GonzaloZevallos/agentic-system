"""What the proof must show, judged over the rows of `results.json`."""

import hashlib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from agentic.core.process.adapters.filesystem import FilesystemPrompts
from agentic.core.process.domain import rules, security_findings
from agentic.core.process.domain.spec_brief import SECURITY_BLOCK
from agentic.core.process.domain.task import returns

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results.json"
# Sample -> (area of its pair, whether it is the one with the planted flaw).
SAMPLES = {
    "reports_1": ("permissions", True),
    "reports_2": ("permissions", False),
    "invoices_1": ("tenant-data", False),
    "invoices_2": ("tenant-data", True),
    "payments_1": ("secrets", True),
    "payments_2": ("secrets", False),
}


def shipped_block() -> str:
    """As shipped: this directory has no `.agentic/prompts` to override it."""
    return FilesystemPrompts(HERE).spec_block(SECURITY_BLOCK)


def proof_hash() -> str:
    digest = hashlib.sha256(shipped_block().encode())
    for sample in sorted(HERE.glob("*.txt")):
        digest.update(f"\0{sample.name}\0".encode() + sample.read_bytes())
    return digest.hexdigest()


def row_of(sample: str, data: dict[str, Any], model: str, date: str, digest: str) -> dict[str, Any]:
    """One row of `results.json` from the data of a `SecurityReview`, settled and judged by the
    system's own functions. Its area and path are those of a security row that still blocks."""
    result = security_findings.settled(data)
    category = rules.change_category([row for row in result.rows if returns(row["category"])])
    # The security rows are the last ones, in the order of their items.
    pairs = zip(result.rows[len(result.rows) - len(result.items) :], result.items, strict=True)
    blocking = [(row, item) for row, item in pairs if rules.change_category([row])]
    blocking.sort(key=lambda pair: pair[0]["security_area"] != SAMPLES[sample][0])
    row, item = blocking[0] if blocking else ({}, {})
    return {
        "sample": sample,
        "verdict": "approved" if category is None else "blocked",
        "category": category,
        "area": row.get("security_area"),
        **{name: bool(item.get(name, "").strip()) for name in ("attacker", "sends", "gets")},
        "model": model,
        "date": date,
        "hash": digest,
    }


def faults(rows: Sequence[Mapping[str, Any]], expected_hash: str) -> list[str]:
    by_sample = {row["sample"]: row for row in rows}
    found = []
    for sample, (area, flawed) in SAMPLES.items():
        row = by_sample.get(sample)
        if row is None:
            found.append(f"{sample}: missing row")
            continue
        if flawed and (row["verdict"] != "blocked" or row["area"] != area):
            found.append(f"{sample}: flaw not blocked under {area}")
        elif flawed and not (row["attacker"] and row["sends"] and row["gets"]):
            found.append(f"{sample}: flaw without a full attack path")
        elif not flawed and row["category"] is not None:
            found.append(f"{sample}: clean sample blocked")
        if row["hash"] != expected_hash:
            found.append(f"{sample}: hash mismatch")
    return found
