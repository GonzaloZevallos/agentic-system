"""The design direction gate's pure domain: the dormant predicate, `design_cause` on an escalation
and its cap, the prompt rows and the document round trip. Nothing here reads Knowledge."""

from __future__ import annotations

from typing import Any, cast, get_args

import pytest

from agentic.core.process.domain import design_answer, document, rules
from agentic.core.process.domain.escalation_prompts import (
    ESCALATION_PROMPTS,
    AskedCause,
    prompt_for,
)
from agentic.core.process.domain.task import (
    DesignCause,
    GateState,
    PauseEntry,
    TaskState,
)

AT = "2026-12-03T10:00:00Z"
SPEC: Any = {"path": "docs/specs/a.md", "slice": "s1"}


def _state(**more: Any) -> TaskState:
    base: dict[str, Any] = {"type": "feature", "flags": {"touches_ui": True}}
    return cast(TaskState, {**base, **more})


def _ran(*roles: str) -> list[dict[str, str]]:
    return [{"role": role} for role in roles]


def _asked(state: TaskState, cause: DesignCause = "design_direction") -> TaskState:
    """`state` after one more design escalation, folded the way the graph folds a patch."""
    patch = rules.logged(rules.escalation("questions", "why", design_cause=cause), at=AT)
    return cast(
        TaskState, {**state, "pause_log": [*state.get("pause_log", []), *patch["pause_log"]]}
    )


# -- design_gate_due ------------------------------------------------------------------------


def test_the_gate_is_due_for_a_ui_feature_with_no_record():
    assert rules.design_gate_due(_state())


@pytest.mark.parametrize("gate", ["absent", "incomplete", "unread"])
def test_the_gate_is_due_while_the_record_is_not_ready(gate: GateState):
    assert rules.design_gate_due(_state(design_direction={"commit": None, "state": gate}))


def test_the_gate_is_not_due_once_the_record_is_ready():
    assert not rules.design_gate_due(
        _state(design_direction={"commit": "a" * 40, "state": "ready"})
    )


def test_the_gate_is_not_due_once_ux_designer_has_a_run():
    assert not rules.design_gate_due(_state(runs=_ran("UX Designer")))


def test_a_failed_ux_designer_attempt_leaves_the_gate_due():
    failure = {"role": "UX Designer", "reason": "other", "error": "boom"}
    assert rules.design_gate_due(_state(runs=[], failures=[failure]))


def test_the_gate_is_not_due_without_a_ui_feature_or_for_a_spec_delivery():
    assert not rules.design_gate_due(_state(flags={}))
    assert not rules.design_gate_due(_state(type="bug"))
    assert not rules.design_gate_due(_state(spec=SPEC))


@pytest.mark.parametrize("record", [None, {}, {"commit": None, "state": "absent"}])
def test_the_ladder_starts_at_the_gate_while_the_direction_is_not_ready(record: Any):
    extra = {} if record is None else {"design_direction": record}
    assert rules.design_step(_state(**extra)) == "design_gate"


def test_the_ladder_goes_on_to_ux_flow_once_the_direction_is_ready():
    ready = {"design_direction": {"commit": None, "state": "ready"}}
    assert rules.design_step(_state(**ready)) == "ux_flow"


def test_the_gate_is_the_only_rung_before_ux_flow_and_never_after_a_ux_designer_run():
    state = _state(runs=_ran("UX Designer"))
    assert rules.design_step(state) == "ux_walk"


def test_after_design_gate_goes_to_the_next_design_node_and_nowhere_when_escalated():
    ready = _state(design_direction={"commit": None, "state": "ready"})
    assert rules.after_design_gate(ready) == "ux_flow"
    assert rules.after_design_gate(cast(TaskState, {**ready, "escalated": "why"})) is None
    assert rules.after_design_gate(_state(flags={})) == "plan"


# -- escalation, logged, resumed ------------------------------------------------------------


@pytest.mark.parametrize("cause", get_args(DesignCause))
def test_design_cause_reaches_the_pause_entry_and_never_the_cause(cause: DesignCause):
    patch = rules.escalation("questions", "why", design_cause=cause)
    assert patch["design_cause"] == cause and patch["escalation_cause"] is None
    entry = rules.logged(patch, at=AT)["pause_log"][-1]
    assert entry.get("design_cause") == cause and "cause" not in entry


def test_an_escalation_without_a_design_cause_writes_none():
    assert "design_cause" not in rules.escalation("questions", "why")


@pytest.mark.parametrize(
    ("kwargs", "words"),
    [
        ({"cls": "failure"}, "questions escalation"),
        ({"cls": "cap"}, "questions escalation"),
        ({"cls": "questions", "cause": "ci_run_unfinished"}, "mechanical cause"),
        ({"cls": "questions", "spec": SPEC, "spec_cause": "conflict"}, "spec_cause"),
    ],
)
def test_design_cause_is_refused_with_anything_but_a_plain_questions_pause(
    kwargs: dict[str, Any], words: str
):
    cls = kwargs.pop("cls")
    with pytest.raises(ValueError, match=words):
        rules.escalation(cls, "why", design_cause="design_direction", **kwargs)


@pytest.mark.parametrize("cause", get_args(DesignCause))
def test_a_design_pause_is_a_humans_and_the_poller_never_retakes_it(cause: DesignCause):
    state = _asked(_state(), cause)
    assert rules.pause_kind(state["pause_log"]) == "human"
    assert rules.auto_resumable(state) is None


def test_resumed_clears_the_design_cause_and_never_touches_the_record():
    state = _state(
        design_cause="design_direction",
        design_direction={"commit": None, "state": "absent"},
        escalated="why",
        escalation_class="questions",
    )
    patch = rules.resumed(state, None, at=AT)
    assert patch["design_cause"] is None and "design_direction" not in patch
    assert "design_cause" not in rules.resumed(_state(escalated="why"), None, at=AT)


# -- design_cause_for -----------------------------------------------------------------------


def test_the_fourth_design_escalation_is_the_cap():
    state = _state()
    seen = []
    for _ in range(4):
        seen.append(rules.design_cause_for(state))
        state = _asked(state, seen[-1])
    assert seen == ["design_direction"] * 3 + ["design_direction_cap"]
    assert rules.DESIGN_DIRECTION_ESCALATIONS_MAX == 3


def test_the_count_ignores_the_reading_behind_each_escalation():
    # absent, unread, absent: three asks, so the next is the cap.
    state = _state()
    for gate in ("absent", "unread", "absent"):
        state = cast(TaskState, {**state, "design_direction": {"commit": None, "state": gate}})
        state = _asked(state)
    assert rules.design_cause_for(state) == "design_direction_cap"


def test_other_escalations_do_not_count():
    other: list[PauseEntry] = [rules.escalation_entry("questions", AT)] * 5
    assert rules.design_cause_for(_state(pause_log=other)) == "design_direction"


# -- the vocabulary and the prompt rows -----------------------------------------------------


def test_the_gate_states_are_the_three_readings_and_unread():
    assert set(get_args(GateState)) == {"absent", "incomplete", "ready", "unread"}


def test_every_design_cause_has_a_questions_row():
    keys = {cause for cls, cause in ESCALATION_PROMPTS if cls == "questions"}
    assert set(get_args(DesignCause)) <= keys
    assert set(get_args(DesignCause)) <= set(get_args(AskedCause))


def test_the_direction_row_guides_the_owner_to_commit_the_file():
    question, recommended, _ = prompt_for("questions", "design_direction")
    for part in ("docs/product/design-direction.md", "adjectives", "outside software", "tokens"):
        assert part in question
    for ban in ("Inter/Roboto", "indigo", "three icon cards", "pill chips", "default theme"):
        assert ban in question
    assert recommended.startswith("agentic resume")


def test_the_cap_row_offers_exactly_two_options_and_no_guidance():
    question, recommended, options = prompt_for("questions", "design_direction_cap")
    assert len(options) == 2 and recommended in options
    assert any("remove-label agentic" in option for option in options)
    assert "adjectives" not in question and "tokens" not in question


# -- the document ---------------------------------------------------------------------------


def _bare(**more: Any) -> dict[str, Any]:
    return {"id": "T-1", "title": "t", "description": "d", "sections": {}, **more}


def test_a_document_with_neither_key_renders_byte_identical():
    text = document.render(_bare())
    assert "design_direction" not in text and "design_cause" not in text
    assert document.render(_bare(design_cause=None)) == text
    loaded = document.parse(text)
    assert "design_direction" not in loaded and "design_cause" not in loaded


@pytest.mark.parametrize("commit", [None, "a" * 40])
def test_the_record_and_the_cause_round_trip(commit: str | None):
    entry = rules.logged(
        rules.escalation("questions", "why", design_cause="design_direction"), at=AT
    )
    record = {"commit": commit, "state": "incomplete"}
    text = document.render(
        _bare(
            design_direction=record, design_cause="design_direction", pause_log=entry["pause_log"]
        )
    )
    loaded = document.parse(text)
    assert loaded["design_direction"] == record
    assert loaded["design_cause"] == "design_direction"
    assert loaded["pause_log"][-1]["design_cause"] == "design_direction"
    assert document.render(loaded | {"sections": {}}) == text


@pytest.mark.parametrize(
    ("good", "bad"),
    [
        ("state: incomplete", "state: bogus"),
        ("commit: null", "commit: 3"),
        ("design_cause: design_direction", "design_cause: nope"),
    ],
)
def test_a_hand_edited_record_that_is_not_whole_reads_as_absent(good: str, bad: str):
    text = document.render(
        _bare(
            design_direction={"commit": None, "state": "incomplete"},
            design_cause="design_direction",
        )
    )
    assert good in text
    loaded = document.parse(text.replace(good, bad))
    assert ("design_cause" in loaded) == ("design_cause" not in bad)
    assert ("design_direction" in loaded) == ("design_cause" in bad)


# -- design questions never spend the direction cap -------------------------------------------


def _log(*causes: str) -> list[PauseEntry]:
    return [
        cast(PauseEntry, {**rules.escalation_entry("questions", AT), "design_cause": c})
        for c in causes
    ]


@pytest.mark.parametrize(
    ("causes", "expected"),
    [
        (["design_option"] * 3, "design_direction"),
        (["design_option"] * 5 + ["design_direction"] * 2, "design_direction"),
        (["design_option"] * 5 + ["design_direction"] * 3, "design_direction_cap"),
        (["design_direction", "design_direction_cap", "design_option"], "design_direction"),
        (["design_direction"] * 2 + ["design_direction_cap"], "design_direction_cap"),
    ],
)
def test_design_cause_for_counts_only_the_direction_causes(causes: list[str], expected: str):
    assert rules.design_cause_for(_state(pause_log=_log(*causes))) == expected


def test_the_design_option_row_names_the_grammar_and_never_decision():
    question, recommended, options = prompt_for("questions", "design_option")
    assert "Design <n>: <A|B|C>" in recommended
    assert all("Decision:" not in part for part in (question, recommended, *options))
    assert len(options) == 2 and recommended in options
    assert any("not planned" in option for option in options)


# -- design_questions and design_direction.runs in the document -------------------------------


def _question(number: int, **more: Any) -> dict[str, Any]:
    options = [
        {"letter": "A", "text": "Dense", "references": ["r1"]},
        {"letter": "B", "text": "Cards", "references": []},
    ]
    base = {
        "number": number,
        "choice": "layout",
        "options": options,
        "recommended": "A",
        "asked_commit": None,
    }
    return {**base, **more}


def test_questions_and_runs_round_trip():
    answered = _question(
        1,
        answer={"letter": "B", "text": "Cards", "closed_by": "letter", "runs": 2},
    )
    questions = [answered, _question(2, malformed=True, asked_commit="c" * 40)]
    direction = {"commit": None, "state": "ready", "runs": 2}
    text = document.render(_bare(design_direction=direction, design_questions=questions))
    loaded = document.parse(text)
    assert loaded["design_questions"] == questions
    assert loaded["design_direction"] == direction
    assert document.render(loaded | {"sections": {}}) == text


def test_a_document_without_them_is_byte_identical():
    text = document.render(_bare(design_direction={"commit": None, "state": "ready"}))
    assert "  runs:" not in text and "design_questions" not in text
    assert (
        document.render(
            _bare(design_direction={"commit": None, "state": "ready"}, design_questions=[])
        )
        == text
    )
    assert document.parse(text)["design_direction"] == {"commit": None, "state": "ready"}


@pytest.mark.parametrize("bad", ["-1", "true", "'2'", "1.5"])
def test_a_bad_runs_drops_only_the_runs(bad: str):
    text = document.render(_bare(design_direction={"commit": None, "state": "ready", "runs": 2}))
    loaded = document.parse(text.replace("runs: 2", f"runs: {bad}"))
    assert loaded["design_direction"] == {"commit": None, "state": "ready"}


def _loaded(raw: Any) -> list[Any]:
    text = document.render(_bare(design_questions=[_question(1)]))
    import yaml

    front = yaml.safe_load(text.split("---\n")[1])
    front["design_questions"] = raw
    body = text.split("---\n", 2)[2]
    return document.parse("---\n" + yaml.safe_dump(front, sort_keys=False) + "---\n" + body).get(
        "design_questions", []
    )


@pytest.mark.parametrize("raw", ["x", 3, {"a": 1}, [None, 4, "x", {"choice": "c"}, {"number": 0}]])
def test_broken_questions_never_crash_the_load(raw: Any):
    assert _loaded(raw) == []


def test_an_entry_with_a_readable_number_and_a_broken_rest_is_a_tombstone():
    broken = _question(2, options=[{"letter": "Z", "text": "x", "references": []}])
    got = _loaded([_question(1), broken, _question(3)])
    assert got == [_question(1), {"number": 2, "unreadable": True}, _question(3)]
    patch = design_answer.ask_patch(
        cast(TaskState, {"design_questions": got}), "other", got[0]["options"], "A", None
    )
    assert patch is not None and patch["design_questions"][-1]["number"] == 4


@pytest.mark.parametrize(
    "mutation",
    [
        {"choice": ""},
        {"options": []},
        {"options": [{"letter": "A", "text": "x", "references": "r"}]},
        {
            "options": [
                {"letter": "B", "text": "x", "references": []},
                {"letter": "A", "text": "y", "references": []},
            ]
        },
        {"recommended": "C"},
        {"asked_commit": 3},
    ],
)
def test_each_broken_field_makes_a_tombstone(mutation: dict[str, Any]):
    assert _loaded([_question(1, **mutation)]) == [{"number": 1, "unreadable": True}]


def test_duplicate_numbers_drop_the_second_and_a_broken_answer_drops_only_the_answer():
    bad = {"letter": "C", "text": "x", "closed_by": "letter", "runs": 1}
    got = _loaded([_question(1), _question(1, choice="again"), _question(2, answer=bad)])
    assert got == [_question(1), _question(2)]
    for answer in ({"letter": None, "text": None, "closed_by": "owner_rule", "runs": 1},):
        assert _loaded([_question(1, answer=answer)])[0]["answer"] == answer
    assert "answer" not in _loaded([_question(1, answer={**bad, "closed_by": "x"})])[0]
    assert "malformed" not in _loaded([_question(1, malformed=False)])[0]
