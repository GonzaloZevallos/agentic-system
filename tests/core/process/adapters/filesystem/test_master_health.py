"""Landing trust part 4: the master health file on disk, over a tmp_path.

Every unreadable shape loads as None, and a failed write leaves the previous file whole.
"""

import json
import os
from datetime import UTC, datetime

import pytest

from agentic.core.process.adapters.filesystem.master_health import FilesystemMasterHealth
from agentic.core.process.domain.merge_trust import MasterHealth, health_mapping

GREEN_SHA = "a" * 40
RED_SHA = "b" * 40
WHEN = datetime(2026, 12, 1, 10, 30, tzinfo=UTC)
GREEN = MasterHealth(GREEN_SHA, WHEN, "green", None)
RED = MasterHealth(GREEN_SHA, WHEN, "red", RED_SHA)
RED_NO_GREEN = MasterHealth(None, WHEN, "red", RED_SHA)
PENDING = MasterHealth(GREEN_SHA, WHEN, "pending", None)


@pytest.mark.parametrize("health", [GREEN, RED, RED_NO_GREEN, PENDING])
def test_a_saved_health_loads_back_equal(tmp_path, health):
    store = FilesystemMasterHealth(tmp_path / "master_health" / "p.json")
    store.save(health)
    assert store.load() == health


def test_save_creates_the_missing_directory_and_leaves_one_file(tmp_path):
    path = tmp_path / "a" / "b" / "p.json"
    FilesystemMasterHealth(path).save(GREEN)
    assert [entry.name for entry in path.parent.iterdir()] == ["p.json"]


def test_a_missing_file_is_none(tmp_path):
    assert FilesystemMasterHealth(tmp_path / "p.json").load() is None


@pytest.mark.parametrize("text", ["", "{", "not json", "[]", "null", '"green"'])
def test_invalid_json_or_a_wrong_shape_is_none(tmp_path, text):
    path = tmp_path / "p.json"
    path.write_text(text)
    assert FilesystemMasterHealth(path).load() is None


def test_bytes_that_are_not_utf8_are_none(tmp_path):
    path = tmp_path / "p.json"
    path.write_bytes(b"\xff\xfe\x00")
    assert FilesystemMasterHealth(path).load() is None


def test_a_directory_in_place_of_the_file_is_none(tmp_path):
    path = tmp_path / "p.json"
    path.mkdir()
    assert FilesystemMasterHealth(path).load() is None


def test_a_state_the_parser_rejects_is_none(tmp_path):
    path = tmp_path / "p.json"
    path.write_text(json.dumps({**health_mapping(GREEN), "state": "banana"}))
    assert FilesystemMasterHealth(path).load() is None


def test_an_extra_key_is_none(tmp_path):
    path = tmp_path / "p.json"
    path.write_text(json.dumps({**health_mapping(GREEN), "counter": 1}))
    assert FilesystemMasterHealth(path).load() is None


def test_the_file_holds_only_the_four_keys(tmp_path):
    path = tmp_path / "p.json"
    FilesystemMasterHealth(path).save(RED)
    assert set(json.loads(path.read_text())) == {"last_green", "last_seen", "state", "red_sha"}


def test_a_stray_temp_file_beside_a_valid_file_changes_nothing(tmp_path):
    path = tmp_path / "p.json"
    store = FilesystemMasterHealth(path)
    store.save(GREEN)
    (tmp_path / ".tmp-x.tmp").write_text("garbage")
    assert store.load() == GREEN


def test_a_failed_replace_keeps_the_previous_file_and_leaves_no_temp(tmp_path, monkeypatch):
    path = tmp_path / "p.json"
    store = FilesystemMasterHealth(path)
    store.save(GREEN)

    def boom(src, dst):
        raise OSError("disk gone")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disk gone"):
        store.save(RED)
    monkeypatch.undo()
    assert store.load() == GREEN
    assert [entry.name for entry in tmp_path.iterdir()] == ["p.json"]


def test_a_second_save_replaces_the_first_whole(tmp_path):
    store = FilesystemMasterHealth(tmp_path / "p.json")
    store.save(GREEN)
    store.save(RED_NO_GREEN)
    assert store.load() == RED_NO_GREEN
