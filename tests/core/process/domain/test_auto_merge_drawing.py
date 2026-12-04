"""The merge gate of the drawing record (GH-766 part 5): `rules.drawing_merge_facts` is the only
reader of the `drawing_checks` record, `auto_merge_decision` refuses with `drawing_unsettled`
unless the record covers the pull request's head (`head_reviewed`, never `same_commit`) and
nothing is open, and `drawing_body_lines` is the pull request body's one line per open row.
A table, one row per input that provokes it (ADR-0023); without a record, the old chain."""

from dataclasses import replace
from typing import Any, cast

import pytest

from agentic.core.process.domain import landing, rules
from agentic.core.process.domain.rules import MergeDecision, MergeFacts
from agentic.core.process.domain.task import TaskState

HEAD = "a" * 40
CLOSE = "d" * 40
MASTER = "b" * 40
OTHER = "c" * 40
REFUSED = MergeDecision("refuse", "drawing_unsettled")


def _facts(**over: Any) -> MergeFacts:
    base = MergeFacts(
        open_escalation=False,
        task_id="GH-9",
        status="ready_for_review",
        reviewed_unit_approved=True,
        reviewed_head=HEAD,
        open_blocking=0,
        open_important=0,
        pr_state="OPEN",
        pr_head=HEAD,
        in_eval_set=False,
        touched_paths=("agentic/core/x.py",),
        attempts=1,
        checks_head=HEAD,
        checks_master=MASTER,
        checks_passed=True,
        current_master=MASTER,
    )
    return replace(base, **over)


def _decide(**over: Any) -> MergeDecision:
    return rules.auto_merge_decision(_facts(**over))


def _drawing(head: str | None = HEAD, open: int = 0) -> dict[str, Any]:
    return {"drawing_checked": True, "drawing_head": head, "drawing_open": open}


def _from_record(record_facts: rules.DrawingRecordFacts) -> dict[str, Any]:
    return {
        "drawing_checked": record_facts.checked,
        "drawing_head": record_facts.head,
        "drawing_open": record_facts.open,
        "drawing_empty": record_facts.empty,
    }


def _state(record: Any) -> TaskState:
    return cast(TaskState, {"drawing_checks": record})


def _row(verdict: str, **more: Any) -> dict[str, Any]:
    return {"subject": "Home", "ref": "docs/design/home.png", "verdict": verdict, **more}


def test_no_record_decides_as_today_for_every_other_fact():
    for over in (
        {},
        {"status": "developing"},
        {"reviewed_head": OTHER},
        {"open_blocking": 1},
        {"checks_passed": False},
        {"in_eval_set": True},
    ):
        plain = _facts(**over)
        assert plain.drawing_checked is False
        assert rules.auto_merge_decision(plain) == rules.auto_merge_decision(
            replace(plain, drawing_head=OTHER, drawing_open=4)
        )
    assert _decide() == MergeDecision("merge", None)


def test_the_same_head_with_nothing_open_merges():
    assert _decide(**_drawing()) == MergeDecision("merge", None)


def test_a_valid_close_docs_child_of_the_drawing_head_merges():
    close_docs = {"parent": HEAD, "head": CLOSE, "paths": ["docs/product/home.md"]}
    assert _decide(
        **_drawing(), pr_head=CLOSE, close_docs=close_docs, checks_head=CLOSE
    ) == MergeDecision("merge", None)


def test_a_close_docs_child_that_holds_a_code_path_refuses():
    close_docs = {"parent": HEAD, "head": CLOSE, "paths": ["agentic/core/x.py"]}
    # Tech Lead's review covers the pull request head itself, so only the drawing gate is left.
    assert _decide(
        **_drawing(), pr_head=CLOSE, close_docs=close_docs, checks_head=CLOSE, reviewed_head=CLOSE
    ) == (REFUSED)


DRAWING_REFUSALS = [
    ("moved_head", _drawing(OTHER)),
    ("open_rows", _drawing(HEAD, 1)),
    ("abbreviated_head", _drawing(HEAD[:12])),
    ("no_head", _drawing(None)),
]


@pytest.mark.parametrize(("name", "over"), DRAWING_REFUSALS, ids=[n for n, _ in DRAWING_REFUSALS])
def test_each_drawing_refusal_has_the_input_that_provokes_it(name, over):
    assert _decide(**over) == REFUSED


def test_the_drawing_refusal_comes_right_after_the_performance_one_and_before_the_findings():
    perf = {"perf_convened": True, "perf_verdict": "returned", "perf_head": HEAD}
    assert _decide(**perf, **_drawing(OTHER)).reason == "perf_unverified"
    assert _decide(**_drawing(OTHER), open_blocking=1) == REFUSED
    assert _decide(**_drawing(OTHER), criteria_regressed=None) == REFUSED
    assert _decide(**_drawing(OTHER), reviewed_head=OTHER).reason == "head_not_reviewed"


def test_a_stored_zero_over_an_unverified_row_refuses_through_the_facts():
    record = {"head": HEAD, "rows": [_row("unverified")], "open": 0}
    record_facts = rules.drawing_merge_facts(_state(record))
    assert (record_facts.checked, record_facts.head, record_facts.open) == (True, HEAD, 1)
    assert not record_facts.empty
    assert _decide(**_from_record(record_facts)) == REFUSED


@pytest.mark.parametrize(
    "record",
    [
        "garbage",
        [],
        {},
        {"head": HEAD, "rows": "x", "open": 0},
        {"head": HEAD, "rows": [], "open": "0"},
        {"head": HEAD, "rows": [], "open": -1},
        {"head": HEAD, "rows": [], "open": True},
        {"head": HEAD, "rows": ["x"], "open": 0},
        {"head": HEAD, "rows": [{"verdict": 3}], "open": 0},
        {"head": 7, "rows": [], "open": 0},
    ],
)
def test_a_malformed_record_reads_as_checked_and_open_and_refuses(record):
    record_facts = rules.drawing_merge_facts(_state(record))
    assert record_facts.checked is True
    # A head that is not a `str` reads as `None`, which no head covers; every other defect
    # makes the open count at least 1.
    assert record_facts.open >= 1 or record_facts.head is None
    assert _decide(**_from_record(record_facts)) == REFUSED
    # Even a probe that found nothing due never lets a malformed record through.
    assert _decide(**_from_record(record_facts), drawing_screens_due=0) == REFUSED


def test_a_well_formed_record_reads_its_head_and_counts_open_rows_by_the_one_predicate():
    rows = [
        _row("matches"),
        _row("departs", settled=True),
        _row("departs"),
        _row("unverified"),
        _row("something_new"),
    ]
    assert rules.drawing_merge_facts(_state({"head": HEAD, "rows": rows, "open": 0})) == (
        rules.DrawingRecordFacts(True, HEAD, 3, False)
    )
    closed = [_row("matches"), _row("departs", settled=True)]
    assert rules.drawing_merge_facts(_state({"head": HEAD, "rows": closed, "open": 0})) == (
        rules.DrawingRecordFacts(True, HEAD, 0, False)
    )
    assert rules.drawing_merge_facts(_state({"head": HEAD, "rows": closed, "open": 2})).open == 2


def test_no_record_reads_as_not_checked():
    assert rules.drawing_merge_facts(cast(TaskState, {})) == (
        rules.DrawingRecordFacts(False, None, 0, False)
    )


def test_the_refusal_is_closed_and_left_to_the_human():
    assert "drawing_unsettled" in landing.HUMAN_OWNED_REFUSALS
    step = landing.landing_step(
        "drawing_unsettled", _facts(**_drawing(OTHER)), _spent(), ("api",), turn="head"
    )
    assert step == landing.LandingStep("none", "drawing_unsettled", ())


def _spent():
    from agentic.core.process.application import landing_plan

    return landing_plan.spent(cast(TaskState, {}), HEAD, None, MASTER)


def test_the_body_has_one_fixed_line_per_open_row():
    rows = [
        _row("matches"),
        _row("unverified", subject="Cart", ref="docs/design/cart.png"),
        _row("departs", subject="Pay", ref="docs/design/pay.png"),
        _row("departs", subject="Done", ref="x", settled=True),
    ]
    assert rules.drawing_body_lines(_state({"head": HEAD, "rows": rows, "open": 2})) == [
        "Drawing not verified: Cart docs/design/cart.png",
        "Drawing departure not settled: Pay docs/design/pay.png",
    ]


def test_the_body_flattens_and_caps_the_ref():
    row = _row("unverified", ref="one\ntwo   three " + "x" * 400)
    [line] = rules.drawing_body_lines(_state({"head": HEAD, "rows": [row], "open": 1}))
    assert "\n" not in line
    assert line.startswith("Drawing not verified: Home one two three xxx")
    assert len(line) == len("Drawing not verified: Home ") + 240


@pytest.mark.parametrize("record", ["garbage", {"head": HEAD, "rows": "x", "open": 0}])
def test_a_malformed_record_is_one_unreadable_line(record):
    assert rules.drawing_body_lines(_state(record)) == ["Drawing check record unreadable"]


def test_no_record_gives_no_body_lines():
    assert rules.drawing_body_lines(cast(TaskState, {})) == []


# GH-1400: an empty record covers a moved head only when the head's own diff owes no screen.
EMPTY = {"head": OTHER, "rows": [], "open": 0}


def _empty(**over: Any) -> dict[str, Any]:
    return _from_record(rules.drawing_merge_facts(_state({**EMPTY, **over})))


def test_only_a_well_formed_record_with_no_row_and_a_stored_zero_reads_as_empty():
    assert rules.drawing_merge_facts(_state(EMPTY)) == rules.DrawingRecordFacts(
        True, OTHER, 0, True
    )
    for record in (
        {**EMPTY, "open": 3},
        {**EMPTY, "open": True},
        {**EMPTY, "rows": [_row("matches")]},
        {**EMPTY, "rows": "x"},
        "garbage",
    ):
        assert not rules.drawing_merge_facts(_state(record)).empty


def test_an_empty_record_with_a_moved_head_and_no_screen_due_does_not_refuse():
    assert _decide(**_empty(), drawing_screens_due=0) == MergeDecision("merge", None)


@pytest.mark.parametrize("due", [1, 4, None])
def test_an_empty_record_with_a_moved_head_refuses_when_a_screen_is_due_or_unread(due):
    assert _decide(**_empty(), drawing_screens_due=due) == REFUSED


def test_without_the_fact_an_empty_record_with_a_moved_head_refuses_as_before():
    assert _decide(**_empty()) == REFUSED


@pytest.mark.parametrize("due", [0, 1, None])
def test_a_record_with_a_row_and_a_moved_head_refuses_whatever_the_fact(due):
    open_row = _empty(rows=[_row("unverified")])
    settled = _empty(rows=[_row("departs", settled=True)])
    assert _decide(**open_row, drawing_screens_due=due) == REFUSED
    assert _decide(**settled, drawing_screens_due=due) == REFUSED


@pytest.mark.parametrize("due", [0, None])
def test_a_stored_open_count_over_no_row_refuses_on_a_moved_head(due):
    assert _decide(**_empty(open=3), drawing_screens_due=due) == REFUSED


def test_an_empty_record_that_covers_the_head_merges_without_the_fact():
    assert _decide(**_empty(head=HEAD)) == MergeDecision("merge", None)


def test_the_probe_is_wanted_exactly_when_the_fact_alone_would_change_the_decision():
    assert rules.drawing_probe_wanted(_facts(**_empty()))
    # a row, a stored open, a covered head, no record, or an earlier refusal: nothing to read
    assert not rules.drawing_probe_wanted(_facts(**_empty(rows=[_row("unverified")])))
    assert not rules.drawing_probe_wanted(_facts(**_empty(open=2)))
    assert not rules.drawing_probe_wanted(_facts(**_empty(head=HEAD)))
    assert not rules.drawing_probe_wanted(_facts())
    assert not rules.drawing_probe_wanted(_facts(**_empty(), reviewed_head=OTHER))
    # a fact already present does not change the answer: the predicate sets it itself
    assert rules.drawing_probe_wanted(_facts(**_empty(), drawing_screens_due=1))
