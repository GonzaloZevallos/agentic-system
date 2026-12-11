"""A `full_checks` record may carry `hung` on a check (GH-1418); a record without it loads and
dumps as it always did."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import TypeAdapter

from agentic.core.process.adapters.filesystem import FilesystemTaskDocuments
from agentic.core.process.domain.task import FullCheckEntry

ENTRIES = TypeAdapter(list[FullCheckEntry])
OLD = {"name": "tests", "passed": True, "duration_s": 3.0}
NEW = {"name": "web", "passed": False, "hung": {"limit_s": 600, "phase": "cancelled"}}


def record(results: list[dict[str, Any]]) -> dict[str, Any]:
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


def test_a_record_without_hung_is_saved_byte_for_byte_again_after_a_load(tmp_path):
    first = FilesystemTaskDocuments(tmp_path / "first")
    second = FilesystemTaskDocuments(tmp_path / "second")
    results = [OLD, {"name": "web", "passed": True, "reused": True, "deferred": True}]
    document = {"id": "T-1", "title": "t", "description": "d", "full_checks": record(results)}

    written = first.save(document).read_bytes()
    loaded = first.load("T-1")
    assert loaded is not None
    rewritten = second.save(loaded).read_bytes()

    assert rewritten == written
    assert b"hung" not in written


def test_a_hung_entry_is_written_and_read_back_whole(tmp_path):
    documents = FilesystemTaskDocuments(tmp_path)
    document = {"id": "T-1", "title": "t", "description": "d", "full_checks": record([NEW])}

    text = documents.save(document).read_text(encoding="utf-8")

    assert "limit_s" in text
    assert documents.load("T-1")["full_checks"]["results"] == [NEW]


def test_an_unknown_hung_phase_is_refused():
    bad = [{"name": "web", "passed": False, "hung": {"limit_s": 600, "phase": "lost"}}]

    with pytest.raises(ValueError):
        ENTRIES.validate_python(bad)
