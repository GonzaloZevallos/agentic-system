"""GH-1229 part 1b-i: `conflict_memo`, the probe results a poller keeps between rounds."""

from __future__ import annotations

import pytest

from agentic.core.process.domain import conflict_memo as cm
from agentic.core.process.domain.conflict_memo import ConflictMemo

MASTER = "m" * 40
NEXT_MASTER = "n" * 40


def head(n: int) -> str:
    return f"{n:040x}"


def test_observe_maps_none_to_unread_never_to_clean():
    memo = cm.observe(ConflictMemo(round=3), (head(1), MASTER), None)
    assert memo.entries[(head(1), MASTER)] == cm.Unread(3)
    assert memo.entries[(head(1), MASTER)] != cm.Clean()


def test_observe_maps_true_and_false():
    memo = cm.observe(ConflictMemo(), (head(1), MASTER), True)
    memo = cm.observe(memo, (head(2), MASTER), False)
    assert memo.entries[(head(1), MASTER)] == cm.Conflict()
    assert memo.entries[(head(2), MASTER)] == cm.Clean()


def test_observe_returns_a_new_memo_and_leaves_the_old_one():
    old = ConflictMemo()
    new = cm.observe(old, (head(1), MASTER), False)
    assert old.entries == {}
    assert new is not old


def test_the_same_pair_hits_the_same_entry():
    memo = cm.observe(ConflictMemo(), (head(1), MASTER), False)
    memo = cm.observe(memo, (head(1), MASTER), True)
    assert len(memo.entries) == 1
    assert cm.due(memo, (head(1), MASTER)) is False


def test_prune_on_a_new_master_drops_the_old_entries():
    memo = cm.observe(ConflictMemo(), (head(1), MASTER), False)
    memo = cm.observe(memo, (head(2), NEXT_MASTER), True)
    pruned = cm.prune(memo, NEXT_MASTER)
    assert set(pruned.entries) == {(head(2), NEXT_MASTER)}


def test_a_master_one_character_different_is_pruned():
    memo = cm.observe(ConflictMemo(), (head(1), MASTER), False)
    assert cm.prune(memo, MASTER[:-1] + "x").entries == {}
    assert cm.prune(memo, MASTER[:12]).entries == {}


def test_a_short_sha_is_a_different_key_never_a_prefix_hit():
    memo = cm.observe(ConflictMemo(), (head(1), MASTER), False)
    assert cm.due(memo, (head(1)[:12], MASTER)) is True
    assert cm.due(memo, (head(1), MASTER[:12])) is True


def test_a_new_pair_is_due():
    assert cm.due(ConflictMemo(), (head(1), MASTER)) is True


def test_unread_backs_off_four_rounds_and_is_due_on_the_fifth():
    pair = (head(1), MASTER)
    memo = cm.observe(ConflictMemo(), pair, None)
    for _ in range(cm.UNREAD_TTL_ROUNDS - 1):
        memo = cm.next_round(memo)
        assert cm.due(memo, pair) is False
    memo = cm.next_round(memo)
    assert memo.round == 5
    assert cm.due(memo, pair) is True


def test_clean_and_conflict_never_become_due_until_pruned():
    memo = cm.observe(ConflictMemo(), (head(1), MASTER), False)
    memo = cm.observe(memo, (head(2), MASTER), True)
    for _ in range(50):
        memo = cm.next_round(memo)
    assert cm.due(memo, (head(1), MASTER)) is False
    assert cm.due(memo, (head(2), MASTER)) is False
    assert cm.due(cm.prune(memo, NEXT_MASTER), (head(1), MASTER)) is True


def test_next_round_adds_one():
    assert cm.next_round(ConflictMemo(round=7)).round == 8


def _probe_all(memo, heads, unread=()):
    chosen, memo = cm.select(memo, heads, MASTER)
    for number, sha in chosen:
        memo = cm.observe(memo, (sha, MASTER), None if number in unread else False)
    return [n for n, _ in chosen], cm.next_round(memo)


def test_one_always_unread_pair_does_not_starve_the_other_eleven():
    heads = {n: head(n) for n in range(1, 13)}
    memo = ConflictMemo()
    read: set[int] = set()
    for _ in range(2):
        chosen, memo = _probe_all(memo, heads, unread={3})
        read.update(chosen)
    assert read - {3} == set(range(1, 13)) - {3}
    assert len(read - {3}) == 11


def test_at_most_ten_pairs_a_round_and_the_cursor_is_the_last_chosen():
    heads = {n: head(n) for n in range(1, 12)}
    chosen, memo = cm.select(ConflictMemo(), heads, MASTER)
    assert [n for n, _ in chosen] == list(range(1, 11))
    assert memo.cursor == 10


def test_exactly_ten_due_pairs_are_all_chosen():
    heads = {n: head(n) for n in range(1, 11)}
    chosen, memo = cm.select(ConflictMemo(), heads, MASTER)
    assert len(chosen) == 10
    assert memo.cursor == 10


def test_the_cursor_wraps_to_the_issues_before_it():
    heads = {n: head(n) for n in range(1, 4)}
    chosen, memo = cm.select(ConflictMemo(cursor=2), heads, MASTER)
    assert [n for n, _ in chosen] == [3, 1, 2]
    assert memo.cursor == 2


def test_zero_due_pairs_keep_the_cursor():
    memo = cm.observe(ConflictMemo(cursor=7), (head(1), MASTER), False)
    chosen, after = cm.select(memo, {1: head(1)}, MASTER)
    assert chosen == []
    assert after.cursor == 7


def test_a_cursor_on_a_vanished_issue_still_works():
    heads = {2: head(2), 9: head(9)}
    chosen, memo = cm.select(ConflictMemo(cursor=5), heads, MASTER)
    assert [n for n, _ in chosen] == [9, 2]
    assert memo.cursor == 2


def test_select_does_not_probe_a_pair_read_against_another_master():
    memo = cm.observe(ConflictMemo(), (head(1), MASTER), False)
    chosen, _ = cm.select(memo, {1: head(1)}, NEXT_MASTER)
    assert chosen == [(1, head(1))]


@pytest.mark.parametrize("bad", ["", " ", " abc", "abc ", "abc\n"])
def test_an_empty_or_padded_id_raises(bad):
    with pytest.raises(ValueError):
        cm.observe(ConflictMemo(), (bad, MASTER), False)
    with pytest.raises(ValueError):
        cm.observe(ConflictMemo(), (head(1), bad), False)
    with pytest.raises(ValueError):
        cm.select(ConflictMemo(), {1: bad}, MASTER)
    with pytest.raises(ValueError):
        cm.select(ConflictMemo(), {1: head(1)}, bad)
