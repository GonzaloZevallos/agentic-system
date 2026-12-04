"""`rules.drawing_settles`, the one predicate of whether a `drawing_checks` record stands for a
head (GH-1401): the merge gate's `drawing_unsettled` refusal and the landing carry both decide
through it, so a fact table asserts they agree; `drawing_carry_probe_wanted` is when a read of
the screens a head owes could change the answer."""

from typing import Any

import pytest

from agentic.core.process.domain import rules
from agentic.core.process.domain.rules import DrawingRecordFacts

from .test_auto_merge_drawing import CLOSE, HEAD, OTHER, REFUSED, _decide

CAPABILITY = {"parent": HEAD, "head": CLOSE, "paths": ["docs/product/x.md"]}


def _record(head: str | None = HEAD, open: int = 0, empty: bool = False) -> DrawingRecordFacts:
    return DrawingRecordFacts(True, head, open, empty)


CASES: list[tuple[str, DrawingRecordFacts, dict[str, Any] | None, str, int | None, bool]] = [
    ("covers the head", _record(), None, HEAD, None, True),
    ("covers through the close docs", _record(), CAPABILITY, CLOSE, None, True),
    ("moved head, rows", _record(), None, OTHER, 0, False),
    ("moved head, empty, nothing due", _record(empty=True), None, OTHER, 0, True),
    ("moved head, empty, a screen due", _record(empty=True), None, OTHER, 2, False),
    ("moved head, empty, unread", _record(empty=True), None, OTHER, None, False),
    ("open row on the head", _record(open=1), None, HEAD, 0, False),
    ("open empty record", _record(open=1, empty=True), None, OTHER, 0, False),
    ("no head stored", _record(head=None, empty=True), None, OTHER, 0, False),
    ("short head stored", _record(head="abc123", empty=True), None, OTHER, 0, False),
]


@pytest.mark.parametrize(
    ("record", "close_docs", "head", "due", "settles"),
    [case[1:] for case in CASES],
    ids=[case[0] for case in CASES],
)
def test_the_merge_gate_refuses_exactly_when_the_predicate_does_not_settle(
    record, close_docs, head, due, settles
):
    assert rules.drawing_settles(record, close_docs, head, due) is settles
    decision = _decide(
        drawing_checked=True,
        drawing_head=record.head,
        drawing_open=record.open,
        drawing_empty=record.empty,
        drawing_screens_due=due,
        close_docs=close_docs,
        pr_head=head,
        checks_head=head,
        reviewed_head=head if close_docs is None else HEAD,
    )
    assert (decision == REFUSED) is (not settles)


@pytest.mark.parametrize(
    ("record", "close_docs", "head", "wanted"),
    [
        (_record(), None, HEAD, False),
        (_record(empty=True), None, HEAD, False),
        (_record(empty=True), None, OTHER, True),
        (_record(), None, OTHER, False),
        (_record(open=1, empty=True), None, OTHER, False),
        (_record(head=None, empty=True), None, OTHER, False),
        (_record(empty=True), CAPABILITY, CLOSE, False),
    ],
    ids=[
        "covers",
        "empty and covers",
        "empty on a moved head",
        "rows on a moved head",
        "open",
        "no stored head",
        "close docs cover",
    ],
)
def test_a_probe_is_wanted_only_where_the_count_decides(record, close_docs, head, wanted):
    assert rules.drawing_carry_probe_wanted(record, close_docs, head) is wanted
    unread = rules.drawing_settles(record, close_docs, head, None)
    zero = rules.drawing_settles(record, close_docs, head, 0)
    assert wanted is (unread != zero)
