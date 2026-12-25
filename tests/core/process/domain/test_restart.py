"""GH-593 domain: the return-limit decision, the clean restart, the mechanical causes and
`pause_kind`, at the seams the plan agrees (`rules.*`, `restart.*`, `ESCALATION_PROMPTS`)."""

import shlex
from typing import Any, get_args

import pytest

from agentic.cli import build_parser
from agentic.core.process.domain import restart, rules
from agentic.core.process.domain.roles import PAIR_PM_PA, pair_for
from agentic.core.process.domain.task import EscalationClass, MechanicalCause, apply

PAIR = pair_for("a")
CAUSES: tuple[Any, ...] = get_args(MechanicalCause)
CLASSES: tuple[Any, ...] = get_args(EscalationClass)


def _state(**sub: Any) -> Any:
    return {
        "id": "T",
        "subtasks": {"a": {"id": "a", "brief": "do a", "status": "returned", **sub}},
        "changes_requested": {PAIR.key: 2},
    }


def _finding(subtask: str = "a", version: int = 1, **extra: Any) -> Any:
    return {
        "subtask": subtask,
        "version": version,
        "location": "x.py:1",
        "claim": "c",
        "severity": "blocking",
        "scope": "subtask",
        "category": "spec-behaviour",
        "status": "open",
        **extra,
    }


# --- eligible / on_return_limit ---------------------------------------------------------


def test_a_never_approved_subtask_at_its_limit_restarts():
    assert restart.eligible(_state(), PAIR, "a") is True
    assert rules.on_return_limit(_state(), PAIR, 2, "a") == "restart"


def test_a_pair_with_returns_left_counts():
    state = _state()
    state["changes_requested"][PAIR.key] = 1
    assert rules.on_return_limit(state, PAIR, 2, "a") == "count"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda s: s["subtasks"]["a"].update(approved_once=True),
        lambda s: s["subtasks"]["a"].update(status="approved"),
        lambda s: s["subtasks"]["a"].update(reviewed_head="h", returned_by="full_checks"),
        lambda s: s["subtasks"]["a"].update(returned_by="qa_performance"),
        lambda s: s.update(pull_request="https://x/pr/1"),
        lambda s: s.update(restarts={PAIR.key: 1}),
    ],
)
def test_each_condition_that_makes_a_restart_ineligible_escalates(mutate):
    state = _state()
    mutate(state)
    assert restart.eligible(state, PAIR, "a") is False
    assert rules.on_return_limit(state, PAIR, 2, "a") == "escalate"


def test_the_integration_and_other_pairs_never_restart():
    state = _state()
    state["subtasks"]["integration"] = {"id": "integration", "status": "returned"}
    state["changes_requested"][pair_for("integration").key] = 2
    assert restart.eligible(state, pair_for("integration"), "integration") is False
    assert restart.eligible(state, PAIR_PM_PA, "a") is False
    state["changes_requested"][PAIR_PM_PA.key] = 2
    assert rules.on_return_limit(state, PAIR_PM_PA, 2, None) == "escalate"


def test_the_restarted_attempts_second_limit_escalates():
    state = _state()
    after = apply(state, restart.restart_patch(state, "a", PAIR, "brief", "h1"))
    assert rules.on_return_limit(after, PAIR, 2, "a") == "count"
    after["changes_requested"][PAIR.key] = 2
    assert rules.on_return_limit(after, PAIR, 2, "a") == "escalate"


# --- restart_patch / brief ---------------------------------------------------------------


def test_restart_patch_writes_every_key_in_one_patch():
    state = _state(reviewed_head="h0", reason="r", returned_by="review", change_category="x")
    state["findings"] = [_finding(version=2), _finding("b", version=5)]
    state["runs"] = [
        {"role": "Developer", "section": "Developer: a", "version": 1, "session_id": "s1"},
        {"role": "Developer", "section": "Developer: a", "version": 2, "session_id": "s2"},
    ]

    patch = restart.restart_patch(state, "a", PAIR, "the brief", "h1")

    assert patch["restarts"] == {PAIR.key: 1}
    assert patch["changes_requested"] == {PAIR.key: 0}
    assert patch["subtasks"]["a"] == {"id": "a", "brief": "do a", "status": "pending", "attempt": 2}
    assert patch["session_floor"] == {"Developer: a": 2}
    assert patch["restart_settled"] == [
        {"subtask": "a", "version": 3, "outcome": "discarded", "reason": "restarted"}
    ]
    assert patch["restart_pending"] == {"subtask": "a", "archived_head": "h1"}
    assert patch["sections"] == {"Restart a": "the brief"}


def test_restart_drops_the_axis_key_with_the_attempt_and_keeps_the_surface():
    state = _state(security_axis=True, security_surface=["secrets"])

    fresh = restart.restart_patch(state, "a", PAIR, "b", "h")["subtasks"]["a"]

    assert "security_axis" not in fresh
    assert fresh["security_surface"] == ["secrets"]


def test_restart_closes_the_open_rows_of_the_subtask_and_forgets_its_session():
    state = _state()
    state["findings"] = [_finding(version=2), _finding("b", location="y.py:2", version=2)]
    state["runs"] = [
        {"role": "Developer", "section": "Developer: a", "version": 1, "session_id": "s1"}
    ]
    after = apply(state, restart.restart_patch(state, "a", PAIR, "b", "h"))

    status = {row["subtask"]: row["status"] for row in rules.findings_rows(after)}
    # Discarded, not fixed: nothing fixed them, so a measurement must not credit a fix.
    assert status == {"a": "dismissed", "b": "open"}
    assert rules.last_session(after, "Developer", "Developer: a") is None
    assert rules.last_session(state, "Developer", "Developer: a") == "s1"


def test_return_sections_after_a_restart_is_only_the_restart_section():
    state = _state()
    assert rules.return_sections(state, "a") == ("Tech Lead: review a",)
    after = apply(state, restart.restart_patch(state, "a", PAIR, "b", "h"))
    assert rules.return_sections(after, "a") == ("Restart a",)
    delivered = apply(after, {"subtasks": {"a": {**after["subtasks"]["a"], "status": "returned"}}})
    assert rules.return_sections(delivered, "a") == ("Tech Lead: review a",)


def test_brief_is_deterministic_and_names_what_repeated():
    first = [_finding(claim="no test")]
    second = [_finding(version=2, claim="still no test")]
    history: Any = [
        {"pair": PAIR.key, "category": "spec-behaviour", "reason": "one"},
        {"pair": PAIR.key, "category": "spec-behaviour", "reason": "two"},
    ]
    text = restart.brief("do a", first, second, history)
    assert text == restart.brief("do a", first, second, history)
    assert "do a" in text and "x.py:1: no test (spec-behaviour)" in text
    assert "still no test" in text and "- one" in text and "- two" in text
    assert "- category spec-behaviour" in text and "- file x.py" in text


def test_approval_writes_approved_once():
    state = _state()
    patch = rules.approval_patch(state, "a", state["subtasks"]["a"], 1, [], "head")
    assert patch["subtasks"]["a"]["approved_once"] is True
    assert patch["subtasks"]["a"]["status"] == "approved"


def test_change_entry_carries_the_attempt_only_above_one():
    assert "attempt" not in rules.change_entry(PAIR, "spec-behaviour", "r")
    assert rules.change_entry(PAIR, "spec-behaviour", "r", 2)["attempt"] == 2
    assert restart.attempt(_state(), PAIR) == 1
    assert restart.attempt({"restarts": {PAIR.key: 1}}, PAIR) == 2


# --- causes, retakes and pause_kind ------------------------------------------------------


def _esc(value: Any, cause: Any = None) -> Any:
    return rules.escalation_entry(value, cause=cause)


def _fail(reason: str) -> Any:
    return {"kind": "failure", "value": reason, "section": "s"}


def test_escalation_writes_the_cause_with_the_class_and_the_log():
    patch = rules.escalation("ci", "no verdict", cause="ci_gh_unavailable")
    assert patch["escalation_cause"] == "ci_gh_unavailable"
    assert rules.escalation("ci", "no verdict")["escalation_cause"] is None
    assert rules.logged(patch, at="t")["pause_log"] == [
        {"kind": "escalation", "value": "ci", "at": "t", "cause": "ci_gh_unavailable"}
    ]
    assert "cause" not in rules.escalation_entry("ci")


def test_auto_resumable_accepts_mechanical_causes_and_mixed_epochs():
    only_cause: Any = {"pause_log": [_esc("ci", "ci_run_unfinished")]}
    assert rules.auto_resumable(only_cause) == "ci_run_unfinished"
    mixed: Any = {"pause_log": [_fail("network"), _esc("failure"), _esc("ci", "ci_gh_unreadable")]}
    assert rules.auto_resumable(mixed) == "ci_gh_unreadable"
    external: Any = {"pause_log": [_fail("account_limit"), _esc("failure")]}
    assert rules.auto_resumable(external) == "account_limit"


@pytest.mark.parametrize(
    "log",
    [
        [_esc("ci")],
        [_esc("returns")],
        [_fail("schema"), _esc("failure")],
        [_fail("network"), _esc("returns")],
        [_esc("ci", "ci_run_unfinished"), _esc("questions")],
        [],
    ],
)
def test_a_judgment_epoch_is_never_auto_resumable(log):
    state: Any = {"pause_log": log}
    assert rules.auto_resumable(state) is None
    assert rules.pause_kind(log) == "human"


def test_pause_kind_is_external_for_mechanical_pauses():
    assert rules.pause_kind([_fail("upstream"), _esc("failure")]) == "external"
    assert rules.pause_kind([_esc("system_delivery", "delivery_transient")]) == "external"


def test_schedule_and_limit_for_mechanical_causes_and_unchanged_reasons():
    for cause in CAUSES:
        assert rules.schedule_for(cause) == rules.RETAKE_SCHEDULE
        expected = (
            rules.CHECK_TIMEOUT_RETAKES
            if cause == "check_timeout"
            else (rules.MECHANICAL_RETAKE_MAX)
        )
        assert rules.auto_resume_limit({}, cause) == expected
    assert rules.MECHANICAL_RETAKE_MAX == 3
    assert rules.schedule_for("account_limit") == rules.ACCOUNT_LIMIT_SCHEDULE
    assert rules.schedule_for("network") == rules.RETAKE_SCHEDULE
    assert rules.auto_resume_limit({}, "account_limit") == len(rules.ACCOUNT_LIMIT_SCHEDULE)
    assert rules.auto_resume_limit({}, "network") == len(rules.RETAKE_SCHEDULE)


# --- the escalation table ----------------------------------------------------------------


def test_every_class_has_a_row_and_the_recommended_answer_is_an_option():
    for cls in CLASSES:
        question, recommended, options = rules.ESCALATION_PROMPTS[(cls, None)]
        assert question and recommended in options
    for _, recommended, options in rules.ESCALATION_PROMPTS.values():
        assert recommended in options and len(set(options)) == len(options)


def _is_known_gh_option(words: list[str]) -> bool:
    """The `gh` options a prompt row may offer: closing the issue, or editing it (the design
    direction cap removes the `agentic` label)."""
    return words[:3] in (["gh", "issue", "close"], ["gh", "issue", "edit"])


def test_every_option_names_a_command_that_exists():
    parser = build_parser()
    # The rows nothing selects yet (GH-766): their comment line is no command and their
    # `--drawing` option arrives with the CLI part, so those two are exempt until then.
    unselected = {("questions", "drawing_departure"), ("questions", "drawing_cap")}
    for row, (_, _, options) in rules.ESCALATION_PROMPTS.items():
        for option in options:
            if row in unselected and not option.startswith("gh "):
                continue
            words = shlex.split(option.format(issue=7, usd=1.5).split(" (")[0])
            if words[0] == "gh":
                assert _is_known_gh_option(words), option
                continue
            if option == rules.ESCALATION_PROMPTS[("questions", "api_break_missing")][1]:
                continue  # the owner's answer is a comment on the issue, not a command (GH-610)
            assert words[0] == "agentic"
            command = parser.commands[(words[1],)]
            flags = {w for w in words[2:] if w.startswith("--")}
            assert flags <= {s for a in command._actions for s in a.option_strings}, option


@pytest.mark.parametrize(
    "option",
    [
        "gh issue delete 7",
        "gh pr merge 7",
        "gh issue",
        "gh repo edit 7",
        "gh issue reopen 7",
    ],
)
def test_a_gh_option_that_is_not_close_or_edit_is_rejected_by_the_check(option: str):
    assert not _is_known_gh_option(shlex.split(option))


@pytest.mark.parametrize("option", ["gh issue close 7", "gh issue edit 7 --remove-label agentic"])
def test_the_gh_options_a_row_offers_are_accepted_by_the_check(option: str):
    assert _is_known_gh_option(shlex.split(option))


def test_a_command_the_cli_does_not_have_is_rejected_by_the_check():
    parser = build_parser()
    assert ("resume",) in parser.commands
    assert ("answer",) not in parser.commands
    assert "--nope" not in {
        s for a in parser.commands[("resume",)]._actions for s in a.option_strings
    }


def test_every_mechanical_cause_has_a_row():
    for cause in CAUSES:
        assert any(key[1] == cause for key in rules.ESCALATION_PROMPTS)


def test_a_record_a_reviewer_closed_still_reads_fixed_beside_a_discarded_one():
    state = _state()
    state["findings"] = [_finding(version=1), _finding(version=2)]
    state["settled_findings"] = ["x.py:1"]
    after = apply(state, restart.restart_patch(state, "a", PAIR, "b", "h"))
    assert [row["status"] for row in rules.findings_rows(after)] == ["fixed"]


def test_no_mechanical_cause_outlives_its_pause():
    mechanical = apply({"id": "T"}, rules.escalation("ci", "m", cause="ci_run_unfinished"))
    assert mechanical["escalation_cause"] == "ci_run_unfinished"
    judged = apply(mechanical, rules.escalation("returns", "again"))
    assert judged["escalation_cause"] is None
    again = apply(judged, rules.escalation("ci", "m", cause="ci_gh_unreadable"))
    resumed = apply(again, rules.resumed({"escalated": "m", **again}, None, at="t"))
    assert resumed["escalation_cause"] is None and resumed["escalated"] is None


def test_the_restarted_returns_prompt_asks_for_a_decision_and_names_existing_commands():
    from agentic.core.process.domain import escalation_prompts

    question, recommended, options = escalation_prompts.restarted_returns_prompt()
    assert "brief" in question and recommended in options
    assert "Decision:" in recommended


# --- settle_open (GH-960) ----------------------------------------------------------------


def test_restart_patch_is_byte_for_byte_the_same_whole_patch():
    state = _state(reviewed_head="h0", reason="r", returned_by="review")
    state["findings"] = [_finding(version=2), _finding("b", version=5)]
    state["runs"] = [{"role": "Developer", "section": "Developer: a", "version": 4}]

    assert restart.restart_patch(state, "a", PAIR, "the brief", "h1") == {
        "restarts": {PAIR.key: 1},
        "changes_requested": {PAIR.key: 0},
        "subtasks": {"a": {"id": "a", "brief": "do a", "status": "pending", "attempt": 2}},
        "session_floor": {"Developer: a": 4},
        "restart_settled": [
            {"subtask": "a", "version": 3, "outcome": "discarded", "reason": "restarted"}
        ],
        "restart_pending": {"subtask": "a", "archived_head": "h1"},
        "sections": {"Restart a": "the brief"},
    }


def test_settle_open_builds_one_row_per_id_one_above_that_ids_highest_version():
    state = _state()
    state["findings"] = [
        _finding("a", version=2),
        _finding("a", version=3),
        _finding("integration", version=4),
        _finding("other", version=9),
    ]

    rows = restart.settle_open(state, ["a", "integration", "never-reviewed"], "owner_decision")

    def row(subtask: str, version: int) -> dict[str, Any]:
        return {
            "subtask": subtask,
            "version": version,
            "outcome": "discarded",
            "reason": "owner_decision",
        }

    assert rows == [row("a", 4), row("integration", 5), row("never-reviewed", 1)]
    assert restart.settle_open(state, [], "restarted") == []


def test_a_row_settled_as_owner_decision_reads_dismissed_below_the_bar_and_open_at_it():
    for unit in ("integration", "a"):
        state = _state()
        state["findings"] = [_finding(unit, version=2)]
        rows = restart.settle_open(state, [unit], "owner_decision")
        state["restart_settled"] = rows
        # The unit is reviewed again: the next review's records sit at the bar or above it.
        state["findings"] = [
            _finding(unit, version=2),
            _finding(unit, version=rows[0]["version"], location="y.py:2"),
            _finding(unit, version=rows[0]["version"] + 1, location="z.py:3"),
        ]
        by_place = {row["location"]: row["status"] for row in rules.findings_rows(state)}
        assert by_place == {"x.py:1": "dismissed", "y.py:2": "open", "z.py:3": "open"}


def test_every_owner_decision_cause_has_a_questions_prompt_with_the_exact_texts():
    from agentic.core.process.domain import escalation_prompts as prompts
    from agentic.core.process.domain.task import OwnerDecisionCause

    for cause in get_args(OwnerDecisionCause):
        assert ("questions", cause) in prompts.ESCALATION_PROMPTS
    assert prompts.prompt_for("questions", "owner_decision") == (
        "The decision was not applied: this task cannot be routed back automatically. Comment a "
        "new `Decision:` and the task is planned again with it.",
        prompts.DECIDE,
        (prompts.DECIDE, prompts.CLOSE_UNPLANNED),
    )
    assert prompts.prompt_for("questions", "spec_owned") == (
        "The Spec is the owner's file: edit it and resume.",
        prompts.RESUME,
        (prompts.RESUME, prompts.CLOSE_UNPLANNED),
    )


# The owner-citable list and the needs_owner verification (GH-1487).

SPEC = {"path": "docs/specs/s.md"}
CITABLE = ["invariant:1", "forbidden:.agentic/tasks/", "spec:docs/specs/s.md"]


def test_citable_lists_the_invariants_then_the_system_paths_then_the_spec() -> None:
    state: Any = {"invariants": ["one", "two"], "spec": SPEC}
    assert restart.citable(state) == [
        "invariant:1",
        "invariant:2",
        *(f"forbidden:{prefix}" for prefix in rules.UNSTAGEABLE),
        "spec:docs/specs/s.md",
    ]


def test_citable_without_invariants_or_a_spec_is_the_system_paths_alone() -> None:
    assert restart.citable({}) == [f"forbidden:{prefix}" for prefix in rules.UNSTAGEABLE]


@pytest.mark.parametrize(
    ("cites", "ok"),
    [
        (["invariant:1"], True),
        (CITABLE, True),
        (["invariant:1", "invariant:2"], False),
        ([], False),
        (["invariant:1 "], False),
        (["Invariant:1"], False),
        (["forbidden:.agentic/tasks"], False),
    ],
)
def test_owner_cites_match_the_citable_list_exactly(cites: list[str], ok: bool) -> None:
    assert restart.owner_cites_ok(cites, CITABLE) is ok


def _marked(severity: str = "blocking", **marker: Any) -> Any:
    return {
        "location": "x.py:1",
        "claim": "wrong",
        "evidence": "e",
        "severity": severity,
        "scope": "subtask",
        "category": "spec-behaviour",
        "needs_owner": {
            "question": "Which one?",
            "options": ["this", "that"],
            "cites": ["invariant:1"],
            **marker,
        },
    }


@pytest.mark.parametrize("options", [["a", "b"], ["a", "b", "c", "d"]])
def test_a_well_formed_marker_with_listed_cites_is_kept(options: list[str]) -> None:
    item = _marked(options=options)
    assert restart.verified_markers([item], CITABLE) == ([item], (0, 0))


@pytest.mark.parametrize(
    "item",
    [
        _marked(severity="important"),
        _marked(severity="observation"),
        _marked(question=""),
        _marked(question="  "),
        _marked(question="one\ntwo"),
        _marked(options=[]),
        _marked(options=["only"]),
        _marked(options=["a", "b", "c", "d", "e"]),
        _marked(options=["a", ""]),
        _marked(options=["a", "b\nc"]),
        _marked(severity="important", cites=["invariant:9"]),
    ],
)
def test_a_malformed_marker_is_removed_and_counted_once_as_malformed(item: Any) -> None:
    before = dict(item)
    findings, dropped = restart.verified_markers([item], CITABLE)
    assert findings == [{**item, "needs_owner": None}]
    assert dropped == restart.Dropped(cites=0, malformed=1)
    assert item == before


@pytest.mark.parametrize("cites", [[], ["invariant:9"], ["invariant:1", "made:up"]])
def test_a_marker_with_cites_off_the_list_is_removed_and_counted_as_a_bad_cite(
    cites: list[str],
) -> None:
    item = _marked(cites=cites)
    findings, dropped = restart.verified_markers([item], CITABLE)
    assert findings == [{**item, "needs_owner": None}]
    assert dropped == restart.Dropped(cites=1, malformed=0)


def test_a_finding_without_a_marker_passes_through_unchanged() -> None:
    bare = {"severity": "blocking"}
    none = {"severity": "blocking", "needs_owner": None}
    assert restart.verified_markers([bare, none], CITABLE) == ([bare, none], (0, 0))


def test_the_citable_block_is_the_heading_and_one_entry_per_line() -> None:
    assert restart.citable_block(CITABLE) == (
        "Owner-citable (cite exactly one of these in needs_owner.cites):\n"
        "invariant:1\nforbidden:.agentic/tasks/\nspec:docs/specs/s.md"
    )


@pytest.mark.parametrize(
    ("dropped", "text"),
    [
        ((0, 0), ""),
        (
            (2, 0),
            "\n\nSystem: 2 needs_owner cite(s) dropped (not in the owner-citable list)",
        ),
        (
            (0, 1),
            "\n\nSystem: 1 needs_owner marker(s) dropped (malformed, or the finding is not "
            "blocking)",
        ),
        (
            (1, 1),
            "\n\nSystem: 1 needs_owner cite(s) dropped (not in the owner-citable list)"
            "\n\nSystem: 1 needs_owner marker(s) dropped (malformed, or the finding is not "
            "blocking)",
        ),
    ],
)
def test_the_system_lines_say_what_was_dropped_and_nothing_when_nothing_was(
    dropped: tuple[int, int], text: str
) -> None:
    assert restart.dropped_lines(restart.Dropped(*dropped)) == text


# --- repeated_return (GH-1489) ------------------------------------------------------------


def _history(*versions: int, **more: Any) -> Any:
    return [
        {**rules.change_entry(PAIR, "spec-behaviour", "r", version=v), **more} for v in versions
    ]


def _repeats(**over: Any) -> bool:
    """Pass 2 raising what pass 1 returned, unless `over` says otherwise."""
    facts: dict[str, Any] = {
        "before": [_finding()],
        "after": [_finding(version=2)],
        "review_settled": False,
        "history": _history(1),
        "pair": PAIR,
        "attempt": 1,
        "floor": 0,
        "version": 2,
    }
    return restart.repeated_return(**{**facts, **over})


def test_the_same_findings_returned_again_repeat():
    assert _repeats() is True


def test_a_reworded_claim_on_the_same_file_and_category_still_repeats():
    reworded = _finding(version=2, location="x.py:9", claim="said otherwise", reason="new")
    assert _repeats(after=[reworded]) is True


def test_three_rows_down_to_one_through_settled_is_progress():
    before = [_finding(), _finding(location="y.py:1"), _finding(location="z.py:1")]
    assert _repeats(before=before, review_settled=True) is False


@pytest.mark.parametrize(
    "rows",
    [
        {"after": [_finding(location="y.py:1")]},
        {"after": [_finding(category="spec-scope")]},
        {"after": [_finding(), _finding(location="y.py:1")]},
        {"system": [_finding(location="y.py:1")]},
        {"after": [], "system": [_finding()]},
    ],
)
def test_a_new_key_or_no_row_of_the_reviewer_does_not_repeat(rows):
    assert _repeats(**rows) is False


def test_a_system_row_on_a_known_key_does_not_break_the_repeat():
    assert _repeats(system=[_finding(version=2)]) is True


@pytest.mark.parametrize(
    "over",
    [
        {"history": []},
        {"history": _history(1, attempt=2)},
        {"history": _history(1, pair=pair_for("b").key)},
        {"history": _history(1, by="landing")},
        {"version": 3},
        {"floor": 1},
    ],
)
def test_only_the_previous_pass_above_the_floor_counts(over):
    assert _repeats(**over) is False


def test_an_entry_of_the_same_later_attempt_counts():
    assert _repeats(history=_history(1, attempt=2), attempt=2) is True


def test_an_entry_without_version_stands_for_pass_one_only():
    bare = [{"pair": PAIR.key, "category": "spec-behaviour", "reason": "r"}]
    assert _repeats(history=bare, version=2) is True
    assert _repeats(history=bare, version=3) is False
