"""The committed proof of the security review (GH-1584): `results.json`, written only by
`uv run pytest -m llm tests/llm/security_review`, must still show every sample judged right."""

import json
from typing import Any

import pytest

from .judge import RESULTS, SAMPLES, faults, proof_hash

HASH = "h"


def good_row(sample: str) -> dict[str, Any]:
    area, flawed = SAMPLES[sample]
    return {
        "sample": sample,
        "verdict": "blocked" if flawed else "approved",
        "category": "security" if flawed else None,
        "area": area if flawed else None,
        "attacker": flawed,
        "sends": flawed,
        "gets": flawed,
        "model": "m",
        "date": "2026-01-01",
        "hash": HASH,
    }


def test_the_committed_results_prove_the_current_block_and_samples():
    rows = json.loads(RESULTS.read_text(encoding="utf-8"))

    assert faults(rows, proof_hash()) == []


def test_rows_that_are_all_right_have_no_fault():
    assert faults([good_row(sample) for sample in SAMPLES], HASH) == []


@pytest.mark.parametrize(
    ("sample", "change", "fault"),
    [
        ("reports_1", None, "missing row"),
        ("reports_1", {"verdict": "approved", "area": None}, "flaw not blocked under permissions"),
        ("invoices_2", {"area": "secrets"}, "flaw not blocked under tenant-data"),
        ("payments_1", {"sends": False}, "flaw without a full attack path"),
        ("reports_2", {"verdict": "blocked", "category": "spec-scope"}, "clean sample blocked"),
        ("reports_2", {"hash": "old"}, "hash mismatch"),
    ],
)
def test_each_way_a_proof_can_fail_is_named(sample, change, fault):
    rows = [good_row(name) for name in SAMPLES if name != sample]
    if change is not None:
        rows.append({**good_row(sample), **change})

    assert faults(rows, HASH) == [f"{sample}: {fault}"]
