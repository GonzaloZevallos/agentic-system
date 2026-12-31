"""The run limit store: two JSON files, read whole or reported as damaged (GH-1636)."""

import json
import os
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from agentic.core.process.adapters.filesystem.run_limit_store import FilesystemRunLimitStore
from agentic.core.process.application.ports import StoredLimits
from agentic.core.process.domain.run_limit import AutomaticLimit, ManualLimit

SET_AT = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
UNTIL = datetime(2026, 1, 10, 18, 0, 0, 5, tzinfo=timezone(timedelta(hours=-3)))


def store_in(tmp_path: Path) -> FilesystemRunLimitStore:
    return FilesystemRunLimitStore(tmp_path / "limit")


def tree(root: Path) -> dict[str, bytes | None]:
    return {
        str(path.relative_to(root)): path.read_bytes() if path.is_file() else None
        for path in sorted(root.rglob("*"))
    }


@pytest.mark.parametrize("until", [None, UNTIL], ids=["no_end", "with_end"])
def test_a_second_store_reads_the_manual_value_the_first_wrote(
    tmp_path: Path, until: datetime | None
) -> None:
    value = ManualLimit(3, SET_AT, until)

    store_in(tmp_path).set_manual(value)

    assert store_in(tmp_path).read() == StoredLimits(manual=value)
    assert list(tree(tmp_path)) == ["limit", "limit/manual.json"]


def test_the_automatic_value_is_read_and_unknown_keys_are_ignored(tmp_path: Path) -> None:
    (tmp_path / "limit").mkdir()
    body = {"limit": 4, "reason": "away", "written_at": "2026-01-10T12:00:00Z", "extra": 1}
    (tmp_path / "limit" / "automatic.json").write_text(json.dumps(body))

    assert store_in(tmp_path).read() == StoredLimits(automatic=AutomaticLimit(4, "away", SET_AT))


def test_no_directory_gives_no_value_no_note_and_creates_nothing(tmp_path: Path) -> None:
    assert store_in(tmp_path).read() == StoredLimits()
    assert tree(tmp_path) == {}


def test_clearing_succeeds_twice_and_creates_nothing_when_absent(tmp_path: Path) -> None:
    store = store_in(tmp_path)
    store.clear_manual()
    assert tree(tmp_path) == {}

    store.set_manual(ManualLimit(3, SET_AT, None))
    store.clear_manual()
    store.clear_manual()

    assert store.read() == StoredLimits()


@pytest.mark.parametrize("step", ["fsync", "replace"])
def test_a_failed_write_raises_and_leaves_the_old_file_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    store = store_in(tmp_path)
    store.set_manual(ManualLimit(3, SET_AT, None))
    before = tree(tmp_path)

    def fail(*args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, step, fail)

    with pytest.raises(OSError, match="disk full"):
        store.set_manual(ManualLimit(9, SET_AT, None))
    assert tree(tmp_path) == before


def test_a_clear_that_fails_raises(tmp_path: Path) -> None:
    (tmp_path / "limit" / "manual.json").mkdir(parents=True)

    with pytest.raises(OSError):
        store_in(tmp_path).clear_manual()


GOOD = {
    "manual.json": {"value": 3, "set_at": "2026-01-10T12:00:00+00:00", "until": None},
    "automatic.json": {"limit": 4, "reason": "away", "written_at": "2026-01-10T12:00:00+00:00"},
}
OTHER = {
    "manual.json": StoredLimits(automatic=AutomaticLimit(4, "away", SET_AT)),
    "automatic.json": StoredLimits(manual=ManualLimit(3, SET_AT, None)),
}
NAIVE = "2026-01-10T12:00:00"


def changed(name: str, field: str, value: object) -> bytes:
    return json.dumps(GOOD[name] | {field: value}).encode()


def without(name: str, field: str) -> bytes:
    return json.dumps({k: v for k, v in GOOD[name].items() if k != field}).encode()


BAD_LIMITS = {"zero": 0, "bool": True, "float": 3.0, "text": "3"}
DAMAGED: dict[str, tuple[str, bytes | None]] = {
    "bad_json": ("manual.json", b"{"),
    "not_utf8": ("manual.json", b"\xff\xfe"),
    "not_an_object": ("manual.json", b"[1]"),
    "very_deep_nesting": ("automatic.json", b"[" * 100_000),
    "a_directory": ("manual.json", None),
    **{f"no_{field}": (name, without(name, field)) for name in GOOD for field in GOOD[name]},
    **{
        f"{name}_{label}": (name, changed(name, field, value))
        for name, field in (("manual.json", "value"), ("automatic.json", "limit"))
        for label, value in BAD_LIMITS.items()
    },
    "naive_until": ("manual.json", changed("manual.json", "until", NAIVE)),
    "garbage_until": ("manual.json", changed("manual.json", "until", "tomorrow")),
    "empty_until": ("manual.json", changed("manual.json", "until", "")),
    "false_until": ("manual.json", changed("manual.json", "until", False)),
    "naive_set_at": ("manual.json", changed("manual.json", "set_at", NAIVE)),
    "naive_written_at": ("automatic.json", changed("automatic.json", "written_at", NAIVE)),
    "garbage_set_at": ("manual.json", changed("manual.json", "set_at", "tomorrow")),
    "garbage_written_at": ("automatic.json", changed("automatic.json", "written_at", "tomorrow")),
    "empty_reason": ("automatic.json", changed("automatic.json", "reason", "")),
}


@pytest.mark.parametrize(("name", "content"), list(DAMAGED.values()), ids=list(DAMAGED))
def test_a_damaged_file_gives_no_value_one_note_and_stays_as_it_was(
    tmp_path: Path, name: str, content: bytes | None
) -> None:
    directory = tmp_path / "limit"
    directory.mkdir()
    for other, body in GOOD.items():
        (directory / other).write_text(json.dumps(body))
    if content is None:
        (directory / name).unlink()
        (directory / name).mkdir()
    else:
        (directory / name).write_bytes(content)
    before = tree(tmp_path)

    found = store_in(tmp_path).read()

    assert (found.manual, found.automatic) == (OTHER[name].manual, OTHER[name].automatic)
    assert len(found.notes) == 1
    assert str(directory / name) in found.notes[0]
    assert tree(tmp_path) == before


def test_two_damaged_files_give_one_note_each(tmp_path: Path) -> None:
    directory = tmp_path / "limit"
    directory.mkdir()
    for name in GOOD:
        (directory / name).write_bytes(b"{")

    found = store_in(tmp_path).read()

    assert (found.manual, found.automatic) == (None, None)
    assert len(found.notes) == 2
    for name, note in zip(GOOD, found.notes, strict=True):
        assert str(directory / name) in note


def test_an_ended_value_stays_on_disk_byte_for_byte(tmp_path: Path) -> None:
    store = store_in(tmp_path)
    store.set_manual(ManualLimit(3, SET_AT, SET_AT))
    before = tree(tmp_path)

    assert store.read().manual == ManualLimit(3, SET_AT, SET_AT)
    assert tree(tmp_path) == before
