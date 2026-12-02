"""GH-1239 part 2: the issue-read cache file, over a tmp_path."""

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agentic.core.process.adapters.filesystem import FilesystemIssueReadCache
from agentic.core.process.domain.issue_cache import ISSUE_CACHE_VERSION, IssueCacheEntry, encode

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def entry(number: int, blocked_by: tuple[int, ...] | None = ()) -> IssueCacheEntry:
    return IssueCacheEntry(number, "2026-11-30T11:00:00Z", blocked_by, ("agentic",), (6,), NOW)


def test_a_missing_file_and_directory_load_empty_and_save_creates_the_directory(
    tmp_path: Path,
) -> None:
    path = tmp_path / "deep" / "cache.json"
    cache = FilesystemIssueReadCache(path)
    assert cache.load() == {}
    cache.save({1: entry(1)})
    assert FilesystemIssueReadCache(path).load() == {1: entry(1)}


def test_a_corrupt_file_loads_empty_and_the_next_save_replaces_it(tmp_path: Path) -> None:
    path = tmp_path / "cache.json"
    path.write_text("{not json", encoding="utf-8")
    cache = FilesystemIssueReadCache(path)
    assert cache.load() == {}
    cache.save({})
    assert json.loads(path.read_text(encoding="utf-8")) == encode({})


def test_an_undecodable_file_loads_empty(tmp_path: Path) -> None:
    path = tmp_path / "cache.json"
    path.write_bytes(b"\xff\xfe\x00")
    assert FilesystemIssueReadCache(path).load() == {}


def test_a_foreign_version_loads_empty_and_is_replaced(tmp_path: Path) -> None:
    path = tmp_path / "cache.json"
    body = encode({1: entry(1)})
    body["version"] = ISSUE_CACHE_VERSION + 1
    path.write_text(json.dumps(body), encoding="utf-8")
    cache = FilesystemIssueReadCache(path)
    assert cache.load() == {}
    cache.save({2: entry(2)})
    assert FilesystemIssueReadCache(path).load() == {2: entry(2)}


def test_one_bad_entry_is_dropped_and_the_others_kept(tmp_path: Path) -> None:
    path = tmp_path / "cache.json"
    body = encode({1: entry(1), 2: entry(2)})
    body["entries"][0]["read_at"] = "yesterday"
    path.write_text(json.dumps(body), encoding="utf-8")
    assert FilesystemIssueReadCache(path).load() == {2: entry(2)}


def test_no_write_when_the_set_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "cache.json"
    FilesystemIssueReadCache(path).save({1: entry(1)})
    cache = FilesystemIssueReadCache(path)
    loaded = cache.load()
    replaced: list[object] = []
    monkeypatch.setattr(os, "replace", lambda *args: replaced.append(args))
    cache.save(loaded)
    cache.save({1: entry(1)})
    assert replaced == []


def test_no_write_when_the_same_set_is_saved_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = FilesystemIssueReadCache(tmp_path / "cache.json")
    cache.load()
    cache.save({1: entry(1)})
    replaced: list[object] = []
    monkeypatch.setattr(os, "replace", lambda *args: replaced.append(args))
    cache.save({1: entry(1)})
    assert replaced == []


def test_a_change_is_written(tmp_path: Path) -> None:
    path = tmp_path / "cache.json"
    cache = FilesystemIssueReadCache(path)
    cache.save({1: entry(1)})
    cache.load()
    cache.save({1: entry(1, blocked_by=None)})
    assert FilesystemIssueReadCache(path).load() == {1: entry(1, blocked_by=None)}


def test_the_replace_is_atomic_and_leaves_no_temp_file(tmp_path: Path) -> None:
    cache = FilesystemIssueReadCache(tmp_path / "cache.json")
    cache.save({1: entry(1)})
    assert [p.name for p in tmp_path.iterdir()] == ["cache.json"]


def test_a_failed_replace_leaves_the_old_file_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "cache.json"
    cache = FilesystemIssueReadCache(path)
    cache.save({1: entry(1)})
    before = path.read_text(encoding="utf-8")

    def boom(*args: object) -> None:
        raise OSError("disk")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        cache.save({2: entry(2)})
    monkeypatch.undo()
    assert path.read_text(encoding="utf-8") == before
    assert [p.name for p in tmp_path.iterdir()] == ["cache.json"]
    assert cache.load() == {1: entry(1)}


def test_a_file_with_a_dropped_entry_is_replaced_by_the_next_save(tmp_path: Path) -> None:
    path = tmp_path / "cache.json"
    body = encode({1: entry(1), 2: entry(2)})
    body["entries"][0]["read_at"] = "yesterday"
    path.write_text(json.dumps(body), encoding="utf-8")
    cache = FilesystemIssueReadCache(path)
    kept = cache.load()
    cache.save(kept)
    assert json.loads(path.read_text(encoding="utf-8")) == encode({2: entry(2)})


def test_a_pathologically_nested_file_loads_empty(tmp_path: Path) -> None:
    path = tmp_path / "cache.json"
    path.write_text("[" * 100_000, encoding="utf-8")
    assert FilesystemIssueReadCache(path).load() == {}
