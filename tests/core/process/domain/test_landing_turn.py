"""`landing.landing_step` by turn (GH-588): a pull request that waits for its turn in the
landing order is left as it is, whatever the refusal and the budgets; the head's table is the
one it always was. Pure."""

from __future__ import annotations

from typing import get_args

import pytest

from agentic.core.process.domain import adr_numbers, ci, landing, rules
from agentic.core.process.domain.landing import HUMAN_OWNED_REFUSALS, LandingStep
from tests.core.process.domain.test_landing import _facts, _spent

ALL_REFUSALS: tuple[rules.MergeRefusal, ...] = get_args(rules.MergeRefusal)
RENAMING = adr_numbers.Renaming((("docs/adr/0049-x.md", "docs/adr/0050-x.md"),), {})
NOT_WAITED_ON = HUMAN_OWNED_REFUSALS | {"not_ready"}

# Budgets every one of which has run out, and the flags that lead to a sync, a release or a
# decision: no combination may take a waiting task anywhere but `wait` / `none`.
EXHAUSTED = _spent(
    passes=landing.LANDING_PASSES_MAX,
    syncs=99,
    reruns_on_head=99,
    diagnoses=1,
    waited_s=ci.CI_WAIT_MAX_S + 1,
    renumbers=99,
    unsynced_for_upstream=99,
    conflicting_syncs_for_upstream=99,
    conflict_ci_syncs_on_pair=99,
    important_passes=99,
    last_verdict="sync",
    ci_release_due=True,
    head_has_upstream=False,
    checks_rerun_on_head=True,
)


def _step(refusal, turn, spent=None, **kwargs) -> LandingStep:
    over = kwargs.pop("facts", {})
    return landing.landing_step(
        refusal, _facts(**over), spent or _spent(), ("api",), turn=turn, **kwargs
    )


def _expected(refusal) -> str:
    return "none" if refusal in NOT_WAITED_ON else "wait"


@pytest.mark.parametrize("refusal", ALL_REFUSALS)
def test_a_waiting_task_gets_wait_or_none_for_every_refusal_under_fresh_budgets(refusal):
    step = _step(refusal, "waiting")
    assert step == LandingStep(_expected(refusal), refusal)


@pytest.mark.parametrize("refusal", ALL_REFUSALS)
def test_a_waiting_task_with_every_budget_spent_is_left_alone_too(refusal):
    step = _step(refusal, "waiting", EXHAUSTED)
    assert step == LandingStep(_expected(refusal), refusal)
    assert step.restart_why is None
    assert step.units == ()
    assert step.names == ()


@pytest.mark.parametrize("refusal", ALL_REFUSALS)
def test_a_waiting_task_never_asks_for_the_slice_inputs(refusal):
    def provider():
        raise AssertionError("a waiting task must not read the slice inputs")

    assert _step(refusal, "waiting", EXHAUSTED, slicing=provider).kind in {"wait", "none"}


def test_the_waiting_branch_answers_the_refusals_the_head_diagnoses_or_syncs_with_wait():
    cases = [
        ("merge_conflict", {}, _spent(), {}),
        ("attempts_exhausted", {}, _spent(), {}),
        ("ci_stale_exhausted", {}, _spent(), {}),
        ("checks_failed", {"failed_step": "conflict"}, _spent(), {}),
        ("ci_missing", {}, _spent(waited_s=ci.CI_WAIT_MAX_S), {}),
        ("ci_failed", {}, _spent(ci_release_due=True, head_has_upstream=True), {}),
        ("ci_blocked_by_conflict", {}, _spent(), {}),
        ("merge_failed", {}, _spent(), {}),
    ]
    for refusal, facts, spent, kwargs in cases:
        assert _step(refusal, "waiting", spent, facts=facts, **kwargs).kind == "wait", refusal


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"adr_escalated": True},
        {"adr_decision_due": True},
    ],
    ids=["renaming", "escalated", "decision_due"],
)
def test_an_adr_collision_waits_whatever_its_state(kwargs):
    facts = {"adr_collision": RENAMING}
    assert _step("adr_number_taken", "waiting", facts=facts, **kwargs).kind == "wait"


@pytest.mark.parametrize(
    ("kwargs", "spent", "kind"),
    [
        ({}, _spent(), "renumber"),
        ({}, _spent(renumbers=3), "escalate_adr"),
        ({"adr_escalated": True}, _spent(renumbers=3), "none"),
        ({"adr_decision_due": True}, _spent(renumbers=3), "apply_adr_decision"),
    ],
    ids=["renumber", "escalate_adr", "asked", "apply_adr_decision"],
)
def test_the_head_turn_keeps_the_adr_collision_steps(kwargs, spent, kind):
    facts = {"adr_collision": RENAMING}
    assert _step("adr_number_taken", "head", spent, facts=facts, **kwargs).kind == kind


def test_the_planning_defect_escalates_at_the_head_and_waits_when_waiting():
    facts = {"ci_unreported": frozenset({"web"})}
    assert _step("ci_unknown_names", "head", facts=facts).kind == "escalate"
    assert _step("ci_unknown_names", "waiting", facts=facts).kind == "wait"


@pytest.mark.parametrize("turn", ["head", "waiting"])
def test_an_unlandable_diagnosis_is_none_at_either_turn(turn):
    assert _step("merge_conflict", turn, _spent(diagnoses=1, last_verdict=None)).kind == "none"


@pytest.mark.parametrize("refusal", ALL_REFUSALS)
def test_the_head_turn_is_the_table_as_it_was(refusal):
    from tests.core.process.domain.test_landing import EXPECTED

    assert _step(refusal, "head").kind == EXPECTED[refusal]


@pytest.mark.parametrize("turn", ["head", "waiting"])
@pytest.mark.parametrize("spent", [_spent(), EXHAUSTED], ids=["fresh", "exhausted"])
def test_an_unreadable_thread_waits_at_either_turn_and_never_spends_a_budget(turn, spent):
    step = _step("thread_unread", turn, spent)
    assert step == LandingStep("wait", "thread_unread")
    assert step.kind not in {"exhausted", "pass_", "diagnose", "restart"}
    assert step.restart_why is None


def test_turn_has_no_default():
    with pytest.raises(TypeError, match="turn"):
        landing.landing_step("merge_conflict", _facts(), _spent(), ())  # type: ignore[call-arg]


# --- GH-1304: the `conflict_lane` turn answers only `none`, `wait` or `sync_master` ---

LANE_CONFLICT_REFUSALS = [
    ("merge_conflict", {}),
    ("checks_failed", {"failed_step": "conflict"}),
    ("ci_blocked_by_conflict", {}),
]
LANE_CONFLICT_IDS = ["merge_conflict", "checks_failed_conflict", "ci_blocked_by_conflict"]
LANE_STEPS = {"none", "wait", "sync_master"}


def _lane(refusal, spent=None, **kwargs) -> LandingStep:
    return _step(refusal, "conflict_lane", spent, **kwargs)


def _is_lane_conflict(refusal, facts) -> bool:
    return refusal in ("merge_conflict", "ci_blocked_by_conflict") or (
        refusal == "checks_failed" and facts.get("failed_step") == "conflict"
    )


@pytest.mark.parametrize(("refusal", "facts"), LANE_CONFLICT_REFUSALS, ids=LANE_CONFLICT_IDS)
def test_a_lane_in_conflict_takes_master_in_and_never_regenerates(refusal, facts):
    assert _lane(refusal, facts=facts) == LandingStep("sync_master", refusal)
    assert _lane(refusal, facts=facts, regenerable=True) == LandingStep("sync_master", refusal)


@pytest.mark.parametrize(("refusal", "facts"), LANE_CONFLICT_REFUSALS, ids=LANE_CONFLICT_IDS)
def test_a_lane_never_asks_for_the_slice_inputs_when_its_sync_budget_runs_out(refusal, facts):
    def provider():
        raise AssertionError("a lane must not read the slice inputs")

    spent = _spent(syncs=landing.LANDING_SYNCS_MAX)
    assert _lane(refusal, spent, facts=facts, slicing=provider) == LandingStep("none", refusal)


@pytest.mark.parametrize(
    ("on_sha", "total", "kind"),
    [
        (0, 0, "sync_master"),
        (0, 1, "sync_master"),
        (1, 1, "none"),
        (0, 2, "none"),
        (1, 2, "none"),
        (0, 3, "none"),
    ],
)
@pytest.mark.parametrize(("refusal", "facts"), LANE_CONFLICT_REFUSALS, ids=LANE_CONFLICT_IDS)
def test_the_lane_caps_are_one_per_sha_and_two_in_total(refusal, facts, on_sha, total, kind):
    assert landing.conflict_lane.CONFLICT_LANE_SESSIONS_PER_SHA == 1
    assert landing.conflict_lane.CONFLICT_LANE_SESSIONS_MAX == 2
    spent = _spent(conflict_lane_sessions_on_sha=on_sha, conflict_lane_sessions=total)
    assert _lane(refusal, spent, facts=facts) == LandingStep(kind, refusal)


@pytest.mark.parametrize("refusal", ALL_REFUSALS)
def test_spent_lane_caps_answer_none_for_every_refusal(refusal):
    for spent in (
        _spent(conflict_lane_sessions_on_sha=1, conflict_lane_sessions=1),
        _spent(conflict_lane_sessions=2),
    ):
        assert _lane(refusal, spent) == LandingStep("none", refusal)


@pytest.mark.parametrize(("refusal", "facts"), LANE_CONFLICT_REFUSALS, ids=LANE_CONFLICT_IDS)
def test_the_head_sync_budgets_freeze_the_lane_too(refusal, facts):
    for name in ("syncs", "unsynced_for_upstream"):
        spent = _spent(**{name: 99})
        assert _lane(refusal, spent, facts=facts) == LandingStep("none", refusal)


@pytest.mark.parametrize(("refusal", "facts"), LANE_CONFLICT_REFUSALS, ids=LANE_CONFLICT_IDS)
def test_the_conflicting_sync_cap_freezes_only_the_confirmed_conflicts(refusal, facts):
    spent = _spent(conflicting_syncs_for_upstream=landing.LANDING_CONFLICT_SYNCS_MAX)
    # `ci_blocked_by_conflict` is a clean sync (`conflicting=False`), as at the head
    expected = "sync_master" if refusal == "ci_blocked_by_conflict" else "none"
    assert _lane(refusal, spent, facts=facts) == LandingStep(expected, refusal)
    assert _step(refusal, "head", spent, facts=facts).kind == (
        "diagnose" if expected == "none" else "sync_master"
    )


@pytest.mark.parametrize("refusal", ALL_REFUSALS)
def test_an_unlandable_task_is_none_before_the_lane_branch(refusal):
    assert _lane(refusal, _spent(diagnoses=1, last_verdict=None)) == LandingStep("none", refusal)


@pytest.mark.parametrize("refusal", ALL_REFUSALS)
def test_a_lane_refusal_that_is_no_conflict_answers_exactly_what_a_waiting_task_does(refusal):
    for facts in ({}, {"failed_step": "tests"}):
        if _is_lane_conflict(refusal, facts):
            continue
        for spent in (_spent(), EXHAUSTED):
            assert _lane(refusal, spent, facts=facts) == _step(
                refusal, "waiting", spent, facts=facts
            )


@pytest.mark.parametrize("refusal", ALL_REFUSALS)
def test_the_lane_answers_only_none_wait_or_sync_master_for_every_refusal(refusal):
    all_spent = [
        _spent(),
        EXHAUSTED,
        _spent(conflict_lane_sessions=2),
        _spent(verdict_sync_due=True, ci_release_due=True, head_has_upstream=False),
    ]
    for facts in ({}, {"failed_step": "conflict"}, {"adr_collision": RENAMING}):
        for spent in all_spent:
            for regenerable in (False, True):
                step = _lane(
                    refusal,
                    spent,
                    facts=facts,
                    regenerable=regenerable,
                    escalated=True,
                    adr_decision_due=True,
                    slicing="single_unit",
                )
                assert step.kind in LANE_STEPS
                assert step.restart_why is None and step.units == () and step.names == ()
