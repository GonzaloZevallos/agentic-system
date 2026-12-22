"""GH-1229: `parse_merge_tree` reads `git merge-tree --write-tree --name-only -z` bytes into a
`MergeProbe`. The byte strings below were captured from real git (2.53.0, `LC_ALL=C`) on small
fixture repositories; none is written from memory."""

from __future__ import annotations

import pytest

from agentic.core.process.domain.merge_probe import MergeProbe, merged_tree, parse_merge_tree

OID = b"38275dc509c1f3a1a03fc7cee7d3718100bd39fe"

# a.txt and b.txt both edited on each side: two content conflicts.
TWO_FILES = (
    OID + b"\x00a.txt\x00b.txt\x00\x00"
    b"1\x00a.txt\x00Auto-merging\x00Auto-merging a.txt\n\x00"
    b"1\x00a.txt\x00CONFLICT (contents)\x00CONFLICT (content): Merge conflict in a.txt\n\x00"
    b"1\x00b.txt\x00Auto-merging\x00Auto-merging b.txt\n\x00"
    b"1\x00b.txt\x00CONFLICT (contents)\x00CONFLICT (content): Merge conflict in b.txt\n\x00"
)
# One file edited on both sides, nothing else.
ONE_FILE = (
    OID + b"\x00a.txt\x00\x00"
    b"1\x00a.txt\x00Auto-merging\x00Auto-merging a.txt\n\x00"
    b"1\x00a.txt\x00CONFLICT (contents)\x00CONFLICT (content): Merge conflict in a.txt\n\x00"
)
# a.txt edited on both sides; b.txt deleted in head and modified in master.
MIXED = (
    b"41edc97135e673e7821a6023452f4ec475d37d76\x00a.txt\x00b.txt\x00\x00"
    b"1\x00a.txt\x00Auto-merging\x00Auto-merging a.txt\n\x00"
    b"1\x00a.txt\x00CONFLICT (contents)\x00CONFLICT (content): Merge conflict in a.txt\n\x00"
    b"1\x00b.txt\x00CONFLICT (modify/delete)\x00CONFLICT (modify/delete): b.txt deleted in "
    b"head and modified in master.  Version master of b.txt left in tree.\n\x00"
)
MODIFY_DELETE = (
    b"774a9920ee89f437b83a397c5e3eda7f577d6802\x00a.txt\x00\x00"
    b"1\x00a.txt\x00CONFLICT (modify/delete)\x00CONFLICT (modify/delete): a.txt deleted in "
    b"head and modified in master.  Version master of a.txt left in tree.\n\x00"
)
RENAME_RENAME = (
    b"e89f92a61908aaad131d0937b2f7d36d2e3faf15\x00a.txt\x00b.txt\x00c.txt\x00\x00"
    b"3\x00a.txt\x00c.txt\x00b.txt\x00CONFLICT (rename/rename)\x00CONFLICT (rename/rename): "
    b"a.txt renamed to c.txt in master and to b.txt in head.\n\x00"
)
FILE_DIRECTORY = (
    b"a8929732de126858e28697793b6cbb56ed15e4d5\x00x~master\x00\x00"
    b"2\x00x~master\x00x\x00CONFLICT (file/directory)\x00CONFLICT (file/directory): directory "
    b"in the way of x from master; moving it to x~master instead.\n\x00"
)
NON_UTF8 = (
    b"ed6ddf1a60fe42253e5a681ac0ab928b0d0becc9\x00\xff.txt\x00\x00"
    b"1\x00\xff.txt\x00Auto-merging\x00Auto-merging \xff.txt\n\x00"
    b"1\x00\xff.txt\x00CONFLICT (contents)\x00CONFLICT (content): Merge conflict in \xff.txt\n\x00"
)
CLEAN = b"e2136bebc204a914ad89a046276032a02b4976b7\x00"


def test_two_conflicting_files_are_both_named_in_git_order():
    assert parse_merge_tree(TWO_FILES, 1) == MergeProbe(True, ("a.txt", "b.txt"))


def test_a_contents_conflict_with_its_auto_merging_message_names_the_path():
    assert parse_merge_tree(ONE_FILE, 1) == MergeProbe(True, ("a.txt",))


def test_a_clean_merge_is_exactly_the_tree_id_and_has_no_paths():
    assert parse_merge_tree(CLEAN, 0) == MergeProbe(False, ())


@pytest.mark.parametrize(
    "stdout",
    [MODIFY_DELETE, RENAME_RENAME, FILE_DIRECTORY, MIXED],
    ids=["modify-delete", "rename-rename", "file-directory", "contents-and-modify-delete"],
)
def test_a_conflict_that_is_not_only_contents_has_unknown_paths(stdout):
    assert parse_merge_tree(stdout, 1) == MergeProbe(True, None)


def test_an_invalid_utf8_path_is_unknown_and_never_raises():
    assert parse_merge_tree(NON_UTF8, 1) == MergeProbe(True, None)


def test_the_conflict_comes_from_the_exit_code_even_when_the_text_is_not_read():
    assert parse_merge_tree(b"\xff\xfe", 1) == MergeProbe(True, None)
    assert parse_merge_tree(b"\xff\xfe", 0) == MergeProbe(False, None)


@pytest.mark.parametrize("exit_code", [2, 128, 129, -9])
def test_any_other_exit_is_unread(exit_code):
    assert parse_merge_tree(TWO_FILES, exit_code) is None


def test_a_listed_path_with_no_contents_message_is_unknown():
    stdout = OID + b"\x00a.txt\x00b.txt\x00\x00" + ONE_FILE.split(b"\x00\x00", 1)[1]
    assert parse_merge_tree(stdout, 1) == MergeProbe(True, None)


def test_a_contents_message_for_an_unlisted_path_is_unknown():
    stdout = OID + b"\x00a.txt\x00\x00" + TWO_FILES.split(b"\x00\x00", 1)[1]
    assert parse_merge_tree(stdout, 1) == MergeProbe(True, None)


def test_a_path_listed_twice_is_unknown():
    stdout = OID + b"\x00a.txt\x00a.txt\x00\x00" + ONE_FILE.split(b"\x00\x00", 1)[1]
    assert parse_merge_tree(stdout, 1) == MergeProbe(True, None)


@pytest.mark.parametrize(
    "stdout",
    [
        b"",
        OID,
        OID + b"\x00",
        OID + b"\x00\x00",
        OID + b"\x00a.txt\x00",
        OID + b"\x00a.txt\x00\x00",
        b"not a tree id\x00a.txt\x00\x00" + ONE_FILE.split(b"\x00\x00", 1)[1],
        b"CONFLICT (content): Merge conflict in a.txt\n",
        ONE_FILE[:-1],
        ONE_FILE[:-30],
        ONE_FILE + b"1\x00a.txt\x00",
        ONE_FILE.replace(b"\x001\x00a.txt\x00CONFLICT", b"\x002\x00a.txt\x00CONFLICT"),
    ],
    ids=[
        "empty",
        "oid-without-nul",
        "oid-only-on-a-conflict",
        "oid-and-boundary-only",
        "no-boundary",
        "no-messages",
        "bad-oid",
        "unstructured-text",
        "unterminated-message",
        "truncated-message",
        "trailing-partial-message",
        "bad-count",
    ],
)
def test_truncated_or_unstructured_output_is_unknown_never_empty(stdout):
    assert parse_merge_tree(stdout, 1) == MergeProbe(True, None)


def test_a_clean_exit_with_more_than_the_tree_id_is_unknown():
    assert parse_merge_tree(ONE_FILE, 0) == MergeProbe(False, None)


def test_a_clean_merge_gives_the_merged_tree():
    assert merged_tree(CLEAN, 0) == "e2136bebc204a914ad89a046276032a02b4976b7"


@pytest.mark.parametrize(
    ("stdout", "exit_code"),
    [
        (ONE_FILE, 1),
        (CLEAN, 1),
        (b"", 0),
        (OID, 0),
        (b"not a tree id\x00", 0),
        (CLEAN + b"a.txt\x00", 0),
        (ONE_FILE, 0),
        (b"\xff\x00", 0),
        (CLEAN, 129),
    ],
    ids=[
        "conflict-with-an-oid",
        "oid-only-on-a-conflict-exit",
        "empty",
        "no-nul",
        "bad-oid",
        "trailing-field",
        "trailing-messages",
        "not-utf8",
        "old-git",
    ],
)
def test_no_tree_comes_from_anything_but_a_clean_merge_read_in_full(stdout, exit_code):
    assert merged_tree(stdout, exit_code) is None
