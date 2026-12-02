"""GH-492: `merge_conflict.applies`, the one question a recorded conflict answers: is it the
conflict of this exact head and master."""

from __future__ import annotations

import pytest

from agentic.core.process.domain import merge_conflict

HEAD = "a" * 40
MASTER = "b" * 40
OTHER = "c" * 40
RECORD = {"head": HEAD, "master": MASTER, "at": "2026-11-04T12:20:00Z"}


def test_the_record_applies_to_the_exact_pair():
    assert merge_conflict.applies(RECORD, HEAD, MASTER) is True


def test_a_record_compares_by_commit_never_by_text():
    assert merge_conflict.applies({**RECORD, "head": HEAD[:12].upper()}, HEAD, MASTER) is True


@pytest.mark.parametrize(
    ("head", "master"),
    [(OTHER, MASTER), (HEAD, OTHER), (None, MASTER), (HEAD, None), ("", ""), (None, None)],
)
def test_it_is_ignored_once_either_sha_moves_or_is_unknown(head, master):
    assert merge_conflict.applies(RECORD, head, master) is False


@pytest.mark.parametrize(
    "record",
    [
        None,
        {},
        "not a mapping",
        {"head": HEAD, "at": "t"},
        {"master": MASTER, "at": "t"},
        {"head": None, "master": MASTER, "at": "t"},
        {"head": HEAD, "master": 7, "at": "t"},
        {"head": HEAD, "master": MASTER},
        {"head": HEAD, "master": MASTER, "at": ""},
    ],
)
def test_a_missing_or_malformed_record_applies_to_nothing(record):
    assert merge_conflict.applies(record, HEAD, MASTER) is False


def test_the_record_is_one_row_that_each_write_replaces():
    first = merge_conflict.record(HEAD, MASTER, "t1")
    second = merge_conflict.record(OTHER, MASTER, "t2")
    assert first == {"head": HEAD, "master": MASTER, "at": "t1"}
    assert second == {"head": OTHER, "master": MASTER, "at": "t2"}
    assert merge_conflict.applies(second, HEAD, MASTER) is False


def test_a_record_without_paths_is_the_old_three_key_row():
    assert merge_conflict.record(HEAD, MASTER, "t") == {"head": HEAD, "master": MASTER, "at": "t"}
    assert merge_conflict.record(HEAD, MASTER, "t", None) == {
        "head": HEAD,
        "master": MASTER,
        "at": "t",
    }


def test_paths_are_kept_in_order_and_read_back():
    row = merge_conflict.record(HEAD, MASTER, "t", ["b.py", "a/c.py"])
    assert row == {"head": HEAD, "master": MASTER, "at": "t", "paths": ["b.py", "a/c.py"]}
    assert merge_conflict.paths_of(row) == ("b.py", "a/c.py")


@pytest.mark.parametrize("paths", [[], ["a", "a"], ["a", 7], ["a", ""], [None]])
def test_a_caller_defect_in_paths_raises(paths):
    with pytest.raises(ValueError):
        merge_conflict.record(HEAD, MASTER, "t", paths)


def test_the_cap_on_the_number_of_paths_omits_the_whole_list():
    kept = merge_conflict.record(HEAD, MASTER, "t", [f"f{n}" for n in range(50)])
    over = merge_conflict.record(HEAD, MASTER, "t", [f"f{n}" for n in range(51)])
    assert len(kept["paths"]) == 50
    assert "paths" not in over
    assert merge_conflict.paths_of({**RECORD, "paths": [f"f{n}" for n in range(51)]}) is None


def test_the_cap_on_the_length_of_a_path_omits_the_whole_list():
    kept = merge_conflict.record(HEAD, MASTER, "t", ["ok", "x" * 300])
    over = merge_conflict.record(HEAD, MASTER, "t", ["ok", "x" * 301])
    assert kept["paths"] == ["ok", "x" * 300]
    assert "paths" not in over
    assert merge_conflict.paths_of({**RECORD, "paths": ["ok", "x" * 301]}) is None


UNSAFE = [
    "a\tb",
    "a\x00b",
    "a\x1bb",
    "a\x7fb",
    "a\x85b",
    "a\x9fb",
    "a b",
    "a b",
    "a\nb",
    "a\rb",
    "a`b",
    "a<!--b",
    "a-->b",
    "a{{b",
    "a}}b",
]


@pytest.mark.parametrize("bad", UNSAFE)
def test_an_unsafe_path_omits_the_whole_list_on_write_and_reads_as_none(bad):
    row = merge_conflict.record(HEAD, MASTER, "t", ["fine.py", bad])
    assert row == {"head": HEAD, "master": MASTER, "at": "t"}
    assert merge_conflict.paths_of({**RECORD, "paths": ["fine.py", bad]}) is None


@pytest.mark.parametrize("name", ["my file.py", "ñandú/é.txt", "a b/c d"])
def test_spaces_and_non_ascii_letters_are_kept(name):
    row = merge_conflict.record(HEAD, MASTER, "t", [name])
    assert row["paths"] == [name]
    assert merge_conflict.paths_of(row) == (name,)


@pytest.mark.parametrize(
    "row",
    [
        None,
        "x",
        RECORD,
        {**RECORD, "paths": []},
        {**RECORD, "paths": "a.py"},
        {**RECORD, "paths": ("a.py",)},
        {**RECORD, "paths": ["a", "a"]},
        {**RECORD, "paths": ["a", 3]},
        {**RECORD, "paths": [""]},
    ],
)
def test_paths_of_is_none_for_an_old_or_malformed_row(row):
    assert merge_conflict.paths_of(row) is None


def test_applies_ignores_paths():
    assert merge_conflict.applies({**RECORD, "paths": []}, HEAD, MASTER) is True
    assert merge_conflict.applies({**RECORD, "paths": "junk"}, HEAD, MASTER) is True
    assert merge_conflict.applies({**RECORD, "paths": ["a"]}, OTHER, MASTER) is False


def test_an_unhashable_item_on_a_hand_edited_row_reads_as_none():
    assert merge_conflict.paths_of({**RECORD, "paths": [["a"], {"b": 1}]}) is None
