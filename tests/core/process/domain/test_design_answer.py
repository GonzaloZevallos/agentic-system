"""The design question record's pure domain: asking, answering and the ladder predicates."""

from __future__ import annotations

import re
from typing import Any, cast

import pytest

from agentic.core.knowledge.domain import design_direction
from agentic.core.process.domain import design_answer as da
from agentic.core.process.domain import schemas
from agentic.core.process.domain.schemas import DesignQuestion, UiDesignItem, UiDesignReview
from agentic.core.process.domain.task import (
    DesignQuestionRecord,
    DesignQuestionTombstone,
    TaskState,
)
from tests.fakes import FakeDesignDirectionJudge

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


OFFER: dict[int, tuple[str, ...]] = {1: ("A", "B"), 2: ("A", "B", "C"), 7: ("A", "B")}

ANSWERS_CASES: list[Any] = [
    pytest.param(["Design 1: A"], (), {1: "A"}, id="valid letter"),
    pytest.param(["Design 1: C"], (), {1: "malformed"}, id="letter not offered"),
    pytest.param(["design 1: a"], (), {1: "malformed"}, id="lowercase"),
    pytest.param(["Design 1: a"], (), {1: "malformed"}, id="lowercase letter only"),
    pytest.param(["DESIGN 1: A"], (), {1: "malformed"}, id="uppercase word"),
    pytest.param(["Design 1: A please"], (), {1: "malformed"}, id="trailing text"),
    pytest.param(["Design 1:A"], (), {1: "malformed"}, id="no space"),
    pytest.param(["Design 7 is B"], (), {7: "malformed"}, id="prose naming a number"),
    pytest.param(["Design 1: A\nDesign 1: B"], (), {1: "malformed"}, id="contradiction"),
    pytest.param(["Design 1: A\nDesign 1: A"], (), {1: "A"}, id="same letter twice"),
    pytest.param(["Design 1: A", "Design 1: B"], (), {1: "B"}, id="last wins across comments"),
    pytest.param(["Design 1: Z", "Design 1: B"], (), {1: "B"}, id="clean repairs malformed"),
    pytest.param(
        ["Design 1: A", "Design 1 was a mistake"], (), {1: "malformed"}, id="prose replaces letter"
    ),
    pytest.param(
        ["Design 1: A\nDesign 2: C"], (), {1: "A", 2: "C"}, id="two numbers in one comment"
    ),
    pytest.param([], (1,), {1: "owner_rule"}, id="rule alone closes"),
    pytest.param(["thanks, go ahead"], (1,), {1: "owner_rule"}, id="rule with unrelated prose"),
    pytest.param(["Design 1: Z"], (1,), {1: "malformed"}, id="rule plus malformed stays open"),
    pytest.param(["Design 1: B"], (1,), {1: "B"}, id="rule plus letter takes the letter"),
    pytest.param(
        ["Design 1: B", "unrelated"], (1,), {1: "B"}, id="letter first, rule later: letter"
    ),
    pytest.param(["unrelated", "Design 1: B"], (1,), {1: "B"}, id="rule first, letter later"),
    pytest.param(["Design 2: A"], (1,), {1: "owner_rule", 2: "A"}, id="rule on another number"),
    pytest.param(["Design 9: A"], (), {}, id="number not offered"),
    pytest.param(["Design 9: A"], (9,), {}, id="rule on a number not offered"),
    pytest.param(["Design 0: A"], (), {}, id="zero"),
    pytest.param(["Design 1234567: A"], (), {}, id="seven digits"),
    pytest.param(["Design 1234567: A"], (7,), {7: "owner_rule"}, id="seven digits name nothing"),
    pytest.param(["Design 0000001: A"], (1,), {1: "owner_rule"}, id="long run is skipped"),
    pytest.param(["Design 007: A"], (), {7: "malformed"}, id="leading zero is shaped, not valid"),
    pytest.param(["```\nDesign 1: A\n```"], (), {}, id="fenced ignored"),
    pytest.param(["> Design 1: A"], (), {}, id="quoted ignored"),
    pytest.param(["```\nDesign 1: Z\n```"], (1,), {1: "owner_rule"}, id="fenced does not name"),
    pytest.param(["Design 1: A\r\nDesign 2: B\r\n"], (), {1: "A", 2: "B"}, id="CRLF"),
    pytest.param(["   Design 1: B   "], (), {1: "B"}, id="whitespace around"),
    pytest.param(["\tDesign 1: B"], (), {1: "B"}, id="leading tab"),
    pytest.param([], (), {}, id="no comments"),
    pytest.param([""], (), {}, id="empty comment"),
]


@pytest.mark.parametrize(("comments", "marked", "expected"), ANSWERS_CASES)
def test_answers(comments: list[str], marked: tuple[int, ...], expected: dict[int, str]) -> None:
    assert dict(da.answers(comments, OFFER, marked)) == expected


def test_a_huge_digit_run_raises_nothing_and_changes_nothing() -> None:
    huge = "Design " + "9" * 5000 + ": A"
    assert dict(da.answers([huge, "Design 1: B"], OFFER, ())) == {1: "B"}
    assert dict(da.answers([huge], OFFER, ())) == {}


def test_the_valid_pattern_is_case_sensitive_and_the_shaped_one_is_not() -> None:
    assert da._ANSWER.flags & re.IGNORECASE == 0
    assert da._SHAPED.match("dEsIgN 3")
    assert not da._ANSWER.match("design 3: A")


# -- stray_numbers --------------------------------------------------------------------------


def test_stray_numbers_names_each_unopen_number_with_its_comment():
    comments = ["Design 1: B\nDesign 3: A", "design 4 - C", "Design 1: A"]
    assert da.stray_numbers(comments, {1, 2}) == [
        (3, "Design 1: B\nDesign 3: A"),
        (4, "design 4 - C"),
    ]


def test_stray_numbers_ignores_prose_fences_quotes_and_open_numbers():
    comments = ["Designing 7 is fun", "> Design 3: A", "```\nDesign 4: A\n```", "Design 2: A"]
    assert da.stray_numbers(comments, {2}) == []


def test_stray_numbers_lists_a_comment_once_per_number():
    assert da.stray_numbers(["Design 5: A\nDesign 5: B"], set()) == [
        (5, "Design 5: A\nDesign 5: B")
    ]


def test_stray_numbers_skips_a_number_too_long_to_be_one():
    assert da.stray_numbers(["Design 1234567: A"], set()) == []


# -- closed_choice and closed_block (GH-1357) -----------------------------------------------


def _dq(choice: str) -> DesignQuestion:
    return DesignQuestion.model_validate(
        {
            "choice": choice,
            "options": [
                {"letter": "A", "text": "Dense", "references": ["r"], "bans_checked": True},
                {"letter": "B", "text": "Cards", "references": ["r"], "bans_checked": True},
            ],
            "recommended": "A",
        }
    )


def _closed_state() -> TaskState:
    return _state(
        _q(1, choice="Layout of the list", answer=_answer("B")),
        _q(2, choice="Accent colour", commit="c2", answer=_answer(None, closed_by="owner_rule")),
        _q(3, choice="Still open"),
        _tomb(4),
    )


@pytest.mark.parametrize(
    ("choice", "number"),
    [
        ("Layout of the list", 1),
        ("  layout   OF the\tlist ", 1),
        ("LAYOUT OF THE LIST", 1),
        ("accent colour", 2),
    ],
)
def test_closed_choice_names_the_answered_question_whatever_case_or_spacing(choice, number):
    assert da.closed_choice(_closed_state(), _dq(choice)) == number


@pytest.mark.parametrize(
    "choice", ["Still open", "Something new", "The layout of the list", "Layout for the list"]
)
def test_closed_choice_is_none_for_an_open_unknown_or_paraphrased_choice(choice):
    """A paraphrase is not caught: the closed block and the prompt are the guard against it."""
    assert da.closed_choice(_closed_state(), _dq(choice)) is None


def test_closed_choice_ignores_the_commit_and_the_tombstones():
    state = _state(_q(1, choice="x", commit="old", answer=_answer("A")), _tomb(2))
    assert da.closed_choice(state, _dq("x")) == 1
    assert da.closed_choice(_state(), _dq("x")) is None


def test_closed_block_is_empty_when_nothing_is_closed():
    assert da.closed_block(_state()) == ""
    assert da.closed_block(_state(_q(1), _tomb(2))) == ""
    assert da.closed_block(cast(TaskState, {})) == ""


def test_closed_block_lists_each_closed_question_with_its_resolution():
    assert da.closed_block(_closed_state()) == (
        "Closed design questions (do not ask them again):\n"
        "Design 1 - Layout of the list: B, Cards (cite as: Design 1)\n"
        "Design 2 - Accent colour: closed by an owner's rule, see the Human section "
        "(cite as: Design 2)"
    )


# -- tokens and the cite check (GH-1354) ------------------------------------------------------

DIRECTION = (
    "## Concepto\nCálido y sobrio.\n## Tokens\n- radius 4\n"
    "## Prohibidos\n- Sin sombras duras.\n- No pills.\n"
)


def _item(cites: str = "", kind: str = "blocking", criterion: str = "direction") -> UiDesignItem:
    return UiDesignItem.model_validate(
        {"kind": kind, "step": "s", "text": "t", "criterion": criterion, "cites": cites}
    )


def _refusal(items: list[UiDesignItem], text: str | None = DIRECTION, tokens=frozenset()):
    return da.cite_refusal(items, text, tokens, design_direction.cited)


def test_token_is_the_only_shape_of_a_design_number():
    assert da.token(3) == "Design 3"


def test_answer_tokens_names_each_closed_question_the_owner_rule_included():
    assert da.answer_tokens(_closed_state()) == {"Design 1", "Design 2"}
    assert da.answer_tokens(_state(_q(1), _tomb(2))) == frozenset()
    assert da.answer_tokens(cast(TaskState, {})) == frozenset()


def test_an_item_citing_the_exact_prohibidos_line_passes():
    assert _refusal([_item("- Sin sombras duras.")]) is None
    assert _refusal([_item("Sin sombras duras.")]) is None


def test_a_line_not_in_the_direction_is_refused_with_direction_cite():
    refusal = _refusal([_item("Sin sombras duras."), _item("Todo con sombras")])
    assert refusal is not None
    assert (refusal.rule, refusal.field) == ("direction_cite", "items[1].cites")
    assert "Todo con sombras" in refusal.detail and refusal.value == "Todo con sombras"


def test_an_empty_cite_on_a_direction_item_is_refused():
    refusal = _refusal([_item("")])
    assert refusal is not None and refusal.field == "items[0].cites"


def test_a_cite_differing_only_in_case_is_refused():
    assert _refusal([_item("sin sombras duras.")]) is not None


def test_observations_and_other_items_pass_with_an_empty_cite():
    items = [_item("", kind="observation"), _item("", criterion="other")]
    assert _refusal(items) is None
    assert _refusal(items, None) is None


def test_the_owner_picks_b_and_the_token_after_cite_as_is_accepted():
    state = _state(_q(1, choice="Radius", answer=_answer("B")))
    block = da.closed_block(state)
    token = re.search(r"\(cite as: (.+)\)$", block)
    assert token is not None
    assert _refusal([_item(token.group(1))], DIRECTION, da.answer_tokens(state)) is None
    assert _refusal([_item(f" {token.group(1)} ")], DIRECTION, da.answer_tokens(state)) is None


def test_known_limit_the_old_tokens_line_is_still_cited():
    state = _state(_q(1, choice="Radius", answer=_answer("B")))
    assert _refusal([_item("- radius 4")], DIRECTION, da.answer_tokens(state)) is None


def test_known_limit_the_token_of_an_owner_rule_question_is_cited():
    state = _state(_q(2, answer=_answer(None, closed_by="owner_rule")))
    assert _refusal([_item("Design 2")], DIRECTION, da.answer_tokens(state)) is None


def test_known_limit_a_heading_is_cited():
    assert _refusal([_item("## Tokens")]) is None


def test_no_text_and_no_tokens_name_the_other_criterion_as_the_way_out():
    refusal = _refusal([_item("anything")], None)
    assert refusal is not None and refusal.rule == "direction_cite"
    assert refusal.detail == (
        "no direction text and no picks to cite: mark the item `criterion: other`"
    )


def test_cite_check_without_a_judge_fails_closed_on_a_direction_item():
    state = _closed_state()
    refusal = da.cite_check(state, None, DIRECTION)([_item("Sin sombras duras.")])
    assert refusal is not None and refusal.detail == "the direction cannot be checked"
    assert da.cite_check(state, None, DIRECTION)([_item("", criterion="other")]) is None


def test_cite_check_asks_the_judge_with_the_tokens_of_the_state():
    judge = FakeDesignDirectionJudge()
    check = da.cite_check(_closed_state(), judge, DIRECTION)
    assert check([_item("Design 2"), _item("- No pills.")]) is None
    assert check([_item("Design 9")]) is not None
    assert judge.cited_calls[0] == (DIRECTION, "Design 2", frozenset({"Design 1", "Design 2"}))


def test_a_blocking_item_without_a_criterion_fails_validation_in_both_ui_schemas():
    raw = {
        "markdown": "m",
        "verdict": "returned",
        "reason": "r",
        "items": [{"kind": "blocking", "step": "s", "text": "t"}],
    }
    with pytest.raises(ValueError, match="criterion"):
        schemas.validate(UiDesignReview, raw, {})
    final = {**raw, "drawing_checks": [], "departures": []}
    with pytest.raises(ValueError, match="criterion"):
        schemas.validate(schemas.UiFinalDesignReview, final, {})
    ok = {**raw, "items": [{**raw["items"][0], "criterion": "other"}]}
    assert schemas.validate(UiDesignReview, ok, {})["items"][0]["cites"] == ""
