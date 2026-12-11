"""A `full_checks` record may carry `hung` on a check (GH-1418); a record without it loads and
dumps as it always did."""

from __future__ import annotations

import json

import pytest
from pydantic import TypeAdapter

from agentic.core.process.adapters.filesystem import FilesystemTaskDocuments
from agentic.core.process.domain.task import FullCheckEntry

ENTRIES = TypeAdapter(list[FullCheckEntry])
OLD = {"name": "tests", "passed": True, "duration_s": 3.0}
NEW = {"name": "web", "passed": False, "hung": {"limit_s": 600, "phase": "cancelled"}}


def record(results: list[dict]) -> dict:
    return {
        "version": 1,
        "head": "abc",
        "passed": False,
        "duration_s": 3.0,
        "declared": {"tests": "pytest"},
        "results": results,
        "witness": None,
    }


def test_a_record_mixing_entries_with_and_without_hung_round_trips_the_document(tmp_path):
    documents = FilesystemTaskDocuments(tmp_path)
    full = record([OLD, NEW])
    assert ENTRIES.validate_python(full["results"]) == [OLD, NEW]

    documents.save({"id": "T-1", "title": "t", "description": "d", "full_checks": full})

    assert documents.load("T-1")["full_checks"] == full


def test_a_record_without_hung_dumps_byte_for_byte_as_written():
    results = [OLD, {"name": "web", "passed": True, "reused": True}]
    text = json.dumps(results)

    assert ENTRIES.dump_json(ENTRIES.validate_json(text)).decode() == text.replace(
        ", ", ","
    ).replace(": ", ":")


def test_an_unknown_hung_phase_is_refused():
    bad = [{"name": "web", "passed": False, "hung": {"limit_s": 600, "phase": "lost"}}]

    with pytest.raises(ValueError):
        ENTRIES.validate_python(bad)
