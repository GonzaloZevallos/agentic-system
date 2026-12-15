"""`landing_plan.spent` (GH-239, GH-255): the budgets counted off the document's own
`landing` list. A `sync_master` that answered a conflict is a model pass; every other one is
a clean sync. Pure: a document in, the counts out."""

from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace

import pytest

from agentic.core.process.application import landing_plan
from agentic.core.process.application.ports import IssueComment, IssueState
from agentic.core.process.domain import adr_numbers, ci, landing, landing_order, rules
from agentic.core.process.domain.docs import Docs
from agentic.core.process.domain.task import apply
from agentic.shared.configuration import Configuration
from tests.core.process.application import gh374_shape as gh374
from tests.core.process.application.spec_fixtures import (
    SPEC,
    SPEC_PATH,
    NeverRead,
    SpecAt,
    spy_intact_at,
)
from tests.fakes import MemoryStack, MemoryTracker, memory_ports

HEAD = "a" * 40


def _sync(refusal: str) -> dict:
    return {"head": HEAD, "step": "sync_master", "refusal": refusal}


@pytest.mark.parametrize("refusal", landing.CONFLICTING_SYNC_REFUSALS)
def test_a_conflicting_sync_is_a_sync_of_its_own_and_never_a_pass(refusal):
    spent = landing_plan.spent({"landing": [_sync(refusal)]}, HEAD, None)
    assert (spent.passes, spent.syncs) == (0, 1)


def test_a_sync_answering_anything_else_is_a_clean_one():
    spent = landing_plan.spent({"landing": [_sync("attempts_exhausted")]}, HEAD, None)
    assert (spent.passes, spent.syncs) == (0, 1)


def test_the_loop_of_two_conflicting_syncs_for_one_sha_reaches_the_diagnose():
    entries = [
        {**_sync("merge_conflict"), "upstream": "b" * 40},
        {**_sync("checks_failed"), "upstream": "b" * 40},
    ]
    raw = {"landing": entries}
    spent = landing_plan.spent(raw, HEAD, None, "b" * 40)
    assert (spent.passes, spent.syncs, spent.conflicting_syncs_for_upstream) == (0, 2, 2)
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
        current_master="b" * 40,
        conflicts=True,
    )
    step = landing_plan.step_for(
        {"id": "GH-9", "title": "", "description": "", **raw}, "merge_conflict", facts, turn="head"
    )
    assert step.kind == "diagnose"


def _diagnose(**more) -> dict:
    return {"head": HEAD, "step": "diagnose", "refusal": "merge_failed", **more}


def test_only_a_delivered_diagnosis_counts_as_diagnosed():
    attempt = _diagnose(failure="account_limit")
    assert landing_plan.spent({"landing": [attempt]}, HEAD, None).diagnoses == 0
    both = {"landing": [attempt, _diagnose(delivered=True)]}
    assert landing_plan.spent(both, HEAD, None).diagnoses == 1


def test_a_redelivery_keeps_the_diagnosis_counted():
    resolved = landing.resolve_open([_diagnose(delivered=True)], "2026-10-15T13:00:00+00:00", 3.0)
    assert landing_plan.spent({"landing": resolved}, HEAD, None).diagnoses == 1


def test_an_undelivered_diagnose_entry_is_not_a_dispatched_step():
    assert not landing.already_dispatched([_diagnose(failure="sdk")], HEAD, "diagnose", None)
    assert landing.already_dispatched([_diagnose(delivered=True)], HEAD, "diagnose", None)
    assert landing.already_dispatched([{**_sync("x"), "step": "fix"}], HEAD, "fix", None)


def test_the_gate_skips_a_retry_that_is_not_due_and_an_escalation_already_made():
    from datetime import UTC, datetime, timedelta

    at = datetime(2026, 10, 15, 12, tzinfo=UTC)
    raw = {"landing": [_diagnose(failure="account_limit", at=at.isoformat())]}
    wait = timedelta(minutes=rules.ACCOUNT_LIMIT_SCHEDULE[0])
    assert landing_plan.diagnose_gate(raw, "diagnose", at + wait - timedelta(seconds=1)) == "skip"
    assert landing_plan.diagnose_gate(raw, "diagnose", at + wait) == "go"
    assert landing_plan.diagnose_gate(raw, "diagnose", None) == "skip"
    assert landing_plan.diagnose_gate(raw, "fix", None) == "go"
    sdk = {"landing": [_diagnose(failure="sdk", at=at.isoformat())]}
    assert landing_plan.diagnose_gate(sdk, "diagnose", at) == "escalate"
    assert landing_plan.diagnose_gate({**sdk, "escalated": "x"}, "diagnose", at) == "skip"


# --- GH-328: releasing an escalated landing diagnose --------------------------------------------

ATTEMPT_AT = "2026-10-23T06:00:00+00:00"
ESCALATED_AT = "2026-10-23T06:05:00+00:00"
ANSWERED_AT = "2026-10-23T06:47:00+00:00"


def _escalated(**over) -> dict:
    raw = {
        "id": "GH-5",
        "status": "waiting_on_human",
        "escalated": "Landing Diagnoser did not deliver after 1 attempt: max_turns",
        "escalation_class": "failure",
        "pull_request": "https://github.com/o/r/pull/5",
        "landing": [
            {
                "head": HEAD,
                "step": "diagnose",
                "refusal": "merge_failed",
                "at": ATTEMPT_AT,
                "failure": "max_turns",
            }
        ],
        "cost_usd": 4.0,
    }
    return {**raw, **over}


class _ReadingTracker(MemoryTracker):
    """A tracker that remembers what was read from it."""

    def __init__(self) -> None:
        super().__init__()
        self.reads: list[str] = []

    def timestamped_comments(self, task_id: str) -> list[IssueComment]:
        self.reads.append(task_id)
        return super().timestamped_comments(task_id)


def _world(
    comments=("Escalated: x", "merge master in"),
    *,
    labels: tuple[str, ...] | None = (),
    state="OPEN",
):
    ports = memory_ports(tracker=_ReadingTracker())
    ports.tracker.timestamped["GH-5"] = [
        IssueComment(body, (ESCALATED_AT, ANSWERED_AT)[min(i, 1)])
        for i, body in enumerate(comments)
    ]
    ports.tracker.states[5] = IssueState(state, "", (), None, labels)
    return ports


def _release(ports, raw=None, cfg=None):
    cfg = cfg or Configuration(product_dir="/p")
    return landing_plan.release(ports, cfg, "GH-5", raw or _escalated(), 5)


def test_a_human_answer_after_the_escalation_releases_it():
    found = _release(_world())
    assert (found.decision, found.why) == ("merge master in", "released")


def test_without_a_human_comment_after_the_escalation_it_waits_on_a_human():
    found = _release(_world(("Escalated: x", "Auto-merge refused: ci_missing")))
    assert (found.decision, found.why) == (None, "waiting_on_human")


@pytest.mark.parametrize(
    "world",
    [
        dict(labels=("needs-human",)),
        dict(labels=None),
        dict(state="CLOSED"),
    ],
    ids=["label_still_there", "labels_unreadable", "issue_closed"],
)
def test_a_comment_does_not_release_while_a_condition_fails(world):
    found = _release(_world(**world))
    assert (found.decision, found.why) == (None, "waiting_on_human")


def test_a_label_that_was_never_added_counts_as_removed():
    assert _release(_world(labels=("agentic",))).why == "released"


def test_a_tracker_that_cannot_answer_does_not_release():
    ports = _world()
    del ports.tracker.states[5]  # `issue_state` raises
    ports.tracker.state_errors.add(5)
    assert _release(ports).why == "waiting_on_human"


def test_a_spent_cap_does_not_release_and_is_its_own_reason():
    cfg = Configuration(product_dir="/p", task_max_budget_usd=10.0)
    raw = _escalated(cost_usd=6.0, landing_cost_carried=4.0)
    found = _release(_world(), raw, cfg)
    assert (found.decision, found.why) == (None, "task_cap")
    under = _release(_world(), _escalated(cost_usd=6.0, landing_cost_carried=3.0), cfg)
    assert under.why == "released"


def test_an_escalation_after_a_delivered_diagnosis_is_the_humans_to_restart():
    delivered = {**_escalated()["landing"][0], "delivered": True}
    ports = _world()
    found = _release(ports, _escalated(landing=[delivered]))
    assert (found.decision, found.why) == (None, "needs_restart")
    # Nothing was read for it: the shape alone says no.
    assert ports.tracker.reads == []


def test_only_a_failure_class_escalation_is_releasable():
    assert _release(_world(), _escalated(escalation_class="questions")).why == "needs_restart"


def test_pending_counts_a_released_diagnose_as_go_and_still_skips_an_unreleased_one():
    facts = rules.MergeFacts(
        open_escalation=False,
        task_id="GH-5",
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
        current_master="b" * 40,
        merge_failures=3,
        merge_failure="gh_rejected",
    )
    live = landing_plan.LIVE_STEPS
    now = datetime.fromisoformat("2026-10-23T07:00:00+00:00")
    raw = _escalated()
    assert landing_plan.pending(raw, "merge_failed", facts, live, now, turn="head") is None
    step = landing_plan.pending(raw, "merge_failed", facts, live, now, released=True, turn="head")
    assert step is not None and step.kind == "diagnose"
    # Released has no effect on any other step.
    other = landing_plan.pending({}, "master_moved", facts, live, now, released=True, turn="head")
    assert other is None


def _checks(head: str, *entries: dict) -> dict:
    return {"merge_checks": {"head": head, "passed": False, "checks": list(entries)}}


@pytest.mark.parametrize(
    ("raw", "reran"),
    [
        (_checks(HEAD, {"name": "tests", "passed": False, "tail": "x", "rerun": True}), True),
        (_checks(HEAD, {"name": "tests", "passed": False, "tail": "x"}), False),
        (_checks("c" * 40, {"name": "tests", "passed": False, "tail": "x", "rerun": True}), False),
        (_checks(HEAD, {"name": "tests", "passed": True, "flake": True}), False),
        ({}, False),
        ({"merge_checks": "garbage"}, False),
        ({"merge_checks": {"head": HEAD, "checks": "garbage"}}, False),
    ],
    ids=[
        "rerun_row",
        "before_the_change",
        "other_head",
        "flake_only",
        "absent",
        "text",
        "bad_list",
    ],
)
def test_a_red_check_with_a_rerun_row_on_the_head_is_a_fact_of_the_plan(raw, reran):
    assert landing_plan.spent(raw, HEAD, None).checks_rerun_on_head is reran


def test_a_pass_written_before_the_pull_request_spends_the_important_budget_and_no_model_pass():
    raw = {"landing": [{"head": "h", "step": "fix_important", "before_pr": True, "at": "t"}]}
    spent = landing_plan.spent(raw, "h", None)
    assert spent.important_passes == landing.LANDING_IMPORTANT_PASSES_MAX
    assert spent.passes == 0 and spent.syncs == 0 and spent.reruns_on_head == 0
    assert landing_plan.spent({"landing": [{"step": "fix"}]}, "h", None).important_passes == 0


def _asked(step: str, *, head: str = HEAD, refusal: str = "adr_number_taken", **more) -> dict:
    return {"step": step, "head": head, "refusal": refusal, **more}


def test_an_open_escalate_adr_entry_does_not_count_as_asked_but_a_resolved_one_does():
    open_ = {"landing": [_asked("escalate_adr")]}
    done = {"landing": [_asked("escalate_adr", resolved_at="2026-10-28T10:00:00Z")]}
    recorded = landing_plan.escalation_recorded
    assert not recorded(open_, HEAD, "adr_number_taken", "escalate_adr", resolved_only=True)
    assert recorded(done, HEAD, "adr_number_taken", "escalate_adr", resolved_only=True)


def test_another_head_refusal_or_step_is_not_the_question_asked():
    raw = {"landing": [_asked("escalate_adr", resolved_at="t")]}
    recorded = landing_plan.escalation_recorded
    assert not recorded(raw, "b" * 40, "adr_number_taken", "escalate_adr", resolved_only=True)
    assert not recorded(raw, HEAD, "merge_failed", "escalate_adr", resolved_only=True)
    assert not recorded(raw, HEAD, "adr_number_taken", "escalate_ledger", resolved_only=True)


def test_escalate_ledger_keeps_counting_an_entry_without_resolved_at():
    raw = {"landing": [_asked("escalate_ledger", refusal="open_findings_blocking")]}
    assert landing_plan.escalation_recorded(raw, HEAD, "open_findings_blocking", "escalate_ledger")


def test_escalate_adr_is_a_live_step_but_not_an_always_taken_one():
    assert "escalate_adr" in landing_plan.LIVE_STEPS
    assert "escalate_adr" not in landing_plan.ALWAYS_TAKEN
    assert landing_plan.takes_action("escalate_adr", landing_plan.LIVE_STEPS)
    assert not landing_plan.takes_action("escalate_adr", frozenset())


def _adr_facts(
    collision=adr_numbers.Ambiguous("unclassified_token", "docs/a.md:3: 0054", (("a", "b"),)),
):
    return rules.MergeFacts(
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
        touched_paths=(),
        attempts=1,
        checks_head=HEAD,
        checks_master="b" * 40,
        checks_passed=True,
        current_master="b" * 40,
        adr_collision=collision,
    )


def _adr_step(raw: dict) -> landing.LandingStep:
    return landing_plan.step_for(raw, "adr_number_taken", _adr_facts(), turn="head")


def test_step_for_asks_until_the_escalation_is_resolved_then_waits(monkeypatch):
    monkeypatch.setattr(landing, "ADR_AUTO_APPLY", False)  # the owner's chain; the rule's below
    assert _adr_step({}).kind == "escalate_adr"
    assert _adr_step({"landing": [_asked("escalate_adr")]}).kind == "escalate_adr"
    assert _adr_step({"landing": [_asked("escalate_adr", resolved_at="t")]}).kind == "none"
    other_head = _asked("escalate_adr", head="c" * 40, resolved_at="t")
    assert _adr_step({"landing": [other_head]}).kind == "escalate_adr"


def test_d_be76583a_a_collision_the_rule_settles_is_applied_with_no_question():
    assert _adr_step({}).kind == "apply_adr_decision"


@pytest.mark.parametrize(
    "collision",
    [
        adr_numbers.Ambiguous("duplicate_own_number", "0049 twice", (("a", "b"),)),
        adr_numbers.Ambiguous("unclassified_token", "docs/a.md:3: 0054", ()),
        adr_numbers.Renaming((("a", "b"),), {}),
    ],
    ids=["duplicate_own_number", "no_moves", "renaming"],
)
def test_d_be76583a_a_collision_the_rule_cannot_settle_is_still_asked(collision):
    step = landing_plan.step_for({}, "adr_number_taken", _adr_facts(collision), turn="head")
    assert step.kind != "apply_adr_decision"


def test_d_be76583a_a_question_already_asked_on_the_head_is_never_replaced_by_the_rule():
    raw = {"landing": [_asked("escalate_adr", resolved_at="t")]}
    assert _adr_step(raw).kind == "none"
    unresolved = {"landing": [_asked("escalate_adr")]}
    assert _adr_step(unresolved).kind == "escalate_adr"


def test_d_be76583a_a_spent_cap_asks_as_before():
    spent = [
        {"head": HEAD, "step": "apply_adr_decision", "outcome": "checks_red", "gate_tier": "all"}
        | {"bounds": landing.ADR_EDIT_BOUNDS, "decided_by": "rule"}
        for _ in range(landing.LANDING_ADR_DECISIONS_MAX)
    ]
    assert _adr_step({"landing": spent}).kind == "escalate_adr"


def test_d_be76583a_the_off_switch_asks_as_before(monkeypatch):
    monkeypatch.setattr(landing, "ADR_AUTO_APPLY", False)
    assert _adr_step({}).kind == "escalate_adr"


# --- GH-544: an owner's decision on an `escalate_adr` question releases it ---

ASKED_AT = "2026-11-07T10:00:00+00:00"
ESCALATED_COMMENT_AT = "2026-11-07T10:00:10+00:00"
DECIDED_AT = "2026-11-07T11:00:00+00:00"


def _adr_raw(*extra: dict, escalated: bool = True, resolved_at: str | None = ASKED_AT) -> dict:
    entry = _asked("escalate_adr", at=ASKED_AT)
    if resolved_at is not None:
        entry["resolved_at"] = resolved_at
    return {
        "escalated": "ADR collision" if escalated else None,
        "escalation_class": "questions",
        "landing": [entry, *extra],
    }


def _adr_ports(*comments: tuple[str, str], labels=(), state="OPEN"):
    ports = memory_ports(tracker=MemoryTracker())
    ports.tracker.timestamped["GH-9"] = [IssueComment(body, at) for body, at in comments]
    ports.tracker.states[9] = IssueState(state, "", (), None, labels)
    return ports


def _adr_release(raw: dict, *comments: tuple[str, str], **world):
    ports = _adr_ports(*comments, **world)
    cfg = Configuration(product_dir="/p")
    return landing_plan.release(ports, cfg, "GH-9", raw, 9, head=HEAD)


OWNER_DECIDED = (("Escalated: ADR collision", ESCALATED_COMMENT_AT), ("renumber it", DECIDED_AT))


def test_release_asked_holds_back_an_adr_question_on_a_collision_a_decision_can_apply():
    raw = _adr_raw()
    assert landing_plan.release_asked(raw, "none", refusal="adr_number_taken", facts=_adr_facts())


@pytest.mark.parametrize(
    ("raw", "refusal", "collision", "head"),
    [
        (_adr_raw(), None, "ambiguous", HEAD),
        (_adr_raw(), "merge_failed", "ambiguous", HEAD),
        (_adr_raw(escalated=False), "adr_number_taken", "ambiguous", HEAD),
        (_adr_raw(resolved_at=None), "adr_number_taken", "ambiguous", HEAD),
        (_adr_raw(), "adr_number_taken", "ambiguous", "c" * 40),
        (_adr_raw(), "adr_number_taken", "no_moves", HEAD),
        (_adr_raw(), "adr_number_taken", "renaming", HEAD),
        (_adr_raw(), "adr_number_taken", None, HEAD),
        (
            _adr_raw(
                {"head": HEAD, "step": "apply_adr_decision", "outcome": "checks_red", "at": "1"},
                {"head": HEAD, "step": "apply_adr_decision", "outcome": "role_failed", "at": "2"},
            ),
            "adr_number_taken",
            "ambiguous",
            HEAD,
        ),
    ],
    ids=[
        "no_refusal",
        "other_refusal",
        "not_escalated",
        "question_open",
        "other_head",
        "no_moves",
        "renaming",
        "no_collision",
        "cap_spent",
    ],
)
def test_release_asked_is_false_when_any_part_of_the_adr_shape_is_missing(
    raw, refusal, collision, head
):
    found = {
        "ambiguous": adr_numbers.Ambiguous("unclassified_token", "d", (("a", "b"),)),
        "no_moves": adr_numbers.Ambiguous("unclassified_token", "d"),
        "renaming": adr_numbers.Renaming((("a", "b"),), {}),
        None: None,
    }[collision]
    facts = _adr_facts(found)
    facts = facts if head == HEAD else rules.MergeFacts(**{**facts.__dict__, "pr_head": head})
    assert not landing_plan.release_asked(raw, "none", refusal=refusal, facts=facts)


def test_release_asked_without_refusal_and_facts_is_what_it_was():
    assert not landing_plan.release_asked(_adr_raw(), "none")
    assert landing_plan.release_asked(_adr_raw(), "diagnose")
    assert not landing_plan.release_asked(_adr_raw(), "renumber")


def test_an_owner_comment_after_the_adr_question_releases_it_and_the_table_applies_it():
    raw = _adr_raw()
    outcome = _adr_release(raw, *OWNER_DECIDED)
    assert (outcome.released, outcome.decision) == (True, "renumber it")
    view = apply(raw, landing_plan.release_patch(raw, outcome, "b" * 40, DECIDED_AT))
    assert not view.get("escalated")
    assert _adr_step(raw).kind == "none"
    assert _adr_step(view).kind == "apply_adr_decision"


def test_a_legacy_adr_entry_without_moves_is_released_and_applied_too():
    raw = _adr_raw()
    assert "moves" not in raw["landing"][0]
    outcome = _adr_release(raw, *OWNER_DECIDED)
    assert outcome.released


@pytest.mark.parametrize(
    ("comments", "world"),
    [
        ((), {}),
        ((("go on", "2026-11-07T09:00:00+00:00"), OWNER_DECIDED[0]), {}),
        (OWNER_DECIDED, {"labels": ("needs-human",)}),
        (OWNER_DECIDED, {"labels": None}),
        (OWNER_DECIDED, {"state": "CLOSED"}),
    ],
    ids=["no_comment", "comment_before_the_escalation", "needs_human", "unreadable", "closed"],
)
def test_the_adr_release_waits_while_a_condition_fails(comments, world):
    outcome = _adr_release(_adr_raw(), *comments, **world)
    assert (outcome.released, outcome.why) == (False, "waiting_on_human")


def test_the_adr_release_is_measured_against_the_question_not_the_last_diagnose():
    old_diagnose = {
        "head": HEAD,
        "step": "diagnose",
        "delivered": True,
        "at": "2026-11-07T08:00:00+00:00",
    }
    raw = {**_adr_raw(), "landing": [old_diagnose, *_adr_raw()["landing"]]}
    comments = (
        ("Escalated: ADR collision", "2026-11-07T08:30:00+00:00"),
        ("later", "2026-11-07T08:40:00+00:00"),
    )
    # An `Escalated:` comment that predates the question is not the question's.
    assert not _adr_release(raw, *comments).released
    assert _adr_release(raw, *OWNER_DECIDED).released


def test_an_apply_entry_keyed_to_the_decision_is_not_applied_again():
    raw = _adr_raw()
    released = apply(
        raw,
        landing_plan.release_patch(
            raw, landing_plan.Release("x", "released", True), "b" * 40, DECIDED_AT
        ),
    )
    done = {
        "head": HEAD,
        "step": "apply_adr_decision",
        "decision_at": DECIDED_AT,
        "outcome": "applied",
        "at": DECIDED_AT,
    }
    again = {**released, "landing": [*released["landing"], done]}
    assert _adr_step(released).kind == "apply_adr_decision"
    assert _adr_step(again).kind != "apply_adr_decision"
    assert landing_plan.adr_decision_at(landing_plan.live_entries(released), HEAD) == DECIDED_AT


def test_apply_adr_decision_is_a_live_step():
    assert landing_plan.takes_action("apply_adr_decision", landing_plan.LIVE_STEPS)


# --- GH-442: a landing escalation only CI caused is released by the table, never by a restart ---


def _gh374(**over) -> dict:
    return gh374.document(**over)


def _step(raw: dict, ancestry=None, facts=None) -> landing.LandingStep:
    return landing_plan.step_for(
        raw, "ci_failed", facts or gh374.facts(), ancestry=ancestry, turn="head"
    )


def test_the_recorded_deadlock_shape_is_the_diagnose_before_any_release():
    """Red first: the table sends the exhausted `ci_failed` of GH-374 to a restart's path."""
    step = _step(_gh374())
    assert step.kind == "diagnose"


def test_a_ci_escalation_is_an_escalated_ci_failed_on_the_head_with_at_most_a_rerun_after_it():
    raw = _gh374()
    assert landing.ci_escalation(raw, gh374.HEAD)
    assert landing.ci_escalation(
        _gh374(landing=gh374.document()["landing"][:5]), gh374.HEAD
    )  # no rerun
    assert not landing.ci_escalation(raw, "f" * 40)
    assert not landing.ci_escalation(_gh374(escalated=None), gh374.HEAD)


@pytest.mark.parametrize(
    "after",
    [
        {"head": gh374.HEAD, "step": "escalate_ledger", "refusal": "ci_failed"},
        {"head": gh374.HEAD, "step": "escalate_adr", "refusal": "ci_failed"},
        {"head": gh374.HEAD, "step": "diagnose", "refusal": "ci_failed", "delivered": True},
        {"head": gh374.HEAD, "step": "rerun", "refusal": "ci_failed"},
        {"head": "f" * 40, "step": "rerun", "refusal": "ci_failed"},
    ],
    ids=["ledger", "adr", "delivered_diagnose", "second_rerun", "rerun_on_another_head"],
)
def test_an_entry_after_the_escalation_that_is_not_its_one_rerun_makes_it_no_ci_escalation(after):
    assert not landing.ci_escalation(
        _gh374(landing=[*gh374.document()["landing"], after]), gh374.HEAD
    )


@pytest.mark.parametrize(
    "escalate",
    [
        {**gh374.ESCALATE, "refusal": "open_findings_blocking"},
        {**gh374.ESCALATE, "step": "escalate_ledger"},
        {**gh374.ESCALATE, "head": "f" * 40},
    ],
    ids=["other_refusal", "ledger_step", "other_head"],
)
def test_only_an_escalate_entry_for_ci_failed_on_the_head_is_a_ci_escalation(escalate):
    raw = _gh374(landing=[*gh374.document()["landing"][:4], escalate])
    assert not landing.ci_escalation(raw, gh374.HEAD)


def test_the_entries_of_an_archived_run_are_not_the_escalation():
    archived = {**gh374.ESCALATE, "at": "2026-10-19T00:00:00+00:00"}
    raw = _gh374(landing=[archived, *gh374.document()["landing"][:4]])
    assert not landing.ci_escalation(raw, gh374.HEAD)


def test_an_old_escalate_entry_has_no_checks_to_read():
    entry = landing.ci_escalation_entry(_gh374(), gh374.HEAD)
    assert entry is not None
    assert landing.escalation_checks(entry, ("web", "api")) == ("web", "api")
    recorded = {**entry, "checks": ["web"]}
    assert landing.escalation_checks(recorded, ("web", "api")) == ("web",)


def test_released_by_ci_clears_the_escalation_and_stamps_the_pair_and_nothing_else():
    raw = _gh374()
    patch = landing.released_by_ci(raw, gh374.NEW_MASTER, gh374.RELEASED_AT)
    assert patch["escalated"] is None and patch["escalation_class"] is None
    assert "sections" not in patch
    released = apply(raw, patch)
    assert released["sections"] == raw["sections"]
    assert released["sections"]["Human"].encode() == gh374.HUMAN.encode()
    stamped = [e for e in released["landing"] if e["step"] == "escalate"]
    assert [(e["ci_released"], e["released_at"]) for e in stamped] == [
        (gh374.NEW_MASTER, gh374.RELEASED_AT)
    ]
    assert len(released["landing"]) == len(raw["landing"])


def test_a_second_release_of_the_same_pair_writes_nothing():
    raw = _gh374()
    released = apply(raw, landing.released_by_ci(raw, gh374.NEW_MASTER, gh374.RELEASED_AT))
    assert landing.released_by_ci(released, gh374.NEW_MASTER, gh374.RELEASED_AT) == {}
    again = {**released, "escalated": "again"}
    assert landing.released_by_ci(again, gh374.NEW_MASTER, "2026-10-30T00:00:00+00:00") == {}


def _released(upstream: str = gh374.NEW_MASTER) -> dict:
    raw = _gh374()
    return apply(raw, landing.released_by_ci(raw, upstream, gh374.RELEASED_AT))


def test_the_marker_survives_a_rewrite_of_the_landing_list():
    rewritten = landing.resolve_open(_released()["landing"], "2026-10-30T00:00:00+00:00", 1.0)
    assert any(e.get("ci_released") == gh374.NEW_MASTER for e in rewritten)


@pytest.mark.parametrize(
    ("ancestry", "kind"),
    [(False, "sync_master"), (True, "rerun"), (None, "wait")],
    ids=["head_lacks_upstream", "head_has_upstream", "ancestry_unreadable"],
)
def test_after_a_ci_release_the_table_syncs_reruns_or_waits_by_the_ancestry(ancestry, kind):
    assert _step(_released(), lambda: ancestry).kind == kind


def test_a_marker_for_another_upstream_changes_nothing():
    assert _step(_released(gh374.MASTER), lambda: False).kind == "diagnose"


def test_the_sync_and_the_rerun_of_a_release_are_each_owed_once():
    synced = {"head": gh374.HEAD, "step": "sync_master", "refusal": "ci_failed"}
    raw = _released()
    after_sync = {**raw, "landing": [*raw["landing"], synced]}
    assert _step(after_sync, lambda: False).kind == "diagnose"
    rerun = {**gh374.RERUN, "at": "2026-10-29T09:00:01+00:00"}
    after_rerun = {**raw, "landing": [*raw["landing"], rerun]}
    assert _step(after_rerun, lambda: True).kind == "diagnose"


def test_the_rerun_before_the_release_does_not_spend_the_one_the_release_owes():
    assert [e["step"] for e in _released()["landing"]][-1] == "rerun"
    assert _step(_released(), lambda: True).kind == "rerun"


def test_the_marker_never_changes_a_refusal_that_is_not_ci_failed():
    raw = _released()
    step = landing_plan.step_for(
        raw, "merge_conflict", gh374.facts(), ancestry=lambda: True, turn="head"
    )
    assert (
        step.kind
        == landing_plan.step_for(_gh374(), "merge_conflict", gh374.facts(), turn="head").kind
    )


def test_the_ancestry_is_not_read_without_the_marker():
    def boom() -> bool:
        raise AssertionError("read")

    assert _step(_gh374(), boom).kind == "diagnose"


def test_a_rerun_recorded_before_the_release_is_not_a_dispatch_of_the_one_it_owes():
    entries = landing_plan.live_entries(_released())
    assert not landing.already_dispatched(entries, gh374.HEAD, "rerun", gh374.NEW_MASTER)
    plain = landing_plan.live_entries(_gh374())
    assert landing.already_dispatched(plain, gh374.HEAD, "rerun", gh374.NEW_MASTER)
    new = [*entries, {**gh374.RERUN, "at": "2026-10-29T09:00:01+00:00"}]
    assert landing.already_dispatched(new, gh374.HEAD, "rerun", gh374.NEW_MASTER)


def _report(*checks: ci.CiCheck) -> ci.CiReport:
    return gh374.report(*checks)


@pytest.mark.parametrize(
    ("base", "red", "green"),
    [
        (_report(gh374.web("FAILURE")), ("web",), False),
        (_report(gh374.web("SUCCESS")), (), True),
        (_report(gh374.web(None)), (), False),
        (_report(), (), False),
        (ci.CiUnreadable("gh_unavailable"), (), False),
        (None, (), False),
    ],
    ids=["red", "green", "running", "check_missing", "unreadable", "not_read"],
)
def test_the_base_is_green_only_for_a_readable_complete_green_report(base, red, green):
    assert ci.red_names_on_base(base, ("web",)) == red
    assert ci.base_green(base, ("web",)) is green


def test_red_names_on_base_compared_with_a_head_keeps_only_the_names_red_on_both():
    head = _report(gh374.web("FAILURE"), ci.CiCheck("api", "COMPLETED", "FAILURE", "x"))
    base = _report(gh374.web("FAILURE"), ci.CiCheck("api", "COMPLETED", "SUCCESS", "y"))
    assert ci.red_names_on_base(base, ("web", "api"), head) == ("web",)


# --- GH-588: the turn in the landing order ---


def test_a_waiting_task_is_left_alone_by_the_plan_and_reads_no_slice_inputs(monkeypatch):
    monkeypatch.setattr(
        landing, "ADR_AUTO_APPLY", False
    )  # the owner's chain; the rule's is tested above

    def provider():
        raise AssertionError("a waiting task must not read the slice inputs")

    exhausted = {"landing": [_sync("merge_conflict") | {"head": HEAD, "at": "t"}] * 9}
    waiting = landing_plan.step_for(
        exhausted, "merge_conflict", _adr_facts(None), provider, turn="waiting"
    )
    assert waiting.kind == "wait"
    ask = landing_plan.step_for({}, "adr_number_taken", _adr_facts(), turn="waiting")
    assert ask.kind == "wait"
    assert landing_plan.step_for({}, "pr_not_open", _adr_facts(), turn="waiting").kind == "none"
    assert _adr_step({}).kind == "escalate_adr"  # the head's table is as it was


def test_d_be76583a_with_the_rule_on_the_head_applies_and_a_waiting_task_still_waits():
    """GH-588 x D-be76583a: the turn decides first. The head of the order applies the renumbering
    the rule settles; a task waiting for its turn waits on it, however the collision reads."""
    settled = adr_numbers.Ambiguous("unclassified_token", "docs/a.md:3: 0054", (("a", "b"),))
    asked = adr_numbers.Ambiguous("duplicate_own_number", "0049 twice", (("a", "b"),))
    assert landing.ADR_AUTO_APPLY is True

    head = landing_plan.step_for({}, "adr_number_taken", _adr_facts(settled), turn="head")
    waiting = landing_plan.step_for({}, "adr_number_taken", _adr_facts(settled), turn="waiting")
    head_asked = landing_plan.step_for({}, "adr_number_taken", _adr_facts(asked), turn="head")
    waiting_asked = landing_plan.step_for({}, "adr_number_taken", _adr_facts(asked), turn="waiting")

    assert head.kind == "apply_adr_decision"
    assert waiting.kind == "wait"
    assert head_asked.kind == "escalate_adr"  # what the rule cannot settle is still asked
    assert waiting_asked.kind == "wait"


def test_a_waiting_task_is_never_worth_a_land_child_nor_a_released_step():
    live = landing_plan.LIVE_STEPS
    now = datetime.fromisoformat("2026-10-23T07:00:00+00:00")
    facts = _adr_facts()
    assert landing_plan.pending({}, "adr_number_taken", facts, live, now, turn="head") is not None
    assert landing_plan.pending({}, "adr_number_taken", facts, live, now, turn="waiting") is None
    released = landing_plan.Release(None, "released_by_ci", True)
    step = landing_plan.released_step(
        {}, released, facts, "merge_conflict", at="2026-10-23T07:00:00+00:00", turn="waiting"
    )
    assert step.kind == "wait"


def test_a_waiting_task_with_a_planning_defect_waits_and_the_head_escalates():
    facts = rules.MergeFacts(**{**_adr_facts().__dict__, "ci_unreported": frozenset({"web"})})
    assert landing_plan.step_for({}, "ci_unknown_names", facts, turn="head").kind == "escalate"
    assert landing_plan.step_for({}, "ci_unknown_names", facts, turn="waiting").kind == "wait"


def test_release_does_not_release_a_task_paused_on_tracker_items_even_with_a_ci_escalation():
    """A CI landing escalation on the same head with a green base releases (GH-442); with
    `tracker_human` it does not, and the tracker is not read."""
    from tests.core.process.application.test_landing_escalate import _ci_release, _ci_world, _green

    raw = gh374.document()
    ports = _ci_world(_green())
    assert _ci_release(ports, raw, head=gh374.HEAD, upstream=gh374.NEW_MASTER).released
    ports = _ci_world(_green())
    held = _ci_release(
        ports,
        {**raw, "tracker_human": ["abc123abc123"]},
        head=gh374.HEAD,
        upstream=gh374.NEW_MASTER,
    )
    assert (held.released, held.why, held.decision) == (False, "waiting_on_human", None)
    assert ports.tracker.reads == []


# ---- the spec carry gate in the tramo (GH-594, part 4b-3b) -------------------------------

TRAMO_BASE, TRAMO_MASTER = "1" * 40, "2" * 40
TRAMO_A, TRAMO_B = "3" * 40, "4" * 40


def _tramo(reader, *, spec=True, own=("own.py",), master=("master.py",)):
    """Two approved units reviewed at `TRAMO_A` and `TRAMO_B`, master moved on files the units
    did not touch (unless `master` says so), read through `reader`."""
    ports = memory_ports(spec_reader=reader)
    ports.workspace.existing_branches[rules.task_branch("GH-1")] = ("x", TRAMO_BASE)
    ports.workspace.changed_paths = lambda base, head: own if base == TRAMO_BASE else master
    raw = {
        "id": "GH-1",
        "subtasks": {
            "a": {"status": "approved", "reviewed_head": TRAMO_A},
            "b": {"status": "approved", "reviewed_head": TRAMO_B},
        },
        **({"spec": SPEC} if spec else {}),
    }
    return raw, ports


def _reads(raw, ports):
    return landing_plan.unit_reads(raw, ["a", "b"], None, ports, TRAMO_MASTER)[0]


def test_a_unit_whose_spec_changed_at_its_reviewed_head_does_not_carry():
    raw, ports = _tramo(SpecAt(lambda commit: commit == TRAMO_A))

    assert _reads(raw, ports) == {"a": False, "b": True}


def test_a_spec_changed_only_on_master_cuts_every_unit_and_master_is_read_once():
    reader = SpecAt(lambda commit: commit == TRAMO_MASTER)
    raw, ports = _tramo(reader)

    assert _reads(raw, ports) == {"a": False, "b": False}
    assert [call for call in reader.calls if call[0] == TRAMO_MASTER] == [(TRAMO_MASTER, SPEC_PATH)]


def test_a_unit_whose_review_does_not_carry_reads_no_spec():
    reader = SpecAt()
    raw, ports = _tramo(reader, own=("shared.py",), master=("shared.py",))

    assert _reads(raw, ports) == {"a": False, "b": False}
    assert reader.calls == []


def test_a_unit_that_does_not_hold_reads_no_spec_even_after_another_one_did():
    reader = SpecAt()
    raw, ports = _tramo(reader)
    # `a` holds (master touched other files); `b` does not (master touched what it did)
    ports.workspace.changed_paths = lambda base, head: (
        ("own.py",) if base == TRAMO_BASE else ("own.py",) if base == TRAMO_B else ("master.py",)
    )

    assert _reads(raw, ports) == {"a": True, "b": False}
    assert (TRAMO_B, SPEC_PATH) not in reader.calls
    assert (TRAMO_A, SPEC_PATH) in reader.calls


def test_the_tramo_asks_the_gate_with_the_spec_of_the_state(monkeypatch):
    seen = spy_intact_at(monkeypatch)
    raw, ports = _tramo(SpecAt())

    assert _reads(raw, ports) == {"a": True, "b": True}
    assert seen == [True, True, True]  # master once, then each unit's reviewed head


def test_a_tramo_without_a_spec_never_reads_one():
    raw, ports = _tramo(NeverRead(), spec=False)

    assert _reads(raw, ports) == {"a": True, "b": True}


def test_a_spec_changed_only_on_master_restarts_instead_of_slicing(tmp_path):
    from tests.core.process.application.test_poll import _cfg

    raw, ports = _tramo(SpecAt())
    cfg = _cfg(tmp_path)
    assert isinstance(
        landing.slice_or_restart(
            landing_plan.slice_inputs(raw, cfg, ports, TRAMO_MASTER, "5" * 40)
        ),
        landing.Slice,
    )  # the same world without the change slices: the cut below is the spec's

    raw, ports = _tramo(SpecAt(lambda commit: commit == TRAMO_MASTER))
    inputs = landing_plan.slice_inputs(raw, cfg, ports, TRAMO_MASTER, "5" * 40)

    assert landing.slice_or_restart(inputs) == "no_clean_slice"


# ---- regenerable_for (GH-1273) ------------------------------------------------------------

_UP = "b" * 40
_GEN = Docs("make docs", ("docs/gen/**",))


def _recorded(*paths: str, master: str = _UP) -> dict:
    return {"head": HEAD, "master": master, "at": "2026-12-01T00:00:00+00:00", "paths": list(paths)}


@pytest.mark.parametrize(
    ("docs", "record", "expected"),
    [
        (_GEN, _recorded("docs/gen/a.md"), True),
        (replace(_GEN, mode="validate"), _recorded("docs/gen/a.md"), False),
        (None, _recorded("docs/gen/a.md"), False),
        (_GEN, _recorded("docs/gen/a.md", master="c" * 40), False),
        (_GEN, _recorded("docs/gen/a.md", "app/code.py"), False),
        (_GEN, {k: v for k, v in _recorded("x").items() if k != "paths"}, False),
        (_GEN, None, False),
    ],
    ids=["commit", "validate", "absent", "other upstream", "mixed paths", "no paths", "no record"],
)
def test_regenerable_for_is_true_only_for_a_docs_only_record_of_this_upstream(
    docs, record, expected
):
    ports = memory_ports(stack=MemoryStack(docs=docs))
    raw = {"id": "GH-9", **({"merge_conflict": record} if record else {})}

    assert landing_plan.regenerable_for(ports, raw, SimpleNamespace(pr_head=HEAD), _UP) is expected


def _conflict_facts() -> rules.MergeFacts:
    return rules.MergeFacts(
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
        current_master=_UP,
        conflicts=True,
    )


def _regenerated(head: str = HEAD, **more) -> dict:
    entry = {"head": head, "step": "regenerate_master", "refusal": "merge_conflict"}
    return {**entry, "upstream": _UP, "at": "2026-12-01T00:00:00+00:00", **more}


@pytest.mark.parametrize(
    ("regenerable", "entries", "kind"),
    [
        (True, [], "regenerate_master"),
        (False, [], "sync_master"),  # a non-docs conflict still gives the sync
        (True, [_regenerated(closed_at="t")], "sync_master"),  # failed on this head
        (True, [_regenerated("d" * 40, resolved_at="t")], "sync_master"),  # the sha's quota
        (True, [_regenerated()], "sync_master"),  # one already open for this sha
        (True, [_regenerated(resolved_at="t")], "sync_master"),  # one already resolved
    ],
    ids=["regenerable", "non-docs", "failed on head", "quota spent", "open", "resolved"],
)
def test_a_confirmed_conflict_gives_regenerate_master_only_when_regenerable_and_unspent(
    regenerable, entries, kind
):
    raw = {"id": "GH-9", "title": "", "description": "", "landing": entries}

    step = landing_plan.step_for(
        raw, "merge_conflict", _conflict_facts(), turn="head", regenerable=regenerable
    )

    assert step.kind == kind


@pytest.mark.parametrize(
    ("entry", "unproductive"),
    [(_regenerated(closed_at="t"), 1), (_regenerated(resolved_at="t"), 0)],
    ids=["closed unresolved", "resolved"],
)
def test_a_regeneration_spends_no_budget_but_a_failed_one_is_an_unproductive_step(
    entry, unproductive
):
    spent = landing_plan.spent({"landing": [entry]}, HEAD, None, _UP)
    since = datetime.fromisoformat("2026-11-30T00:00:00+00:00")

    assert (spent.passes, spent.syncs, spent.unsynced_for_upstream) == (0, 0, 0)
    assert landing_order.unproductive_steps([entry], HEAD, since) == unproductive
