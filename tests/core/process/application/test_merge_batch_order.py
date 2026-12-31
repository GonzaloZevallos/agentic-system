"""GH-1482: the batch use case merges in order and ends at the first member that does not."""

from __future__ import annotations

import pytest

from agentic.core.process.application.merge import MergeResult
from agentic.core.process.application.merge_batch import BatchOutcome, merge_batch


@pytest.mark.parametrize(
    "second", [MergeResult("refused", "not_ready"), MergeResult("stopped", "batch_uncovered")]
)
def test_the_members_after_the_first_that_does_not_merge_are_not_tried(second):
    asked: list[int] = []
    answers = {12: MergeResult("merged"), 15: second, 18: MergeResult("merged")}

    def merge_member(number: int) -> MergeResult:
        asked.append(number)
        return answers[number]

    outcome = merge_batch((12, 15, 18), merge_member)

    assert asked == [12, 15]
    assert outcome == BatchOutcome((12,), second)


def test_every_member_is_merged_in_the_order_given():
    asked: list[int] = []

    def merge_member(number: int) -> MergeResult:
        asked.append(number)
        return MergeResult("merged")

    outcome = merge_batch((18, 12, 15), merge_member)

    assert asked == [18, 12, 15]
    assert outcome == BatchOutcome((18, 12, 15))
