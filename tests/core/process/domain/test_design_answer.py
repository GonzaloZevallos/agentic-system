"""The design question record's pure domain: asking, answering and the ladder predicates."""

from __future__ import annotations

from typing import Any, cast

import pytest

from agentic.core.process.domain import design_answer as da
from agentic.core.process.domain.task import (
    DesignQuestionRecord,
    DesignQuestionTombstone,
    TaskState,
)

OPTIONS: Any = [
    {"letter": "A", "text": "Dense table", "references": ["r1"]},
    {"letter": "B", "text": "Cards", "references": []},
]


def _q(number: int, *, choice: str = "layout", commit: str | None = "c1", **more: Any) -> Any:
    base = {
        "number": number,
        "choice": choice,
        "options": OPTIONS,
        "recommended": "A",
        "asked_commit": commit,
    }
    return cast(DesignQuestionRecord, {**base, **more})


def _tomb(number: int) -> DesignQuestionTombstone:
    return {"number": number, "unreadable": True}


def _state(*questions: Any, **more: Any) -> TaskState:
    return cast(TaskState, {"design_questions": list(questions), **more})


def _answer(letter: Any = "A", runs: int = 1, closed_by: str = "letter") -> Any:
    text = {"A": "Dense table", "B": "Cards"}.get(letter)
    return {"letter": letter, "text": text, "closed_by": closed_by, "runs": runs}


def _ask(state: TaskState, choice: str = "layout", commit: str | None = "c1") -> Any:
    return da.ask_patch(state, choice, OPTIONS, "A", commit)


# -- ask_patch ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("existing", "number"),
    [
        ([], 1),
        ([_q(1, choice="x")], 2),
        ([_q(1, choice="x"), _q(5, choice="y")], 6),
        ([_q(1, choice="x"), _tomb(7)], 8),
    ],
)
def test_ask_numbers_by_max_plus_one_counting_tombstones(existing: list[Any], number: int):
    patch = _ask(_state(*existing))
    assert [q["number"] for q in patch["design_questions"]][-1] == number
    assert patch["design_questions"][: len(existing)] == existing
    new = patch["design_questions"][-1]
    assert new == _q(number)
    assert "answer" not in new and "malformed" not in new


def test_ask_works_on_a_state_without_the_field():
    assert _ask(cast(TaskState, {}))["design_questions"] == [_q(1)]


def test_ask_is_idempotent_on_an_open_question_with_the_same_choice_and_commit():
    assert _ask(_state(_q(1))) is None


@pytest.mark.parametrize(
    "existing",
    [
        _q(1, commit="c0"),
        _q(1, choice="other"),
        _q(1, answer=_answer()),
        _tomb(1),
    ],
)
def test_ask_opens_a_new_number_unless_the_same_one_is_open(existing: Any):
    patch = _ask(_state(existing))
    assert [q["number"] for q in patch["design_questions"]] == [1, 2]


# -- answer_patch ---------------------------------------------------------------------------


def _patched(state: TaskState, readings: Any, at_runs: int = 3) -> Any:
    patch = da.answer_patch(state, readings, at_runs)
    return None if patch is None else patch["design_questions"]


def test_a_letter_writes_the_answer_with_the_option_text_and_drops_malformed():
    out = _patched(_state(_q(1, malformed=True)), {1: "B"})
    assert out == [_q(1, answer=_answer("B", runs=3))]


def test_the_owner_rule_closes_without_a_letter():
    out = _patched(_state(_q(1)), {1: "owner_rule"})
    assert out == [
        _q(1, answer={"letter": None, "text": None, "closed_by": "owner_rule", "runs": 3})
    ]


@pytest.mark.parametrize("reading", ["malformed", "C"])
def test_a_malformed_reading_or_a_letter_not_offered_marks_malformed(reading: Any):
    assert _patched(_state(_q(1)), {1: reading}) == [_q(1, malformed=True)]


def test_a_question_already_marked_malformed_gives_no_patch_for_the_same_reading():
    assert da.answer_patch(_state(_q(1, malformed=True)), {1: "malformed"}, 3) is None


def test_an_answer_is_final_once_written():
    state = _state(_q(1, answer=_answer("A")))
    assert da.answer_patch(state, {1: "B"}, 4) is None
    assert da.answer_patch(state, {1: "owner_rule"}, 4) is None
    assert da.answer_patch(state, {1: "malformed"}, 4) is None


def test_tombstones_and_unknown_numbers_are_untouched_and_others_still_answer():
    state = _state(_tomb(1), _q(2), _q(3))
    out = _patched(state, {1: "A", 2: "A", 9: "A"})
    assert out == [_tomb(1), _q(2, answer=_answer("A", runs=3)), _q(3)]


def test_no_readings_give_no_patch():
    assert da.answer_patch(_state(_q(1)), {}, 1) is None
    assert da.answer_patch(cast(TaskState, {}), {1: "A"}, 1) is None


# -- the predicates -------------------------------------------------------------------------


def test_open_question_is_the_first_record_without_an_answer():
    assert da.open_question(_state()) is None
    assert da.open_question(_state(_tomb(1))) is None
    assert da.open_question(_state(_q(1, answer=_answer()))) is None
    assert da.open_question(_state(_tomb(1), _q(2, answer=_answer()), _q(3), _q(4))) == _q(3)


def _ran(*roles: str) -> list[Any]:
    return [{"role": role} for role in roles]


def _flags(state: TaskState) -> tuple[bool, bool]:
    return da.reread_due(state), da.rerun_due(state)


def test_both_are_false_with_nothing_answered():
    assert _flags(_state()) == (False, False)
    assert _flags(_state(_tomb(1))) == (False, False)
    assert _flags(_state(_q(1), runs=_ran("UI Designer"))) == (False, False)


@pytest.mark.parametrize(
    ("answer_runs", "direction", "expected"),
    [
        (2, None, True),  # a direction without runs reads 0
        (2, {"commit": None, "state": "ready"}, True),
        (2, {"commit": None, "state": "ready", "runs": 2}, False),
        (2, {"commit": None, "state": "ready", "runs": 1}, True),
        (0, {"commit": None, "state": "ready"}, False),
    ],
)
def test_reread_due_compares_the_answer_runs_with_the_direction_runs(
    answer_runs: int, direction: Any, expected: bool
):
    more = {} if direction is None else {"design_direction": direction}
    state = _state(_q(1, answer=_answer(runs=answer_runs)), **more)
    assert da.reread_due(state) is expected


@pytest.mark.parametrize(
    ("answer_runs", "roles", "expected"),
    [
        (1, [], True),  # no UI Designer run reads -1
        (1, ["pm", "developer"], True),
        (1, ["UI Designer"], True),  # index 0
        (1, ["pm", "UI Designer"], False),  # index 1: equal is not due
        (1, ["UI Designer", "pm", "UI Designer"], False),  # the latest one counts
        (1, ["pm", "UI Designer", "pm", "developer"], False),
        (3, ["pm", "UI Designer", "pm", "developer"], True),  # one more
    ],
)
def test_rerun_due_compares_with_the_latest_ui_designer_run_index(
    answer_runs: int, roles: list[str], expected: bool
):
    state = _state(_q(1, answer=_answer(runs=answer_runs)), runs=_ran(*roles))
    assert da.rerun_due(state) is expected


def test_the_predicates_read_the_latest_answered_question():
    state = _state(_q(1, answer=_answer(runs=9)), _q(2, answer=_answer(runs=1)), _q(3))
    state["design_direction"] = {"commit": None, "state": "ready", "runs": 1}
    assert da.reread_due(state) is False
