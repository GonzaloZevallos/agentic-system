"""What the proof must show, judged over the rows of `results.json`. Pure but for reading the
shipped block and the samples into their hash."""

import hashlib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from agentic.core.process.adapters.filesystem import FilesystemPrompts
from agentic.core.process.domain.spec_brief import SECURITY_BLOCK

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
    """The block as the system ships it: this directory has no `.agentic/prompts` to override
    it."""
    return FilesystemPrompts(HERE).spec_block(SECURITY_BLOCK)


def proof_hash() -> str:
    digest = hashlib.sha256(shipped_block().encode())
    for sample in sorted(HERE.glob("*.txt")):
        digest.update(f"\0{sample.name}\0".encode() + sample.read_bytes())
    return digest.hexdigest()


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
