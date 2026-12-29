from typing import cast, get_args

import pytest

from agentic.core.process.domain.task import (
    REDUCERS,
    DrawingEscalation,
    EarlySplitCause,
    PullRequest,
    PullRequestCommit,
    SplitTree,
    TaskInput,
    TaskState,
    TreeCause,
    TreeNode,
    add,
    add_drawing_escalation,
    add_split_tree,
    apply,
    delta,
    last,
    merge,
    merge_subtasks,
    subtasks_reset,
)


def test_merge_overrides_per_key_and_keeps_the_rest():
    current = {"PM→Product Analyst": 2, "Tech Lead→Developer:s1": 1}
    # Resetting a pair when the human answers is an explicit update.
    assert merge(current, {"PM→Product Analyst": 0}) == {
        "PM→Product Analyst": 0,
        "Tech Lead→Developer:s1": 1,
    }


def test_merge_tolerates_missing_sides():
    assert merge(None, {"a": 1}) == {"a": 1}
    assert merge({"a": 1}, None) == {"a": 1}


def test_add_accumulates_cost():
    assert add(0.1, 0.2) == 0.1 + 0.2


def test_reducers_are_read_from_the_annotations():
    assert set(REDUCERS) == {
        "sections",
        "changes_requested",
        "change_history",
        "failures",
        "runs",
        "prompts",
        "playbooks",
        "playbooks_changed",
        "cost_usd",
        "subtasks",
        "findings",
        "required_paths_revisions",
        "settled_findings",
        "approval_settled",
        "plan_settled",
        "merge_ci",
        "full_checks_reads",
        "early_split",
        "split_tree",
        "late_split",
        "split_plan_posted_at",
        "merge_conflict",
        "merge_refusal",
        "worktree_release_lapse",
        "lead_time",
        "status",
        "current_role",
        "escalated",
        "escalation_class",
        "escalation_cause",
        "tracker_human",
        "owner_decision_unbuilt",
        "owner_decision_seen",
        "owner_decision_route",
        "tracker_items",
        "tracker_actions_done",
        "restarts",
        "restart_pending",
        "restart_settled",
        "session_floor",
        "repeat_floor",
        "estimate",
        "estimate_revisions",
        "proposed_estimate",
        "actual_files",
        "planned_size",
        "actual_size",
        "parts",
        "tracker_checklist",
        "tracker_checklist_posted",
        "split_issues",
        "carve_out",
        "fit_waived",
        "no_size_margin",
        "fit_question",
        "plan_due",
        "proposed_invariants",
        "experiment",
        "pause_log",
        "design_items",
        "flakes",
        "tracker_failures",
        "format_issue",
        "restorations",
        "review_scopes",
        "stack_restacks",
        "stack_pauses",
        "reintegrations",
        "shadow_reviews",
        "drawing_departures",
        "drawing_escalation",
        "plan_held",
        "spec_cause",
        "design_direction",
        "design_cause",
        "design_questions",
        "spec_refusal",
        "spec",
        "spec_delivery",
        "spec_draft",
        "assumptions",
    }
    assert REDUCERS["cost_usd"] is add and REDUCERS["sections"] is merge
    assert REDUCERS["experiment"] is last
    assert REDUCERS["carve_out"] is merge
    assert REDUCERS["split_tree"] is add_split_tree
    assert REDUCERS["late_split"] is last and REDUCERS["split_plan_posted_at"] is last


def test_apply_uses_the_reducers_and_overrides_the_rest():
    state = {
        "id": "T-1",
        "status": "open",
        "cost_usd": 0.1,
        "sections": {"PjM": "a"},
        "runs": [{"role": "PjM"}],
        "flags": {"touches_ui": False},
    }
    patch = {
        "status": "defined",
        "cost_usd": 0.2,
        "sections": {"Product Analyst": "b"},
        "runs": [{"role": "Product Analyst"}],
        "flags": {"touches_ui": True},
        "changes_requested": {"PM→Product Analyst": 1},  # absent in the state: taken as is
    }
    merged = apply(state, patch)
    assert merged["status"] == "defined"
    assert merged["cost_usd"] == 0.1 + 0.2
    assert merged["sections"] == {"PjM": "a", "Product Analyst": "b"}
    assert merged["runs"] == [{"role": "PjM"}, {"role": "Product Analyst"}]
    assert merged["flags"] == {"touches_ui": True}  # no reducer: replaced
    assert merged["changes_requested"] == {"PM→Product Analyst": 1}
    assert state["sections"] == {"PjM": "a"}  # the input is not mutated


def test_delta_is_what_a_branch_added_and_apply_puts_it_back():
    """A pipeline of nodes ends holding the whole state. Handing that to the parent
    would fold it in a second time, so it hands back the difference."""
    before = {
        "id": "T-1",
        "status": "planned",
        "cost_usd": 1.5,
        "sections": {"Tech Lead": "plan"},
        "runs": [{"role": "Tech Lead"}],
        "subtasks": {"api": {"status": "pending"}, "domain": {"status": "pending"}},
    }
    after = {
        **before,
        "status": "developing",
        "cost_usd": 2.2,
        "sections": {"Tech Lead": "plan", "Developer: api": "x"},
        "runs": [{"role": "Tech Lead"}, {"role": "Developer"}],
        "subtasks": {"api": {"status": "approved"}, "domain": {"status": "pending"}},
        "subtask_id": "api",
    }
    patch = delta(before, after)
    assert patch == {
        "status": "developing",
        "cost_usd": pytest.approx(0.7),
        "sections": {"Developer: api": "x"},
        "runs": [{"role": "Developer"}],
        "subtasks": {"api": {"status": "approved"}},
    }
    # Which subtask a branch ran never travels back: the parent has one per branch.
    assert "subtask_id" not in patch
    assert "id" not in patch  # unchanged, so nothing to say
    assert apply(before, patch) == {k: v for k, v in after.items() if k != "subtask_id"}


def test_delta_drops_the_measurement_only_keys_a_branch_wrote():
    """`review_kind` and `presubmit_checks` are read once by the adapter inside the
    branch's own node and never travel back: two branches of the same wave would
    otherwise both write the parent's single channel in the same step, which LangGraph
    refuses (`InvalidUpdateError`) even when the two values happen to agree."""
    before = {"id": "T-1", "subtask_id": "api"}
    after = {
        **before,
        "review_kind": "first",
        "presubmit_checks": [[{"name": "tests", "passed": True}]],
    }
    patch = delta(before, after)
    assert "review_kind" not in patch and "presubmit_checks" not in patch


def test_pull_request_is_a_frozen_value_object_equal_by_value():
    commit = PullRequestCommit(
        author_emails=("dev@example.com",),
        message_headline="fix: x",
        additions=3,
        deletions=1,
        parent_count=1,
    )
    one = PullRequest(
        state="MERGED", created_at="2026-09-01T00:00:00Z", merged_at=None, commits=(commit,)
    )
    other = PullRequest(
        state="MERGED", created_at="2026-09-01T00:00:00Z", merged_at=None, commits=(commit,)
    )
    assert one == other
    with pytest.raises(AttributeError):
        setattr(one, "state", "CLOSED")


def test_delta_takes_a_field_the_branch_started_as_it_is():
    before = {"id": "T-1"}
    after = {
        "id": "T-1",
        "cost_usd": 0.4,
        "failures": [{"role": "PjM"}],
        "changes_requested": {"p": 1},
    }
    assert delta(before, after) == {
        "cost_usd": 0.4,
        "failures": [{"role": "PjM"}],
        "changes_requested": {"p": 1},
    }


def test_experiment_uses_last_and_two_branch_patches_fold_without_colliding():
    """`review.py` writes `experiment` from N sister branches in one superstep
    (ADR-0004, fifth addendum); `last`'s own docstring says a key without a reducer
    makes the graph refuse two writes in one step. Every branch of a wave writes the
    identical snapshot, so folding two of them in sequence must not collide and must
    leave the snapshot exactly as written."""
    snapshot = {"review_mode": "light", "skip_ephemeral": "False", "reviewer_model": "m"}
    state = {"id": "T-1"}
    once = apply(state, {"experiment": snapshot})
    twice = apply(once, {"experiment": snapshot})
    assert twice["experiment"] == snapshot


def test_pause_log_round_trips_through_delta_and_apply_with_a_non_empty_before():
    """`pause_log` is `operator.add` like `runs`/`failures`: a branch that already has
    entries, folded with what a new pause adds, round-trips through `delta` and `apply`
    exactly like any other append-only key."""
    before = {"id": "T-1", "pause_log": [{"kind": "escalation", "value": "cap"}]}
    after = {
        "id": "T-1",
        "pause_log": [
            {"kind": "escalation", "value": "cap"},
            {"kind": "resumed"},
            {"kind": "failure", "value": "account_limit", "section": "Developer: api"},
        ],
    }
    patch = delta(before, after)
    assert patch == {
        "pause_log": [
            {"kind": "resumed"},
            {"kind": "failure", "value": "account_limit", "section": "Developer: api"},
        ]
    }
    assert apply(before, patch) == after


def test_design_items_round_trips_through_delta_and_apply_like_pause_log():
    """`design_items` (ADR-0040) is `operator.add` too: a branch that already carries a
    lead's remark, folded with what a later node adds, round-trips through `delta` and
    `apply` exactly like `pause_log` does, with nothing bespoke for this key."""
    before = {
        "id": "T-1",
        "design_items": [
            {"role_slug": "ux_lead", "kind": "observation", "step": "Sign in", "text": "slow"}
        ],
    }
    after = {
        "id": "T-1",
        "design_items": [
            {"role_slug": "ux_lead", "kind": "observation", "step": "Sign in", "text": "slow"},
            {"role_slug": "ui_lead", "kind": "blocking", "step": "Pay", "text": "no button"},
        ],
    }
    patch = delta(before, after)
    assert patch == {
        "design_items": [
            {"role_slug": "ui_lead", "kind": "blocking", "step": "Pay", "text": "no button"},
        ]
    }
    assert apply(before, patch) == after


def test_a_cold_plan_patch_never_introduces_the_solution_interview_section():
    """The ephemeral-arm skip path (issue #28) runs no interview, so it writes no
    interview section: the `sections` merge reducer folds in only the Tech Lead's own
    delivery, and a state that never held the interview key stays without it -- never
    assumed, asserted here at the reducer `plan.py`'s cold path actually calls."""
    from agentic.core.process.domain.roles import SOLUTION_INTERVIEW

    state = {"id": "T-1", "sections": {"PM": "def"}}
    patch = {"sections": {"Tech Lead": "plan text"}}
    merged = apply(state, patch)
    assert SOLUTION_INTERVIEW not in merged["sections"]
    assert merged["sections"] == {"PM": "def", "Tech Lead": "plan text"}


def test_a_carve_out_patch_with_only_issue_url_keeps_data_and_fit():
    """GH-719: the record only grows; the shallow merge keeps what a later patch does not name."""
    record = {"data": {"steps": ["a"]}, "fit": {"fits": False}}
    assert merge(record, {"issue_url": "https://github.com/o/r/issues/9"}) == {
        **record,
        "issue_url": "https://github.com/o/r/issues/9",
    }
    assert apply({"carve_out": record}, {"carve_out": {"issue_url": "u"}})["carve_out"] == {
        "data": {"steps": ["a"]},
        "fit": {"fits": False},
        "issue_url": "u",
    }


def test_a_growing_carve_out_record_round_trips_through_delta_and_apply():
    opened = {"data": {"steps": ["a"]}, "fit": {"fits": False}}
    posted = {**opened, "issue_url": "https://github.com/o/r/issues/9"}
    closed = {**posted, "outcome": "applied"}
    states = [{"id": "T-1", "carve_out": opened}, {"carve_out": posted}, {"carve_out": closed}]
    for before, after in zip(states, states[1:], strict=False):
        before = {"id": "T-1", **before}
        after = {"id": "T-1", **after}
        assert apply(before, delta(before, after)) == after
    first = {"id": "T-1"}
    assert apply(first, delta(first, states[0])) == states[0]


def _escalation(round_: int, numbers: list[int], cause: str = "drawing_departure"):
    return cast(DrawingEscalation, {"round": round_, "numbers": numbers, "cause": cause})


_ESCALATIONS = [
    _escalation(3, [2, 5]),
    _escalation(4, [5, 1], "drawing_cap"),
    _escalation(1, [9]),
    _escalation(4, [], "drawing_departure"),
]


def test_add_drawing_escalation_takes_max_round_sorted_union_and_the_cap():
    merged = add_drawing_escalation(_escalation(3, [5, 2]), _escalation(4, [1, 5], "drawing_cap"))
    assert merged == _escalation(4, [1, 2, 5], "drawing_cap")
    assert add_drawing_escalation(None, _escalation(1, [3, 1])) == _escalation(1, [1, 3])
    assert add_drawing_escalation(_escalation(2, [1], "drawing_cap"), _escalation(1, [1])) == (
        _escalation(2, [1], "drawing_cap")
    )


@pytest.mark.parametrize("a", _ESCALATIONS)
@pytest.mark.parametrize("b", _ESCALATIONS)
def test_add_drawing_escalation_is_equal_in_both_merge_orders_from_the_same_base(a, b):
    base = _escalation(2, [4])
    assert add_drawing_escalation(add_drawing_escalation(base, a), b) == (
        add_drawing_escalation(add_drawing_escalation(base, b), a)
    )


@pytest.mark.parametrize("a", _ESCALATIONS)
@pytest.mark.parametrize("b", _ESCALATIONS)
@pytest.mark.parametrize("c", _ESCALATIONS)
def test_add_drawing_escalation_is_associative(a, b, c):
    assert add_drawing_escalation(add_drawing_escalation(a, b), c) == add_drawing_escalation(
        a, add_drawing_escalation(b, c)
    )


def _staged(round_: int, numbers: list[int], stage: str | None, cause: str = "drawing_departure"):
    record = {"round": round_, "numbers": numbers, "cause": cause}
    return cast(DrawingEscalation, record if stage is None else {**record, "stage": stage})


# Every stage (absent, plan, delivery) at rounds that tie and rounds that do not.
_STAGED = [
    _staged(round_, numbers, stage, cause)
    for round_, numbers, stage, cause in [
        (1, [1], None, "drawing_departure"),
        (1, [2], "plan", "drawing_departure"),
        (1, [3], "delivery", "drawing_cap"),
        (2, [1, 4], None, "drawing_departure"),
        (2, [5], "plan", "drawing_cap"),
        (2, [], "delivery", "drawing_departure"),
        (3, [2], "plan", "drawing_departure"),
    ]
]


@pytest.mark.parametrize("a", _STAGED)
@pytest.mark.parametrize("b", _STAGED)
def test_add_drawing_escalation_with_stage_is_commutative(a, b):
    assert add_drawing_escalation(a, b) == add_drawing_escalation(b, a)


@pytest.mark.parametrize("a", _STAGED)
@pytest.mark.parametrize("b", _STAGED)
@pytest.mark.parametrize("c", _STAGED)
def test_add_drawing_escalation_with_stage_is_associative(a, b, c):
    assert add_drawing_escalation(add_drawing_escalation(a, b), c) == add_drawing_escalation(
        a, add_drawing_escalation(b, c)
    )


@pytest.mark.parametrize("a", _STAGED)
def test_an_empty_side_is_the_identity_of_the_staged_reducer(a):
    empty = cast(DrawingEscalation, {})
    assert add_drawing_escalation(empty, a) == add_drawing_escalation(None, a)
    assert add_drawing_escalation(a, empty) == add_drawing_escalation(empty, a)
    assert add_drawing_escalation(a, empty).get("stage") != "delivery"
    assert add_drawing_escalation(empty, a).get("stage") == (
        "plan" if a.get("stage") == "plan" else None
    )


def test_the_higher_round_decides_the_stage_and_a_tie_goes_to_delivery():
    plan_late = add_drawing_escalation(_staged(1, [1], "delivery"), _staged(2, [2], "plan"))
    assert plan_late == _staged(2, [1, 2], "plan")
    delivery_late = add_drawing_escalation(_staged(1, [1], "plan"), _staged(2, [2], None))
    assert delivery_late == _escalation(2, [1, 2])
    tie = add_drawing_escalation(_staged(2, [1], "plan"), _staged(2, [2], "delivery"))
    assert tie == _escalation(2, [1, 2]) and "stage" not in tie
    assert add_drawing_escalation(_staged(2, [1], "plan"), _staged(2, [2], None)) == tie


def test_the_result_keeps_stage_only_when_plan_even_from_a_single_side():
    assert "stage" not in add_drawing_escalation(None, _staged(1, [1], "delivery"))
    assert add_drawing_escalation(None, _staged(1, [1], "plan"))["stage"] == "plan"
    assert "stage" not in add_drawing_escalation(
        _staged(1, [1], "delivery"), _staged(1, [2], "delivery")
    )


def test_drawing_escalation_round_trips_through_apply_and_delta():
    bare = cast(TaskState, {"id": "T-1"})
    first = cast(TaskState, {"id": "T-1", "drawing_escalation": _escalation(1, [1, 2])})
    assert apply(bare, delta(bare, first)) == first
    assert apply(bare, first) == first
    later = cast(
        TaskState, {"id": "T-1", "drawing_escalation": _escalation(2, [1, 2, 3], "drawing_cap")}
    )
    patch = delta(first, later)
    assert patch["drawing_escalation"] == later["drawing_escalation"]
    assert apply(first, patch) == later
    assert "drawing_escalation" not in delta(later, later)


def test_a_state_without_drawing_escalation_goes_through_apply_and_delta():
    state = cast(TaskState, {"id": "T-1", "cost_usd": 0.5})
    assert apply(state, cast(TaskState, {"cost_usd": 0.25}))["cost_usd"] == 0.75
    assert "drawing_escalation" not in delta(state, state)
    assert "drawing_escalation" not in TaskInput.__annotations__
    assert "drawing_escalation" in TaskState.__optional_keys__


def test_add_drawing_escalation_treats_an_empty_side_as_the_identity():
    # The graph's channel starts from `DrawingEscalation()` and may fold an empty update.
    empty = cast(DrawingEscalation, {})
    held = _escalation(2, [3, 1])
    assert add_drawing_escalation(empty, held) == _escalation(2, [1, 3])
    assert add_drawing_escalation(held, empty) == _escalation(2, [1, 3])
    assert add_drawing_escalation(empty, empty) == {}
    assert add_drawing_escalation(None, empty) == {}


_GRID = [
    _staged(round_, numbers, stage, cause)
    for round_ in (1, 2)
    for numbers in ([], [1], [2, 3])
    for stage in (None, "plan", "delivery")
    for cause in ("drawing_departure", "drawing_cap")
]


def test_staged_escalation_reducer_laws_hold_over_the_whole_grid():
    empty = cast(DrawingEscalation, {})
    for a in _GRID:
        assert add_drawing_escalation(a, empty) == add_drawing_escalation(empty, a)
        for b in [*_GRID, empty]:
            assert add_drawing_escalation(a, b) == add_drawing_escalation(b, a)
            for c in [*_GRID[::5], empty]:
                assert add_drawing_escalation(
                    add_drawing_escalation(a, b), c
                ) == add_drawing_escalation(a, add_drawing_escalation(b, c))


_AT_EARLY = "2026-11-18T10:00:00.000+00:00"
_AT_LATE = "2026-11-18T10:00:00.001+00:00"


def _full(round_, numbers, cause, stage, unverified, unverified_at):
    record: dict[str, object] = {"round": round_, "numbers": numbers, "cause": cause}
    if stage is not None:
        record["stage"] = stage
    if unverified:
        record["unverified"] = unverified
    if unverified_at:
        record["unverified_at"] = unverified_at
    return cast(DrawingEscalation, record)


_FULL = [
    _full(round_, numbers, cause, stage, unverified, at)
    for round_, numbers, cause, stage in [
        (1, [1], "drawing_departure", None),
        (2, [], "drawing_cap", "plan"),
        (2, [2, 3], "drawing_departure", "delivery"),
    ]
    for unverified, at in [
        ([], ""),
        (["a.png"], _AT_EARLY),
        (["b.png", "a.png"], _AT_LATE),
        (["c.png"], "x"),
    ]
]


def _same(a, b):
    """Equal records, `unverified` compared as a set: its order depends on the fold order."""
    assert set(a.get("unverified", [])) == set(b.get("unverified", []))
    assert len(a.get("unverified", [])) == len(set(a.get("unverified", [])))
    drop = {k: v for k, v in a.items() if k != "unverified"}
    other = {k: v for k, v in b.items() if k != "unverified"}
    assert drop == other


def test_the_escalation_reducer_laws_hold_over_records_with_unverified_asks():
    empty = cast(DrawingEscalation, {})
    for a in _FULL:
        assert add_drawing_escalation(a, empty) == add_drawing_escalation(empty, a)
        assert add_drawing_escalation(empty, a) == add_drawing_escalation(None, a)
        assert set(add_drawing_escalation(empty, a).get("unverified", [])) == set(
            a.get("unverified", [])
        )
        for b in [*_FULL, empty]:
            _same(add_drawing_escalation(a, b), add_drawing_escalation(b, a))
            for c in [*_FULL[::3], empty]:
                _same(
                    add_drawing_escalation(add_drawing_escalation(a, b), c),
                    add_drawing_escalation(a, add_drawing_escalation(b, c)),
                )


def test_unverified_is_the_order_kept_union_with_the_existing_side_first():
    merged = add_drawing_escalation(
        _full(1, [1], "drawing_departure", None, ["b.png", "a.png"], _AT_EARLY),
        _full(1, [2], "drawing_departure", None, ["c.png", "a.png"], _AT_LATE),
    )
    assert merged["unverified"] == ["b.png", "a.png", "c.png"]
    assert merged["unverified_at"] == _AT_LATE


def test_unverified_at_is_the_plain_string_max_and_never_parsed():
    a = _full(1, [1], "drawing_departure", None, ["a.png"], "x")
    b = _full(1, [1], "drawing_departure", None, [], _AT_LATE)
    assert add_drawing_escalation(a, b)["unverified_at"] == "x"
    assert add_drawing_escalation(b, a)["unverified_at"] == "x"
    assert add_drawing_escalation(b, _full(1, [1], "drawing_departure", None, [], ""))[
        "unverified_at"
    ] == (_AT_LATE)


def test_a_record_without_the_new_fields_merges_without_those_keys():
    merged = add_drawing_escalation(_escalation(1, [1]), _escalation(2, [2]))
    assert merged == _escalation(2, [1, 2])
    assert "unverified" not in merged and "unverified_at" not in merged


_SAMPLES: dict[str, object] = {
    "round": 2,
    "numbers": [1, 3],
    "cause": "drawing_cap",
    "stage": "plan",
    "unverified": ["pantallas/Home.png"],
    "unverified_at": _AT_LATE,
}


def test_every_key_of_the_drawing_escalation_has_a_sample_that_survives_the_merge():
    keys = set(DrawingEscalation.__annotations__)
    assert keys == set(_SAMPLES), "a new DrawingEscalation key needs a sample here"
    record = cast(DrawingEscalation, dict(_SAMPLES))
    empty = cast(DrawingEscalation, {})
    assert add_drawing_escalation(record, empty) == record
    assert add_drawing_escalation(empty, record) == record
    assert add_drawing_escalation(None, record) == record
    assert add_drawing_escalation(record, record) == record


# --- merge_subtasks and the reset (GH-960) -----------------------------------------------


def _unit(status: str = "pending") -> dict:
    return {"id": "x", "status": status}


def test_the_reset_key_can_never_be_a_valid_subtask_id():
    from agentic.core.process.domain.schemas import SLUG
    from agentic.core.process.domain.task import SUBTASKS_RESET

    assert not SLUG.match(SUBTASKS_RESET)
    assert subtasks_reset() == {SUBTASKS_RESET: {}}
    assert REDUCERS["subtasks"] is merge_subtasks


@pytest.mark.parametrize(
    ("current", "update"),
    [
        (None, None),
        (None, {"a": _unit()}),
        ({"a": _unit()}, None),
        ({"a": _unit()}, {}),
        ({"a": _unit(), "b": _unit()}, {"a": _unit("approved")}),
        ({"a": _unit()}, {"b": _unit()}),
    ],
)
def test_merge_subtasks_without_the_key_is_merge(current, update):
    assert merge_subtasks(current, update) == merge(current, update)


def test_the_reset_empties_then_merges_what_else_the_update_carries():
    current = {"a": _unit(), "b": _unit()}
    assert merge_subtasks(current, subtasks_reset()) == {}
    assert merge_subtasks(current, {**subtasks_reset(), "c": _unit()}) == {"c": _unit()}
    assert merge_subtasks(None, {**subtasks_reset(), "c": _unit()}) == {"c": _unit()}


def test_apply_never_stores_the_key_with_or_without_subtasks_in_the_state():
    from agentic.core.process.domain.task import SUBTASKS_RESET

    with_subtasks = apply({"subtasks": {"a": _unit()}}, {"subtasks": subtasks_reset()})
    assert with_subtasks["subtasks"] == {}
    without = apply({"id": "T"}, {"subtasks": {**subtasks_reset(), "b": _unit()}})
    assert without["subtasks"] == {"b": _unit()}
    bare = apply({"id": "T"}, {"subtasks": subtasks_reset()})
    assert bare["subtasks"] == {}
    for result in (with_subtasks, without, bare):
        assert SUBTASKS_RESET not in result["subtasks"]


@pytest.mark.parametrize(
    "patch",
    [
        {},
        {"subtasks": {}},
        {"subtasks": {"a": _unit("approved")}},
        {"subtasks": {"a": {"id": "a"}}},  # a whole-unit replacement
        {"subtasks": {"z": _unit()}},
    ],
)
def test_a_patch_without_the_key_never_shrinks_the_subtask_keys(patch):
    state = {"subtasks": {"a": _unit(), "b": _unit()}}
    assert set(apply(state, patch).get("subtasks", {})) >= {"a", "b"}


def test_delta_with_a_dropped_key_emits_the_reset_and_round_trips():
    before = {"id": "T", "subtasks": {"a": _unit(), "b": _unit(), "c": _unit()}}
    after = {"id": "T", "subtasks": {"a": _unit("approved"), "d": _unit()}}
    patch = delta(before, after)
    assert patch == {"subtasks": {**subtasks_reset(), "a": _unit("approved"), "d": _unit()}}
    assert apply(before, patch) == after
    emptied = {"id": "T", "subtasks": {}}
    assert apply(before, delta(before, emptied)) == emptied


def test_delta_without_a_dropped_key_never_emits_the_reset():
    before = {"subtasks": {"a": _unit(), "b": _unit()}}
    after = {"subtasks": {"a": _unit("approved"), "b": _unit(), "c": _unit()}}
    assert delta(before, after) == {"subtasks": {"a": _unit("approved"), "c": _unit()}}
    assert delta(before, before) == {}


def _ui_item(**over):
    return {"kind": "blocking", "step": "Pay", "text": "no button", **over}


def test_design_item_record_carries_criterion_and_cites_only_with_a_cite():
    from agentic.core.process.domain.task import design_item_record

    plain = design_item_record("ui_lead", "Pay", _ui_item(criterion="other", cites=""))
    assert plain == {"role_slug": "ui_lead", "kind": "blocking", "step": "Pay", "text": "no button"}
    bare = design_item_record("ux_lead", "Pay", _ui_item())
    assert bare == plain | {"role_slug": "ux_lead"}
    cited = design_item_record(
        "ui_lead_final", "final", _ui_item(criterion="direction", cites="- no gradients")
    )
    assert cited == {
        "role_slug": "ui_lead_final",
        "kind": "blocking",
        "step": "final",
        "text": "no button",
        "criterion": "direction",
        "cites": "- no gradients",
    }


def test_design_items_with_and_without_cites_read_back_identically_from_the_document():
    from agentic.core.process.domain import document
    from agentic.core.process.domain.task import design_item_record

    items = [
        design_item_record("ui_lead", "Pay", _ui_item(criterion="direction", cites="Design 1")),
        design_item_record("ui_lead", "Pay", _ui_item(criterion="other")),
        design_item_record("ux_lead", "Pay", {"kind": "observation", "step": "Pay", "text": "t"}),
    ]
    state = {"id": "T-1", "title": "t", "description": "d", "design_items": items}
    assert document.parse(document.render(state), "T-1")["design_items"] == items


def test_tree_causes_are_the_early_split_causes_plus_the_flatten_refusal():
    assert get_args(TreeCause) == (*get_args(EarlySplitCause), "flatten_refused")


def tree_node(node_id: str, title: str = "Part", **extra: object) -> TreeNode:
    node = {
        "id": node_id,
        "parent": "",
        "depth": 1,
        "title": title,
        "body": "Build it.",
        "depends_on": [],
        "depends_on_reasons": [],
        "leaf": True,
        "cause": "fits",
        **extra,
    }
    return cast(TreeNode, node)


def split_tree(*nodes: TreeNode, complete: bool = False) -> SplitTree:
    return {"nodes": list(nodes), "complete": complete}


def test_a_known_node_id_is_replaced_whole_in_place_and_a_new_one_appended():
    held = split_tree(tree_node("1", hand_files=3), tree_node("2"))
    merged = add_split_tree(held, split_tree(tree_node("3"), tree_node("1", title="Renamed")))
    assert merged["nodes"] == [tree_node("1", title="Renamed"), tree_node("2"), tree_node("3")]
    assert held == split_tree(tree_node("1", hand_files=3), tree_node("2"))


def test_an_id_repeated_in_one_update_keeps_the_last_value_at_the_first_position():
    new = split_tree(tree_node("1"), tree_node("2"), tree_node("1", title="Last"))
    merged = add_split_tree(None, new)
    assert merged == split_tree(tree_node("1", title="Last"), tree_node("2"))


@pytest.mark.parametrize(
    ("held", "new", "complete"),
    [(False, False, False), (False, True, True), (True, False, True), (True, True, True)],
)
def test_complete_is_set_by_an_update_and_never_cleared(held: bool, new: bool, complete: bool):
    merged = add_split_tree(split_tree(complete=held), split_tree(complete=new))
    assert merged["complete"] is complete


@pytest.mark.parametrize("empty", [None, cast(SplitTree, {})])
def test_an_empty_side_gives_a_whole_record(empty: SplitTree | None):
    tree = split_tree(tree_node("1"), complete=True)
    assert add_split_tree(empty, tree) == tree
    assert add_split_tree(empty, cast(SplitTree, {})) == split_tree()


def test_an_empty_update_is_the_identity_on_a_stored_tree():
    tree = split_tree(tree_node("1"), complete=True)
    assert add_split_tree(tree, cast(SplitTree, {})) == tree


def stored(state: TaskState, patch: object) -> SplitTree:
    return apply(state, cast(TaskState, {"split_tree": patch}))["split_tree"]


def test_a_first_write_through_apply_runs_the_reducer():
    repeated = split_tree(tree_node("1"), tree_node("1", title="Last"))
    assert stored({"id": "T-1"}, repeated) == split_tree(tree_node("1", title="Last"))
    assert stored({"id": "T-1"}, {"complete": True}) == split_tree(complete=True)
    assert stored({"id": "T-1"}, {"nodes": [tree_node("1")]}) == split_tree(tree_node("1"))


def test_a_patch_without_split_tree_leaves_the_record_unchanged():
    state: TaskState = {"id": "T-1", "split_tree": split_tree(tree_node("1"), complete=True)}
    after = apply(state, {"status": "open"})
    assert after["split_tree"] == split_tree(tree_node("1"), complete=True)


def state_with(tree: SplitTree | None) -> TaskState:
    return {"id": "T-1"} if tree is None else {"id": "T-1", "split_tree": tree}


def test_resending_the_same_tree_gives_no_patch():
    tree = split_tree(tree_node("1"), tree_node("2"), complete=True)
    before = state_with(tree)
    after = apply(before, {"split_tree": split_tree(tree_node("1"), tree_node("2"))})
    assert delta(before, after) == {}


def test_a_changed_node_is_replaced_in_place_and_is_alone_in_the_patch():
    before = state_with(split_tree(tree_node("1"), tree_node("2"), tree_node("3")))
    after = apply(before, {"split_tree": split_tree(tree_node("2", title="Renamed"))})
    assert [node["id"] for node in after["split_tree"]["nodes"]] == ["1", "2", "3"]
    assert delta(before, after) == {"split_tree": split_tree(tree_node("2", title="Renamed"))}


def test_a_new_node_is_alone_in_the_patch_and_a_complete_record_stays_complete_in_it():
    before = state_with(split_tree(tree_node("1"), complete=True))
    after = apply(before, {"split_tree": split_tree(tree_node("2"))})
    assert delta(before, after) == {"split_tree": split_tree(tree_node("2"), complete=True)}


def test_a_flip_of_complete_alone_gives_a_patch_with_no_nodes():
    before = state_with(split_tree(tree_node("1")))
    after = apply(before, {"split_tree": split_tree(complete=True)})
    assert delta(before, after) == {"split_tree": split_tree(complete=True)}


@pytest.mark.parametrize(
    "before_tree",
    [None, cast(SplitTree, {}), split_tree(), split_tree(tree_node("1"), tree_node("2"))],
)
@pytest.mark.parametrize(
    "update",
    [
        cast(SplitTree, {}),
        split_tree(),
        split_tree(complete=True),
        split_tree(tree_node("2", title="Renamed"), tree_node("3")),
        split_tree(tree_node("1"), tree_node("1", title="Last"), complete=True),
    ],
)
def test_the_split_tree_delta_applied_to_before_gives_after(
    before_tree: SplitTree | None, update: SplitTree
):
    before = state_with(before_tree)
    after = apply(before, {"split_tree": update})
    replayed = apply(before, delta(before, after))
    assert (replayed.get("split_tree") or split_tree()) == after["split_tree"]
