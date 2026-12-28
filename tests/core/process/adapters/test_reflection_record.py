"""The reflection health record on disk: one JSON file per product under `<root>/reflection/`.

Seam: `FilesystemReflectionRecord.load / save`."""

from __future__ import annotations

import json
import os

import pytest

from agentic.core.process.adapters.reflection_record import FilesystemReflectionRecord
from agentic.core.process.domain.reflection_health import (
    ReflectionHealth,
    Verdict,
    transition,
)

HEALTH = ReflectionHealth(3, 7, "the run raised RuntimeError", "2026-12-28T10:00:00Z", True)


def test_a_saved_record_loads_back_from_the_product_file_under_the_root(tmp_path):
    record = FilesystemReflectionRecord(tmp_path)
    record.save("agentic", HEALTH)
    assert (tmp_path / "reflection" / "agentic.json").is_file()
    assert record.load("agentic") == HEALTH
    assert record.load("other") is None


@pytest.mark.parametrize(
    "prior",
    [None, ReflectionHealth(0, None, "", "", False), HEALTH],
    ids=["no-record", "clean", "failing"],
)
@pytest.mark.parametrize(
    "verdict",
    [Verdict("failure", "the run raised OSError"), Verdict("success"), Verdict("neither")],
    ids=["failure", "success", "neither"],
)
def test_every_record_a_transition_produces_is_saved_and_loaded_back_equal(
    tmp_path, prior, verdict
):
    after = transition(prior, verdict, "2026-12-28T11:00:00Z")
    if after is None:
        assert prior is None and verdict.kind == "neither"
        return
    record = FilesystemReflectionRecord(tmp_path)
    record.save("agentic", after)
    assert record.load("agentic") == after


def test_save_writes_through_a_temp_file_in_the_same_directory_then_a_replace(
    tmp_path, monkeypatch
):
    replaced = []
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda a, b: (replaced.append((a, b)), real(a, b))[1])
    FilesystemReflectionRecord(tmp_path).save("agentic", HEALTH)
    target = tmp_path / "reflection" / "agentic.json"
    assert [str(dest) for _, dest in replaced] == [str(target)]
    assert os.path.dirname(replaced[0][0]) == str(target.parent)
    assert [p.name for p in target.parent.iterdir()] == ["agentic.json"]


@pytest.mark.parametrize("call", ["fsync", "replace"])
def test_an_interrupted_write_leaves_the_old_record_whole_and_no_temp_file(
    tmp_path, monkeypatch, call
):
    record = FilesystemReflectionRecord(tmp_path)
    record.save("agentic", HEALTH)
    target = tmp_path / "reflection" / "agentic.json"
    before = target.read_text(encoding="utf-8")

    def boom(*args):
        raise OSError("disk full")

    monkeypatch.setattr(os, call, boom)
    with pytest.raises(OSError):
        record.save("agentic", ReflectionHealth(0, None, "", "", False))
    assert target.read_text(encoding="utf-8") == before
    assert [p.name for p in target.parent.iterdir()] == ["agentic.json"]


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b'{"version": 1, "streak"',
        b"[]",
        b"\xff\xfe",
        json.dumps({**HEALTH.to_data(), "version": 2}).encode(),
    ],
    ids=["empty", "truncated", "not-an-object", "not-utf8", "other-version"],
)
def test_a_corrupt_or_other_version_file_loads_as_none(tmp_path, content):
    path = tmp_path / "reflection" / "agentic.json"
    path.parent.mkdir()
    path.write_bytes(content)
    assert FilesystemReflectionRecord(tmp_path).load("agentic") is None


def test_an_unreadable_file_loads_as_none(tmp_path):
    path = tmp_path / "reflection" / "agentic.json"
    path.mkdir(parents=True)
    assert FilesystemReflectionRecord(tmp_path).load("agentic") is None


@pytest.mark.parametrize("product", ["../x", "a/b", "", ".hidden", "a..b"])
def test_a_product_name_that_could_leave_the_directory_is_refused_and_loads_none(tmp_path, product):
    record = FilesystemReflectionRecord(tmp_path)
    with pytest.raises(ValueError):
        record.save(product, HEALTH)
    assert record.load(product) is None
