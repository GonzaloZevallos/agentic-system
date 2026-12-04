"""`domain.drawing_probe.DrawingMemo` (GH-1400): what the poller remembers of the screens-due
read per exact `(pr_head, master)` pair. A count is served until the pair or master moves; an
unread pair is never served as a count and is due again after `UNREAD_TTL_ROUNDS`."""

import pytest

from agentic.core.process.domain import drawing_probe as memo_mod
from agentic.core.process.domain.drawing_probe import DrawingMemo, Unread

HEAD = "a" * 40
MASTER = "b" * 40
NEWER = "c" * 40
PAIR = (HEAD, MASTER)


def _aged(memo: DrawingMemo, rounds: int) -> DrawingMemo:
    for _ in range(rounds):
        memo = memo_mod.next_round(memo)
    return memo


def test_a_new_pair_is_due_and_serves_nothing():
    memo = DrawingMemo()
    assert memo_mod.due(memo, PAIR)
    assert memo_mod.served(memo, PAIR) is None


@pytest.mark.parametrize("count", [0, 3])
def test_an_observed_count_is_served_and_never_due_again(count):
    memo = _aged(memo_mod.observe(DrawingMemo(), PAIR, count), 50)
    assert memo_mod.served(memo, PAIR) == count
    assert not memo_mod.due(memo, PAIR)


def test_an_unread_pair_serves_nothing_and_is_due_again_only_after_the_ttl():
    memo = memo_mod.observe(DrawingMemo(), PAIR, None)
    assert memo.entries[PAIR] == Unread(0)
    assert memo_mod.served(memo, PAIR) is None
    assert not memo_mod.due(_aged(memo, memo_mod.UNREAD_TTL_ROUNDS - 1), PAIR)
    assert memo_mod.due(_aged(memo, memo_mod.UNREAD_TTL_ROUNDS), PAIR)


def test_a_moved_head_or_master_is_another_pair():
    memo = memo_mod.observe(DrawingMemo(), PAIR, 0)
    assert memo_mod.due(memo, (NEWER, MASTER))
    assert memo_mod.due(memo, (HEAD, NEWER))


def test_prune_keeps_only_the_pairs_of_the_current_master():
    memo = memo_mod.observe(memo_mod.observe(DrawingMemo(), PAIR, 0), (HEAD, NEWER), 2)
    pruned = memo_mod.prune(memo, NEWER)
    assert set(pruned.entries) == {(HEAD, NEWER)}
    assert memo_mod.due(pruned, PAIR)


@pytest.mark.parametrize("bad", ["", " " + HEAD, HEAD + "\n"])
def test_a_key_that_is_not_exact_text_is_refused(bad):
    with pytest.raises(ValueError):
        memo_mod.observe(DrawingMemo(), (bad, MASTER), 0)
    with pytest.raises(ValueError):
        memo_mod.observe(DrawingMemo(), (HEAD, bad), 0)
