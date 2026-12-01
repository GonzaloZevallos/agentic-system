"""`landing_plan.spent` counts the GH-330 budgets off the document's own `landing` list: conflicting
syncs and verdict syncs per upstream sha inside the `sync_epoch`, `passes` from `re_review` and
`fix` only, and what the latest delivered diagnosis reads as."""

import pytest

from agentic.core.process.application import landing_plan
from agentic.core.process.domain import ci, conflict_lane, landing, rules
from agentic.core.process.domain.conflict_lane import conflict_lane_entry
from agentic.core.process.domain.task import VERDICT_SYNC, VERDICT_UNLANDABLE
from tests.core.process.landing_fixtures import (
    gh320_conflicting_facts,
    gh320_slice_inputs,
)

HEAD = "a" * 40
MASTER = "b" * 40
OLDER = "c" * 40


def _sync(upstream: str | None, refusal: str = "merge_conflict", **more) -> dict:
    entry = {"head": HEAD, "step": "sync_master", "refusal": refusal, **more}
    return {**entry, "upstream": upstream} if upstream is not None else entry


def _diagnose(verdict: str | None = None, upstream: str | None = None, **more) -> dict:
    entry = {"head": HEAD, "step": "diagnose", "refusal": "merge_failed", "delivered": True}
    entry.update(more)
    if verdict is not None:
        entry["verdict"] = verdict
    if upstream is not None:
        entry["upstream"] = upstream
    return entry


def _spent(entries: list[dict], upstream: str = MASTER):
    return landing_plan.spent({"landing": entries}, HEAD, None, upstream)


@pytest.mark.parametrize("refusal", landing.CONFLICTING_SYNC_REFUSALS)
def test_a_conflicting_sync_is_counted_per_upstream_and_never_as_a_pass(refusal):
    spent = _spent([_sync(MASTER, refusal), _sync(OLDER, refusal)])
    assert spent.passes == 0
    assert spent.syncs == 2
    assert spent.conflicting_syncs_for_upstream == 1


def test_a_new_master_sha_starts_a_fresh_conflict_budget():
    entries = [_sync(OLDER), _sync(OLDER)]
    assert (
        _spent(entries, OLDER).conflicting_syncs_for_upstream == landing.LANDING_CONFLICT_SYNCS_MAX
    )
    assert _spent(entries, MASTER).conflicting_syncs_for_upstream == 0
    assert _spent(entries, MASTER).syncs == 2


def test_a_clean_sync_counts_as_a_sync_but_not_as_a_conflicting_one():
    spent = _spent([_sync(MASTER, "attempts_exhausted")])
    assert (spent.syncs, spent.conflicting_syncs_for_upstream, spent.passes) == (1, 0, 0)


def test_the_passes_are_the_reviews_and_the_fixes_only():
    entries = [
        {"head": HEAD, "step": "re_review"},
        {"head": HEAD, "step": "fix"},
        {"head": HEAD, "step": "fix_important"},
        _sync(MASTER),
    ]
    assert _spent(entries).passes == 2


def test_the_sync_counts_restart_after_a_resolved_land_slice():
    slice_done = {"head": HEAD, "step": "land_slice", "resolved_at": "t"}
    spent = _spent([_sync(MASTER), slice_done, _sync(MASTER)])
    assert (spent.syncs, spent.conflicting_syncs_for_upstream) == (1, 1)


def test_a_task_with_no_diagnosis_reads_none():
    spent = _spent([_sync(MASTER)])
    assert (spent.diagnoses, spent.last_verdict, spent.verdict_sync_due) == (0, None, False)
    assert not spent.unlandable


def test_a_sync_verdict_for_the_current_sha_is_due_until_a_sync_follows_it():
    spent = _spent([_diagnose(VERDICT_SYNC, MASTER)])
    assert (spent.diagnoses, spent.last_verdict) == (1, VERDICT_SYNC)
    assert spent.verdict_sync_due and not spent.unlandable
    assert spent.verdict_syncs_for_upstream == 0
    served = _spent([_diagnose(VERDICT_SYNC, MASTER), _sync(MASTER)])
    assert not served.verdict_sync_due
    assert served.verdict_syncs_for_upstream == 1
    assert served.last_verdict == VERDICT_SYNC


def test_a_sync_verdict_for_another_sha_is_not_due():
    spent = _spent([_diagnose(VERDICT_SYNC, OLDER)])
    assert not spent.verdict_sync_due
    assert spent.last_verdict == VERDICT_SYNC


def test_an_earlier_sync_does_not_serve_a_later_verdict():
    spent = _spent([_sync(MASTER), _diagnose(VERDICT_SYNC, MASTER)])
    assert spent.verdict_sync_due


def test_a_second_diagnosis_for_a_served_sha_reads_as_unlandable_whatever_it_says():
    entries = [_diagnose(VERDICT_SYNC, MASTER), _sync(MASTER), _diagnose(VERDICT_SYNC, MASTER)]
    spent = _spent(entries)
    assert spent.last_verdict == VERDICT_UNLANDABLE
    assert spent.unlandable and not spent.verdict_sync_due
    assert spent.diagnoses == 2


def test_a_second_sync_verdict_with_no_sync_between_reads_as_unlandable():
    entries = [_diagnose(VERDICT_SYNC, MASTER), _diagnose(VERDICT_SYNC, MASTER)]
    spent = _spent(entries)
    assert spent.last_verdict == VERDICT_UNLANDABLE
    assert spent.unlandable and not spent.verdict_sync_due
    assert _spent(entries[:1]).verdict_sync_due


def test_a_verdict_sync_closed_with_lacks_makes_the_next_diagnosis_unlandable():
    closed = _sync(MASTER, lacks=MASTER, closed_at="t")
    entries = [_diagnose(VERDICT_SYNC, MASTER), closed, _diagnose(VERDICT_SYNC, MASTER)]
    spent = _spent(entries)
    assert spent.unsynced_for_upstream == 1
    assert spent.last_verdict == VERDICT_UNLANDABLE


def test_a_new_master_sha_gives_a_new_verdict_sync():
    entries = [_diagnose(VERDICT_SYNC, OLDER), _sync(OLDER), _diagnose(VERDICT_SYNC, MASTER)]
    spent = _spent(entries)
    assert spent.last_verdict == VERDICT_SYNC and spent.verdict_sync_due
    assert spent.verdict_syncs_for_upstream == 0


def test_a_sync_verdict_with_no_sha_to_sync_to_reads_as_unlandable():
    assert _spent([_diagnose(VERDICT_SYNC)]).last_verdict == VERDICT_UNLANDABLE


@pytest.mark.parametrize("verdict", [VERDICT_UNLANDABLE, None])
def test_an_unlandable_or_unmarked_diagnosis_is_unlandable(verdict):
    spent = _spent([_diagnose(verdict, MASTER)])
    assert (spent.diagnoses, spent.last_verdict, spent.unlandable) == (1, VERDICT_UNLANDABLE, True)


def test_only_a_delivered_diagnosis_counts():
    attempt = _diagnose(failure="account_limit", delivered=False)
    spent = _spent([attempt])
    assert (spent.diagnoses, spent.last_verdict, spent.unlandable) == (0, None, False)


def test_the_document_before_verdicts_gets_the_step_it_got():
    """No `verdict`, no `upstream` on a diagnose or a sync: the step table reads as before."""
    facts = rules.MergeFacts(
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
        touched_paths=None,
        attempts=0,
        checks_head=None,
        checks_master=None,
        checks_passed=None,
        current_master=MASTER,
        conflicts=True,
    )
    legacy = {"id": "GH-9", "title": "", "description": ""}
    diagnosed = {**legacy, "landing": [_diagnose()]}
    assert landing_plan.step_for(diagnosed, "merge_conflict", facts, turn="head").kind == "none"
    syncing = {**legacy, "landing": [_sync(None)]}
    assert (
        landing_plan.step_for(syncing, "merge_conflict", facts, turn="head").kind == "sync_master"
    )
    assert (
        landing_plan.pending(syncing, "merge_conflict", facts, landing_plan.LIVE_STEPS, turn="head")
        is None
    )


def test_the_gh320_shape_is_a_diagnose_for_no_clean_slice_until_a_sync_verdict_is_due():
    facts, document = gh320_conflicting_facts()
    assert facts.conflicts is True
    assert facts.ci_waited_s is not None and facts.ci_waited_s >= ci.CI_WAIT_MAX_S
    assert landing.restart_depth(document) == 0
    inputs = gh320_slice_inputs()
    assert landing.slice_or_restart(inputs) == "no_clean_slice"
    assert landing.integration_blocked(inputs)
    spent = landing_plan.spent(document, HEAD, facts.ci_waited_s, MASTER)
    assert spent.conflicting_syncs_for_upstream == landing.LANDING_CONFLICT_SYNCS_MAX
    assert spent.passes == 0
    step = landing_plan.step_for(
        document, "merge_conflict", facts, inputs_slicing := "no_clean_slice", turn="head"
    )
    assert (step.kind, step.restart_why) == ("diagnose", inputs_slicing)
    due = {**document, "landing": [*document["landing"], _diagnose(VERDICT_SYNC, MASTER)]}
    step = landing_plan.step_for(due, "merge_conflict", facts, "no_clean_slice", turn="head")
    assert step.kind == "sync_master"


# --- GH-1249: `regenerate_master` is counted by upstream sha and moves no other budget ---


def _regen_entry(upstream: str | None = MASTER, head: str = HEAD, **more) -> dict:
    entry = {"head": head, "step": "regenerate_master", "refusal": "merge_conflict", **more}
    return {**entry, "upstream": upstream} if upstream is not None else entry


def test_two_regenerations_of_one_upstream_count_two_and_move_no_other_budget():
    spent = _spent([_regen_entry(), _regen_entry(head="d" * 40, resolved_at="t")])
    assert spent.regenerations_for_upstream == 2
    assert (spent.passes, spent.syncs, spent.unsynced_for_upstream) == (0, 0, 0)
    assert spent.conflicting_syncs_for_upstream == 0
    assert spent.conflict_ci_syncs_on_pair == 0


def test_a_regeneration_of_another_upstream_does_not_count_for_this_one():
    entries = [_regen_entry(OLDER, closed_at="t")]
    assert _spent(entries, MASTER).regenerations_for_upstream == 0
    assert _spent(entries, OLDER).regenerations_for_upstream == 1
    assert landing_plan.spent({"landing": entries}, HEAD, None).regenerations_for_upstream == 0


def test_the_quota_is_never_keyed_by_head():
    entries = [_regen_entry(head="e" * 40, resolved_at="t")]
    assert _spent(entries).regenerations_for_upstream == landing.LANDING_REGENERATIONS_MAX


def test_a_failed_regeneration_of_the_head_is_read_whatever_the_upstream_is_now():
    entries = [_regen_entry(OLDER, closed_at="t", cost_usd=0.0)]
    assert _spent(entries, MASTER).regeneration_failed_on_head is True
    assert _spent(entries, MASTER).regenerations_for_upstream == 0


@pytest.mark.parametrize(
    "entry",
    [
        _regen_entry(),
        _regen_entry(resolved_at="t"),
        _regen_entry(head="d" * 40, closed_at="t"),
        _regen_entry(resolved_at="t", closed_at="t"),
    ],
    ids=["open", "resolved", "other_head", "resolved_and_closed"],
)
def test_only_an_unresolved_close_on_the_head_is_a_failure(entry):
    assert _spent([entry]).regeneration_failed_on_head is False


def test_a_regeneration_close_is_no_unsynced_sync():
    entries = landing.close_failed([_regen_entry()], "t1", 0.0)
    spent = _spent([dict(e) for e in entries])
    assert spent.unsynced_for_upstream == 0
    assert spent.regeneration_failed_on_head is True


# --- GH-1304: a conflict lane's entries move no head budget ---

LANE_FIELDS = ("conflict_lane_sessions_on_sha", "conflict_lane_sessions")


def _without_lane_fields(spent: landing.LandingSpent) -> dict:
    return {k: v for k, v in vars(spent).items() if k not in LANE_FIELDS}


def test_a_head_with_a_closed_lane_entry_has_untouched_budgets_and_no_resume():
    head = [_sync(MASTER, resolved_at="t")]
    lane = conflict_lane_entry({**_sync(MASTER), "closed_at": "t", "lacks": MASTER})
    with_lane = _spent([*head, lane])
    assert _without_lane_fields(with_lane) == _without_lane_fields(_spent(head))
    assert (with_lane.conflict_lane_sessions_on_sha, with_lane.conflict_lane_sessions) == (1, 1)
    assert rules.landing_pass({"landing": [*head, lane], "pull_request": "1"}) is None
    assert rules.conflict_lane_live({"landing": [*head, lane]}) is False


def test_a_head_refused_not_ready_with_an_open_lane_entry_gets_none_and_spent_is_unchanged():
    facts, state = gh320_conflicting_facts()
    lane = conflict_lane_entry(_sync(MASTER))
    plain = {**state, "landing": [e for e in state["landing"]]}
    laned = {**state, "landing": [*state["landing"], lane]}
    step = landing_plan.step_for(laned, "not_ready", facts, turn="head")
    assert step.kind == "none"
    assert step == landing_plan.step_for(plain, "not_ready", facts, turn="head")
    before = landing_plan.spent(plain, facts.pr_head, facts.ci_waited_s, facts.current_master)
    after = landing_plan.spent(laned, facts.pr_head, facts.ci_waited_s, facts.current_master)
    assert _without_lane_fields(after) == _without_lane_fields(before)
    assert after.conflict_lane_sessions == before.conflict_lane_sessions + 1


def test_a_closed_unresolved_lane_regeneration_never_sets_the_heads_regeneration_counters():
    lane = conflict_lane_entry({**_regen_entry(), "closed_at": "t"})
    spent = _spent([lane])
    assert spent.regenerations_for_upstream == 0
    assert spent.regeneration_failed_on_head is False
    assert (spent.conflict_lane_sessions_on_sha, spent.conflict_lane_sessions) == (0, 0)


def test_closed_lane_conflict_syncs_move_no_head_budget_and_only_the_lane_fields():
    lanes = [
        conflict_lane_entry({**_sync(MASTER, refusal), "closed_at": "t", "lacks": MASTER})
        for refusal in landing.CONFLICTING_SYNC_REFUSALS
    ][:3]
    lanes += [conflict_lane_entry({**_sync(MASTER), "closed_at": "t", "lacks": MASTER})] * (
        3 - len(lanes)
    )
    spent = _spent(lanes)
    for name in ("syncs", "unsynced_for_upstream", "conflicting_syncs_for_upstream"):
        assert getattr(spent, name) == 0
    assert spent.conflict_ci_syncs_on_pair == 0
    assert (spent.conflict_lane_sessions_on_sha, spent.conflict_lane_sessions) == (3, 3)
    assert _without_lane_fields(spent) == _without_lane_fields(_spent([]))


def test_the_cut_order_holds_through_spent():
    """An archived lane entry, the restoration's cut at the raw length, then a head entry: the
    head's counters read the head entry, the lane total still counts the archived one."""
    archived = conflict_lane_entry({**_sync(MASTER), "closed_at": "t"})
    head = _sync(MASTER)
    state = {"landing": [archived, head], "restorations": [{"at": "t", "landing_cut": 1}]}
    spent = landing_plan.spent(state, HEAD, None, MASTER)
    assert spent.syncs == 1
    assert spent.conflicting_syncs_for_upstream == 1
    assert (spent.conflict_lane_sessions_on_sha, spent.conflict_lane_sessions) == (1, 1)


def test_an_open_lane_regeneration_closed_failed_as_a_lane_entry_sets_no_head_counter():
    entries = [conflict_lane_entry(_regen_entry(cost_base=1.0))]
    closed = landing.close_failed(entries, "t", 3.0, lane=True)
    assert conflict_lane.is_conflict_lane(closed[0]) and closed[0]["closed_at"] == "t"
    spent = _spent([dict(entry) for entry in closed])
    assert spent.regenerations_for_upstream == 0
    assert spent.regeneration_failed_on_head is False
    assert (spent.conflict_lane_sessions_on_sha, spent.conflict_lane_sessions) == (0, 0)
