import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, cast, get_args

import pytest

from agentic.core.process.application import resume
from agentic.core.process.application.ports import BranchPullRequest
from agentic.core.process.domain import (
    ci,
    cost_history,
    document,
    footprint,
    landing_order,
    rate_limit,
    retakes,
    roles,
    rules,
    size_budget,
    task,
)
from agentic.core.process.domain.adr_numbers import Renaming
from agentic.core.process.domain.denials import denial_for
from agentic.core.process.domain.docs import Docs, conflict_line
from agentic.core.process.domain.roles import (
    DEVELOPER,
    FINDINGS,
    INTERVIEW_DEFINITION,
    INTERVIEW_SOLUTION,
    PAIR_PM_PA,
    PAIR_UI_LEAD,
    PAIR_UX_LEAD,
    PJM,
    PRODUCT_ANALYST_BUG,
    TECH_LEAD_EPHEMERAL,
    pair_for,
)
from agentic.core.process.domain.schemas import FitDecision, TaskType
from agentic.core.process.domain.scratch import INODE_FLOOR, SpaceReading
from agentic.core.process.domain.size_budget import (
    NO_MARGIN,
    PROVEN_PAIRS,
    UNPROVEN_RATIO,
    ActualSize,
    PlanSize,
)
from agentic.core.process.domain.task import INTEGRATION, Carried, FailureReason
from tests.fakes import measured

PAIR = PAIR_PM_PA
KEY = PAIR.key
DEF = {"pair": KEY, "category": "definition", "reason": "gap"}

_STAMP = "2026-11-06T12:00:00+00:00"


def test_remaining_changes_counts_down_from_the_limit():
    assert rules.remaining_changes({}, PAIR, 2) == 2
    assert rules.remaining_changes({"changes_requested": {KEY: 1}}, PAIR, 2) == 1
    assert rules.remaining_changes({"changes_requested": {KEY: 2}}, PAIR, 2) == 0
    assert rules.remaining_changes({"changes_requested": {"other": 5}}, PAIR, 2) == 2


def test_record_return_adds_one_to_that_pair_only():
    assert rules.record_return({}, PAIR) == {KEY: 1}
    assert rules.record_return({"changes_requested": {KEY: 1, "other": 5}}, PAIR) == {KEY: 2}


def test_limit_reached_names_the_pair_the_limit_and_the_reason():
    assert (
        rules.limit_reached(PAIR, 2, "still no metrics", rows=())
        == f"{KEY} hit 2 returns: still no metrics"
    )


def test_escalation_carries_the_reason_and_its_class_together():
    # The only place either key is written, so a patch cannot set `escalated` without
    # `escalation_class` (issue #24, task-events).
    assert rules.escalation("cap", "PjM stopped by the task cap") == {
        "escalated": "PjM stopped by the task cap",
        "escalation_class": "cap",
        "escalation_cause": None,
    }


def test_returns_pair_reads_the_class_first_and_falls_back_to_the_text():
    at_limit = f"{KEY} hit 2 returns: still no metrics"
    # A document written before `escalation_class` existed: no class, so the text alone
    # decides (ADR-0003, addendum).
    assert rules.returns_pair({"escalated": at_limit}) == KEY
    # The class confirms it.
    assert rules.returns_pair({"escalated": at_limit, "escalation_class": "returns"}) == KEY
    # A class that says this was not a pair at its limit gates the text out, even if it
    # happens to match the pattern.
    assert rules.returns_pair({"escalated": at_limit, "escalation_class": "cap"}) is None
    assert rules.returns_pair({"escalated": "PjM failed twice"}) is None


def test_next_version_counts_that_roles_runs_only():
    runs = [{"role": "PjM"}, {"role": "PM"}, {"role": "PM"}]
    assert rules.next_version({"runs": runs}, "PM") == 3
    assert rules.next_version({"runs": runs}, "Product Analyst") == 1
    assert rules.next_version({}, "PM") == 1


def test_sections_for_keeps_the_superseded_delivery_as_history():
    assert rules.sections_for({}, "PM", "new") == {"PM": "new"}
    state = {"sections": {"PM": "old"}, "runs": [{"role": "PM"}]}
    assert rules.sections_for(state, "PM", "new") == {"PM": "new", "PM (v1)": "old"}


def test_interview_progress_on_a_fresh_interview_gives_the_whole_budget_and_no_sessions():
    assert rules.interview_progress({}, INTERVIEW_DEFINITION, 4) == rules.InterviewProgress(
        rounds_done=0, rounds_left=4, sessions={}
    )


def test_interview_progress_counts_the_interviewers_own_runs_including_the_closing_one():
    # Four interviewer runs under the interview's section: three questions and the
    # closing turn. The interviewee's own runs (answers) do not double the count.
    section = INTERVIEW_DEFINITION.section
    runs = [
        {"role": "Product Analyst", "section": section, "session_id": f"q{i}"} for i in range(1, 5)
    ] + [{"role": "PM", "section": section, "session_id": f"a{i}"} for i in range(1, 4)]
    progress = rules.interview_progress({"runs": runs}, INTERVIEW_DEFINITION, 4)
    assert progress.rounds_done == 4
    # Exactly two more, the retake's own budget, even though the ordinary cap is spent.
    assert progress.rounds_left == 2
    assert progress.sessions == {"product_analyst_interviewer": "q4", "pm_interviewee": "a3"}


def test_interview_progress_resumed_at_the_cap_gets_the_two_it_had_left():
    # Cut at round 2 by a role failure or the task cap: the same formula still gives it
    # exactly the rounds a fresh interview would have left, `INTERVIEW_RETAKE_ROUNDS` as
    # the floor for one that closed already using up the ordinary budget.
    section = INTERVIEW_DEFINITION.section
    runs = [
        {"role": "Product Analyst", "section": section, "session_id": "q1"},
        {"role": "PM", "section": section, "session_id": "a1"},
        {"role": "Product Analyst", "section": section, "session_id": "q2"},
    ]
    progress = rules.interview_progress({"runs": runs}, INTERVIEW_DEFINITION, 4)
    assert progress.rounds_done == 2
    assert progress.rounds_left == 2


def test_interview_progress_seeds_invariants_from_the_state():
    # `state["proposed_invariants"]` is what the whole interview accumulated so far
    # (issue #42): a retake's ephemeral transcript starts from it, never empty.
    state = {"proposed_invariants": ["Every X does Y."]}
    progress = rules.interview_progress(state, INTERVIEW_SOLUTION, 4)
    assert progress.invariants == ["Every X does Y."]
    assert rules.interview_progress({}, INTERVIEW_SOLUTION, 4).invariants == []


def test_interview_progress_ignores_runs_of_other_sections():
    # The consultant's own runs (PM's section, not the interview's) never count as a
    # round, and a seat with no run there is simply absent from `sessions`.
    runs = [
        {"role": "Product Analyst", "section": INTERVIEW_DEFINITION.section, "session_id": "q1"},
        {"role": "PM", "section": "PM", "session_id": "pm-1"},
    ]
    progress = rules.interview_progress({"runs": runs}, INTERVIEW_DEFINITION, 4)
    assert progress.rounds_done == 1
    assert progress.sessions == {"product_analyst_interviewer": "q1"}


def test_decided_is_true_for_a_level_two_heading_however_it_is_cased_or_punctuated():
    assert rules.decided("Intro\n\n## Decided\n- one\n")
    assert rules.decided("## Decided:\n")
    assert rules.decided("## DECIDED  \n")
    assert rules.decided("## decided")


def test_decided_rejects_what_is_not_a_level_two_heading_outside_a_fence():
    assert not rules.decided("### Decided\n")
    assert not rules.decided("# Decided\n")
    assert not rules.decided("## Decided later\n")
    assert not rules.decided("## Decided::\n")
    assert not rules.decided("We Decided this in a grill.\n## Undecided\n")
    assert not rules.decided("```\n## Decided\n```\n")
    assert not rules.decided("~~~md\n## Decided\n~~~\n")
    assert not rules.decided("")


def test_decided_reads_the_heading_again_once_a_fence_closes_and_at_the_level_asked():
    assert rules.decided("```\nx\n```\n## Decided\n")
    assert rules.decided("### Decided\n", level=3)
    assert not rules.decided("## Decided\n", level=3)


def test_decided_reads_the_demoted_request_back_at_level_three():
    assert rules.decided(document.demote("## Decided\n- a\n"), level=3)


def test_entering_marks_a_decided_request_only_when_the_cap_is_on():
    task = {"id": "GH-1", "title": "t", "description": "Body\n\n## Decided\n- a\n"}
    assert rules.entering(task, cap=True) == {**task, "decided": True}
    assert "decided" not in task
    assert rules.entering(task, cap=False) == task
    assert "decided" not in rules.entering(task, cap=False)
    plain = {"id": "GH-1", "title": "t", "description": "Body\n"}
    assert "decided" not in rules.entering(plain, cap=True)


def test_interview_cap_is_one_only_for_a_decided_state_at_a_stage_in_the_set():
    decided = {"decided": True}
    assert rules.interview_cap(decided, INTERVIEW_DEFINITION, 4) == 1
    assert rules.interview_cap(decided, INTERVIEW_SOLUTION, 4) == 1
    assert rules.interview_cap({}, INTERVIEW_SOLUTION, 4) == 4
    assert rules.interview_cap({"decided": False}, INTERVIEW_SOLUTION, 4) == 4
    assert rules.interview_cap(decided, INTERVIEW_SOLUTION, 1) == 1
    # A configured cap below one stays: the cap never raises.
    assert rules.interview_cap(decided, INTERVIEW_SOLUTION, 0) == 0


def test_interview_cap_ignores_a_stage_that_is_not_in_the_set(monkeypatch):
    monkeypatch.setattr(rules, "DECIDED_CAP_STAGES", frozenset({"definition"}))
    assert rules.interview_cap({"decided": True}, INTERVIEW_SOLUTION, 4) == 4
    assert rules.interview_cap({"decided": True}, INTERVIEW_DEFINITION, 4) == 1


def test_a_state_with_no_decided_key_keeps_the_configured_cap_whatever_its_request_holds():
    state = {"description": "Body\n\n### Decided\n- a\n"}
    assert rules.interview_cap(state, INTERVIEW_SOLUTION, 4) == 4
    assert rules.interview_progress(state, INTERVIEW_SOLUTION, 4).rounds_left == 4


def test_interview_progress_for_a_cap_of_two_or_more_is_what_it_always_was():
    section = INTERVIEW_DEFINITION.section
    runs = [
        {"role": "Product Analyst", "section": section, "session_id": f"q{i}"} for i in range(4)
    ]
    for cap, done, left in [(4, 0, 4), (4, 4, 2), (3, 3, 2), (2, 2, 2), (2, 0, 2)]:
        progress = rules.interview_progress({"runs": runs[:done]}, INTERVIEW_DEFINITION, cap)
        assert (progress.rounds_done, progress.rounds_left) == (done, left)


def test_interview_progress_of_a_decided_state_gives_a_retake_one_round():
    section = INTERVIEW_DEFINITION.section
    runs = [
        {"role": "Product Analyst", "section": section, "session_id": f"q{i}"} for i in range(2)
    ]
    for done in (0, 1, 2):
        state = {"decided": True, "runs": runs[:done]}
        progress = rules.interview_progress(state, INTERVIEW_DEFINITION, 4)
        assert (progress.rounds_done, progress.rounds_left) == (done, 1)


def test_interview_retake_delta_names_the_branch_the_head_and_the_edit_rule():
    delta = rules.interview_retake_delta({}, INTERVIEW_DEFINITION, "agentic/GH-1", "abc123")
    assert "`agentic/GH-1`" in delta and "`abc123`" in delta
    assert "edit" in delta.lower() and "never re-create" in delta
    assert "## Human" not in delta  # nothing decided yet: no section to carry


def test_interview_retake_delta_carries_the_human_section_unconditionally():
    state = {"sections": {"Human": "### Decision 1\n\nUSD."}}
    delta = rules.interview_retake_delta(state, INTERVIEW_DEFINITION, "agentic/GH-1", "abc123")
    assert delta.endswith("## Human\n\n### Decision 1\n\nUSD.")


def test_routing_ends_on_escalation_and_loops_on_return():
    assert rules.after_classify({"type": "feature"}) == "define"
    assert rules.after_classify({"escalated": "x"}) is None
    assert rules.after_define({}) == "validate"
    assert rules.after_define({"escalated": "x"}) is None
    assert rules.after_validate({"status": "returned"}) == "define"
    assert rules.after_validate({"status": "definition_ready"}) == "plan"
    assert rules.after_validate({"status": "returned", "escalated": "x"}) is None


def test_a_platform_enhancement_skips_the_definition_stage():
    """The shortest of the three paths (README.md, 2; issue #46): no product behaviour
    to define, so the plan is the first node after PjM."""
    assert rules.after_classify({"type": "platform_enhancement"}) == "plan"


def test_a_bug_is_diagnosed_then_validated_and_may_end_discarded():
    """The bug path (README.md, 2; issue #65): the diagnosis in place of the definition,
    the same PM after it. PM's return goes back to whoever wrote what it validated; an
    approval goes to the plan, unless PM ruled the behaviour expected, which discards."""
    assert rules.after_classify({"type": "bug"}) == "diagnose"
    assert rules.after_diagnose({}) == "validate"
    assert rules.after_diagnose({"escalated": "x"}) is None
    assert rules.after_validate({"status": "returned", "type": "bug"}) == "diagnose"
    assert rules.after_validate({"status": "returned", "type": "feature"}) == "define"
    assert rules.after_validate({"status": "definition_ready", "type": "bug"}) == "plan"
    assert rules.after_validate({"status": "discarded"}) == "discard"
    assert rules.after_discard({}) is None


# The definition-side design branch (ADR-0040).

UX_FLAGS = {"type": "feature", "flags": {"touches_ui": True}}


def test_design_step_is_none_off_the_feature_plus_touches_ui_path():
    # Neither a bug nor a platform enhancement runs this branch, whatever its flags.
    assert rules.design_step({"type": "bug", "flags": {"touches_ui": True}}) is None
    platform = {"type": "platform_enhancement", "flags": {"touches_ui": True}}
    assert rules.design_step(platform) is None
    # A feature PM did not flag `touches_ui` does not either.
    assert rules.design_step({"type": "feature", "flags": {}}) is None
    assert rules.design_step({"type": "feature"}) is None
    # `after_validate`/`resume_target` fall through to `plan` exactly as before this
    # task on every one of these: a bug and a platform enhancement get today's nodes.
    assert rules.after_validate({"status": "definition_ready", "type": "bug"}) == "plan"
    assert rules.resume_target({"status": "definition_ready", "type": "bug"}) == "plan"


def test_design_step_walks_the_five_steps_in_order_then_falls_through_to_plan():
    """A `touches_ui` feature, built up one run at a time: each step is next exactly
    once its own thinker has nothing new to validate, and consolidation is last."""
    state: dict = {**UX_FLAGS, "runs": []}
    assert rules.design_step(state) == "design_gate"
    state["design_direction"] = {"commit": None, "state": "ready"}
    assert rules.design_step(state) == "ux_flow"

    state["runs"] = [*state["runs"], run("UX Designer")]
    assert rules.design_step(state) == "ux_walk"

    state["runs"] = [*state["runs"], run("UX Lead")]  # approved: no change_history entry
    assert rules.design_step(state) == "ui_screens"

    state["runs"] = [*state["runs"], run("UI Designer")]
    assert rules.design_step(state) == "design_review"

    state["runs"] = [*state["runs"], run("UI Lead")]  # approved
    assert rules.design_step(state) == "consolidate"

    state["runs"] = [*state["runs"], run("PM: consolidation")]
    assert rules.design_step(state) is None
    # The routing falls through to `plan` exactly like a task this branch does not
    # apply to, once every step is satisfied.
    assert rules.after_consolidate({**state, "status": "definition_ready"}) == "plan"


def test_design_step_never_skips_ux_walk_even_with_a_stray_lead_run_out_of_order():
    """An enforcement check: a UX Lead run recorded with no UX Designer run at all
    (a malformed or out-of-order state) must not read as the UX step satisfied -- the
    thinker is still next, never skipped on the strength of the lead's run alone."""
    state = {
        **UX_FLAGS,
        "runs": [run("UX Lead")],
        "design_direction": {"commit": None, "state": "ready"},
    }
    assert rules.design_step(state) == "ux_flow"
    assert rules.design_step(
        {**state, "design_direction": {"commit": None, "state": "absent"}}
    ) == ("design_gate")


def test_a_ux_lead_return_sends_the_task_back_to_ux_designer_and_counts_its_pair():

    state = {
        **UX_FLAGS,
        "runs": [run("UX Designer"), run("UX Lead")],
        "change_history": [rules.change_entry(PAIR_UX_LEAD, rules.PRD_RETURN, "dead end")],
    }
    assert rules.design_step(state) == "ux_flow"
    assert rules.after_ux_walk(state) == "ux_flow"
    # A second return escalates, like any other pair at its limit; the design node's
    # own `after_*` stops there, same as every other `after_*` on an escalation.
    assert rules.after_ux_walk({**state, "escalated": "x"}) is None


def test_design_step_table_covers_a_consolidation_return_and_prd_v2_reopening_the_branch():
    """The table's own hard case (the plan's acceptance list): a consolidation return
    to Product Analyst, a new PRD version, which reopens `ux_flow` even though UX Lead
    had already approved; and the flow's own re-walk, which in turn reopens
    `ui_screens` even though UI Lead had already approved that too."""
    runs = [
        run("Product Analyst"),  # PRD v1
        run("UX Designer"),
        run("UX Lead"),  # approved
        run("UI Designer"),
        run("UI Lead"),  # approved
        run("PM: consolidation"),  # returned, below
    ]
    state = {**UX_FLAGS, "runs": runs}
    assert rules.design_step(state) is None  # fully consolidated, falls through to plan

    # PM's consolidation returns to Product Analyst; a new PRD lands.
    state["runs"] = [*state["runs"], run("Product Analyst")]  # PRD v2
    assert rules.design_step(state) == "ux_flow"

    # The flow is rewritten and re-walked, approved again.
    state["runs"] = [*state["runs"], run("UX Designer")]
    assert rules.design_step(state) == "ux_walk"
    state["runs"] = [*state["runs"], run("UX Lead")]
    # UI's own step is now stale: UX Designer is newer than UI Lead's approval.
    assert rules.design_step(state) == "ui_screens"


def test_resume_target_sends_a_ui_feature_back_to_ux_designer_after_a_lead_hits_its_limit():

    state = {
        **UX_FLAGS,
        "status": "definition_ready",
        "runs": [run("Product Analyst"), run("PM"), run("UX Designer"), run("UX Lead")],
        "change_history": [rules.change_entry(PAIR_UX_LEAD, rules.PRD_RETURN, "dead end")],
        "changes_requested": {PAIR_UX_LEAD.key: 2},
        **rules.escalation("returns", rules.limit_reached(PAIR_UX_LEAD, 2, "dead end", rows=())),
    }
    resumed = task.apply(state, rules.resumed(state, None, at=_STAMP))
    assert resumed["changes_requested"][PAIR_UX_LEAD.key] == 0
    assert rules.resume_target(resumed) == "ux_flow"


def test_resume_target_lands_on_ui_screens_after_an_unrelated_failure_there():
    """A UI feature with one UX Lead return (already resolved: UX Designer redid the
    flow, UX Lead approved it), escalated later while at `ui_screens` by something
    unrelated (a role failure, not a pair at its limit): the resume must land back on
    `ui_screens`, not restart the whole branch at `define`."""

    state = {
        **UX_FLAGS,
        "status": "definition_ready",
        "runs": [
            run("Product Analyst"),
            run("PM"),
            run("UX Designer"),
            run("UX Lead"),  # returned
            run("UX Designer"),
            run("UX Lead"),  # approved
        ],
        "change_history": [rules.change_entry(PAIR_UX_LEAD, rules.PRD_RETURN, "dead end")],
        **rules.escalation("failure", "UI Designer failed twice: boom"),
    }
    resumed = task.apply(state, rules.resumed(state, "fixed", at=_STAMP))
    assert rules.resume_target(resumed) == "ui_screens"


def test_a_pre_change_document_with_no_design_sections_resumes_into_plan():
    """A document written before this task existed: `definition_ready`, no `flags`
    key at all, so `design_applies` reads `False` and the resume lands exactly where
    it would have before this branch existed."""
    assert rules.resume_target({"status": "definition_ready"}) == "plan"


def test_resume_target_of_a_fresh_touches_ui_task_with_nothing_run_starts_at_ux_flow():
    state = measured({**UX_FLAGS, "status": "definition_ready"})
    assert rules.resume_target(state) == "design_gate"
    assert (
        rules.resume_target({**state, "design_direction": {"commit": None, "state": "ready"}})
        == "ux_flow"
    )


def test_final_validation_due_rejects_a_plain_feature_and_an_unapproved_one():
    """The guard's own rejecting inputs: no design branch at all, and a design-branch
    task not every subtask of which is approved yet -- neither is ever due, whatever
    `runs` holds."""
    plain = {"type": "feature", "flags": {}, "subtasks": {"api": {"status": "approved"}}}
    assert rules.final_validation_due(plain) is False
    pending = {**UX_FLAGS, "subtasks": {"api": {"status": "pending"}}}
    assert rules.final_validation_due(pending) is False


def test_final_validation_due_table_covers_the_single_subtask_case_and_a_pm_return():
    """The accepting case -- due once the single subtask's own review approved and PM
    never validated it -- and the table's own hard case: PM's return is matched by a
    newer, approving review before this reads due again (ADR-0040's own ladder)."""
    review = rules.review_section("api")
    state = {
        **UX_FLAGS,
        "subtasks": {"api": {"status": "approved"}},
        "runs": [run("Tech Lead", review)],
    }
    assert rules.final_validation_due(state) is True

    # PM's own approving run now covers this review: not due again.
    state["runs"] = [*state["runs"], run(roles.PM_FINAL.name)]
    assert rules.final_validation_due(state) is False

    # PM returns the subtask; the Developer and a fresh, approving review follow.
    state["change_history"] = [
        rules.change_entry(roles.PAIR_PM_TECH_LEAD, "spec-behaviour", "fix the gap")
    ]
    state["runs"] = [*state["runs"], run("Tech Lead", review)]
    assert rules.final_validation_due(state) is True


def test_a_task_escalated_in_deliver_after_final_validation_resumes_with_no_rerun():
    """An escalation past final validation (`deliver`'s own `task_checkout` failing, for
    instance) resumes through `integrate`, the same road every other subtask-based
    resume takes; `after_integrate` reads the same approving run `final_validation_due`
    already does and falls straight through to `deliver`, never back to
    `final_validation`."""
    review = rules.review_section("api")
    state = {
        **UX_FLAGS,
        "subtasks": {"api": {"status": "approved"}},
        "runs": [run("Tech Lead", review), run(roles.PM_FINAL.name)],
        **rules.escalation("failure", "deliver's own checkout failed"),
    }
    resumed = task.apply(state, rules.resumed(state, "fixed", at=_STAMP))
    assert rules.resume_target(resumed) == "integrate"
    assert rules.after_integrate(resumed) == "deliver"


def test_return_section_reads_pm_final_validation_only_when_it_is_the_open_return():
    plain = {"subtasks": {"api": {"status": "returned"}}}
    assert rules.return_section(plain, "api") == rules.review_section("api")
    final = {"subtasks": {"api": {"status": "returned", "returned_by": "final_validation"}}}
    assert rules.return_section(final, "api") == roles.PM_FINAL.name
    # Absent entirely -- a document from before this key existed -- the same default.
    assert rules.return_section({"subtasks": {}}, "api") == rules.review_section("api")


def test_design_effect_by_role_counts_lead_returns_and_blocking_items_per_role():

    state = {
        "change_history": [
            rules.change_entry(PAIR_UX_LEAD, rules.PRD_RETURN, "x"),
            rules.change_entry(PAIR_UI_LEAD, rules.PRD_RETURN, "y"),
            rules.change_entry(PAIR_PM_PA, rules.PRD_RETURN, "z"),  # not a design pair
        ],
        "design_items": [
            {"role_slug": "ux_lead", "kind": "blocking", "step": "Sign in", "text": "dead end"},
            {"role_slug": "ux_lead", "kind": "observation", "step": "Pay", "text": "slow"},
            {"role_slug": "ui_lead", "kind": "blocking", "step": "Cart", "text": "no state"},
        ],
    }
    assert rules.design_effect_by_role(state) == {"ux_lead": 2, "ui_lead": 2}
    assert rules.design_effect_by_role({}) == {}


def test_design_observations_markdown_is_a_table_with_the_cell_escaping_findings_has():
    items = [{"role_slug": "ux_lead", "step": "Pay | Cart", "text": "slow"}]
    rendered = rules.design_observations_markdown(items)
    assert rendered.splitlines()[0] == "| Role | Step | Text |"
    assert "Pay \\| Cart" in rendered


def test_review_kind_is_first_incremental_or_integration():
    # Which review this is (ADR-0016): the integration subtask's is always
    # `integration`; any other is `first` until a return sends it back, then every
    # pass after that is `incremental` (ADR-0015).
    assert rules.review_kind("api", reviewed_before=False) == "first"
    assert rules.review_kind("api", reviewed_before=True) == "incremental"
    assert rules.review_kind(INTEGRATION, reviewed_before=False) == "integration"
    assert rules.review_kind(INTEGRATION, reviewed_before=True) == "integration"


def test_the_verdict_and_the_category_come_from_the_blocking_findings():
    # A review returns only on a blocking finding, and the return takes the category of
    # the first one; anything else approves, with remarks (ADR-0016).
    block = {"severity": "blocking", "category": "spec-behaviour"}
    other = {"severity": "blocking", "category": "standard-seams"}
    note = {"severity": "important", "category": "standard-architecture"}
    assert rules.change_category([]) is None
    assert rules.change_category([note]) is None
    assert rules.change_category([note, block, other]) == "spec-behaviour"


def finding(severity="blocking", evidence="$ pytest\nFAILED", scope="subtask", at="x.py:1"):
    return {
        "location": at,
        "claim": "c",
        "evidence": evidence,
        "severity": severity,
        "scope": scope,
        "category": "spec-behaviour",
    }


def test_a_block_without_backing_is_lowered_not_failed():
    # Filling a field badly must not cost a retry, let alone escalate the task: the
    # system lowers the block and says so (ADR-0016). Without evidence it is an
    # observation; of the plan's scope, the Developer cannot fix it here: important.
    kept = finding(at="a.py:1")
    bare = finding(evidence="  ", at="b.py:2")
    planned = finding(scope="plan", at="c.py:3")
    note = finding("observation", evidence="", at="d.py:4")
    findings, lowered = rules.lower_unbacked_blocks([kept, bare, planned, note])
    assert [f["severity"] for f in findings] == [
        "blocking",
        "observation",
        "important",
        "observation",
    ]
    assert findings[0] is kept and bare["severity"] == "blocking"  # the input is untouched
    assert lowered == [
        "`b.py:2` blocking lowered to observation: no evidence",
        "`c.py:3` blocking lowered to important: scope plan, not fixable in this subtask",
    ]
    assert rules.lower_unbacked_blocks([kept]) == ([kept], [])
    # Both wrong: the lower level wins, since without evidence nothing supports it.
    (both,), _ = rules.lower_unbacked_blocks([finding(evidence="", scope="plan")])
    assert both["severity"] == "observation"


def test_the_system_writes_the_verdict_heading_of_a_review():
    # The verdict is derived, so the reviewer never writes it: its section cannot
    # contradict what the system decided (ADR-0016).
    findings = "### Findings\n\n| blocking | ... |"
    assert rules.review_markdown(None, "all good", findings) == (
        f"### Verdict\n\n**approved**: all good\n\n{findings}"
    )
    assert rules.review_markdown("spec-behaviour", "no test", findings).startswith(
        "### Verdict\n\n**returned** (`spec-behaviour`): no test\n\n### Findings"
    )
    lowered = ["`b.py:2` blocking lowered to observation: no evidence"]
    assert rules.review_markdown(None, "ok", findings, lowered) == (
        "### Verdict\n\n**approved**: ok\n\nLowered by the system:\n\n"
        f"- `b.py:2` blocking lowered to observation: no evidence\n\n{findings}"
    )


def test_review_markdown_lists_the_blocking_rows_the_system_added_after_the_lowered_ones():
    # GH-511: the section names the rows the system wrote that block, so a reader sees
    # why a review with an empty table returned; with none, the output is unchanged.
    findings = "### Findings\n\nNone."
    lowered = ["`b.py:2` blocking lowered to observation: no evidence"]
    added = ["`docs/adr/`: the integrated diff touches none of the plan's required paths"]
    assert rules.review_markdown(None, "ok", findings, lowered, ()) == rules.review_markdown(
        None, "ok", findings, lowered
    )
    assert rules.review_markdown("spec-scope", "r", findings, lowered, added) == (
        "### Verdict\n\n**returned** (`spec-scope`): r\n\nLowered by the system:\n\n"
        f"- {lowered[0]}\n\nBlocking, added by the system:\n\n- {added[0]}\n\n{findings}"
    )
    assert "Blocking, added by the system:" in rules.review_markdown(None, "r", findings, (), added)


def row(severity="blocking", evidence="$ pytest\nFAILED", scope="subtask", at="x.py:1", claim="c"):
    return {**finding(severity, evidence, scope, at), "claim": claim}


@pytest.mark.parametrize(
    ("severity", "scope", "evidence", "category"),
    [
        ("observation", "subtask", "", None),
        ("observation", "outside", "$ x", None),
        ("important", "subtask", "$ x", None),
        ("important", "outside", "$ x", None),
        ("blocking", "outside", "$ x", None),
        ("blocking", "plan", "$ x", None),
        ("blocking", "subtask", "", None),
        ("blocking", "subtask", "$ x", "spec-behaviour"),
    ],
)
def test_only_a_backed_blocking_row_in_scope_counts_as_a_return(
    severity, scope, evidence, category
):
    # GH-511: the verdict derives from `change_category` over the lowered rows; `outside`
    # rows, observations and an `important` never return (ADR-0016, ADR-0053).
    lowered, _ = rules.lower_unbacked_blocks([row(severity, evidence, scope)])
    assert rules.change_category(lowered) == category


def test_the_reason_of_a_return_is_that_of_the_first_blocking_row_whoever_wrote_it():
    mine = row(at="a.py:1", claim="reviewer says")
    theirs = row(at="docs/adr/", claim="system says")
    note = row("observation", at="n.py:2", claim="note")
    assert rules.verdict_reason([mine], [theirs], "why") == "why"
    assert rules.verdict_reason([note], [theirs], "why") == "system says (docs/adr/)"
    assert rules.verdict_reason([], [theirs], "why") == "system says (docs/adr/)"
    assert rules.verdict_reason([note], [row("observation")], "why") == "why"
    assert rules.verdict_reason([], [], "why") == "why"


def test_appended_is_the_tail_a_writer_added_and_never_raises():
    before = [row(at="a.py:1")]
    added = row(at="b.py:2")
    assert rules.appended(before, [*before, added]) == [added]
    assert rules.appended(before, before) == []
    assert rules.appended([], [added]) == [added]
    # A writer that broke the append-only contract: attribution falls back, no raise.
    assert rules.appended(before, [added, *before]) == []
    assert rules.appended(before, []) == []


def test_system_blocking_names_each_blocking_row_by_location_and_claim():
    rows = [
        row(at="docs/adr/", claim="touches none"),
        row("observation", at="CI: e2e", claim="also red on master"),
        row(at="CI: unit", claim="red"),
    ]
    assert rules.system_blocking(rows) == ["`docs/adr/`: touches none", "`CI: unit`: red"]
    assert rules.system_blocking([]) == []


def test_a_return_is_recorded_with_its_category_for_the_history():
    assert rules.change_entry(PAIR, "definition", "no metrics") == {
        "pair": KEY,
        "category": "definition",
        "reason": "no metrics",
    }


# The task cap and the phases (ADR-0004, 2026-10-05 addendum).


def subtasks(*ids):
    return {"subtasks": {sid: {"id": sid, "status": "pending"} for sid in ids}}


def test_the_task_cap_is_the_flat_ceiling_which_an_override_raises_and_never_lowers():
    assert rules.task_cap(250, None) == 250
    assert rules.task_cap(250, 400) == 400
    assert rules.task_cap(250, 120) == 250  # rejected: an override below the ceiling
    assert rules.task_cap(0.7, None) == 0.7


def test_a_cap_escalation_is_recognised_and_proposes_one_more_attempt_cap():
    reason = rules.cap_reached("Developer", 106.27, 100)
    assert reason == "Developer stopped by the task cap: 106.27 of 100.00 USD spent"
    assert rules.stopped_by_cap({"escalated": reason})
    assert not rules.stopped_by_cap({"escalated": "PM hit 2 returns: x"})
    assert rules.suggested_budget({"cost_usd": 106.27}, 10) == 117


def test_spent_by_phase_sums_the_runs_by_section_and_keeps_what_they_miss():
    runs = [
        {"role": "PjM", "section": "PjM", "cost_usd": 0.5},
        {"role": "PM", "section": "PM", "cost_usd": 1.0},
        {"role": "Tech Lead", "section": "Interview: Tech Lead efímero→Tech Lead", "cost_usd": 2},
        {"role": "Tech Lead", "section": "Tech Lead", "cost_usd": 1.0},
        {"role": "Developer", "section": "Developer: api", "cost_usd": 3.0},
        {"role": "Tech Lead", "section": "Tech Lead: review api", "cost_usd": 4.0},
    ]
    assert rules.spent_by_phase({"runs": runs, "cost_usd": 11.5}) == {
        "definition": 1.5,
        "plan": 3.0,
        "development": 3.0,
        "review": 4.0,
    }
    assert rules.spent_by_phase({"runs": runs, "cost_usd": 12.5})["other"] == 1.0


_SPLIT_RUNS = [
    {"role": "PM", "section": "PM", "cost_usd": 1.0},
    {"role": "Tech Writer", "section": "Tech Writer", "cost_usd": 0.5},
    {"role": "QA Performance", "section": "QA Performance", "cost_usd": 0.25},
    {"role": "Tech Lead", "section": "Tech Lead", "cost_usd": 2.0},
    {"role": "Developer", "section": "Developer: api", "cost_usd": 3.0},
    {"role": "Tech Lead", "section": "Tech Lead: review api", "cost_usd": 4.0},
]


def test_spent_split_names_a_half_for_every_phase():
    assert set(rules._SPLIT_OF) == set(rules.PHASES)


def test_spent_split_halves_the_phases_and_keeps_the_residual_apart():
    state = {"runs": _SPLIT_RUNS, "cost_usd": 10.75 + 1.5}
    split = rules.spent_split(state)
    # Tech Writer and QA Performance are not recognised by `phase_of`: they count as definition.
    assert split == {"definition": 1.75 + 2.0, "build": 7.0, "unattributed": 1.5}
    assert sum(split.values()) == pytest.approx(state["cost_usd"])


def test_spent_split_residual_under_the_floor_is_not_shown():
    state = {"runs": _SPLIT_RUNS, "cost_usd": 10.75 + 0.004}
    split = rules.spent_split(state)
    assert split["unattributed"] == 0.0
    assert 0 < state["cost_usd"] - sum(split.values()) < 0.005


def test_spent_split_never_shows_a_negative_unattributed():
    state = {"runs": _SPLIT_RUNS, "cost_usd": 10.0}
    split = rules.spent_split(state)
    assert split["unattributed"] == 0.0
    assert sum(split.values()) > state["cost_usd"]


def test_spent_split_of_a_phase_it_does_not_name_goes_to_unattributed(monkeypatch):
    monkeypatch.setattr(rules, "spent_by_phase", lambda state: {"development": 2.0, "audit": 3.0})
    split = rules.spent_split({})
    assert split == {"definition": 0.0, "build": 2.0, "unattributed": 3.0}


def test_spent_split_line_has_one_text_in_both_modes():
    split: rules.SpentSplit = {"definition": 3.754, "build": 7.0, "unattributed": 1.5}
    assert (
        rules.spent_split_line(split)
        == "definition >= 3.75 USD · build >= 7.00 USD · unattributed 1.50 USD"
    )
    assert rules.spent_split_line(split, build_in_parts=True) == (
        "definition >= 3.75 USD · build: in the parts · unattributed 1.50 USD"
    )


def test_run_ended_is_true_only_for_ready_for_review_discarded_split_and_tracker_only():
    ended = {"ready_for_review", "discarded", "split", "tracker_only", "evaluated", "rerooted"}
    for status in get_args(task.Status):
        assert rules.run_ended(status) is (status in ended)


def test_finished_ends_a_rerooted_task_and_its_run_is_over():
    at = "2026-12-29T10:00:00+00:00"
    assert rules.finished("rerooted", at) == {"status": "rerooted", "finished_at": at}
    assert rules.run_ended("rerooted") is True


# Pause and resume (ADR-0003, addendum).


def run(role, section=None):
    return {"role": role, "section": section or role, "cost_usd": 0.1}


def test_the_status_before_the_escalation_is_derived_from_the_definition_runs():
    interview = run("PM", "Interview: Product Analyst→PM")
    assert rules.resumed_status({"runs": [run("PjM"), interview]}) == "open"
    assert rules.resumed_status({"runs": [run("Product Analyst")]}) == "defined"
    returned = {"runs": [run("Product Analyst"), run("PM")], "change_history": [DEF]}
    assert rules.resumed_status(returned) == "returned"
    approved = {"runs": [run("Product Analyst"), run("PM")]}
    assert rules.resumed_status(approved) == "definition_ready"
    # The last return, at the limit, is not counted, but the reason says it happened.
    at_limit = {**approved, "escalated": rules.limit_reached(PAIR, 2, "gap", rows=())}
    assert rules.resumed_status(at_limit) == "returned"
    # The same, with the class a fresh escalation now carries alongside the text.
    assert rules.resumed_status({**at_limit, "escalation_class": "returns"}) == "returned"
    # A document from before the history has only the counter.
    assert rules.resumed_status({**approved, "changes_requested": {KEY: 1}}) == "returned"
    assert rules.resumed_status(subtasks("api")) == "planned"
    assert rules.resumed_status({"subtasks": {"api": {"status": "delivered"}}}) == "developing"
    # A discard is an end: its runs (a diagnosis, PM's ruling) do not make it a
    # definition ready to plan.
    discarded = {**approved, "status": "discarded", "type": "bug"}
    assert rules.resumed_status(discarded) == "discarded"
    assert rules.resume_target({**discarded, **rules.resumed(discarded, None, at=_STAMP)}) is None


def test_resuming_clears_the_escalation_resets_the_pair_and_keeps_the_decision():
    state = {
        "status": "waiting_on_human",
        "escalated": "Tech Lead→Developer:api hit 2 returns: still",
        "escalation_class": "returns",
        "questions_for_human": ["Which currency?"],
        "subtasks": {"api": {"id": "api", "status": "returned"}},
    }
    patch = rules.resumed(state, "  Keep USD.\n\n## Why\n\nAudits.  ", at=_STAMP)
    assert patch["escalated"] is None and patch["status"] == "developing"
    assert patch["escalation_class"] is None
    assert patch["questions_for_human"] == []
    assert patch["changes_requested"] == {"Tech Lead→Developer:api": 0}
    assert patch["sections"]["Human"] == (
        "### Decision 1\n\nEscalated: Tech Lead→Developer:api hit 2 returns: still\n\n"
        "**Questions this answers:**\n\n1. Which currency?\n\n"
        "Keep USD.\n\n### Why\n\nAudits."
    )
    again = rules.human_section({"sections": {"Human": patch["sections"]["Human"]}}, "x", "Go")
    assert again.startswith("### Decision 1") and again.endswith(
        "### Decision 2\n\nEscalated: x\n\nGo"
    )
    assert "changes_requested" not in rules.resumed(
        {"escalated": "PjM stopped by the task cap: 1 of 1"}, None, at=_STAMP
    )
    assert "sections" not in rules.resumed({}, "   ", at=_STAMP)


def test_human_section_with_no_questions_is_byte_identical_to_today():
    """The proof nothing observable changed for the ordinary case: a cap escalation and
    a pair-limit escalation never carry `questions_for_human`, so their `## Human` text
    must render exactly as it did before this subtask."""
    state = {"sections": {"Human": "### Decision 1\n\nEscalated: x\n\nGo"}}
    assert rules.human_section(state, "y", "  Do it.  ") == (
        "### Decision 1\n\nEscalated: x\n\nGo\n\n### Decision 2\n\nEscalated: y\n\nDo it."
    )
    assert rules.human_section({}, None, "Do it.") == "### Decision 1\n\nDo it."
    assert rules.human_section({"questions_for_human": []}, None, "Do it.") == (
        "### Decision 1\n\nDo it."
    )


def test_human_section_pairs_each_question_with_the_decision():
    state = {"questions_for_human": ["Which currency?", "Which cap?"]}
    text = rules.human_section(state, "x", "Keep USD.")
    assert text == (
        "### Decision 1\n\nEscalated: x\n\n"
        "**Questions this answers:**\n\n1. Which currency?\n2. Which cap?\n\n"
        "Keep USD."
    )


def test_human_section_demotes_a_question_that_carries_a_heading():
    """A question is system-authored text, rendered through the same `demote()` the
    decision goes through: a `##` line embedded in one, at column 0, must not open a
    section of its own."""
    state = {"questions_for_human": ["Which currency?\n## Follow-up"]}
    text = rules.human_section(state, None, "Go")
    assert "\n### Follow-up" in text
    assert "\n## Follow-up" not in text


def test_human_section_demotes_a_question_that_opens_a_line_with_a_decision_heading():
    """The one shape whose neutralisation actually depends on `demote()` reaching the
    decision count: a question whose second line begins, at column 0, with the literal
    `### Decision `. A quote mid-sentence (below) is already harmless to the
    line-anchored regex without `demote()`'s help; this shape is not — undemoted, it
    would read as a heading of its own and would inflate the next count."""
    state = {"questions_for_human": ["Which cap?\n### Decision 9: already answered?"]}
    text = rules.human_section(state, None, "Go")
    assert "\n#### Decision 9: already answered?" in text
    assert "\n### Decision 9: already answered?" not in text
    again = rules.human_section({"sections": {"Human": text}}, None, "Next")
    assert again.endswith("### Decision 2\n\nNext")


def test_human_section_counts_decisions_with_a_line_anchored_match():
    """A decision (or a question) that merely quotes the literal `### Decision ` inside
    a sentence must not shift the numbering: only a heading at column 0 counts."""
    previous = '### Decision 1\n\nEscalated: x\n\nSee also "### Decision " above.'
    text = rules.human_section({"sections": {"Human": previous}}, None, "Go")
    assert text.endswith("### Decision 2\n\nGo")


def test_human_section_round_trips_through_the_document():
    """Not just a raw-string assertion: a paired-questions decision goes through
    `document.render` and back through `document.parse` and comes back whole, proving
    against the real parser — not a substring check — that the questions block opens no
    section of its own and that a quoted `### Decision ` inside one is not read as a
    heading either."""
    questions = [
        "Which currency?\n## Follow-up",
        'Was it: "### Decision " already answered?',
    ]
    text = rules.human_section({"questions_for_human": questions}, "x", "Keep USD.")

    document_state = {
        "id": "T-1",
        "title": "Pick a currency",
        "description": "Users want a default currency.",
        "sections": {document.HUMAN: text},
    }
    raw = document.render(document_state)
    parsed = document.parse(raw)

    # No stray `##` section: the embedded heading line was demoted before it ever
    # reached the parser, and the quoted "### Decision " never was one.
    assert set(parsed["sections"]) == {document.HUMAN}
    roundtripped = parsed["sections"][document.HUMAN]
    assert roundtripped == text.strip()
    assert "1. Which currency?" in roundtripped
    assert "### Follow-up" in roundtripped
    assert '"### Decision " already answered?' in roundtripped

    # The round-tripped text still counts as exactly one decision: the quoted literal
    # inside it is not mistaken for a second heading by `human_section` either.
    again = rules.human_section({"sections": {document.HUMAN: roundtripped}}, None, "Next")
    assert again.endswith("### Decision 2\n\nNext")


def test_resuming_leaves_the_proposed_invariants_untouched():
    # A resume is not a fresh interview: what the ephemeral proposed across the whole
    # interview (issue #42) survives a resume exactly as it was, for the next retake to
    # seed from; `resumed` never mentions the key, so `apply` keeps it as is.
    assert "proposed_invariants" not in rules.resumed(
        {"proposed_invariants": ["Do X."]}, None, at=_STAMP
    )


def test_resuming_leaves_the_integration_to_the_fan_in():
    """Only the fan-in knows what its merges could not settle, so only it may add the
    integration; a resume just points the task at it."""
    state = {"subtasks": {"api": {"status": "approved"}, "domain": {"status": "approved"}}}
    patch = rules.resumed(state, None, at=_STAMP)
    assert "subtasks" not in patch
    assert rules.resume_target(task.apply(state, patch)) == "integrate"


def test_the_resume_target_follows_the_state():
    assert rules.resume_target({"escalated": "x", "status": "defined"}) is None
    assert rules.resume_target({"status": "open"}) == "classify"
    assert rules.resume_target({"status": "open", "type": "feature"}) == "define"
    # A bug paused in its diagnosis goes back to it (issue #65); a platform enhancement
    # paused in the solution interview with no plan yet goes back to the plan, not to a
    # definition it never had (issue #46).
    assert rules.resume_target({"status": "open", "type": "bug"}) == "diagnose"
    assert rules.resume_target({"status": "open", "type": "platform_enhancement"}) == "plan"
    assert rules.resume_target({"status": "defined"}) == "validate"
    assert rules.resume_target({"status": "returned"}) == "define"
    assert rules.resume_target({"status": "returned", "type": "bug"}) == "diagnose"
    assert rules.resume_target({"status": "definition_ready"}) == "plan"
    # Discarded is an end, like a pull request: nothing left to run.
    assert rules.resume_target({"status": "discarded", "type": "bug"}) is None
    # With a plan every road goes through the fan-in, which decides the wave itself.
    both = {"api": {"status": "delivered"}, "domain": {"status": "pending"}}
    assert rules.resume_target({"subtasks": both}) == "integrate"
    assert rules.resume_target({"subtasks": {"api": {"status": "returned"}}}) == "integrate"
    assert rules.resume_target({"subtasks": {"api": {"status": "approved"}}}) == "integrate"
    assert rules.resume_target({"pull_request": "u", "subtasks": both}) is None


def test_the_fan_in_dispatches_a_delivery_before_it_is_built_again():
    """A delivery the review never reached is reviewed, not built twice: where a run the
    cap stopped between the two resumes."""
    both = {"api": {"status": "delivered"}, "domain": {"status": "pending"}}
    assert rules.dispatched_subtasks({"subtasks": both}) == ["domain", "api"]
    assert rules.pipeline_entry({"subtasks": both, "subtask_id": "api"}) == "review"
    assert rules.pipeline_entry({"subtasks": both, "subtask_id": "domain"}) == "develop"


def test_a_plan_that_cannot_move_has_nothing_to_resume_into():
    """Nothing to dispatch and not everything approved: a `depends_on` on a subtask that
    does not exist, or a cycle. The caller says so instead of taking the task out of the
    queue, announcing a resume and running nothing."""
    stuck = {"api": {"status": "pending", "depends_on": ["ghost"]}}
    assert rules.dispatched_subtasks({"subtasks": stuck}) == []
    assert rules.resume_target({"subtasks": stuck}) is None
    cycle = {
        "a": {"status": "pending", "depends_on": ["b"]},
        "b": {"status": "pending", "depends_on": ["a"]},
    }
    assert rules.resume_target({"subtasks": cycle}) is None


def test_a_dependency_that_does_not_merge_escalates_before_the_developer_costs_anything():
    patch = rules.unmergeable("api", "domain", "CONFLICT (content): x.py")
    assert patch["status"] == "waiting_on_human"
    # No role ran, so nothing seeded `current_role`: without this the human reads the
    # name of whoever wrote last.
    assert patch["current_role"] == "Developer"
    assert "subtask 'api' cannot start on 'domain'" in patch["escalated"]
    assert "CONFLICT (content): x.py" in patch["escalated"]
    # An answer alone fixes nothing here, so the escalation says what to do instead.
    assert "by hand" in patch["escalated"]
    assert patch["escalation_class"] == "unmergeable"


def test_conflict_markers_are_found_only_at_the_start_of_a_line():
    assert rules.has_conflict_markers("<<<<<<< HEAD\nours\n=======\ntheirs\n>>>>>>> dep\n")
    assert rules.has_conflict_markers("before\n=======\nafter\n")
    assert not rules.has_conflict_markers("no markers here\njust text\n")
    # A marker inside a line, not at its start, is prose (a comment about the format,
    # a shell one-liner), never the leftover git wrote.
    assert not rules.has_conflict_markers("the docs show `<<<<<<< HEAD` as an example\n")


def test_dependency_before_decides_from_the_state_alone_with_no_git():
    contained = task.DependencyState(contained=True, merge_in_progress=False, marked_paths=())
    assert rules.dependency_before(contained) == "skip"
    # A merge in progress wins even when the branch also reads as contained: nothing
    # here calls `merge_keeping_conflicts` on top of an unfinished merge, whatever else
    # is true (this is the resume case: a human's partial fix, or this run's own
    # earlier attempt left the checkout mid-merge).
    resumed = task.DependencyState(contained=True, merge_in_progress=True, marked_paths=("x.py",))
    assert rules.dependency_before(resumed) == "hand_over"
    fresh = task.DependencyState(contained=False, merge_in_progress=False, marked_paths=())
    assert rules.dependency_before(fresh) == "attempt"


def test_dependency_after_attempt_tells_clean_from_conflicted_from_unmergeable():
    clean = task.MergeOutcome(reason=None)
    assert rules.dependency_after_attempt(clean) == "clean"
    conflicted = task.MergeOutcome(reason="CONFLICT (content): x.py", conflicted_paths=("x.py",))
    assert rules.dependency_after_attempt(conflicted) == "hand_over"
    # Refused with nothing for a Developer to resolve (unknown branch, dirty tree, a
    # git error): no conflicted paths at all, so paying an attempt would discover
    # nothing new.
    refused = task.MergeOutcome(reason="fatal: not something we can merge")
    assert rules.dependency_after_attempt(refused) == "unmergeable"


def test_dependency_delivered_needs_ancestry_no_merge_and_no_leftover_markers():
    clean = task.DependencyState(contained=True, merge_in_progress=False, marked_paths=())
    assert rules.dependency_delivered(clean)
    not_landed = task.DependencyState(contained=False, merge_in_progress=False, marked_paths=())
    assert not rules.dependency_delivered(not_landed)
    mid_merge = task.DependencyState(contained=True, merge_in_progress=True, marked_paths=())
    assert not rules.dependency_delivered(mid_merge)
    # Ancestry holds (a `git add` past the marker, then a commit) but the marker is
    # still in the file's own content: not a resolution, whatever git's index says.
    staged_marker = task.DependencyState(
        contained=True, merge_in_progress=False, marked_paths=("x.py",)
    )
    assert not rules.dependency_delivered(staged_marker)


def test_dependency_unresolved_reason_names_which_fact_is_still_unsettled():
    mid_merge = task.DependencyState(contained=False, merge_in_progress=True, marked_paths=())
    assert "in progress" in rules.dependency_unresolved_reason(mid_merge)
    marked = task.DependencyState(contained=True, merge_in_progress=False, marked_paths=("x.py",))
    reason = rules.dependency_unresolved_reason(marked)
    assert "x.py" in reason and "marker" in reason
    missing = task.DependencyState(contained=False, merge_in_progress=False, marked_paths=())
    assert "not" in rules.dependency_unresolved_reason(missing)


def test_merge_notice_names_the_paths_and_forbids_whole_side_strategies():
    notice = rules.merge_notice("domain", "agentic/GH-1.domain", ["pyproject.toml", "x.py"])
    assert "agentic/GH-1.domain" in notice and "domain" in notice
    assert "`pyproject.toml`" in notice and "`x.py`" in notice
    assert "git restore --ours" in notice and "git restore --theirs" in notice
    assert "git checkout --theirs" in notice  # named as denied, never told to widen it
    assert "-s ours" in notice and "-X ours" in notice and "-X theirs" in notice
    assert "checks" in notice and "commit" in notice
    assert "section" in notice  # the conflicted paths and the diff land there


def test_merge_notice_gains_the_docs_conflict_line_only_when_the_product_declares_docs():
    args = ("domain", "agentic/GH-1.domain", ["docs/architecture/generated/a.md"])
    bare = rules.merge_notice(*args)
    assert rules.merge_notice(*args, None) == bare
    docs = Docs("make docs", ("docs/architecture/generated/**",))
    declared = rules.merge_notice(*args, docs)
    assert declared == bare + conflict_line(docs)
    assert "make docs" in declared and "do not merge them by hand" in declared


def test_resumed_after_unmergeable_says_why_and_what_may_already_be_done():
    state = {
        "subtasks": {"api": {"conflicted_paths": ["pyproject.toml"]}},
    }
    text = rules.resumed_after_unmergeable(state, "api", "agentic/GH-1.api", "abc123")
    assert "agentic/GH-1.api" in text and "abc123" in text
    assert "pyproject.toml" in text
    assert "human" in text
    assert "do not go looking for work to redo" in text.lower() or "redo" in text


def test_a_setup_step_that_fails_escalates_with_its_own_class():
    from agentic.core.process.domain.roles import DEVELOPER

    patch = rules.setup_unprepared(DEVELOPER, "agentic/GH-1.api", "deps", "uv sync", "boom")
    assert patch["status"] == "waiting_on_human" and patch["current_role"] == "Developer"
    assert "setup step 'deps' failed on 'agentic/GH-1.api'" in patch["escalated"]
    assert "uv sync" in patch["escalated"] and "boom" in patch["escalated"]
    assert patch["escalation_class"] == "setup"


# The findings table (issue #42).


def found(claim="double count", severity="blocking", scope="subtask", evidence="$ pytest\nF"):
    return {
        "location": "x.py:1",
        "claim": claim,
        "evidence": evidence,
        "severity": severity,
        "scope": scope,
        "category": "spec-behaviour",
    }


def test_a_finding_nobody_can_check_is_dismissed_on_the_spot():
    """An observation with no evidence is either the reviewer's hunch or a blocking the
    system lowered for having none. Neither is a live objection for the next role."""
    records = rules.finding_records(
        "api", 1, [found(), found(claim="maybe", severity="observation", evidence="  ")]
    )
    assert [r["status"] for r in records] == ["open", "dismissed"]
    # No evidence on the record: it is the command and its output, it already lives in
    # the review's section, and a copy per finding per pass only grows the document.
    assert records[0] == {
        "subtask": "api",
        "version": 1,
        "location": "x.py:1",
        "claim": "double count",
        "severity": "blocking",
        "scope": "subtask",
        "category": "spec-behaviour",
        "status": "open",
    }


MARKER = {"question": "which one?", "options": ["a", "b"], "cites": ["invariant:1"]}


def test_a_marked_finding_records_that_it_needs_the_owner_and_nothing_of_the_marker():
    (plain,) = rules.finding_records("api", 1, [found()])
    (marked,) = rules.finding_records("api", 1, [{**found(), "needs_owner": MARKER}])

    assert marked == {**plain, "needs_owner": True}


def test_an_unmarked_finding_records_no_needs_owner_key():
    (absent,) = rules.finding_records("api", 1, [found()])
    (none,) = rules.finding_records("api", 1, [{**found(), "needs_owner": None}])

    assert none == absent
    assert "needs_owner" not in none


def marked_records(subtask="api", version=1, **more):
    return rules.finding_records(subtask, version, [{**found(**more), "needs_owner": MARKER}])


def test_a_row_is_marked_when_a_later_open_record_of_it_is():
    state = {"findings": [*rules.finding_records("api", 1, [found()]), *marked_records("domain")]}

    (row,) = rules.findings_rows(state)

    assert row["needs_owner"] is True
    assert row["status"] == "open"


def test_a_row_loses_the_mark_a_clean_restart_discarded():
    state = {
        "findings": [*marked_records(), *rules.finding_records("api", 2, [found()])],
        "restart_settled": [{"subtask": "api", "version": 2, "reason": "restarted"}],
    }

    (row,) = rules.findings_rows(state)

    assert row == rules.finding_records("api", 1, [found()])[0]


def test_a_closed_row_carries_no_mark():
    state = {"findings": marked_records(), "settled_findings": ["x.py:1"]}

    (row,) = rules.findings_rows(state)

    assert (row["status"], "needs_owner" in row) == ("fixed", False)


def test_a_row_first_raised_as_dismissed_carries_no_mark():
    state = {
        "findings": [
            *marked_records(severity="observation", evidence=""),
            *marked_records("domain"),
        ]
    }

    (row,) = rules.findings_rows(state)

    assert (row["status"], "needs_owner" in row) == ("dismissed", False)


def test_unmarked_records_fold_to_the_same_rows_as_before():
    first = rules.finding_records("api", 1, [found()])
    state = {"findings": [*first, *rules.finding_records("api", 2, [found()])]}

    assert rules.findings_rows(state) == first


def test_the_first_verdict_on_a_finding_is_the_one_that_stands():
    """Same location and same claim is one row. A later review raising what an earlier
    one dismissed does not reopen the argument, whichever subtask raises it."""
    state = {
        "findings": [
            *rules.finding_records("api", 1, [found(severity="observation", evidence="")]),
            *rules.finding_records("domain", 1, [found()]),
        ]
    }
    (row,) = rules.findings_rows(state)
    # One row, and it names every subtask that raised it: the prompts route on that
    # column ("a row about another subtask" vs "a row about yours").
    assert (row["status"], row["subtask"]) == ("dismissed", "api, domain")
    assert rules.open_findings(state) == []


def test_the_same_objection_written_twice_is_one_row():
    """Two reviewer runs do not write the same string. A trailing space or a capital must
    not split the row the whole feature exists to collapse."""
    state = {
        "findings": [
            *rules.finding_records("api", 1, [found()]),
            *rules.finding_records(
                "domain", 1, [{**found(), "location": "x.py:1 ", "claim": "Double  count"}]
            ),
        ]
    }
    (row,) = rules.findings_rows(state)
    assert row["subtask"] == "api, domain"


def test_only_a_reviewer_saying_so_closes_a_row():
    """A pass that stops mentioning a row usually means it did not look: every pass after
    the first is incremental and is told not to re-read what it approved (ADR-0015).
    Closing on silence would make the first return of a subtask wipe its carried remarks,
    which is the exact class of thing issue #17 is about."""
    silent = {
        "findings": [
            *rules.finding_records("api", 1, [found()]),
            *rules.finding_records("api", 2, [found(claim="something else")]),
        ]
    }
    rows = {row["claim"]: row["status"] for row in rules.findings_rows(silent)}
    assert rows == {"double count": "open", "something else": "open"}

    said = {**silent, "settled_findings": ["x.py:1"]}
    assert {row["status"] for row in rules.findings_rows(said)} == {"fixed"}


def test_the_integration_review_can_close_what_a_subtask_review_could_not():
    """A `plan` row is by definition something no single Developer could fix, so the
    subtask that raised it is never reviewed again. The integration review reads the
    whole branch and is the one that settles it."""
    raised = rules.finding_records("api", 1, [found(scope="plan", severity="important")])
    state = {"findings": raised, "settled_findings": []}
    assert rules.open_findings(state)
    state["settled_findings"] = ["x.py:1"]
    assert rules.open_findings(state) == []


def test_what_the_roles_read_is_the_open_rows_with_the_plan_ones_first():
    """The plan-scoped ones lead: no single Developer can fix one, so they are what the
    next wave and the integrator have to act on. Within a scope, worst first."""
    state = {
        "findings": [
            *rules.finding_records("api", 1, [found(claim="a", severity="important")]),
            *rules.finding_records("api", 1, [found(claim="b")]),
            *rules.finding_records(
                "domain", 1, [found(claim="c", severity="important", scope="plan")]
            ),
            *rules.finding_records("domain", 1, [found(claim="d", severity="observation")]),
        ]
    }
    assert [row["claim"] for row in rules.open_findings(state)] == ["c", "b", "a", "d"]

    table = rules.findings_section(state)[FINDINGS]
    # No status column: every row here is open, and a cell that always says the same
    # thing is context three roles pay for and nobody reads.
    assert table.startswith("| Severity | Scope | Category | Subtask | Location | Claim |")
    assert "| important | plan | spec-behaviour | domain | `x.py:1` | c |" in table
    assert rules.findings_section({})[FINDINGS] == "None open."


def test_a_claim_with_a_pipe_or_a_newline_does_not_break_the_table():
    state = {"findings": rules.finding_records("api", 1, [found(claim="a | b\nand c")])}
    (line,) = rules.findings_section(state)[FINDINGS].splitlines()[2:]
    assert line.endswith(r"| a \| b and c |")


def test_the_integration_runs_a_developer_only_when_there_is_something_to_do():
    """The system merges each approved subtask as it is approved, so joining them is not
    a role's job any more. The integration review of the whole branch always is."""
    plain = rules.integration_subtask()
    assert plain["status"] == "delivered" and plain["conflicts"] == []
    assert rules.integration_subtask(conflicts=["agentic/GH-1.api"])["status"] == "pending"
    declared = rules.integration_subtask("Wire the two ends.")
    assert declared["status"] == "pending" and "Wire the two ends." in declared["brief"]
    both = rules.integration_subtask("Wire it.", ["agentic/GH-1.api"])
    assert "Wire it." in both["brief"] and "`agentic/GH-1.api`" in both["brief"]


def test_the_invariants_reach_a_prompt_as_a_list():
    state = {"invariants": ["fold duplicates", "no relative imports"]}
    # Numbered, in the order the state holds them: the coverage map refers to them as
    # `invariant N` (GH-174), and every reader numbers them through this one renderer.
    assert rules.invariants_markdown(state) == "1. fold duplicates\n2. no relative imports"
    assert rules.invariants_markdown({}) == "- none"
    assert rules.invariants_markdown({"invariants": []}) == "- none"


def _returned_state(**more) -> dict:
    return {
        "subtasks": {"api": {"status": "returned", "reason": "half the brief"}},
        "sections": {"Review of api": "Missing the docs."},
        **more,
    }


def test_the_returned_delta_asks_for_the_whole_map_again_only_with_invariants():
    plain = rules.returned_developer_delta(_returned_state(), "api", "agentic/GH-1.api", "abc")
    empty = rules.returned_developer_delta(
        _returned_state(invariants=[]), "api", "agentic/GH-1.api", "abc"
    )
    assert plain == empty
    assert "coverage map" not in plain
    with_invariants = rules.returned_developer_delta(
        _returned_state(invariants=["fold duplicates"]), "api", "agentic/GH-1.api", "abc"
    )
    assert with_invariants.startswith(plain)
    tail = with_invariants[len(plain) :]
    assert "coverage map" in tail and "current head" in tail and "full" in tail


def test_an_integration_with_nothing_to_do_enters_at_its_review():
    """`delivered` is not a lie: the fan-in delivered it, merge by merge. What matters is
    that the pipeline sends it to `review` and no integrator is paid for a merge already
    done. A conflict, or work the plan declared, sends it to `develop` instead."""
    plain = {INTEGRATION: rules.integration_subtask()}
    assert rules.dispatched_subtasks({"subtasks": plain}) == [INTEGRATION]
    assert rules.pipeline_entry({"subtasks": plain, "subtask_id": INTEGRATION}) == "review"

    work = {INTEGRATION: rules.integration_subtask(conflicts=["agentic/GH-1.api"])}
    assert rules.pipeline_entry({"subtasks": work, "subtask_id": INTEGRATION}) == "develop"


def test_a_returned_integration_stops_saying_there_was_nothing_to_do():
    """The review sent it back, so an integrator runs. A brief still reading "everything
    is already merged" contradicts why it was woken up."""
    nothing = rules.integration_subtask()
    assert "already on the task branch" in nothing["brief"]
    now = rules.integration_work("Wire the two ends.", ["agentic/GH-1.api"])
    assert "Wire the two ends." in now["brief"] and "`agentic/GH-1.api`" in now["brief"]
    assert now["conflicts"] == ["agentic/GH-1.api"]


# The motive of a failed attempt (issue #66, `docs/product/role-failures.md`): a report
# never yields an empty diagnostic, and `success` never names a cause.

LIMIT_PROSE = "API Error: You've hit your session limit · resets 11:20pm"


def test_failure_motive_leads_with_the_result_prose_and_names_neither_success_nor_empty():
    # The 2026-09-17 incident: `subtype="success"`, `errors=[]`, the limit in `result`.
    report = rules.ReportedFailure(subtype="success", errors=(), result=LIMIT_PROSE)
    motive = rules.failure_motive(report)
    assert LIMIT_PROSE in motive
    assert "success" not in motive
    assert motive.strip() and not motive.rstrip().endswith(":")


def test_failure_motive_falls_back_to_the_errors_when_there_is_no_result():
    report = rules.ReportedFailure(subtype="error", errors=("boom", " also this "))
    assert rules.failure_motive(report) == "boom; also this (subtype=error)"


def test_failure_motive_drops_an_errors_entry_that_repeats_the_result_prose():
    report = rules.ReportedFailure(result="API Error: boom", errors=("API Error: boom", "extra"))
    assert rules.failure_motive(report) == "API Error: boom; extra"


def test_failure_motive_a_whitespace_only_result_falls_back_to_errors():
    report = rules.ReportedFailure(result="   ", errors=("real cause",))
    assert rules.failure_motive(report) == "real cause"


def test_failure_motive_appends_metadata_in_order():
    report = rules.ReportedFailure(
        subtype="error_during_execution",
        result="broke",
        terminal_reason="api_error",
        api_error_status=529,
        exit_code=1,
    )
    assert rules.failure_motive(report) == (
        "broke (subtype=error_during_execution, terminal reason: api_error, HTTP 529, exit code 1)"
    )


def test_failure_motive_tier_two_names_the_metadata_when_there_is_no_cause():
    report = rules.ReportedFailure(terminal_reason="api_error", api_error_status=529)
    assert (
        rules.failure_motive(report)
        == "the SDK reported no message (terminal reason: api_error, HTTP 529)"
    )


def test_failure_motive_tier_three_names_the_exit_code_when_that_is_all_there_is():
    with_code = rules.ReportedFailure(exit_code=1)
    assert rules.failure_motive(with_code) == "the SDK ended with exit code 1 and reported no cause"
    # The `ResultMessage` site structurally carries none: no formatted `None`.
    without_code = rules.ReportedFailure()
    assert rules.failure_motive(without_code) == "the SDK reported no cause and no exit code"


def test_max_turns_motive_is_bare_when_the_sdk_reports_nothing_beyond_the_subtype():
    # `subtype` is always `error_max_turns` here — that is how the runner knows to call
    # this — so repeating it would be the same tautology issue #66 fixed for a
    # different field (issues #69, #81): tier 3 of the definition, the fixed sentence
    # standing alone, not "max_turns (N) exhausted...: the SDK reported no cause...".
    report = rules.ReportedFailure(subtype="error_max_turns")
    assert rules.max_turns_motive(30, report) == "max_turns (30) exhausted without a result"


def test_max_turns_motive_carries_the_sdks_prose():
    report = rules.ReportedFailure(subtype="error_max_turns", result="wrote a heredoc; denied")
    assert rules.max_turns_motive(30, report) == (
        "max_turns (30) exhausted without a result: wrote a heredoc; denied"
    )


# `failure_reason` (ADR-0029): pins the pair `(failure_reason(report), failure_motive(report))`
# from one `ReportedFailure` per real payload, read verbatim from the task document's own
# request and from ADR-0029 itself -- `.agentic/tasks/` is untracked in this checkout
# (ADR-0020), so GH-31's and GH-73's log lines come from the original request quoted in this
# task's document, and GH-32's from ADR-0029's own "El clasificador es una función pura del
# dominio" section. `error_max_budget_usd` is the shape `test_runner.py:220` and `:514` raise.


def test_failure_reason_gh31_session_limit_429_is_account_limit():
    # `~/.agentic-runs/GH-31-20260921-172042.log`: "You've hit your session limit ·
    # resets 7:30pm ... (terminal reason: api_error, HTTP 429, exit code 1)". The
    # population `_metadata_core` reports no subtype for is `subtype="success"`
    # (ADR-0029): omitted from the motive's metadata, never a `subtype` clause match.
    report = rules.ReportedFailure(
        subtype="success",
        result="You've hit your session limit · resets 7:30pm",
        terminal_reason="api_error",
        api_error_status=429,
        exit_code=1,
    )
    assert rules.failure_reason(report) == "account_limit"
    assert rules.failure_motive(report) == (
        "You've hit your session limit · resets 7:30pm "
        "(terminal reason: api_error, HTTP 429, exit code 1)"
    )


def test_failure_reason_gh73_529_overloaded_is_upstream():
    # `~/.agentic-runs/GH-73-resume-20260921-220410.log`: "API Error: 529 Overloaded
    # ... (terminal reason: api_error, HTTP 529, exit code 1)".
    report = rules.ReportedFailure(
        subtype="success",
        result="API Error: 529 Overloaded",
        terminal_reason="api_error",
        api_error_status=529,
        exit_code=1,
    )
    assert rules.failure_reason(report) == "upstream"
    assert rules.failure_motive(report) == (
        "API Error: 529 Overloaded (terminal reason: api_error, HTTP 529, exit code 1)"
    )


def test_failure_reason_gh32_structured_output_exhaustion_is_schema():
    # ADR-0029: "Failed to provide valid structured output after 5 attempts
    # (subtype=error_max_structured_output_retries, terminal reason:
    # structured_output_retry_exhausted, exit code 1)" -- a relabelling of what the
    # glossary's Fallo de rol already names, not a new value (`reason` was `sdk`).
    report = rules.ReportedFailure(
        subtype="error_max_structured_output_retries",
        result="Failed to provide valid structured output after 5 attempts",
        terminal_reason="structured_output_retry_exhausted",
        exit_code=1,
    )
    assert rules.failure_reason(report) == "schema"
    assert rules.failure_motive(report) == (
        "Failed to provide valid structured output after 5 attempts "
        "(subtype=error_max_structured_output_retries, "
        "terminal reason: structured_output_retry_exhausted, exit code 1)"
    )


def test_failure_reason_error_max_budget_usd_is_limit():
    # `test_runner.py:220` and `:514`: the two byte-identical assertions this task must
    # not touch. Pinned here too, off the same `ReportedFailure` shape.
    report = rules.ReportedFailure(subtype="error_max_budget_usd", errors=("over budget",))
    assert rules.failure_reason(report) == "limit"
    assert rules.failure_motive(report) == "over budget (subtype=error_max_budget_usd)"


def test_failure_reason_rejects_limit_worded_prose_with_no_status_as_sdk():
    # The account_limit clause reads `api_error_status`, never prose: the same words
    # with no status attached must not classify as a limit.
    report = rules.ReportedFailure(subtype="success", result=LIMIT_PROSE)
    assert rules.failure_reason(report) == "sdk"


def test_failure_reason_rejects_499_as_sdk():
    report = rules.ReportedFailure(api_error_status=499)
    assert rules.failure_reason(report) == "sdk"


def test_failure_reason_rejects_600_as_sdk():
    report = rules.ReportedFailure(api_error_status=600)
    assert rules.failure_reason(report) == "sdk"


def test_failure_reason_null_subtype_with_429_is_account_limit():
    # The latent break ADR-0029 names: `subtype=None` used to raise `TypeError` inside
    # `except ResultError`. `report.subtype or ""` -- the `ResultMessage` site's own
    # guard, verbatim -- makes this classify instead.
    report = rules.ReportedFailure(subtype=None, api_error_status=429)
    assert rules.failure_reason(report) == "account_limit"


def test_failure_reason_null_subtype_with_nothing_is_sdk():
    report = rules.ReportedFailure(subtype=None)
    assert rules.failure_reason(report) == "sdk"


def test_failure_reason_budget_subtype_wins_over_upstream_status():
    # Pins the precedence instead of leaving it a docstring claim: a 529 report that
    # also carries a budget subtype is still `limit`, first.
    report = rules.ReportedFailure(subtype="error_max_budget_usd", api_error_status=529)
    assert rules.failure_reason(report) == "limit"


def test_failure_reason_gh19_api_error_with_no_status_is_network():
    # apostrophe GH-19: "API Error: Can't reach the API server -- check your internet
    # or DNS (EAI_AGAIN)", a `ResultError` with no HTTP status to read at all (issue
    # #137). Never read from the prose: only `terminal_reason` and the absent status.
    report = rules.ReportedFailure(
        subtype="success",
        result="API Error: Can't reach the API server — check your internet or DNS (EAI_AGAIN)",
        terminal_reason="api_error",
        exit_code=1,
    )
    assert rules.failure_reason(report) == "network"


def test_failure_reason_api_error_with_a_status_is_not_network():
    # The declared seam's rejected input: the same `terminal_reason="api_error"` the
    # network clause looks at, but with a status present, must still read as whatever
    # status clause matches -- never fall through to `network`.
    report = rules.ReportedFailure(terminal_reason="api_error", api_error_status=429)
    assert rules.failure_reason(report) == "account_limit"


def test_max_turns_motive_carries_metadata_when_there_is_no_prose():
    report = rules.ReportedFailure(subtype="error_max_turns", terminal_reason="api_error")
    assert rules.max_turns_motive(12, report) == (
        "max_turns (12) exhausted without a result: "
        "the SDK reported no message (terminal reason: api_error)"
    )


def test_exception_motive_reads_the_message_or_names_the_type():
    assert rules.exception_motive(ValueError("be humble")) == "be humble"
    assert rules.exception_motive(RuntimeError()) == "RuntimeError, with no message"
    assert rules.exception_motive(RuntimeError("  ")) == "RuntimeError, with no message"


def test_motive_collapses_crlf_and_drops_control_characters_but_keeps_newline_and_tab():
    raw = "line one\r\nline\x07 two\twith a tab"
    assert rules.motive(raw, "other") == "line one\nline two\twith a tab"


def test_motive_neutralises_a_triple_backtick_so_no_fence_stays_open():
    raw = "before ```danger\ncode``` after"
    result = rules.motive(raw, "other")
    assert "```" not in result
    assert "before" in result and "danger" in result and "after" in result


def test_motive_backstops_an_empty_or_colon_ending_text_keeping_the_prefix():
    assert rules.motive("", "sdk") == "no cause reported (reason: sdk)"
    assert rules.motive("   ", "sdk") == "no cause reported (reason: sdk)"
    assert rules.motive("run failed (success): ", "sdk") == (
        "run failed (success): no cause reported (reason: sdk)"
    )
    assert rules.motive("run failed (success):", "sdk") == (
        "run failed (success): no cause reported (reason: sdk)"
    )
    # A text that already names a cause is left alone.
    assert rules.motive("boom (subtype=error)", "sdk") == "boom (subtype=error)"


def test_motive_caps_a_long_text_at_2000_keeping_head_and_tail():
    text = ("A" * 5000) + "B" * 5000
    capped = rules.motive(text, "other")
    assert len(capped) < len(text)
    assert capped.startswith("A" * 1600)
    assert capped.endswith("B" * 300)
    assert "characters elided" in capped


def test_stopped_by_cap_prefers_the_escalation_class_when_the_state_carries_one():
    reason = rules.cap_reached("Developer", 106.27, 100)
    assert rules.stopped_by_cap({"escalated": reason, "escalation_class": "cap"})


def test_stopped_by_cap_is_false_when_the_class_says_something_else_even_if_the_text_matches():
    reason = rules.cap_reached("Developer", 106.27, 100)
    assert not rules.stopped_by_cap({"escalated": reason, "escalation_class": "returns"})


def test_stopped_by_cap_falls_back_to_the_text_when_the_state_carries_no_class():
    reason = rules.cap_reached("Developer", 106.27, 100)
    assert rules.stopped_by_cap({"escalated": reason})
    assert not rules.stopped_by_cap({"escalated": "PM hit 2 returns: x"})
    assert not rules.stopped_by_cap({})


def test_system_note_wraps_the_text_in_italics():
    # The one helper every system-written line goes through (denial_note's,
    # cold_fallback_note's, and turn_notice.notice_note's).
    assert rules.system_note("x happened") == "_x happened_"


def test_denial_note_names_the_count_and_the_role_rule():
    # Glossary: Negación — one line, system-written, with how many and the rule.
    note = rules.denial_note(PRODUCT_ANALYST_BUG, 8)
    assert note == f"_The system denied 8 write attempts: {denial_for(PRODUCT_ANALYST_BUG)}_"


def test_denial_note_uses_the_singular_for_one():
    note = rules.denial_note(PJM, 1)
    assert "1 write attempt:" in note
    assert "1 write attempts:" not in note


def test_interview_participant_slugs_match_the_interview_specs():
    # The hardcoded set must not drift from the specs it is meant to mirror
    # (`domain/roles.py`'s `Interview` objects): every seat of every interview, by slug.
    specs = roles.INTERVIEWS
    seats = {
        role.slug
        for spec in specs
        for role in (spec.interviewer, spec.interviewee, spec.consultant)
        if role is not None
    }
    assert rules.INTERVIEW_PARTICIPANT_SLUGS == seats


def test_turn_cut_message_orders_the_commit_before_the_delivery_for_an_executing_role():
    message = rules.turn_cut_retry_message(DEVELOPER)
    assert "turn cap ended your previous attempt" in message
    commit_at = message.index("Commit what you have")
    deliver_at = message.index("deliver anyway")
    assert commit_at < deliver_at
    assert "checks are red" in message
    assert "name the gap in `summary`" in message
    # Never a branch or a head: that fact belongs to `returned_developer_delta` alone.
    assert "branch" not in message and "head" not in message


def test_turn_cut_message_tells_an_interview_participant_to_close_the_turn():
    message = rules.turn_cut_retry_message(TECH_LEAD_EPHEMERAL)
    assert "Close this turn with what you have." in message
    assert "Commit" not in message
    assert "verdict" not in message


def test_turn_cut_message_defaults_to_not_delivering_an_unreached_verdict():
    # `product_analyst_bug` is the role this arm exists for
    # (`docs/product/role-failures.md`): a spent budget must never read as a ruling.
    message = rules.turn_cut_retry_message(PRODUCT_ANALYST_BUG)
    assert "Do not deliver a verdict you have not reached." in message
    assert "say in your own output what you could not read" in message
    assert "Commit" not in message
    assert "Close this turn" not in message


def test_turn_cut_message_never_asserts_a_branch_or_a_head():
    for role in (DEVELOPER, TECH_LEAD_EPHEMERAL, PRODUCT_ANALYST_BUG):
        message = rules.turn_cut_retry_message(role)
        assert "branch" not in message
        assert "head" not in message


# Archiving (ADR-0011, sixth addendum): `--fresh` archives a previous run instead of
# building on top of it. `archive_prefix` and `archive_ref` are the naming rule;
# `branches_of_task` is the segment-exact predicate every caller of a `Workspace`
# prefix verb must go through; `next_archive_run` is the three-case rule for `N`.


def test_archive_prefix_names_the_run_and_the_system_commit():
    assert rules.archive_prefix(4, "75de807") == "archive/run4-75de807"


def test_archive_prefix_falls_back_to_the_literal_unknown():
    # A document that could not be read or parsed decides nothing about `N`: it only
    # ever changes this literal (ADR-0011, sixth addendum).
    assert rules.archive_prefix(1, "unknown") == "archive/run1-unknown"


def test_archive_ref_keeps_the_whole_branch_name():
    assert rules.archive_ref("agentic/GH-12", 4, "75de807") == "archive/run4-75de807/agentic/GH-12"
    assert (
        rules.archive_ref("agentic/GH-12.api", 4, "75de807")
        == "archive/run4-75de807/agentic/GH-12.api"
    )


def test_branches_of_task_compares_whole_segments_never_startswith():
    # gym-saas is at GH-88: `agentic/GH-1` and `agentic/GH-12` coexist today, and an
    # unfiltered prefix verb would let `--fresh` on GH-1 rename GH-12's live branch.
    names = ["agentic/GH-1", "agentic/GH-1.api", "agentic/GH-12", "agentic/GH-12.domain"]
    assert rules.branches_of_task(names, "GH-1") == ["agentic/GH-1", "agentic/GH-1.api"]
    assert rules.branches_of_task(names, "GH-12") == ["agentic/GH-12", "agentic/GH-12.domain"]


def test_branches_of_task_ignores_an_unrelated_branch():
    assert rules.branches_of_task(["main", "feature/x"], "GH-1") == []


def test_next_archive_run_is_one_past_the_highest_archived_when_the_task_branch_is_live():
    # The hand-made gym-saas GH-12 refs, without the `agentic/` prefix: the fourth run
    # of GH-12 would be `run4`, exactly as the ADR's own worked example says.
    refs = ["archive/run2-04abd2c/GH-12", "archive/run3-75de807/GH-12"]
    assert rules.next_archive_run(refs, ["agentic/GH-12"], "GH-12") == 4


def test_next_archive_run_recognises_the_prefixed_spelling_too():
    refs = ["archive/run1-abc1234/agentic/GH-12", "archive/run2-def5678/agentic/GH-12.api"]
    assert rules.next_archive_run(refs, ["agentic/GH-12"], "GH-12") == 3


def test_next_archive_run_reuses_n_when_only_a_subtask_branch_is_still_live():
    # An archive cut short after the task branch was renamed but before its subtask
    # branch was: `agentic/<task>` absent, `agentic/<task>.<sub>` still live.
    refs = ["archive/run4-abc1234/agentic/GH-12"]
    live = ["agentic/GH-12.api"]
    assert rules.next_archive_run(refs, live, "GH-12") == 4


def test_next_archive_run_is_none_when_neither_branch_is_live_nor_archived():
    assert rules.next_archive_run([], [], "GH-12") is None
    assert rules.next_archive_run(["archive/run1-x/GH-1"], [], "GH-12") is None


def test_next_archive_run_does_not_confuse_gh_1_with_gh_12():
    # Both the archived refs and the live branches must be filtered by whole segment,
    # not by `startswith`, the same predicate `branches_of_task` enforces elsewhere.
    refs = ["archive/run1-abc1234/GH-12"]
    live = ["agentic/GH-12"]
    assert rules.next_archive_run(refs, live, "GH-1") is None


# The poller's own pure core (issue #137): `rules.logged`, `rules.auto_resumable`,
# `rules.auto_resume_limit`, `rules.next_attempt_at`, `rules.blocker_resolved` and
# `rules.poll_plan`. `rules.escalation` and `rules.unmergeable` are untouched; `logged`
# is the only place a `pause_log` entry is ever appended.


def test_logged_appends_one_escalation_entry_reading_the_patchs_own_class():
    patch = {"status": "waiting_on_human"} | rules.escalation("cap", "PjM stopped: 1 of 1")
    logged = rules.logged(patch, at=_STAMP)
    assert logged["pause_log"] == [{"kind": "escalation", "value": "cap", "at": _STAMP}]
    # Everything else in the patch travels untouched.
    assert logged["escalated"] == "PjM stopped: 1 of 1" and logged["status"] == "waiting_on_human"


def test_logged_folds_failures_before_the_escalation_entry_in_order():
    patch = rules.escalation("failure", "Developer failed 2 times: network down")
    failures = [
        {
            "role": "Developer",
            "attempt": 1,
            "error": "x",
            "cost_usd": 0.1,
            "session_id": "",
            "reason": "network",
            "section": "Developer: api",
        },
        {
            "role": "Developer",
            "attempt": 2,
            "error": "y",
            "cost_usd": 0.2,
            "session_id": "",
            "reason": "account_limit",
            "section": "Developer: api",
        },
    ]
    logged = rules.logged(patch, failures, at=_STAMP)
    assert logged["pause_log"] == [
        {"kind": "failure", "value": "network", "section": "Developer: api", "at": _STAMP},
        {"kind": "failure", "value": "account_limit", "section": "Developer: api", "at": _STAMP},
        {"kind": "escalation", "value": "failure", "at": _STAMP},
    ]


def test_logged_defaults_a_legacy_failure_with_no_reason_to_other():
    failures = [{"role": "PM", "attempt": 1, "error": "x", "cost_usd": 0.0, "session_id": ""}]
    logged = rules.logged(
        rules.escalation("failure", "PM failed 2 times: x"),
        failures,
        at=_STAMP,
    )
    assert logged["pause_log"][0] == {
        "kind": "failure",
        "value": "other",
        "section": "",
        "at": _STAMP,
    }


def test_logged_with_unmergeable_has_no_failures_since_no_role_ran():
    patch = rules.unmergeable("api", "domain", "CONFLICT (content): x.py")
    logged = rules.logged(patch, at=_STAMP)
    assert logged["pause_log"] == [{"kind": "escalation", "value": "unmergeable", "at": _STAMP}]


def _failure_entry(reason: str, section: str = "Developer: api") -> dict:
    return {"kind": "failure", "value": reason, "section": section}


def _escalation_entry(cls: str) -> dict:
    return {"kind": "escalation", "value": cls}


def test_auto_resumable_is_the_reason_of_an_account_limit_pause():
    state = {"pause_log": [_failure_entry("account_limit"), _escalation_entry("failure")]}
    assert rules.auto_resumable(state) == "account_limit"


def test_auto_resumable_is_none_for_questions():
    # A `questions`-class escalation never carries a `"failure"` entry at all: no role
    # broke, an interviewee simply ran out of things it could decide.
    state = {"pause_log": [_escalation_entry("questions")]}
    assert rules.auto_resumable(state) is None


def test_auto_resumable_is_none_when_the_class_is_not_failure():
    # Rejected input: a `"failure"` entry sits beside an `"escalation"` entry that is
    # not `"failure"` -- e.g. the task cap landed right after an external failure.
    state = {"pause_log": [_failure_entry("upstream"), _escalation_entry("cap")]}
    assert rules.auto_resumable(state) is None


def test_auto_resumable_is_none_when_a_failure_reason_is_not_external():
    # Rejected input: a genuine `sdk` break alongside an external one in the same
    # epoch must not read as auto-resumable.
    state = {
        "pause_log": [
            _failure_entry("account_limit"),
            _failure_entry("sdk"),
            _escalation_entry("failure"),
        ]
    }
    assert rules.auto_resumable(state) is None


def test_a_stall_is_a_reason_of_its_own_and_never_external():
    assert "stall" not in rules.EXTERNAL_REASONS


def test_auto_resumable_is_none_for_an_epoch_whose_last_failure_is_a_stall():
    # Rejected input: a stalled role escalated as `failure`, and the poller must not
    # retake it on its own the way it does an account limit (ADR-0057).
    alone = {"pause_log": [_failure_entry("stall"), _escalation_entry("failure")]}
    after_external = {
        "pause_log": [
            _failure_entry("account_limit"),
            _failure_entry("stall"),
            _escalation_entry("failure"),
        ]
    }
    assert rules.auto_resumable(alone) is None
    assert rules.auto_resumable(after_external) is None


def test_auto_resumable_never_retakes_a_plan_that_failed_its_check_twice_in_a_row():
    # Rejected input (GH-462): the Tech Lead's check refused two attempts, the task escalated
    # as `failure`, a human resumed it and it failed the same way again. The poller does not
    # retake either pause: `check` is not an external reason.
    twice = [_failure_entry("check", "Tech Lead"), _failure_entry("check", "Tech Lead")]
    state = {
        "pause_log": [
            *twice,
            _escalation_entry("failure"),
            {"kind": "resumed"},
            *twice,
            _escalation_entry("failure"),
        ]
    }
    assert rules.auto_resumable(state) is None
    assert rules.auto_resumable({"pause_log": [*twice, _escalation_entry("failure")]}) is None


def test_auto_resumable_returns_the_most_recent_failures_reason():
    state = {
        "pause_log": [
            _failure_entry("account_limit"),
            _failure_entry("upstream"),
            _escalation_entry("failure"),
        ]
    }
    assert rules.auto_resumable(state) == "upstream"


def test_auto_resumable_retakes_a_role_whose_retry_hit_the_account_limit_after_a_failed_check():
    # GH-640: the Tech Lead's attempt 1 failed its check and was retried; only the retry's
    # 429 ended the run, so that one decides.
    log = [
        _failure_entry("check", "Tech Lead"),
        _failure_entry("account_limit", "Tech Lead"),
        _escalation_entry("failure"),
    ]
    assert rules.auto_resumable({"pause_log": log}) == "account_limit"
    assert rules.pause_kind(log) == "external"


def test_auto_resumable_is_none_when_the_last_failure_of_the_section_is_not_external():
    # Rejected input: the reverse order, the check ended the run.
    log = [
        _failure_entry("account_limit", "Tech Lead"),
        _failure_entry("check", "Tech Lead"),
        _escalation_entry("failure"),
    ]
    assert rules.auto_resumable({"pause_log": log}) is None
    assert rules.pause_kind(log) == "human"


def test_auto_resumable_is_none_when_sections_interleave():
    # Rejected input: `Developer: a` check is the last of its section, whatever b did between.
    log = [
        _failure_entry("check", "Developer: a"),
        _failure_entry("account_limit", "Developer: b"),
        _failure_entry("check", "Developer: a"),
        _escalation_entry("failure"),
    ]
    assert rules.auto_resumable({"pause_log": log}) is None


def test_auto_resumable_does_not_let_one_batch_supersede_another_branchs():
    # Rejected input: two parallel branches log one batch each; B's external failure must not
    # hide A's check, with distinct sections or the same bare one.
    for a, b in (("Developer: a", "Developer: b"), ("Developer", "Developer")):
        log = [
            _failure_entry("check", a),
            _failure_entry("check", a),
            _escalation_entry("failure"),
            _failure_entry("account_limit", b),
            _escalation_entry("failure"),
        ]
        assert rules.auto_resumable({"pause_log": log}) is None


def test_auto_resumable_never_supersedes_a_failure_with_an_empty_section():
    # Rejected input: with no section there is no way to tell it was retried.
    log = [
        _failure_entry("check", ""),
        _failure_entry("account_limit", ""),
        _escalation_entry("failure"),
    ]
    assert rules.auto_resumable({"pause_log": log}) is None


def test_auto_resumable_does_not_supersede_across_batches_without_a_resumed():
    # Rejected input: the same section in two batches is two runs of the role, not a retry.
    log = [
        _failure_entry("check", "Developer: a"),
        _escalation_entry("failure"),
        _failure_entry("account_limit", "Developer: a"),
        _escalation_entry("failure"),
    ]
    assert rules.auto_resumable({"pause_log": log}) is None


def test_auto_resumable_only_reads_the_current_epoch_after_the_last_resumed():
    # An old epoch's external failure must not leak into a fresh one that escalated on
    # `questions` after a human already resumed the task once.
    state = {
        "pause_log": [
            _failure_entry("account_limit"),
            _escalation_entry("failure"),
            {"kind": "resumed"},
            _escalation_entry("questions"),
        ]
    }
    assert rules.auto_resumable(state) is None


def test_auto_resume_limit_is_one_inside_an_interview_section():
    section = INTERVIEW_SOLUTION.section
    state = {"pause_log": [_failure_entry("upstream", section=section)]}
    assert rules.auto_resume_limit(state, "upstream") == 1


def test_auto_resume_limit_is_six_outside_an_interview_section():
    state = {"pause_log": [_failure_entry("upstream", section="Developer: api")]}
    assert rules.auto_resume_limit(state, "upstream") == 6


def test_auto_resume_limit_of_an_account_limit_is_the_whole_window_calendar_in_an_interview():
    state = {"pause_log": [_failure_entry("account_limit", section=INTERVIEW_SOLUTION.section)]}
    assert rules.auto_resume_limit(state, "account_limit") == 24


def test_auto_resume_limit_of_an_account_limit_is_the_whole_window_calendar_outside_one():
    state = {"pause_log": [_failure_entry("account_limit", section="Developer: api")]}
    assert rules.auto_resume_limit(state, "account_limit") == 24


def test_next_attempt_at_is_none_before_its_own_slot_elapses():
    since = datetime(2026, 10, 3, 19, 30)
    now = datetime(2026, 10, 3, 19, 40)  # 10 of the first slot's 15 minutes
    assert (
        rules.next_attempt_at(since, prior=0, limit=6, now=now, schedule=rules.RETAKE_SCHEDULE)
        is None
    )


def test_next_attempt_at_is_due_once_its_own_slot_elapses():
    since = datetime(2026, 10, 3, 19, 30)
    now = datetime(2026, 10, 3, 19, 46)
    due = rules.next_attempt_at(since, prior=0, limit=6, now=now, schedule=rules.RETAKE_SCHEDULE)
    assert due == datetime(2026, 10, 3, 19, 45)


def test_next_attempt_at_is_none_once_the_calendar_is_spent():
    since = datetime(2026, 10, 3, 19, 30)
    now = datetime(2026, 10, 4, 19, 30)  # a full day later, no slot left to run out
    assert (
        rules.next_attempt_at(since, prior=1, limit=1, now=now, schedule=rules.RETAKE_SCHEDULE)
        is None
    )


def test_launch_schedule_keeps_the_growing_calendar():
    assert rules.LAUNCH_SCHEDULE == (15, 30, 60, 120, 120, 120)


def test_poll_plan_does_not_launch_a_late_attempt_before_its_growing_slot():
    # prior=5 is the sixth slot, 120 minutes: 20 minutes after the last attempt is far
    # from it, so the launch calendar is never the flat 15-minute one.
    late = rules.LaunchCandidate(
        issue=9, blocked=False, since=NOW - timedelta(minutes=20), prior=5, limit=6
    )
    actions = rules.poll_plan(
        closes=[], resumes=[], launches=[late], available_slots=1, now=NOW
    ).actions
    assert actions == []


def test_poll_plan_launches_a_late_attempt_once_its_growing_slot_elapses():
    late = rules.LaunchCandidate(
        issue=9, blocked=False, since=NOW - timedelta(minutes=121), prior=5, limit=6
    )
    actions = rules.poll_plan(
        closes=[], resumes=[], launches=[late], available_slots=1, now=NOW
    ).actions
    assert actions == [rules.PollAction("launch", 9)]


ACCOUNT = rules.ACCOUNT_LIMIT_SCHEDULE
T0 = datetime(2026, 10, 5, 7, 40)


def test_next_attempt_at_on_the_account_limit_calendar_is_flat_fifteen_minutes():
    for k in (0, 12, 23):
        due = rules.next_attempt_at(
            T0, prior=k, limit=24, now=T0 + timedelta(minutes=15), schedule=ACCOUNT
        )
        assert due == T0 + timedelta(minutes=15)


def test_next_attempt_at_on_the_account_limit_calendar_is_none_a_second_early():
    now = T0 + timedelta(minutes=14, seconds=59)
    assert rules.next_attempt_at(T0, prior=23, limit=24, now=now, schedule=ACCOUNT) is None


def test_next_attempt_at_on_the_account_limit_calendar_is_none_after_the_last_slot():
    now = T0 + timedelta(days=1)
    assert rules.next_attempt_at(T0, prior=24, limit=24, now=now, schedule=ACCOUNT) is None
    assert rules._schedule_exhausted(24, 24, schedule=ACCOUNT)
    assert not rules._schedule_exhausted(23, 24, schedule=ACCOUNT)


def test_the_account_limit_calendar_covers_a_whole_five_hour_window():
    assert rules.ACCOUNT_LIMIT_SCHEDULE == (15,) * 24
    assert sum(rules.ACCOUNT_LIMIT_SCHEDULE) >= 5 * 60


def test_next_attempt_at_on_the_growing_calendar_is_none_past_its_six_slots():
    now = T0 + timedelta(days=1)
    assert (
        rules.next_attempt_at(T0, prior=10, limit=6, now=now, schedule=rules.RETAKE_SCHEDULE)
        is None
    )


def test_schedule_for_gives_the_flat_calendar_to_an_account_limit_only():
    assert rules.schedule_for("account_limit") == rules.ACCOUNT_LIMIT_SCHEDULE
    assert rules.schedule_for("upstream") == rules.RETAKE_SCHEDULE
    assert rules.schedule_for("network") == rules.RETAKE_SCHEDULE


def test_a_mixed_epoch_takes_the_calendar_of_its_last_failure():
    account_then_upstream = {
        "pause_log": [_failure_entry("account_limit"), _failure_entry("upstream")]
    }
    upstream_then_account = {
        "pause_log": [_failure_entry("upstream"), _failure_entry("account_limit")]
    }
    reason = rules.auto_resumable(account_then_upstream)
    assert reason is not None and rules.schedule_for(reason) == rules.RETAKE_SCHEDULE
    reason = rules.auto_resumable(upstream_then_account)
    assert reason is not None and rules.schedule_for(reason) == rules.ACCOUNT_LIMIT_SCHEDULE


def test_account_limit_hourly_covers_a_week_of_sixty_minute_slots():
    assert rules.ACCOUNT_LIMIT_HOURLY == (60,) * 168
    assert sum(rules.ACCOUNT_LIMIT_HOURLY) == 7 * 24 * 60


def test_schedule_for_follows_the_hourly_calendar_only_for_an_account_limit_past_the_chase_max():
    past = rules.ACCOUNT_LIMIT_CHASE_MAX
    assert rules.schedule_for("account_limit", past - 1) == rules.ACCOUNT_LIMIT_SCHEDULE
    assert rules.schedule_for("account_limit", past) == rules.ACCOUNT_LIMIT_HOURLY
    # Rejected input: no other reason ever gets the hourly calendar, however long the chase.
    for reason in ("upstream", "network"):
        assert rules.schedule_for(reason, past + 50) == rules.RETAKE_SCHEDULE


def test_the_hourly_calendar_is_indexed_from_the_chase_max_and_spent_after_168_slots():
    past = rules.ACCOUNT_LIMIT_CHASE_MAX
    base = rules.ResumeCandidate(5, "account_limit", T0, prior=3, limit=24, chase_prior=past)
    assert not rules.resume_exhausted(base)
    # Slot 0 of the hourly calendar is 60 minutes after the pause, not 15.
    assert rules.retake_due(base, T0 + timedelta(minutes=59)) is None
    assert rules.retake_due(base, T0 + timedelta(minutes=60)) == T0 + timedelta(minutes=60)
    last = replace(base, chase_prior=past + 167)
    assert not rules.resume_exhausted(last)
    assert rules.retake_due(last, T0 + timedelta(minutes=60)) is not None
    spent = replace(base, chase_prior=past + 168)
    assert rules.resume_exhausted(spent)
    assert rules.retake_due(spent, T0 + timedelta(days=30)) is None


def test_only_an_account_limit_that_spent_the_hourly_calendar_persisted():
    past = rules.ACCOUNT_LIMIT_CHASE_MAX
    spent = rules.ResumeCandidate(5, "account_limit", T0, 0, 24, chase_prior=past + 168)
    assert rules.account_limit_persisted(spent)
    assert not rules.account_limit_persisted(replace(spent, chase_prior=past + 167))
    # Rejected input: an upstream chase this long is exhausted, but is not this escalation.
    assert not rules.account_limit_persisted(replace(spent, reason="upstream"))


def test_the_persisted_escalation_is_a_failure_class_pause_auto_resumable_does_not_retake():
    patch = rules.account_limit_persisted_patch(at=_STAMP)
    assert patch["escalated"] == "account limit persisted 7 days"
    assert patch["escalation_class"] == "failure"
    state = {
        "pause_log": [_failure_entry("account_limit"), {"kind": "escalation", "value": "failure"}]
    }
    assert rules.auto_resumable(state) == "account_limit"
    assert rules.auto_resumable(task.apply(state, patch)) is None


@pytest.mark.parametrize(
    "cls", [c for c in get_args(task.EscalationClass) if c != "failure"], ids=str
)
def test_auto_resumable_never_retakes_a_document_escalated_with_a_class_but_failure(cls):
    # GH-462: a new class (`ci`) must never be retaken by the poller on its own.
    state = {
        "pause_log": [_failure_entry("account_limit"), _escalation_entry(cls)],
        "escalation_class": cls,
    }
    assert rules.auto_resumable(cast(Any, state)) is None
    # Control: the same epoch escalated as `failure` is retaken.
    control = {"pause_log": [_failure_entry("account_limit"), _escalation_entry("failure")]}
    assert rules.auto_resumable(cast(Any, control)) == "account_limit"


def _paused_by(*entries: dict, escalated: str = "Developer failed") -> dict:
    return {"pause_log": list(entries), "escalated": escalated}


def test_an_account_limit_only_pause_needs_no_human():
    state = _paused_by(_failure_entry("account_limit"), _escalation_entry("failure"))
    assert rules.auto_resumable(state) == "account_limit"
    assert not rules.needs_a_human(cast(Any, state))


def test_a_persisted_account_limit_needs_a_human():
    # Rejected input: the pause reads as an account limit, but the hourly week is spent.
    state = _paused_by(
        _failure_entry("account_limit"),
        _escalation_entry("failure"),
        escalated=rules.ACCOUNT_LIMIT_PERSISTED,
    )
    assert rules.needs_a_human(cast(Any, state))
    patched = task.apply(
        _paused_by(_failure_entry("account_limit"), _escalation_entry("failure")),
        rules.account_limit_persisted_patch(at=_STAMP),
    )
    assert rules.needs_a_human(patched)


@pytest.mark.parametrize("reason", ["upstream", "network"])
def test_an_upstream_or_network_pause_keeps_the_label(reason):
    state = _paused_by(_failure_entry(reason), _escalation_entry("failure"))
    assert rules.auto_resumable(state) == reason
    assert rules.needs_a_human(cast(Any, state))


def test_a_mixed_external_and_own_failure_set_needs_a_human():
    state = _paused_by(
        _failure_entry("account_limit"), _failure_entry("sdk"), _escalation_entry("failure")
    )
    assert rules.needs_a_human(cast(Any, state))


@pytest.mark.parametrize("cls", ["cap", "returns"])
def test_a_non_failure_escalation_needs_a_human(cls):
    state = _paused_by(_failure_entry("account_limit"), _escalation_entry(cls))
    assert rules.needs_a_human(cast(Any, state))
    assert rules.needs_a_human(cast(Any, _paused_by(_escalation_entry("failure"))))


def test_low_confidence_type_resolves_every_task_type():
    # `platform_enhancement` has no path of its own to guess into: it is a feature.
    assert rules.low_confidence_type("platform_enhancement") == "feature"
    assert rules.low_confidence_type("bug") == "bug"
    assert rules.low_confidence_type("feature") == "feature"
    for guess in get_args(TaskType):
        assert rules.low_confidence_type(guess) in get_args(TaskType)


def test_the_chase_backstop_is_inert_for_an_upstream_whose_schedule_is_spent():
    spent = rules.ResumeCandidate(5, "upstream", T0, prior=6, limit=6, chase_prior=6)
    assert rules.resume_exhausted(spent)
    live = rules.ResumeCandidate(5, "upstream", T0, prior=5, limit=6, chase_prior=5)
    assert not rules.resume_exhausted(live)


def test_resume_exhausted_by_the_interview_ceiling_but_no_longer_by_the_chase_max():
    # GH-239 edits the case that asserted `chase_prior=96` handed the task to the human:
    # past `ACCOUNT_LIMIT_CHASE_MAX` the hourly calendar takes over.
    base = rules.ResumeCandidate(5, "account_limit", T0, prior=2, limit=24, chase_prior=95)
    assert not rules.resume_exhausted(base)
    assert not rules.resume_exhausted(replace(base, chase_prior=96))
    assert rules.resume_exhausted(replace(base, ceiling_spent=True))


def test_window_probes_counts_a_comment_inside_the_clock_tolerance_of_the_last_run_end():
    end = datetime(2026, 10, 5, 8, 0)
    inside = end - timedelta(seconds=119)
    outside = end - timedelta(seconds=121)
    assert rules.window_probes([inside], end) == 1
    assert rules.window_probes([outside], end) == 0


def test_window_probes_counts_everything_when_no_run_ended():
    times = [T0, T0 + timedelta(minutes=16), T0 + timedelta(minutes=32)]
    assert rules.window_probes(times, None) == 3


def _starts(*offsets_s: int) -> list[datetime]:
    return [T0 + timedelta(seconds=s) for s in offsets_s]


def test_productive_retakes_counts_a_round_just_before_its_comment():
    retakes = [T0 + timedelta(minutes=15)]
    assert rules.productive_retakes(retakes, [retakes[0] - timedelta(seconds=1)]) == 1


def test_productive_retakes_counts_a_round_inside_the_tolerance_before_its_comment():
    retakes = [T0 + timedelta(minutes=15)]
    assert rules.productive_retakes(retakes, [retakes[0] - timedelta(seconds=119)]) == 1


def test_productive_retakes_does_not_count_a_round_older_than_the_tolerance():
    retakes = [T0 + timedelta(minutes=15)]
    assert rules.productive_retakes(retakes, [retakes[0] - timedelta(seconds=121)]) == 0


def test_productive_retakes_attributes_a_round_to_the_retake_whose_window_holds_it():
    first, second = T0 + timedelta(minutes=15), T0 + timedelta(minutes=31)
    # One round, in the second window: only the second retake ran something.
    assert rules.productive_retakes([first, second], [second + timedelta(minutes=1)]) == 1
    # A round in each window: both were productive.
    both = [first + timedelta(minutes=1), second + timedelta(minutes=1)]
    assert rules.productive_retakes([first, second], both) == 2


def test_productive_retakes_is_zero_when_no_retake_ran_a_round():
    retakes = [T0 + timedelta(minutes=m) for m in (15, 31, 47)]
    assert rules.productive_retakes(retakes, []) == 0


def test_productive_retakes_fails_closed_when_the_round_starts_are_unreadable():
    assert rules.productive_retakes([T0], None) == 1


def test_interview_rounds_is_the_interviewers_own_runs_of_the_section():
    section = INTERVIEW_DEFINITION.section
    runs = [
        {"role": "Product Analyst", "section": section},
        {"role": "PM", "section": section},
        {"role": "Product Analyst", "section": "PM"},
    ]
    assert rules.interview_rounds({"runs": runs}, INTERVIEW_DEFINITION) == [runs[0]]
    assert rules.interview_rounds({}, INTERVIEW_DEFINITION) == []


def test_round_starts_parses_every_started_at():
    rounds = [{"started_at": "2026-10-05T08:00:00.000+00:00"}]
    assert rules.round_starts(rounds) == [datetime(2026, 10, 5, 8, 0, tzinfo=UTC)]
    assert rules.round_starts([]) == []


def test_round_starts_is_none_when_any_start_is_missing_or_unparseable():
    good = {"started_at": "2026-10-05T08:00:00.000+00:00"}
    assert rules.round_starts([good, {}]) is None
    assert rules.round_starts([good, {"started_at": ""}]) is None
    assert rules.round_starts([good, {"started_at": "not a time"}]) is None
    # A start with no offset cannot be compared with GitHub's own aware timestamps.
    assert rules.round_starts([{"started_at": "2026-10-05T08:00:00"}]) is None


def test_run_ends_is_none_when_any_end_is_missing_or_unparseable():
    good = {"ended_at": "2026-10-05T08:00:00.000+00:00"}
    assert rules.run_ends({"runs": [good]}) == [datetime(2026, 10, 5, 8, 0, tzinfo=UTC)]
    assert rules.run_ends({}) == []
    assert rules.run_ends({"runs": [good, {"role": "PM"}]}) is None
    assert rules.run_ends({"runs": [good, {"ended_at": "garbage"}]}) is None


def test_interview_for_section_finds_the_interview_of_a_section_only():
    assert rules.interview_for_section(INTERVIEW_SOLUTION.section) == INTERVIEW_SOLUTION
    assert rules.interview_for_section("Developer: api") is None


def test_interview_ceiling_is_spent_by_a_productive_account_limit_interview_retake():
    state = {"pause_log": [_failure_entry("account_limit", section=INTERVIEW_SOLUTION.section)]}
    assert rules.interview_ceiling_spent(state, "account_limit", 1) is True
    assert rules.interview_ceiling_spent(state, "account_limit", 0) is False


def test_interview_ceiling_is_never_spent_for_upstream_or_outside_an_interview():
    interview = {"pause_log": [_failure_entry("upstream", section=INTERVIEW_SOLUTION.section)]}
    assert rules.interview_ceiling_spent(interview, "upstream", 3) is False
    outside = {"pause_log": [_failure_entry("account_limit", section="Developer: api")]}
    assert rules.interview_ceiling_spent(outside, "account_limit", 3) is False


def test_blocker_resolved_not_planned_resolves_without_a_merge():
    assert rules.blocker_resolved("NOT_PLANNED", merged_into_checkout=False) is True


def test_blocker_resolved_completed_needs_the_merge_in_the_checkout():
    assert rules.blocker_resolved("COMPLETED", merged_into_checkout=True) is True
    assert rules.blocker_resolved("COMPLETED", merged_into_checkout=False) is False


def test_blocker_resolved_rejects_open_and_unknown_state_reasons():
    assert rules.blocker_resolved("OPEN", merged_into_checkout=True) is False
    assert rules.blocker_resolved(None, merged_into_checkout=True) is False
    assert rules.blocker_resolved("SOME_FUTURE_REASON", merged_into_checkout=True) is False


# GH-142 (apostrophe #8): an empty native list is `blockedBy.nodes: []`, GitHub's own
# shape for "no native dependency", indistinguishable from a field GitHub never
# exposed at all -- so `blocker_numbers` falls back to the body for both, the one
# place in the product that branches on `blocked_by` being `None` or `()`.


def test_blocker_numbers_falls_back_to_the_body_when_native_is_empty():
    assert rules.blocker_numbers((), lambda: "Blocked by: #7") == (7,)


def test_blocker_numbers_falls_back_to_the_body_when_native_is_none():
    assert rules.blocker_numbers(None, lambda: "Blocked by: #7") == (7,)


def test_blocker_numbers_is_empty_when_native_is_empty_and_the_body_names_none():
    assert rules.blocker_numbers((), lambda: "just a description, no blockers") == ()


def test_blocker_numbers_never_calls_the_body_thunk_when_native_is_not_empty():
    def _raising() -> str:
        raise AssertionError("body must not be read when native blockers exist")

    assert rules.blocker_numbers((3,), _raising) == (3,)


def test_blocker_numbers_reads_a_blocked_by_line_below_other_text():
    assert rules.blocker_numbers((), lambda: "intro\n\nBlocked by: #7") == (7,)


@pytest.mark.parametrize(
    ("native", "body"),
    [
        (None, "Blocked by: #7"),
        ((), "Blocked by: #7, #9"),
        ((3,), "Blocked by: #7"),
        ((), "no blockers here"),
        (None, "```\nBlocked by: #7\n```"),
    ],
)
def test_blocker_numbers_from_agrees_with_blocker_numbers_on_parsed_numbers(native, body):
    parsed = rules.blockers_from_body(body)
    calls = []

    def _thunk() -> tuple[int, ...]:
        calls.append(1)
        return parsed

    assert rules.blocker_numbers_from(native, _thunk) == rules.blocker_numbers(native, lambda: body)
    assert bool(calls) is not bool(native)


def _line_22(line: str) -> str:
    return "\n".join([f"text {n}" for n in range(1, 22)] + [line, "tail"])


def test_blockers_from_body_reads_a_line_far_below_the_first():
    assert rules.blockers_from_body(_line_22("Blocked by: #460")) == (460,)


def test_blockers_from_body_unites_every_line_in_order_without_duplicates():
    body = "Blocked by: #1\nmiddle\nBlocked by: #2, #1"
    assert rules.blockers_from_body(body) == (1, 2)


@pytest.mark.parametrize("fence", ["```", "~~~", "````", "~~~~~"])
def test_blockers_from_body_ignores_a_line_inside_a_fence(fence):
    assert rules.blockers_from_body(f"text\n{fence}\nBlocked by: #5\n{fence}\n") == ()


def test_blockers_from_body_ignores_a_fence_with_an_info_string():
    assert rules.blockers_from_body("```text\nBlocked by: #5\n```") == ()


def test_blockers_from_body_closes_a_four_backtick_fence_only_with_four_or_more():
    body = "````\nBlocked by: #1\n```\nBlocked by: #2\n````\nBlocked by: #3"
    assert rules.blockers_from_body(body) == (3,)


def test_blockers_from_body_does_not_close_a_backtick_fence_with_tildes_or_the_reverse():
    assert rules.blockers_from_body("```\n~~~\nBlocked by: #1\n```\nBlocked by: #2") == (2,)
    assert rules.blockers_from_body("~~~\n```\nBlocked by: #1\n~~~\nBlocked by: #2") == (2,)


def test_blockers_from_body_reads_the_line_right_after_a_closed_fence():
    assert rules.blockers_from_body("```\ncode\n```\nBlocked by: #8") == (8,)


def test_blockers_from_body_ignores_everything_after_an_unclosed_fence():
    assert rules.blockers_from_body("Blocked by: #1\n```\nBlocked by: #2") == (1,)


def test_blockers_from_body_reads_a_crlf_body_and_an_indented_line():
    assert rules.blockers_from_body("intro\r\nBlocked by: #4\r\n") == (4,)
    assert rules.blockers_from_body("intro\n  Blocked by: #4") == (4,)


@pytest.mark.parametrize(
    "body",
    [
        "see Blocked by: #5 above",
        "> Blocked by: #5",
        "**Blocked by:** #5",
        "Blocked by: #5 and more",
        "",
    ],
)
def test_blockers_from_body_ignores_prose_quote_and_bold_mentions(body):
    assert rules.blockers_from_body(body) == ()


# (body, parent, targets, rewritten body, indexes of the lines that change)
_REPOINT_ROWS = {
    "multi-blocker line": ("Blocked by: #5, #7", 5, (7, 9), "Blocked by: #7, #9", (0,)),
    "parent in the middle": ("Blocked by: #1, #5, #8", 5, (7,), "Blocked by: #1, #7, #8", (0,)),
    "five is not fifty": ("Blocked by: #50", 5, (7,), None, ()),
    "fifty stays beside five": (
        "Blocked by: #5, #50",
        5,
        (7, 9),
        "Blocked by: #7, #9, #50",
        (0,),
    ),
    "target already on the line": ("Blocked by: #7, #5", 5, (7, 9), "Blocked by: #7, #9", (0,)),
    "duplicate target": ("Blocked by: #5", 5, (7, 7), "Blocked by: #7", (0,)),
    "fenced line is kept": (
        "```\nBlocked by: #5\n```\nBlocked by: #5\n",
        5,
        (7,),
        "```\nBlocked by: #5\n```\nBlocked by: #7\n",
        (3,),
    ),
    "only a fenced line": ("~~~\nBlocked by: #5\n~~~", 5, (7,), None, ()),
    "markers are kept": (
        "<!-- agentic-split: GH-9 part 1 depth 1 -->\nBlocked by: #5\n\nCloses #12\n",
        5,
        (7,),
        "<!-- agentic-split: GH-9 part 1 depth 1 -->\nBlocked by: #7\n\nCloses #12\n",
        (1,),
    ),
    "crlf endings": (
        "intro\r\nBlocked by: #5\r\nend\r\n",
        5,
        (7,),
        "intro\r\nBlocked by: #7\r\nend\r\n",
        (1,),
    ),
    "unicode line separator": (
        "a Blocked by: #5 b",
        5,
        (7,),
        "a Blocked by: #7 b",
        (1,),
    ),
    "form feed ending": ("a\x0cBlocked by: #5\x0cb", 5, (7,), "a\x0cBlocked by: #7\x0cb", (1,)),
    "indentation and prefix kept": (
        "  blocked BY:   #5 ,#8  ",
        5,
        (7,),
        "  blocked BY:   #7, #8  ",
        (0,),
    ),
    "trailing newline survives": ("Blocked by: #5\n", 5, (7,), "Blocked by: #7\n", (0,)),
    "two lines": (
        "Blocked by: #5\nx\nBlocked by: #5, #6\n",
        5,
        (7,),
        "Blocked by: #7\nx\nBlocked by: #7, #6\n",
        (0, 2),
    ),
    "no match": ("Blocked by: #6\nsee Blocked by: #5 here", 5, (7,), None, ()),
    "target is the parent": ("Blocked by: #5", 5, (5,), None, ()),
    "no targets": ("Blocked by: #5", 5, (), None, ()),
    "empty body": ("", 5, (7,), None, ()),
}


@pytest.mark.parametrize("name", list(_REPOINT_ROWS))
def test_repoint_blockers_table(name):
    body, parent, targets, expected, rewritten = _REPOINT_ROWS[name]
    new = rules.repoint_blockers(body, parent, targets)
    assert new == expected
    if new is None:
        return
    before, after = body.splitlines(keepends=True), new.splitlines(keepends=True)
    assert len(before) == len(after)
    assert (
        tuple(i for i, (a, b) in enumerate(zip(before, after, strict=True)) if a != b) == rewritten
    )
    # oracle: the reader sees the old blockers with the parent replaced in place by the targets
    expected_blockers: list[int] = []
    for number in rules.blockers_from_body(body):
        for replacement in targets if number == parent else (number,):
            if replacement not in expected_blockers:
                expected_blockers.append(replacement)
    assert rules.blockers_from_body(new) == tuple(expected_blockers)
    # a second pass finds nothing left to do
    assert rules.repoint_blockers(new, parent, targets) is None


def test_repoint_blockers_reads_blockers_as_the_reader_does():
    body = "Blocked by: #5, #50\n```\nBlocked by: #5\n```\n"
    new = rules.repoint_blockers(body, 5, (7, 9))
    assert new is not None
    assert rules.blockers_from_body(new) == (7, 9, 50)


def test_blocker_numbers_reads_several_blockers_off_one_line():
    assert rules.blocker_numbers((), lambda: "Blocked by: #7, #9") == (7, 9)


NOW = datetime(2026, 10, 3, 20, 0)


def test_poll_plan_closes_everything_lowest_first_and_never_spends_a_slot():
    actions = rules.poll_plan(
        closes=[9, 3], resumes=[], launches=[], available_slots=0, now=NOW
    ).actions
    assert actions == [rules.PollAction("close", 3), rules.PollAction("close", 9)]


def test_poll_plan_resumes_a_due_account_limit_pause():
    due = rules.ResumeCandidate(
        issue=5, reason="account_limit", since=NOW.replace(hour=0), prior=0, limit=6
    )
    actions = rules.poll_plan(
        closes=[], resumes=[due], launches=[], available_slots=1, now=NOW
    ).actions
    assert actions == [rules.PollAction("resume", 5)]


def test_poll_plan_does_not_resume_a_pause_still_waiting_out_its_own_calendar():
    # Escalated one minute ago: its own 15-minute first slot has not elapsed yet.
    not_due = rules.ResumeCandidate(
        issue=5, reason="account_limit", since=NOW - timedelta(minutes=1), prior=0, limit=6
    )
    actions = rules.poll_plan(
        closes=[], resumes=[not_due], launches=[], available_slots=1, now=NOW
    ).actions
    assert actions == []


def test_poll_plan_caps_resumes_at_available_slots_lowest_issue_first():
    since = NOW.replace(hour=0)
    a = rules.ResumeCandidate(issue=20, reason="upstream", since=since, prior=0, limit=6)
    b = rules.ResumeCandidate(issue=5, reason="upstream", since=since, prior=0, limit=6)
    actions = rules.poll_plan(
        closes=[], resumes=[a, b], launches=[], available_slots=1, now=NOW
    ).actions
    assert actions == [rules.PollAction("resume", 5)]


def test_poll_plan_launches_the_lowest_unblocked_issue():
    blocked = rules.LaunchCandidate(issue=4, blocked=True, since=None, prior=0, limit=6)
    ready = rules.LaunchCandidate(issue=9, blocked=False, since=None, prior=0, limit=6)
    actions = rules.poll_plan(
        closes=[], resumes=[], launches=[blocked, ready], available_slots=1, now=NOW
    ).actions
    assert actions == [rules.PollAction("launch", 9)]


def test_poll_plan_does_not_launch_an_issue_with_an_open_blocker():
    # Rejected input: the one candidate there is stays blocked -- nothing launches.
    blocked = rules.LaunchCandidate(issue=4, blocked=True, since=None, prior=0, limit=6)
    actions = rules.poll_plan(
        closes=[], resumes=[], launches=[blocked], available_slots=1, now=NOW
    ).actions
    assert actions == []


def test_poll_plan_launches_nothing_when_the_cap_is_full():
    ready = rules.LaunchCandidate(issue=9, blocked=False, since=None, prior=0, limit=6)
    actions = rules.poll_plan(
        closes=[], resumes=[], launches=[ready], available_slots=0, now=NOW
    ).actions
    assert actions == []


def test_poll_plan_does_not_launch_an_issue_whose_own_wait_has_not_elapsed():
    # Rejected input: the only launch candidate there is was attempted a minute ago,
    # its own first 15-minute slot has not elapsed yet -- nothing launches this round.
    not_due = rules.LaunchCandidate(
        issue=9, blocked=False, since=NOW - timedelta(minutes=1), prior=0, limit=6
    )
    actions = rules.poll_plan(
        closes=[], resumes=[], launches=[not_due], available_slots=1, now=NOW
    ).actions
    assert actions == []


def test_poll_plan_does_not_launch_an_issue_whose_own_calendar_is_spent():
    # Rejected input: every slot of this issue's own calendar already ran out
    # (`prior == limit`) -- excluded until a human acts, per "al llegar al límite".
    exhausted = rules.LaunchCandidate(
        issue=9, blocked=False, since=NOW - timedelta(days=1), prior=6, limit=6
    )
    actions = rules.poll_plan(
        closes=[], resumes=[], launches=[exhausted], available_slots=1, now=NOW
    ).actions
    assert actions == []


def test_poll_plan_launches_even_though_an_exhausted_resume_elsewhere_cannot_retry():
    # A resume whose own calendar is spent (`prior >= limit`) is not "an external wait
    # not yet elapsed": it needs a human now, like any other escalation, and must not
    # freeze every launch in the product until one acts.
    exhausted = rules.ResumeCandidate(
        issue=5, reason="account_limit", since=NOW - timedelta(days=1), prior=24, limit=24
    )
    ready = rules.LaunchCandidate(issue=9, blocked=False, since=None, prior=0, limit=6)
    actions = rules.poll_plan(
        closes=[], resumes=[exhausted], launches=[ready], available_slots=1, now=NOW
    ).actions
    assert actions == [rules.PollAction("launch", 9)]


def test_poll_plan_launches_nothing_while_a_pause_elsewhere_still_waits():
    # No se lanza nada mientras haya una espera externa sin vencer en el producto,
    # whether or not a slot is free for the launch.
    not_due = rules.ResumeCandidate(
        issue=5, reason="account_limit", since=NOW - timedelta(minutes=1), prior=0, limit=6
    )
    ready = rules.LaunchCandidate(issue=9, blocked=False, since=None, prior=0, limit=6)
    actions = rules.poll_plan(
        closes=[], resumes=[not_due], launches=[ready], available_slots=1, now=NOW
    ).actions
    assert actions == []


def test_poll_plan_called_twice_with_the_same_closes_never_doubles_the_action():
    # `poll_plan` is pure and stateless: not relaunching an already-registered issue is
    # the caller's own bookkeeping (the launches ledger), never this function's memory.
    once = rules.poll_plan(closes=[7], resumes=[], launches=[], available_slots=1, now=NOW).actions
    twice = rules.poll_plan(closes=[7], resumes=[], launches=[], available_slots=1, now=NOW).actions
    assert once == twice == [rules.PollAction("close", 7)]


def _ready_launch() -> rules.LaunchCandidate:
    return rules.LaunchCandidate(issue=9, blocked=False, since=None, prior=0, limit=6)


def test_poll_plan_blocks_a_launch_while_the_last_account_limit_slot_still_waits():
    waiting = rules.ResumeCandidate(
        issue=5, reason="account_limit", since=NOW - timedelta(minutes=1), prior=23, limit=24
    )
    actions = rules.poll_plan(
        closes=[], resumes=[waiting], launches=[_ready_launch()], available_slots=1, now=NOW
    ).actions
    assert actions == []


def test_poll_plan_retakes_an_account_limit_pause_on_the_flat_calendar():
    due = rules.ResumeCandidate(
        issue=5, reason="account_limit", since=NOW - timedelta(minutes=16), prior=12, limit=24
    )
    actions = rules.poll_plan(
        closes=[], resumes=[due], launches=[], available_slots=1, now=NOW
    ).actions
    assert actions == [rules.PollAction("resume", 5)]


def test_poll_plan_retakes_hourly_once_the_chase_max_is_reached():
    # GH-239 edits the case that asserted nothing was retaken at `chase_prior=96`.
    since = NOW - timedelta(minutes=16)
    over = rules.ResumeCandidate(
        issue=5, reason="account_limit", since=since, prior=2, limit=24, chase_prior=96
    )
    # The hourly slot is 60 minutes after the pause: at 16 it is not due, and the
    # waiting pause still blocks the launch.
    actions = rules.poll_plan(
        closes=[], resumes=[over], launches=[_ready_launch()], available_slots=1, now=NOW
    ).actions
    assert actions == []
    due = replace(over, since=NOW - timedelta(minutes=61))
    actions = rules.poll_plan(
        closes=[], resumes=[due], launches=[], available_slots=1, now=NOW
    ).actions
    assert actions == [rules.PollAction("resume", 5)]
    spent = replace(over, chase_prior=rules.ACCOUNT_LIMIT_CHASE_MAX + 168)
    actions = rules.poll_plan(
        closes=[], resumes=[spent], launches=[_ready_launch()], available_slots=1, now=NOW
    ).actions
    assert actions == [rules.PollAction("launch", 9)]


def test_poll_plan_does_not_retake_nor_block_once_the_interview_ceiling_is_spent():
    since = NOW - timedelta(minutes=16)
    spent = rules.ResumeCandidate(
        issue=5, reason="account_limit", since=since, prior=1, limit=24, ceiling_spent=True
    )
    actions = rules.poll_plan(
        closes=[], resumes=[spent], launches=[_ready_launch()], available_slots=1, now=NOW
    ).actions
    assert actions == [rules.PollAction("launch", 9)]
    open_ceiling = replace(spent, ceiling_spent=False)
    actions = rules.poll_plan(
        closes=[], resumes=[open_ceiling], launches=[], available_slots=1, now=NOW
    ).actions
    assert actions == [rules.PollAction("resume", 5)]


def test_poll_plan_treats_a_zero_limit_as_exhausted_never_as_a_flag():
    for prior in (0, 3):
        zero = rules.ResumeCandidate(
            issue=5, reason="account_limit", since=NOW - timedelta(days=1), prior=prior, limit=0
        )
        assert (
            rules.next_attempt_at(zero.since, zero.prior, zero.limit, NOW, schedule=ACCOUNT) is None
        )
        actions = rules.poll_plan(
            closes=[], resumes=[zero], launches=[_ready_launch()], available_slots=1, now=NOW
        ).actions
        assert actions == [rules.PollAction("launch", 9)]


# --- interrupted_run: the pure decision to retake a run a reboot cut (GH-176) ---


def _interrupted_task(**more) -> dict:
    """An open task a run is in the middle of: no `closed_at`, not escalated, no pull
    request, status `developing`. `more` overrides or adds document keys."""
    return {"status": "developing", **more}


PREVIOUS_BOOT = rules.LockFacts(other_boot=True, alive=False)
SAME_BOOT = rules.LockFacts(other_boot=False, alive=False)
UNKNOWN_BOOT = rules.LockFacts(other_boot=None, alive=False)
CRASHED = rules.LockFacts(other_boot=False, alive=False, crashed_version="abc123")
STOPPED = rules.LockFacts(other_boot=False, alive=False, stopped_deliberately=True)

INTERRUPT_NOW = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)
NO_BUDGET = retakes.Budget(0, None, None)


def _used(n: int, last_minutes_ago: int = 600) -> retakes.Budget:
    last = INTERRUPT_NOW - timedelta(minutes=last_minutes_ago)
    return retakes.Budget(n, last, last) if n else NO_BUDGET


def _interrupted(raw=None, lock=SAME_BOOT, used=NO_BUDGET, **over):
    kwargs = {
        "in_tray": True,
        "document_written_at": INTERRUPT_NOW - timedelta(minutes=10),
        **over,
    }
    task_doc = _interrupted_task() if raw is None else raw
    return rules.interrupted_run(task_doc, lock, used, INTERRUPT_NOW, **kwargs)


@pytest.mark.parametrize(
    ("name", "lock", "expected"),
    [
        ("SIGKILL or OOM in the same boot", SAME_BOOT, "retake"),
        ("a killed scope, boot unknown", UNKNOWN_BOOT, "retake"),
        ("a reboot (shutdown-kept record)", PREVIOUS_BOOT, "retake"),
        ("the graph raised, crash mark", CRASHED, "retake_crash"),
        ("a crash mark of another boot", rules.LockFacts(True, False, "abc123"), "retake_crash"),
    ],
)
def test_every_crash_shape_is_retaken_while_the_budget_is_unspent(name, lock, expected):
    assert _interrupted(lock=lock) == expected, name
    assert _interrupted(lock=lock, used=_used(2)) == expected, name


def test_the_oom_kill_of_this_boot_is_a_retake_named_case():
    # An OOM kill leaves the lock and no crash mark: what used to go straight to the human.
    oom = rules.LockFacts(other_boot=False, alive=False)
    assert _interrupted(lock=oom) == "retake"


def test_a_deliberate_mark_is_never_retaken_whatever_else_the_record_says():
    assert _interrupted(lock=STOPPED) == "none"
    marked_crash = rules.LockFacts(False, False, "abc123", stopped_deliberately=True)
    assert _interrupted(lock=marked_crash) == "none"
    assert _interrupted(lock=rules.LockFacts(True, False, stopped_deliberately=True)) == "none"


def test_a_task_waiting_on_the_owner_or_paused_on_the_account_limit_is_not_retaken():
    assert _interrupted({"status": "waiting_on_human"}) == "none"
    paused = _interrupted_task(escalated="Account limit: resets 7:30pm")
    assert _interrupted(paused) == "none"


def test_a_task_out_of_the_tray_is_not_retaken():
    assert _interrupted(in_tray=False) == "none"
    assert _interrupted(in_tray=False, lock=CRASHED) == "none"
    assert _interrupted({}, in_tray=False) == "none"


def test_a_live_process_is_running_even_with_a_stale_starttime_fed_as_alive():
    alive = rules.LockFacts(other_boot=False, alive=True)
    assert _interrupted(lock=alive) == "running"
    assert _interrupted(lock=rules.LockFacts(True, True)) == "running"
    assert _interrupted(lock=alive, used=_used(3)) == "running"


def test_a_crash_mark_proves_the_process_ended_even_when_the_pid_reads_alive():
    lock = rules.LockFacts(other_boot=False, alive=True, crashed_version="abc123")
    assert _interrupted(lock=lock) == "retake_crash"


def test_no_lock_record_means_there_is_nothing_to_retake():
    assert _interrupted(lock=None) == "none"


def test_a_task_with_any_of_these_fields_is_not_an_interrupted_run():
    for extra in (
        {"closed_at": "2026-10-05T10:00:00.000Z"},
        {"escalated": "needs a human"},
        {"pull_request": "https://github.com/o/r/pull/3"},
    ):
        assert _interrupted(_interrupted_task(**extra), lock=PREVIOUS_BOOT) == "none", extra


def test_a_task_in_a_finished_or_waiting_status_is_not_an_interrupted_run():
    for status in ("ready_for_review", "discarded", "split", "tracker_only", "waiting_on_human"):
        assert _interrupted({"status": status}, lock=PREVIOUS_BOOT) == "none", status


def test_a_falsy_closed_at_escalated_or_pull_request_does_not_stop_a_retake():
    task_doc = _interrupted_task(closed_at=None, escalated="", pull_request=None)
    assert _interrupted(task_doc, lock=PREVIOUS_BOOT) == "retake"


def test_a_document_with_no_status_goes_to_the_human():
    assert _interrupted({}, lock=PREVIOUS_BOOT) == "human"


def test_the_budget_is_shared_so_three_retakes_of_any_shape_spend_it():
    for lock in (SAME_BOOT, PREVIOUS_BOOT, CRASHED, UNKNOWN_BOOT):
        assert _interrupted(lock=lock, used=_used(retakes.RETAKE_MAX - 1)) != "spent"
        assert _interrupted(lock=lock, used=_used(retakes.RETAKE_MAX)) == "spent"


def test_a_stale_dead_lock_of_this_boot_is_the_humans_but_a_fresh_one_is_retaken():
    old = INTERRUPT_NOW - timedelta(hours=25)
    fresh = INTERRUPT_NOW - timedelta(hours=23)
    assert _interrupted(document_written_at=old) == "stale"
    assert _interrupted(document_written_at=old, lock=UNKNOWN_BOOT) == "stale"
    assert _interrupted(document_written_at=fresh) == "retake"
    # A reboot and a crash mark are explained by what killed them, so age does not make them stale.
    assert _interrupted(document_written_at=old, lock=PREVIOUS_BOOT) == "retake"
    assert _interrupted(document_written_at=old, lock=CRASHED) == "retake_crash"
    assert _interrupted(document_written_at=None) == "retake"  # unknown is not stale


def test_a_stale_lock_is_stale_even_with_the_budget_spent():
    old = INTERRUPT_NOW - timedelta(hours=25)
    assert _interrupted(document_written_at=old, used=_used(3)) == "stale"


def test_the_first_retake_of_a_dead_lock_is_immediate_and_the_second_follows_the_calendar():
    just_now = INTERRUPT_NOW
    assert _interrupted(document_written_at=just_now) == "retake"
    assert _interrupted(used=_used(1, last_minutes_ago=29)) == "calendar"
    assert _interrupted(used=_used(1, last_minutes_ago=30)) == "retake"
    assert _interrupted(used=_used(2, last_minutes_ago=59)) == "calendar"
    assert _interrupted(used=_used(2, last_minutes_ago=60)) == "retake"


def test_a_second_crash_retake_waits_on_the_calendar_too():
    assert _interrupted(lock=CRASHED, used=_used(1, last_minutes_ago=5)) == "calendar"


def test_a_live_process_stays_running_even_when_the_boot_is_another():
    alive = rules.LockFacts(other_boot=True, alive=True)
    assert _interrupted(lock=alive) == "running"


def test_poll_plan_orders_closes_then_retakes_then_resumes_then_a_launch():
    due = rules.ResumeCandidate(
        issue=2, reason="account_limit", since=NOW.replace(hour=0), prior=0, limit=6
    )
    actions = rules.poll_plan(
        closes=[8],
        retakes=[6, 4],
        resumes=[due],
        launches=[_ready_launch()],
        available_slots=3,
        now=NOW,
    ).actions
    assert actions == [
        rules.PollAction("close", 8),
        rules.PollAction("retake", 4),
        rules.PollAction("retake", 6),
        rules.PollAction("resume", 2),
    ]


def test_poll_plan_launches_after_a_retake_only_when_a_slot_remains():
    plan = dict(closes=[], resumes=[], launches=[_ready_launch()], now=NOW)
    assert rules.poll_plan(retakes=[4], available_slots=2, **plan).actions == [
        rules.PollAction("retake", 4),
        rules.PollAction("launch", 9),
    ]
    assert rules.poll_plan(retakes=[4], available_slots=1, **plan).actions == [
        rules.PollAction("retake", 4)
    ]


def test_poll_plan_never_spends_more_slots_than_available_on_retakes_resumes_and_a_launch():
    since = NOW.replace(hour=0)
    resumes = [
        rules.ResumeCandidate(issue=n, reason="upstream", since=since, prior=0, limit=6)
        for n in (1, 2)
    ]
    for slots in range(0, 6):
        actions = rules.poll_plan(
            closes=[],
            retakes=[10, 11, 12],
            resumes=resumes,
            launches=[_ready_launch()],
            available_slots=slots,
            now=NOW,
        ).actions
        spent = [a for a in actions if a.kind != "close"]
        assert len(spent) == min(slots, 6), slots


def test_poll_plan_gives_retakes_the_slots_before_resumes():
    since = NOW.replace(hour=0)
    resume = rules.ResumeCandidate(issue=1, reason="upstream", since=since, prior=0, limit=6)
    actions = rules.poll_plan(
        closes=[], retakes=[9], resumes=[resume], launches=[], available_slots=1, now=NOW
    ).actions
    assert actions == [rules.PollAction("retake", 9)]


def test_poll_plan_retakes_nothing_when_the_cap_is_full():
    actions = rules.poll_plan(
        closes=[], retakes=[9], resumes=[], launches=[], available_slots=0, now=NOW
    ).actions
    assert actions == []


def test_poll_plan_retakes_do_not_unblock_a_launch_while_a_resume_still_waits():
    not_due = rules.ResumeCandidate(
        issue=5, reason="account_limit", since=NOW - timedelta(minutes=1), prior=0, limit=6
    )
    actions = rules.poll_plan(
        closes=[],
        retakes=[4],
        resumes=[not_due],
        launches=[_ready_launch()],
        available_slots=3,
        now=NOW,
    ).actions
    assert actions == [rules.PollAction("retake", 4)]


# An approval settles its own subtask's earlier blocking records (GH-201, ADR-0015 addendum).


def _approved(state, subtask="api", version=2, findings=()):
    """`state` after `subtask`'s review at `version` approved: the settlement the approval
    appends, plus that review's own findings, exactly as `review.py` appends them."""
    settled = rules.settled_on_approval(state, subtask, version, list(findings))
    return {
        **state,
        "findings": [
            *state.get("findings", []),
            *rules.finding_records(subtask, version, findings),
        ],
        "approval_settled": [*state.get("approval_settled", []), *settled],
    }


def _statuses(state):
    return {row["claim"]: row["status"] for row in rules.findings_rows(state)}


def test_an_approval_closes_its_own_subtasks_earlier_blocking_row():
    """The apostrophe GH-107 shape: a v1 blocking, a v2 approval with nothing to settle."""
    state = {"findings": rules.finding_records("api", 1, [found()])}
    settled = rules.settled_on_approval(state, "api", 2, [])
    assert settled == [
        {"subtask": "api", "location": "x.py:1", "claim": "double count", "version": 2}
    ]
    approved = _approved(state)
    assert _statuses(approved) == {"double count": "fixed"}
    assert rules.open_findings(approved) == []


def test_an_approval_never_settles_what_is_not_its_subtasks_blocking_record():
    """Each input here must leave the row open: approval is a verdict on this subtask's own
    earlier blocking records and nothing else."""
    rejected = {
        "its own important": rules.finding_records("api", 1, [found(severity="important")]),
        "a plan-scope row": rules.finding_records(
            "api", 1, [found(scope="plan", severity="important")]
        ),
        "a blocking lowered to important": rules.finding_records(
            "api", 1, rules.lower_unbacked_blocks([found(scope="plan")])[0]
        ),
        "a sister's blocking at the same key": rules.finding_records("domain", 1, [found()]),
        "its own observation": rules.finding_records("api", 1, [found(severity="observation")]),
    }
    for name, records in rejected.items():
        state = {"findings": records}
        assert rules.settled_on_approval(state, "api", 2, []) == [], name
        assert {r["status"] for r in rules.findings_rows(_approved(state))} == {"open"}, name


def test_a_key_raised_by_both_the_approved_subtask_and_a_sister_stays_open():
    state = {
        "findings": [
            *rules.finding_records("api", 1, [found()]),
            *rules.finding_records("domain", 1, [found()]),
        ]
    }
    (row,) = rules.findings_rows(_approved(state))
    assert row["status"] == "open" and row["subtask"] == "api, domain"


def test_a_sisters_row_at_the_same_location_with_another_claim_stays_open():
    state = {
        "findings": [
            *rules.finding_records("api", 1, [found()]),
            *rules.finding_records("domain", 1, [found(claim="something else")]),
        ]
    }
    assert _statuses(_approved(state)) == {"double count": "fixed", "something else": "open"}


def test_a_same_key_important_keeps_the_row_open_after_the_approval():
    """The blocking is covered, the important beside it is not: the row is one key."""
    state = {
        "findings": [
            *rules.finding_records("api", 1, [found()]),
            *rules.finding_records("api", 1, [found(severity="important")]),
        ]
    }
    assert rules.settled_on_approval(state, "api", 2, []) != []
    assert _statuses(_approved(state)) == {"double count": "open"}


def test_an_approval_that_raises_the_key_again_settles_nothing():
    state = {"findings": rules.finding_records("api", 1, [found()])}
    again = [found(severity="important")]
    assert rules.settled_on_approval(state, "api", 2, again) == []
    assert _statuses(_approved(state, findings=again)) == {"double count": "open"}


def test_an_approval_at_the_first_version_settles_nothing():
    state = {"findings": rules.finding_records("api", 1, [found()])}
    assert rules.settled_on_approval(state, "api", 1, []) == []
    assert _statuses(_approved(state, version=1)) == {"double count": "open"}


def test_an_approval_covers_every_earlier_version_even_with_gaps():
    state = {
        "findings": [
            *rules.finding_records("api", 1, [found()]),
            *rules.finding_records("api", 3, [found()]),
        ]
    }
    assert len(rules.settled_on_approval(state, "api", 5, [])) == 1
    assert _statuses(_approved(state, version=5)) == {"double count": "fixed"}


def test_a_later_regression_reopens_the_row_an_approval_closed():
    """Coverage is per record, never per key: a v3 blocking at the same key is not covered."""
    approved = _approved({"findings": rules.finding_records("api", 1, [found()])})
    assert _statuses(approved) == {"double count": "fixed"}
    regressed = {
        **approved,
        "findings": [*approved["findings"], *rules.finding_records("api", 3, [found()])],
    }
    assert _statuses(regressed) == {"double count": "open"}


def test_a_late_sister_re_raise_stays_open_in_either_append_order():
    state = {"findings": rules.finding_records("api", 1, [found()])}
    approved = _approved(state)
    sister = rules.finding_records("domain", 2, [found()])
    after = {**approved, "findings": [*approved["findings"], *sister]}
    before = {**approved, "findings": [*sister, *approved["findings"]]}
    assert _statuses(after) == {"double count": "open"}
    assert _statuses(before) == {"double count": "open"}


def test_the_reviewers_settled_runs_first_and_is_never_reopened_by_approval_coverage():
    """A location in `settled_findings` closes the row for good, even beside a later record
    no settlement covers."""
    state = {
        "findings": [
            *rules.finding_records("api", 1, [found()]),
            *rules.finding_records("domain", 2, [found()]),
        ],
        "settled_findings": ["x.py:1"],
    }
    assert _statuses(state) == {"double count": "fixed"}
    assert _statuses(_approved(state)) == {"double count": "fixed"}


def test_an_approval_does_not_close_a_key_the_integration_also_raised():
    """`api` and `integration` both raised it; `api` approving at v2 leaves it open until
    the integration review settles it."""
    state = {
        "findings": [
            *rules.finding_records("api", 1, [found()]),
            *rules.finding_records(INTEGRATION, 1, [found()]),
        ]
    }
    assert _statuses(_approved(state)) == {"double count": "open"}
    settled = {**_approved(state), "settled_findings": ["x.py:1"]}
    assert _statuses(settled) == {"double count": "fixed"}


# --- GH-204: what delivery does with a remote task branch that has diverged ----------


def _pr(number, state):
    return BranchPullRequest(number, state, f"https://github.com/o/r/pull/{number}")


def _plan(remote="abc123", in_head=False, prs=(), in_archive=False):
    return rules.push_plan(remote, in_head, list(prs), in_archive)


def test_push_plan_pushes_when_the_remote_has_no_branch_or_is_inside_head():
    assert _plan(remote=None).kind == "push"
    assert _plan(in_head=True).kind == "push"
    # Pull requests are never consulted for a remote that fast-forwards: even an open
    # one does not matter.
    assert _plan(in_head=True, prs=[_pr(1, "OPEN")]).kind == "push"


def test_push_plan_refuses_a_diverged_branch_with_an_open_pull_request():
    plan = _plan(prs=[_pr(1, "CLOSED"), _pr(2, "OPEN")], in_archive=True)
    # A refusal still carries the observed remote sha, so its reason can name it.
    assert (plan.kind, plan.reason, plan.old_sha) == ("refuse", "open_pull_request", "abc123")


def test_push_plan_refuses_a_merged_pull_request_and_open_wins_over_merged():
    merged = _plan(prs=[_pr(1, "CLOSED"), _pr(3, "MERGED")], in_archive=True)
    assert (merged.kind, merged.reason) == ("refuse", "merged_pull_request")
    both = _plan(prs=[_pr(3, "MERGED"), _pr(4, "OPEN")])
    assert both.reason == "open_pull_request"


def test_push_plan_replaces_when_every_pull_request_is_closed():
    plan = _plan(prs=[_pr(1, "CLOSED"), _pr(2, "CLOSED")])
    assert (plan.kind, plan.old_sha, plan.reason) == ("replace", "abc123", None)


def test_push_plan_with_no_pull_request_replaces_only_its_own_archive():
    assert _plan(in_archive=True).kind == "replace"
    assert _plan(in_archive=True).old_sha == "abc123"
    refused = _plan(in_archive=False)
    assert (refused.kind, refused.reason) == ("refuse", "unowned_divergence")


def test_archived_task_branches_are_this_tasks_own_in_both_spellings():
    refs = [
        "archive/run1-abc1234/agentic/GH-1",
        "archive/run2-unknown/agentic/GH-1",
        "archive/run3-04abd2c/GH-1",
        "archive/run1-abc1234/agentic/GH-12",
        "archive/run1-abc1234/GH-12",
        "archive/run1-abc1234/agentic/GH-1.s2",
        "archive/run1-abc1234/GH-1.s2",
        "agentic/GH-1",
        "archive/other/agentic/GH-1",
    ]
    assert rules.archived_task_branches(refs, "GH-1") == [
        "archive/run1-abc1234/agentic/GH-1",
        "archive/run2-unknown/agentic/GH-1",
        "archive/run3-04abd2c/GH-1",
    ]
    assert rules.archived_task_branches(refs, "GH-12") == [
        "archive/run1-abc1234/agentic/GH-12",
        "archive/run1-abc1234/GH-12",
    ]


def test_replace_record_sets_on_a_replace_and_clears_on_a_refusal():
    replace_plan = _plan(prs=[_pr(1, "CLOSED")])
    assert rules.replace_record(None, replace_plan, False) == "abc123"
    assert rules.replace_record("old", replace_plan, True) == "abc123"
    refuse = _plan(prs=[_pr(1, "OPEN")])
    assert rules.replace_record("old", refuse, False) is None


def test_replace_record_clears_after_a_lost_lease_and_keeps_after_a_landed_replace():
    push = _plan(remote="new", in_head=True)
    # Lost lease: the remote is still (or contains) the recorded sha.
    assert rules.replace_record("old", push, recorded_in_remote=True) is None
    # Landed replace: the remote is our pushed head, which does not contain `old`.
    assert rules.replace_record("old", push, recorded_in_remote=False) == "old"
    # Nothing recorded, nothing to keep.
    assert rules.replace_record(None, push, recorded_in_remote=False) is None
    # An absent remote with a recorded sha: the remote no longer contains it either.
    assert rules.replace_record("old", _plan(remote=None), False) == "old"


def test_push_refused_reason_names_the_branch_the_sha_and_the_pull_requests():
    plan = _plan(prs=[_pr(1, "CLOSED"), _pr(2, "OPEN")])
    reason = rules.push_refused_reason(plan, [_pr(1, "CLOSED"), _pr(2, "OPEN")], "agentic/GH-9")
    assert "agentic/GH-9" in reason and "abc123" in reason and "#2" in reason
    assert "open" in reason.lower()
    merged = rules.push_plan("abc123", False, [_pr(5, "MERGED")], False)
    assert "merged" in rules.push_refused_reason(merged, [_pr(5, "MERGED")], "agentic/GH-9").lower()
    unowned = rules.push_plan("abc123", False, [], False)
    text = rules.push_refused_reason(unowned, [], "agentic/GH-9")
    assert "abc123" in text and "archive" in text.lower()


def test_replaced_note_names_the_sha_and_how_to_recover_it():
    note = rules.replaced_note("abc123", [_pr(1, "CLOSED"), _pr(2, "CLOSED")], "agentic/GH-9")
    assert "`agentic/GH-9`" in note and "`abc123`" in note
    assert "#1" in note and "#2" in note
    assert "git push origin abc123:refs/heads/" in note
    bare = rules.replaced_note("abc123", [], "agentic/GH-9")
    assert "`abc123`" in bare and "#" not in bare


def test_entering_carries_the_landing_restart_and_adds_nothing_when_there_is_nothing():
    task = {"id": "GH-1", "title": "t", "description": "plain"}
    assert rules.entering(task, cap=False, carried=Carried(1, 2.5, "", "", ())) == {
        **task,
        "landing_restarts": 1,
        "landing_cost_carried": 2.5,
    }
    assert rules.entering(task, cap=False, carried=Carried(0, 0.0, "", "", ())) == task
    assert rules.entering(task, cap=False, carried=None) == task


HUMAN_TEXT = (
    "### Decision 1\n\nEscalated: the plan did not fit\n\nSplit it in two.\n\n"
    "### Decision 2\n\nKeep the CLI as is."
)


def test_entering_seeds_the_human_section_verbatim_and_the_next_decision_is_numbered_three():
    task = {"id": "GH-1", "title": "t", "description": "plain"}
    entered = rules.entering(task, cap=False, carried=Carried(0, 0.0, "", HUMAN_TEXT, ()))
    assert entered == {**task, "sections": {"Human": HUMAN_TEXT}}
    assert "landing_restarts" not in entered and "landing_cost_carried" not in entered
    grown = rules.human_section(cast(Any, entered), None, "Another call.")
    assert "### Decision 3\n\nAnother call." in grown
    assert grown.startswith(HUMAN_TEXT)


def test_entering_with_a_restart_and_a_human_section_carries_both():
    task = {"id": "GH-1", "title": "t", "description": "plain"}
    entered = rules.entering(task, cap=False, carried=Carried(1, 2.5, "diag", HUMAN_TEXT, ()))
    assert entered["sections"] == {"Human": HUMAN_TEXT}
    assert (entered["landing_restarts"], entered["landing_cost_carried"]) == (1, 2.5)
    assert "diag" not in str(entered["sections"])


def test_entered_human_section_reaches_the_prompt_a_role_of_the_fresh_run_renders():
    task = {"id": "GH-1", "title": "t", "description": "plain"}
    entered = rules.entering(task, cap=False, carried=Carried(0, 0.0, "", HUMAN_TEXT, ()))
    delta = rules.interview_retake_delta(
        cast(Any, entered), INTERVIEW_DEFINITION, "agentic/GH-1", "abc"
    )
    assert f"## Human\n\n{HUMAN_TEXT}" in delta


# --- GH-257: `retake_calendar` is `_calendar`'s body, asked by the landing too ----------------


@pytest.mark.parametrize(
    ("reason", "prior", "chase_prior"),
    [
        ("account_limit", 3, 3),
        ("account_limit", 0, rules.ACCOUNT_LIMIT_CHASE_MAX),
        ("account_limit", 5, rules.ACCOUNT_LIMIT_CHASE_MAX + 4),
        ("upstream", 2, 2),
        ("network", 1, rules.ACCOUNT_LIMIT_CHASE_MAX + 4),
    ],
)
def test_retake_calendar_is_what_calendar_gives_for_the_same_fields(reason, prior, chase_prior):
    candidate = rules.ResumeCandidate(
        7, reason, NOW, prior, len(rules.RETAKE_SCHEDULE), chase_prior
    )
    assert rules.retake_calendar(reason, prior, chase_prior, len(rules.RETAKE_SCHEDULE)) == (
        rules._calendar(candidate)
    )


def test_retake_calendar_names_the_flat_hourly_and_growing_calendars():
    limit = len(rules.RETAKE_SCHEDULE)
    flat = rules.retake_calendar("account_limit", 2, 2, limit)
    assert flat == (rules.ACCOUNT_LIMIT_SCHEDULE, 2, limit)
    past = rules.ACCOUNT_LIMIT_CHASE_MAX
    assert rules.retake_calendar("account_limit", 2, past + 3, limit) == (
        rules.ACCOUNT_LIMIT_HOURLY,
        3,
        len(rules.ACCOUNT_LIMIT_HOURLY),
    )
    assert rules.retake_calendar("upstream", 2, past, limit) == (rules.RETAKE_SCHEDULE, 2, limit)


@pytest.mark.parametrize(
    ("kind", "counts"),
    [("role", True), ("land_model", True), ("merge", False), ("land_checks", False)],
)
def test_only_the_children_that_can_spend_a_model_count_against_the_cap(kind, counts):
    assert rules.counts_against_cap(kind) is counts


def test_counts_against_cap_decides_every_run_kind():
    for kind in get_args(rules.RunKind):
        assert isinstance(rules.counts_against_cap(kind), bool)


# `adr_probe_wanted` is the one answer to "should the ADR-collision read run", derived from the
# order of `auto_merge_decision` the way `conflict_probe_wanted` is.

PROBE_HEAD = "a" * 40


def _probe_facts(**over) -> rules.MergeFacts:
    base = rules.MergeFacts(
        open_escalation=False,
        task_id="GH-9",
        status="ready_for_review",
        reviewed_unit_approved=True,
        reviewed_head=PROBE_HEAD,
        open_blocking=0,
        open_important=0,
        pr_state="OPEN",
        pr_head=PROBE_HEAD,
        in_eval_set=False,
        touched_paths=("docs/adr/0004-x.md",),
        attempts=0,
        checks_head=None,
        checks_master=None,
        checks_passed=None,
        current_master=None,
    )
    return replace(base, **over)


def test_the_adr_probe_is_wanted_for_a_ready_task_with_an_open_pull_request():
    assert rules.adr_probe_wanted(_probe_facts()) is True


def test_the_adr_probe_is_not_wanted_for_a_task_that_is_not_ready():
    assert rules.adr_probe_wanted(_probe_facts(status="developing")) is False


def test_the_adr_probe_is_not_wanted_for_a_pull_request_that_is_not_open():
    assert rules.adr_probe_wanted(_probe_facts(pr_state="CLOSED")) is False
    assert rules.adr_probe_wanted(_probe_facts(pr_state=None)) is False


def test_the_adr_probe_is_wanted_for_an_unapproved_task_because_the_collision_comes_first():
    """The order is the decision's, not a list kept beside it: `adr_number_taken` is ahead of
    `not_approved`, so an unapproved head with a collision is a renumber, not a re-review."""
    facts = _probe_facts(reviewed_unit_approved=False)
    assert rules.auto_merge_decision(facts) == rules.MergeDecision("refuse", "not_approved")
    assert rules.adr_probe_wanted(facts) is True


def test_the_adr_probe_gate_ignores_the_collision_fact_it_is_asked_to_derive():
    renaming = Renaming((("docs/adr/0004-x.md", "docs/adr/0010-x.md"),), {})
    for known in (None, renaming):
        assert rules.adr_probe_wanted(replace(_probe_facts(), adr_collision=known)) is True


# The estimate's one home (invariants 1-3, 6): the thresholds, the factor, the decision
# and the reading of the estimate in force live only in `rules`.


def test_estimate_fits_at_the_limits_and_not_one_past():
    assert rules.estimate_fits(150, 40, None)
    assert not rules.estimate_fits(150.01, 40, None)
    assert not rules.estimate_fits(150, 41, None)


def test_estimate_fits_decides_on_the_larger_of_the_estimate_and_the_history_reference():
    # A declared 100 that the bucket's p90 says is 200 does not fit: never the estimate alone.
    assert not rules.estimate_fits(100, 10, 200.0)
    # A reference below the estimate changes nothing.
    assert rules.estimate_fits(100, 10, 50.0)
    assert not rules.estimate_fits(160, 10, 50.0)


def _size(hand_files=1, hand_lines=1, test_lines=0):
    return size_budget.PlanSize(hand_files, hand_lines, test_lines)


def test_a_plan_with_no_size_is_judged_by_the_cost_line_and_the_legacy_file_limit():
    # The shape of a plan or document written before the size fields (invariant 3).
    assert rules.estimate_fits(150, size_budget.LEGACY_FILES, None, None)
    assert not rules.estimate_fits(150, size_budget.LEGACY_FILES + 1, None, None)
    assert size_budget.legacy_fits(size_budget.LEGACY_FILES)
    assert not size_budget.legacy_fits(size_budget.LEGACY_FILES + 1)
    assert not rules.estimate_fits(150.01, 1, None, None)


def test_a_size_replaces_the_file_count_and_the_cost_line_stays_a_secondary_check():
    # 90 files in total would be refused by the legacy limit; the size is what is judged.
    assert rules.estimate_fits(20, 90, None, _size())
    assert not rules.estimate_fits(150.01, 1, None, _size())
    assert not rules.estimate_fits(100, 1, 200.0, _size())


def test_declared_hand_written_files_are_judged_times_the_floor_factor_rounded_up():
    ratio = size_budget.UNPROVEN_RATIO
    ten = size_budget.HAND_FILES * 2 // 3
    assert size_budget.HAND_FILES == ten * ratio  # 10 files judged 15: on the cap, fits
    assert rules.estimate_fits(20, 1, None, _size(hand_files=ten))
    # 11 files judged 16.5, rounded up to 17: over the cap.
    assert not rules.estimate_fits(20, 1, None, _size(hand_files=ten + 1))
    # A smaller factor lets the same declaration through.
    assert rules.estimate_fits(20, 1, None, _size(hand_files=ten + 1), 1.0)


def test_declared_hand_written_lines_are_judged_the_same_way():
    lines = int(size_budget.HAND_LINES / size_budget.UNPROVEN_RATIO)
    assert rules.estimate_fits(20, 1, None, _size(hand_lines=lines))
    assert not rules.estimate_fits(20, 1, None, _size(hand_lines=lines + 1))


def test_test_lines_get_no_factor_and_their_cap_is_their_own():
    assert rules.estimate_fits(20, 1, None, _size(test_lines=size_budget.TEST_LINES))
    assert not rules.estimate_fits(20, 1, None, _size(test_lines=size_budget.TEST_LINES + 1))


def test_estimate_cap_is_twice_the_estimate():
    assert rules.estimate_cap(110.0) == 220.0


def test_estimate_in_force_is_the_last_revision_else_the_plans_estimate_else_none():
    assert rules.estimate_in_force({}) is None
    plan = {"estimate": {"cost_usd": 110.0, "files": 35}}
    assert rules.estimate_in_force(plan) == 110.0
    revised = {
        **plan,
        "estimate_revisions": [
            {"cost_usd": 150.0, "source": "human"},
            {"cost_usd": 190.0, "source": "human"},
        ],
    }
    assert rules.estimate_in_force(revised) == 190.0
    # An empty list of revisions falls back to the plan's estimate, never to zero.
    assert rules.estimate_in_force({**plan, "estimate_revisions": []}) == 110.0


def test_delivered_files_is_the_patch_that_records_the_actual_files():
    assert rules.delivered_files(12) == {"actual_files": 12}


def test_auto_resumable_never_retakes_an_estimate_escalation():
    # Rejected input: an `estimate` pause, even with an external failure before it.
    state = {"pause_log": [_failure_entry("upstream"), _escalation_entry("estimate")]}
    assert rules.auto_resumable(state) is None
    assert rules.auto_resumable({"pause_log": [_escalation_entry("estimate")]}) is None


# --- The split (ADR-0054): a plan that does not fit ends in `split`, not in a build ---

PARTS = [{"title": "First", "body": "Do it.", "depends_on": []}]


def test_after_plan_routes_a_plan_with_parts_to_split_and_one_without_to_integrate():
    assert rules.after_plan({"status": "planned", "parts": PARTS}) == "split"
    assert rules.after_plan({"status": "planned", "parts": []}) == "integrate"
    assert rules.after_plan({"status": "planned"}) == "integrate"
    assert rules.after_plan({"status": "planned", "parts": PARTS, "escalated": "x"}) is None


def test_the_split_marker_round_trips_and_names_its_task_part_and_depth():
    marker = rules.split_marker("GH-12", 3, 2)
    assert marker == "<!-- agentic-split: GH-12 part 3 depth 2 -->"
    assert rules.split_part_of(f"{marker}\nBody") == ("GH-12", 3, 2)
    assert rules.split_part_of(f"Blocked by: #4\n\ntext\n{marker}") == ("GH-12", 3, 2)
    assert rules.split_part_of(rules.split_marker("GH-12", 1, 1)) == ("GH-12", 1, 1)


def test_the_marker_written_before_depth_existed_reads_as_depth_one():
    old = "<!-- agentic-split: GH-12 part 3 -->"
    assert rules.split_part_of(f"{old}\nBody") == ("GH-12", 3, 1)


def test_split_part_of_reads_no_marker_from_text_that_only_resembles_one():
    assert rules.split_part_of("") is None
    assert rules.split_part_of("A plain description of a task.") is None
    assert rules.split_part_of("<!-- agentic-split: GH-12 -->") is None
    assert rules.split_part_of("<!-- agentic:stack-review anchor=abc -->") is None
    assert rules.split_part_of("agentic-split: GH-12 part 3") is None


def test_a_task_that_is_not_a_part_gets_no_split_part_text():
    assert rules.split_part_text(None) == ""


def test_a_part_at_depth_one_is_told_to_write_parts_when_its_subtasks_do_not_fit():
    text = rules.split_part_text(("GH-316", 2, 1))
    assert "part 2" in text and "GH-316" in text
    assert "write `parts`" in text and "estimate honestly" in text
    assert "never `parts`" not in text and "without asking" not in text


def test_a_part_at_depth_two_is_told_to_write_subtasks_only_and_that_the_human_is_asked():
    text = rules.split_part_text(("GH-316", 2, rules.MAX_SPLIT_DEPTH))
    assert "write subtasks only" in text and "asks the human" in text
    assert "estimate honestly" in text and "never `parts`" in text
    assert "write it as `parts`" not in text and "without asking" not in text


def test_the_parts_wording_is_the_original_for_a_task_that_is_not_a_part():
    assert rules.parts_remedy_text(None).startswith("as one task: write it as `parts`")
    assert rules.parts_step_text(None).startswith("8. `### Parts`")
    assert rules.parts_field_text(None).startswith("- `parts`: one entry per part")


def test_the_parts_wording_of_a_part_at_depth_one_is_the_original():
    part = ("GH-316", 2, 1)
    assert rules.parts_remedy_text(part) == rules.parts_remedy_text(None)
    assert rules.parts_step_text(part) == rules.parts_step_text(None)
    assert rules.parts_field_text(part) == rules.parts_field_text(None)


def test_the_parts_wording_of_a_part_at_the_depth_cap_never_offers_parts_as_the_remedy():
    part = ("GH-316", 2, rules.MAX_SPLIT_DEPTH)
    assert rules.parts_step_text(part) == ""
    for text in (rules.parts_remedy_text(part), rules.parts_field_text(part)):
        assert "write it as `parts`" not in text
        assert "instead of subtasks" not in text
        assert "ONLY when the" not in text
    assert "subtasks anyway" in rules.parts_remedy_text(part)
    assert "always empty" in rules.parts_field_text(part)


def _proven_history() -> cost_history.History:
    pair = (PlanSize(2, 20, 0), ActualSize(6, 100, 0, 0))
    return cost_history.History({}, (), (pair,) * PROVEN_PAIRS)


@pytest.mark.parametrize("history", [cost_history.History({}, ()), _proven_history()])
def test_a_part_at_the_depth_cap_is_judged_with_no_margin(history):
    part = ("GH-316", 2, rules.MAX_SPLIT_DEPTH)
    assert rules.part_size_ratio(history, part) == NO_MARGIN


@pytest.mark.parametrize("part_of", [None, ("GH-316", 2, 1)])
def test_a_task_that_can_still_split_is_judged_at_the_history_ratio(part_of):
    assert rules.part_size_ratio(cost_history.History({}, ()), part_of) == UNPROVEN_RATIO
    assert rules.part_size_ratio(_proven_history(), part_of) == (3.0, 5.0)


def test_no_parts_wording_offers_to_build_a_task_whole():
    for part in (None, ("GH-316", 2, 1), ("GH-316", 2, rules.MAX_SPLIT_DEPTH)):
        for text in (
            rules.split_part_text(part),
            rules.parts_remedy_text(part),
            rules.parts_step_text(part),
            rules.parts_field_text(part),
        ):
            assert "built whole" not in text and "build this task whole" not in text


def test_the_last_parts_are_the_ones_no_other_part_depends_on():
    parts = [{"depends_on": []}, {"depends_on": [1]}, {"depends_on": [1]}, {"depends_on": [2, 3]}]
    assert rules.last_part_numbers(cast(Any, parts)) == [4]
    assert rules.last_part_numbers(cast(Any, parts[:3])) == [2, 3]


def test_tracker_with_parts_states_where_the_work_goes():
    text = rules.TRACKER_WITH_PARTS
    assert "tracker_items" in text and "Blocked by:" in text
    assert "tracker_checklist" not in text
    assert "do not write" in text and "part's own" in text
    assert "first line" not in text and "outside a code fence" in text
    assert "re-points" in text and "close #" not in text


def test_split_is_an_end_with_nothing_to_resume():
    done = {"status": "split", "type": "feature", "parts": PARTS}
    assert rules.resumed_status(done) == "split"
    assert rules.resume_target({**done, **rules.resumed(done, None, at=_STAMP)}) is None


def test_a_task_paused_while_splitting_resumes_at_split_without_planning_again():
    paused = {
        "status": "waiting_on_human",
        "type": "feature",
        "parts": PARTS,
        "split_issues": {"1": "https://github.com/o/r/issues/5"},
        **rules.escalation("failure", "gh failed"),
    }
    resumed = task.apply(paused, rules.resumed(paused, None, at=_STAMP))
    assert rules.resume_target(resumed) == "split"


def test_resuming_an_estimate_escalation_of_a_part_replans_without_waiving_the_fit():
    paused = {
        "status": "waiting_on_human",
        "type": "platform_enhancement",
        "parts": PARTS,
        "estimate": {"cost_usd": 400.0, "files": 90},
        **rules.escalation("estimate", "a part of a split does not fit"),
    }
    patch = rules.resumed(paused, "Build it as one.", at=_STAMP)
    assert "fit_waived" not in patch
    assert patch["parts"] == []
    resumed = task.apply(paused, patch)
    assert rules.resume_target(resumed) == "plan"
    # Nothing here decides the estimate in force: only the cap's own resumption does.
    assert "estimate_revisions" not in patch and "estimate" not in patch


def test_resuming_any_other_escalation_leaves_the_fit_alone():
    paused = {"status": "waiting_on_human", "parts": PARTS, **rules.escalation("failure", "x")}
    patch = rules.resumed(paused, None, at=_STAMP)
    assert "fit_waived" not in patch and "parts" not in patch


# GH-294 pin: with no `important` open the decision is what it was before the final
# important pass existed. This table is written first and never edited by that change.

PIN_HEAD = "a" * 40
PIN_MASTER = "b" * 40


def _pin_facts(**over) -> rules.MergeFacts:
    base = rules.MergeFacts(
        open_escalation=False,
        task_id="GH-9",
        status="ready_for_review",
        reviewed_unit_approved=True,
        reviewed_head=PIN_HEAD,
        open_blocking=0,
        open_important=0,
        pr_state="OPEN",
        pr_head=PIN_HEAD,
        in_eval_set=False,
        touched_paths=("agentic/x.py",),
        attempts=1,
        checks_head=PIN_HEAD,
        checks_master=PIN_MASTER,
        checks_passed=True,
        current_master=PIN_MASTER,
    )
    return replace(base, **over)


_PIN_RED = ci.CiVerdict("red", ("t",), ())
_PIN_PENDING = ci.CiVerdict("pending", (), ("t",))
_PIN_CI = {"ci_required": ("t",), "ci_head": PIN_HEAD}

NO_IMPORTANT_DECISIONS = [
    ("no findings", {}, ("merge", None)),
    ("only blocking", {"open_blocking": 2}, ("refuse", "open_findings_blocking")),
    ("not ready", {"status": "developing"}, ("refuse", "not_ready")),
    ("not approved", {"reviewed_unit_approved": False}, ("refuse", "not_approved")),
    ("ci red", {**_PIN_CI, "ci_verdict": _PIN_RED}, ("refuse", "ci_failed")),
    (
        "ci pending, spent",
        {**_PIN_CI, "ci_verdict": _PIN_PENDING, "ci_waited_s": ci.CI_WAIT_MAX_S},
        ("refuse", "ci_missing"),
    ),
    (
        "ci unreadable, spent",
        {
            **_PIN_CI,
            "ci_unreadable": ci.CiUnreadable("gh_unavailable"),
            "ci_waited_s": ci.CI_WAIT_MAX_S,
        },
        ("refuse", "ci_unreadable"),
    ),
    ("checks failed", {"checks_passed": False}, ("refuse", "checks_failed")),
    (
        "checks failed on a conflict",
        {"checks_passed": False, "failed_step": "conflict"},
        ("refuse", "checks_failed"),
    ),
    ("merge conflict", {"conflicts": True}, ("refuse", "merge_conflict")),
    (
        "adr number taken",
        {"adr_collision": Renaming((("docs/adr/0000-x.md", "docs/adr/0001-x.md"),), {})},
        ("refuse", "adr_number_taken"),
    ),
    (
        "attempts exhausted",
        {"checks_master": "d" * 40, "attempts": rules.MERGE_ATTEMPTS_MAX},
        ("refuse", "attempts_exhausted"),
    ),
    (
        "merge failed",
        {"merge_failures": rules.MERGE_CALLS_MAX},
        ("refuse", "merge_failed"),
    ),
    ("checks to run", {"checks_passed": None, "attempts": 0}, ("run_checks", None)),
]


@pytest.mark.parametrize(
    ("over", "expected"),
    [(o, e) for _, o, e in NO_IMPORTANT_DECISIONS],
    ids=[n for n, _, _ in NO_IMPORTANT_DECISIONS],
)
def test_with_no_important_open_the_merge_decision_is_what_it_was(over, expected):
    assert rules.auto_merge_decision(_pin_facts(**over)) == rules.MergeDecision(*expected)


# GH-975: the decisions a pull request may hold to merge beside a head that re-integrates. An
# approved, clean, green pull request whose recorded evidence is on an older master decides
# `run_checks` (no `ci:`) or `ci_run` (`ci:`): the lane admits both, because the merge verb brings
# the evidence on the pair (head, current master) itself.

_OLD_MASTER = "c" * 40


def _stale_pair(**over):
    return rules.MergeFacts(
        **{
            **vars(_pin_facts(checks_master=_OLD_MASTER, conflicts=False)),
            **over,
        }
    )


def test_a_pr_with_checks_on_an_older_master_decides_run_checks_and_the_lane_admits_it():
    decision = rules.auto_merge_decision(_stale_pair())
    assert decision == rules.MergeDecision("run_checks", None)
    assert landing_order.lane_decision_of(decision.kind, decision.reason) == "run_checks"


def test_a_ci_pr_stale_on_master_decides_ci_run_and_the_lane_admits_it():
    facts = _stale_pair(
        **_PIN_CI, ci_verdict=ci.CiVerdict("green", (), ()), ci_fresh=False, ci_untrusted=False
    )
    decision = rules.auto_merge_decision(facts)
    assert decision == rules.MergeDecision("ci_run", None)
    assert landing_order.lane_decision_of(decision.kind, decision.reason) == "ci_run"


def test_a_pr_whose_checks_cover_the_current_master_decides_merge_and_the_lane_admits_it():
    decision = rules.auto_merge_decision(_pin_facts(conflicts=False))
    assert decision == rules.MergeDecision("merge", None)
    assert landing_order.lane_decision_of(decision.kind, decision.reason) == "merge"


def _pair_record(master, outcome):
    return task.MergeCiRecord(
        head=PIN_HEAD,
        master=master,
        tested="d" * 40,
        mode="push",
        published_at="2026-11-03T10:00:00.000Z",
        republished=False,
        superseded=[],
        outcome=outcome,
    )


_CI_STALE = {**_PIN_CI, "ci_verdict": ci.CiVerdict("green", (), ()), "ci_fresh": False}
_STALE_SPENT = tuple(_pair_record(f"{i:040x}", "stale") for i in range(ci.CI_STALE_PAIRS_MAX))

NOT_ADMITTED = {
    "untrusted_no_dispatch": {**_CI_STALE, "ci_untrusted": True},
    "stale_exhausted": {**_CI_STALE, "ci_untrusted": False, "merge_ci": _STALE_SPENT},
    "wait": {**_PIN_CI, "ci_verdict": _PIN_PENDING, "ci_waited_s": 0.0},
    "not_approved": {"reviewed_unit_approved": False},
    "merge_conflict": {"conflicts": True},
}


@pytest.mark.parametrize("over", list(NOT_ADMITTED.values()), ids=list(NOT_ADMITTED))
def test_a_refusal_or_a_wait_is_never_admitted_by_the_lane(over):
    decision = rules.auto_merge_decision(_stale_pair(**over))
    assert decision.kind in {"refuse", "wait"}
    assert landing_order.lane_decision_of(decision.kind, decision.reason) is None


def test_the_untrusted_and_stale_exhausted_pairs_are_the_refusals_the_table_names():
    reasons = {
        name: rules.auto_merge_decision(_stale_pair(**NOT_ADMITTED[name])).reason
        for name in ("untrusted_no_dispatch", "stale_exhausted")
    }
    assert reasons == {
        "untrusted_no_dispatch": "ci_untrusted_no_dispatch",
        "stale_exhausted": "ci_stale_exhausted",
    }


# GH-294: `reported_severity` and the partition of the open `important` findings.


def test_a_blocking_lowered_for_no_evidence_keeps_what_the_reviewer_reported():
    lowered, _ = rules.lower_unbacked_blocks([found(evidence="  ")])
    (record,) = rules.finding_records("api", 1, lowered)
    assert record["severity"] == "observation"
    assert record["reported_severity"] == "blocking"


def test_a_blocking_of_plan_scope_lowered_to_important_keeps_what_the_reviewer_reported():
    lowered, _ = rules.lower_unbacked_blocks([found(scope="plan")])
    (record,) = rules.finding_records("api", 1, lowered)
    assert (record["severity"], record["reported_severity"]) == ("important", "blocking")


def test_a_finding_the_system_did_not_lower_carries_no_reported_severity():
    kept = [
        found(),
        found(claim="b", severity="important"),
        found(claim="c", severity="important", scope="outside"),
    ]
    lowered, _ = rules.lower_unbacked_blocks(kept)
    assert all("reported_severity" not in r for r in rules.finding_records("api", 1, lowered))
    assert all("reported_severity" not in r for r in rules.finding_records("api", 1, kept))


def _part(subtasks, *records):
    """A document with `subtasks` (name -> status) and the raw records `(subtask, claim,
    severity, scope)`, all open."""
    return {
        "subtasks": {name: {"status": status} for name, status in subtasks.items()},
        "findings": [
            {
                "subtask": who,
                "version": 1,
                "location": "x.py:1",
                "claim": claim,
                "severity": severity,
                "scope": scope,
                "category": "spec-behaviour",
                "status": "open",
            }
            for who, claim, severity, scope in records
        ],
    }


def _claims(rows):
    return [row["claim"] for row in rows]


def test_the_partition_sorts_important_rows_by_scope_and_owner():
    state = _part(
        {"domain": "approved", "api": "approved", INTEGRATION: "approved"},
        ("domain", "d", "important", "subtask"),
        ("api, domain", "shared", "important", "subtask"),
        ("api", "p", "important", "plan"),
        ("api", "o", "important", "outside"),
        ("api", "blocking one", "blocking", "subtask"),
        ("api", "a note", "observation", "subtask"),
    )
    part = rules.important_partition(state)
    assert {name: _claims(rows) for name, rows in part.owned.items()} == {
        "domain": ["d", "shared"],
        "api": ["shared"],
    }
    assert _claims(part.plan) == ["p"]
    assert _claims(part.outside) == ["o"]


def test_an_outside_row_is_never_owned_nor_plan():
    state = _part(
        {"api": "approved"},
        ("api", "o", "important", "outside"),
        ("zzz", "o2", "important", "outside"),
    )
    part = rules.important_partition(state)
    assert part.owned == {} and part.plan == ()
    assert _claims(part.outside) == ["o", "o2"]


def test_a_row_whose_name_is_no_subtask_goes_to_the_reviewed_unit():
    state = _part(
        {"api": "approved", INTEGRATION: "approved"}, ("ghost", "g", "important", "subtask")
    )
    assert {n: _claims(r) for n, r in rules.important_partition(state).owned.items()} == {
        INTEGRATION: ["g"]
    }
    single = _part({"api": "approved"}, ("ghost", "g", "important", "subtask"))
    assert list(rules.important_partition(single).owned) == ["api"]


def test_the_partition_reads_open_rows_only():
    state = _part({"api": "approved"}, ("api", "d", "important", "subtask"))
    state["settled_findings"] = ["x.py:1"]
    part = rules.important_partition(state)
    assert part.owned == {} and part.plan == () and part.outside == ()


def test_a_document_with_an_outside_record_parses_and_folds():
    state = _part({"api": "approved"}, ("api", "o", "important", "outside"))
    parsed = document.parse(
        document.render({**state, "id": "GH-1", "title": "t", "description": "d"})
    )
    assert _claims(rules.findings_rows(parsed)) == ["o"]
    assert _claims(rules.open_findings(parsed)) == ["o"]


def test_the_task_s_own_important_refuses_until_the_pass_or_the_follow_up():
    refused = rules.MergeDecision("refuse", "open_findings")
    merged = rules.MergeDecision("merge", None)
    assert rules.auto_merge_decision(_pin_facts(open_important=1)) == refused
    assert (
        rules.auto_merge_decision(_pin_facts(open_important=1, important_pass_done=True)) == merged
    )
    # A document the landing closed before the pass existed lands as it did.
    assert rules.auto_merge_decision(_pin_facts(open_important=1, followups_filed=True)) == merged


def test_an_outside_row_refuses_until_the_follow_up_and_a_done_pass_does_not_cover_it():
    refused = rules.MergeDecision("refuse", "open_findings")
    assert rules.auto_merge_decision(_pin_facts(open_outside=1)) == refused
    assert (
        rules.auto_merge_decision(_pin_facts(open_outside=1, important_pass_done=True)) == refused
    )
    assert rules.auto_merge_decision(_pin_facts(open_outside=1, followups_filed=True)) == (
        rules.MergeDecision("merge", None)
    )


def test_the_blocking_refusal_still_comes_before_the_important_ones():
    facts = _pin_facts(open_blocking=1, open_important=1, open_outside=1)
    assert rules.auto_merge_decision(facts) == rules.MergeDecision(
        "refuse", "open_findings_blocking"
    )


def test_ending_a_task_without_a_delivery_stamps_finished_at_and_nothing_else_does():
    assert rules.finished("discarded", "2026-10-22T10:00:00+00:00") == {
        "status": "discarded",
        "finished_at": "2026-10-22T10:00:00+00:00",
    }
    assert rules.finished("split", "2026-10-22T10:00:00+00:00")["finished_at"]
    with pytest.raises(ValueError, match="ready_for_review"):
        rules.finished("ready_for_review", "2026-10-22T10:00:00+00:00")
    # The document writes the key only when set: one written before it is byte-identical.
    base = {"id": "T-1", "title": "t", "description": "d", "status": "discarded"}
    assert "finished_at" not in document.render(base)
    stamped = document.render({**base, "finished_at": "2026-10-22T10:00:00+00:00"})
    assert "finished_at: '2026-10-22T10:00:00+00:00'" in stamped


# --- crash retake: a run that raised under the graph (GH-308) ---


def test_crash_version_key_strips_dirty_and_refuses_unknown():
    assert rules.crash_version_key("abc123") == "abc123"
    assert rules.crash_version_key("abc123+dirty") == "abc123"
    assert rules.crash_version_key("unknown") is None
    assert rules.crash_version_key(None) is None
    assert rules.crash_version_key("") is None


def test_the_crash_comment_names_both_versions_and_the_count():
    assert (
        rules.crash_retake_comment("abc+dirty", "def", 2, 2)
        == "run raised under abc+dirty; resuming under def (retake 2 of 2)"
    )


def test_poll_plan_crash_retakes_share_the_slots_with_reboot_retakes_lowest_first():
    plan = dict(closes=[], resumes=[], launches=[], now=NOW)
    actions = rules.poll_plan(retakes=[6], crash_retakes=[4, 9], available_slots=2, **plan).actions
    assert actions == [
        rules.PollAction("retake", 4, reason="crash"),
        rules.PollAction("retake", 6),
    ]
    assert rules.PollAction("retake", 6).reason == "reboot"


def test_poll_plan_crash_retakes_take_a_slot_from_resumes_and_launches():
    plan = dict(closes=[], resumes=[], launches=[_ready_launch()], now=NOW)
    only_retake = rules.poll_plan(crash_retakes=[4], available_slots=1, **plan).actions
    assert only_retake == [rules.PollAction("retake", 4, reason="crash")]
    with_launch = rules.poll_plan(crash_retakes=[4], available_slots=2, **plan).actions
    assert with_launch == [
        rules.PollAction("retake", 4, reason="crash"),
        rules.PollAction("launch", 9),
    ]
    assert rules.poll_plan(crash_retakes=[4], available_slots=0, **plan).actions == []


def test_task_spent_is_the_cost_plus_what_a_restart_carried():
    assert rules.task_spent({"cost_usd": 3.0, "landing_cost_carried": 2.5}) == 5.5
    assert rules.task_spent({"cost_usd": 3.0}) == 3.0
    assert rules.task_spent({"landing_cost_carried": 2.0}) == 2.0
    assert rules.task_spent({}) == 0.0


def test_after_integrate_for_a_plan_that_convenes_no_performance_is_what_it_always_was():
    """Golden (GH-318 invariant 1): a state with no `performance` -- every document written
    before QA Performance -- walks the same ladder the node was added into."""
    review = rules.review_section("api")
    plain = {"type": "feature", "flags": {}, "subtasks": {"api": {"status": "approved"}}}
    assert rules.after_integrate({**plain, "runs": [run("Tech Lead", review)]}) == "deliver"
    assert rules.after_integrate({**plain, "performance": []}) == "deliver"
    design = {
        **UX_FLAGS,
        "subtasks": {"api": {"status": "approved"}},
        "runs": [run("Tech Lead", review)],
    }
    assert rules.after_integrate(design) == "verify"
    assert rules.after_integrate(
        {**design, "runs": [*design["runs"], run(roles.PM_FINAL.name)]}
    ) == ("deliver")
    assert rules.after_integrate({"subtasks": {"api": {"status": "pending"}}}) == "pipeline"


def test_a_review_can_be_returned_by_qa_performance_and_an_absent_value_is_review():
    from typing import get_args

    assert "qa_performance" in get_args(task.ReturnedBy)
    assert {"status": "returned"}.get("returned_by", "review") == "review"
    assert {"perf_verdict", "perf_head"} <= set(task.RoleRun.__annotations__)


CHECKLIST = ["Close #12 as a duplicate", "Retitle #14 to 'Triage the rest'"]
TRACKER_PLAN = {"status": "planned", "type": "feature", "tracker_checklist": CHECKLIST}


def test_tracker_marker_names_the_task_and_a_hash_of_the_stripped_items():
    marker = rules.tracker_marker("GH-307", CHECKLIST)
    assert re.fullmatch(r"<!-- agentic-tracker: GH-307 [0-9a-f]{12} -->", marker)
    assert marker == rules.tracker_marker("GH-307", [f"  {i} " for i in CHECKLIST])
    assert marker != rules.tracker_marker("GH-307", CHECKLIST[:1])
    assert marker != rules.tracker_marker("GH-307", CHECKLIST[::-1])
    assert rules.tracker_hash(CHECKLIST) in marker


def test_after_plan_routes_a_plan_of_only_a_checklist_to_tracker_only():
    assert rules.after_plan(TRACKER_PLAN) == "tracker_only"
    assert rules.after_plan({**TRACKER_PLAN, "escalated": "x"}) is None
    # Not the shape: subtasks (the checklist rides the delivery), parts, or no checklist.
    assert rules.after_plan({**TRACKER_PLAN, "subtasks": {"a": {"status": "pending"}}}) == (
        "integrate"
    )
    assert rules.after_plan({**TRACKER_PLAN, "parts": PARTS}) == "split"
    assert rules.after_plan({**TRACKER_PLAN, "tracker_checklist": []}) == "integrate"
    assert rules.after_tracker_only({"status": "tracker_only"}) is None


def test_tracker_only_is_an_end_with_nothing_to_resume():
    done = {"status": "tracker_only", "type": "feature", "tracker_checklist": CHECKLIST}
    assert rules.resumed_status(done) == "tracker_only"
    assert rules.resume_target({**done, **rules.resumed(done, None, at=_STAMP)}) is None
    assert rules.finished("tracker_only", "2026-10-24T10:00:00+00:00") == {
        "status": "tracker_only",
        "finished_at": "2026-10-24T10:00:00+00:00",
    }
    with pytest.raises(ValueError):
        rules.finished(cast(Any, "ready_for_review"), "now")


def test_a_rerooted_task_with_pending_subtasks_is_read_as_the_end_it_is():
    state: Any = {"status": "rerooted", "subtasks": {"a": {"status": "pending"}}}
    assert rules.resumed_status(state) == "rerooted"
    assert rules.resume_target(state) is None


def test_a_rerooted_task_asked_the_fit_question_is_never_planned_again():
    asked: Any = {"status": "rerooted", "type": "feature", "fit_question": True}
    resumed = task.apply(asked, rules.resumed(asked, "narrow it", at=_STAMP))
    assert resumed["plan_due"] is True
    assert rules.resume_target(resumed) is None


@pytest.mark.parametrize("route", ["pm", "developer"])
def test_a_rerooted_task_is_read_before_a_routed_owner_decision(route):
    state: Any = {"status": "rerooted", "owner_decision_route": route}
    assert rules.resume_target(state) is None


def test_a_tracker_only_task_paused_after_the_plan_or_on_a_failed_comment_resumes_into_it():
    paused = {
        "status": "waiting_on_human",
        "type": "feature",
        "tracker_checklist": CHECKLIST,
        **rules.escalation("failure", "tracker only: commenting failed"),
    }
    resumed = task.apply(paused, rules.resumed(paused, None, at=_STAMP))
    assert rules.resume_target(resumed) == "tracker_only"
    # Paused right after the plan (no failed comment): the same road, never `plan`.
    after_plan = {**TRACKER_PLAN, "status": "planned"}
    assert rules.resume_target(after_plan) == "tracker_only"
    # A task with a pull request is over, whatever the checklist says.
    delivered = {**after_plan, "pull_request": "https://github.com/o/r/pull/3"}
    assert rules.resume_target(delivered) is None


# A part whose plan is over the line asks once (GH-338): "build it whole or stop".

PART_OF = ("GH-316", 2, 2)
GH_338_FIT = FitDecision(False, 20.0, 4, 200.0)


def test_the_fit_question_of_a_sized_plan_quotes_the_size_and_the_fields_it_crossed():
    declared = size_budget.PlanSize(11, 120, 700)
    judged = size_budget.judged(declared)
    fit = FitDecision(False, 20.0, 40, None, declared, judged, size_budget.crossed(judged))
    text = rules.fit_question_text("GH-9", PART_OF, fit)
    assert "11 hand-written files, 120 hand-written lines and 700 test lines" in text
    assert f"judged {judged.hand_files} files and {judged.hand_lines} lines" in text
    assert f"{size_budget.HAND_FILES} hand-written files, {size_budget.HAND_LINES} " in text
    assert "declared hand-written files are over" in text
    assert "declared test lines are over" in text
    assert "hand-written lines are over" not in text
    assert "40 files" not in text


def test_the_fit_question_of_the_gh_338_shape_quotes_its_figures_and_blames_the_reference():
    text = rules.fit_question_text("GH-338", PART_OF, GH_338_FIT)
    assert "part 2 of GH-316" in text and "cannot split again" in text
    assert "20.00 USD and 4 files" in text and "200.00 USD" in text
    assert "the history's reference is over the 150 USD limit" in text
    assert "declared cost is over" not in text and "declared files are over" not in text
    assert "not planned" in text and "leave it open" in text and "do not resume" in text
    assert "completed without a merge leaves the parts behind it blocked" in text
    assert "Build it whole" not in text and "builds it whole" not in text
    assert "Narrow the task" in text and "planned again" in text


def test_the_fit_question_names_a_missing_reference_and_the_limit_the_declaration_crossed():
    text = rules.fit_question_text("GH-9", PART_OF, FitDecision(False, 400.0, 90, None))
    assert "no reference for this many subtasks" in text
    assert "declared cost is over the 150 USD limit" in text
    assert "declared files are over the 40 file limit" in text


def test_the_fit_question_without_figures_says_they_are_not_known():
    text = rules.fit_question_text("GH-9", PART_OF, None)
    assert "not known" in text and "cannot split again" in text


def test_the_fit_question_offers_no_way_to_stop_by_resuming():
    for fit in (GH_338_FIT, None):
        lines = rules.fit_question_text("GH-9", PART_OF, fit).splitlines()
        stops = [line for line in lines if line.startswith("- Stop")]
        assert len(stops) == 2
        assert not any("resume" in line and "do not resume" not in line for line in stops)


def test_a_resume_of_a_part_that_never_asked_does_not_write_fit_waived():
    state = {
        "status": "waiting_on_human",
        "type": "feature",
        "subtasks": {"S1": {"status": "pending"}},
        **rules.escalation("estimate", "the task passed twice its estimate"),
    }
    patch = rules.resumed(state, "go on", at=_STAMP)
    assert "fit_waived" not in patch and "fit_question" not in patch


def test_part_over_line_is_one_estimate_escalation_marked_fit_question_with_no_proposal():
    patch = rules.part_over_line("GH-338", PART_OF, GH_338_FIT, at=_STAMP)
    assert patch["escalation_class"] == "estimate" and patch["fit_question"] is True
    assert patch["escalated"] == rules.fit_question_text("GH-338", PART_OF, GH_338_FIT)
    assert patch["status"] == "waiting_on_human" and patch["current_role"] == "PjM"
    assert "proposed_estimate" not in patch
    assert patch["pause_log"] == [{"kind": "escalation", "value": "estimate", "at": _STAMP}]


def test_a_part_paused_over_the_line_and_resumed_with_a_comment_does_not_waive_the_fit():
    paused = {
        "status": "planned",
        "type": "feature",
        "subtasks": {"S1": {"status": "pending"}},
        "estimate": {"cost_usd": 20.0, "files": 4},
        **rules.part_over_line("GH-338", PART_OF, GH_338_FIT, at=_STAMP),
    }
    paused = task.apply({}, paused)
    patch = rules.resumed(paused, "Narrow it to the list.", at=_STAMP)
    assert "fit_waived" not in patch and patch["fit_question"] is False
    assert "estimate_revisions" not in patch


def test_a_part_resumed_after_its_fit_question_is_planned_again_not_built():
    paused = task.apply(
        {
            "status": "planned",
            "type": "platform_enhancement",
            "estimate": {"cost_usd": 20.0, "files": 4},
        },
        rules.part_over_line("GH-338", PART_OF, GH_338_FIT, at=_STAMP),
    )
    resumed = task.apply(paused, rules.resumed(paused, "Narrow it.", at=_STAMP))
    assert rules.resume_target(resumed) == "plan"


def test_a_part_paused_by_the_cap_at_twice_the_estimate_is_not_waived_by_a_resume():
    paused = {
        "status": "waiting_on_human",
        "type": "feature",
        "subtasks": {"S1": {"status": "pending"}},
        "estimate": {"cost_usd": 20.0, "files": 4},
        "proposed_estimate": 60.0,
        **rules.escalation("estimate", "the task passed twice its estimate"),
    }
    patch = rules.resumed(paused, "Go on.", at=_STAMP)
    assert "fit_waived" not in patch and "fit_question" not in patch
    assert patch["estimate_revisions"] == [{"cost_usd": 60.0, "source": "proposed"}]


# --- GH-342: the record is read defensively, the failure block is bounded and total ---


@pytest.mark.parametrize(
    "raw",
    [
        {},
        {"at": "x"},
        {"hash": "a" * 12},
        {"at": "x", "hash": 5},
        {"at": 1, "hash": "h"},
        [],
        "s",
        3,
        None,
    ],
)
def test_tracker_posted_reads_anything_but_a_full_record_as_nothing_posted(raw):
    assert rules.tracker_posted(raw) is None


def test_tracker_posted_returns_a_full_record():
    record = {"at": "2026-10-25T00:00:00+00:00", "hash": "a" * 12}
    assert rules.tracker_posted(record) == record


@pytest.mark.parametrize("items", [[], ["", "  "], ["", "\n", " "]])
def test_tracker_failure_block_is_empty_without_text(items):
    assert rules.tracker_failure_block(items, "ValueError", "p.md") == ""


def test_tracker_failure_block_caps_the_items_and_points_to_the_document():
    twenty = rules.tracker_failure_block([f"i{n}" for n in range(20)], "OSError", "p.md")
    assert twenty.count("- [ ] ") == 20 and "more, in the task document" not in twenty
    more = rules.tracker_failure_block([f"i{n}" for n in range(21)], "OSError", "p.md")
    assert more.count("- [ ] ") == 20
    assert more.endswith("and 1 more, in the task document at `p.md`")
    assert "(`OSError`)" in more


def test_tracker_failure_block_cuts_long_items_and_takes_any_value():
    block = rules.tracker_failure_block(["x" * 500, None, 7, ""], "E", "p.md")
    assert "- [ ] " + "x" * 200 + "…" in block and "x" * 201 not in block
    assert "- [ ] None" in block and "- [ ] 7" in block and block.count("- [ ] ") == 3


def test_tracker_failure_block_never_carries_the_marker_text():
    sneaky = ["see <!-- agentic-tracker: GH-1 abcdefabcdef -->", "Tracker work for you: x"]
    block = rules.tracker_failure_block(sneaky, "E", "p.md")
    assert "agentic-tracker:" not in block
    assert not block.startswith("Tracker work for you: ")
    assert rules.tracker_marker("GH-1", sneaky) not in block


def test_a_lapse_entry_is_logged_but_never_changes_whether_a_pause_is_retaken():
    failed = rules.logged(
        {**rules.escalation("failure", "cut")},
        [
            {
                "role": "Developer",
                "attempt": 1,
                "error": "x",
                "cost_usd": 0.0,
                "session_id": "",
                "reason": "network",
                "section": "Developer: api",
            }
        ],
        at=_STAMP,
    )
    state = {"pause_log": failed["pause_log"]}
    assert rules.auto_resumable(state) == "network"
    lapsed = rules.logged({}, lapses=["ready comment: OSError"], at=_STAMP)
    assert lapsed["pause_log"] == [{"kind": "lapse", "value": "ready comment: OSError"}]
    with_lapse = {"pause_log": [*failed["pause_log"], *lapsed["pause_log"]]}
    assert rules.auto_resumable(with_lapse) == "network"
    assert rules.logged({"a": 1}, at=_STAMP) == {"a": 1, "pause_log": []}


# GH-344 blocker-resolution: a blocker settled by slices, and the queue-blocked line.


def _sliced(**over):
    document = {
        "closed_by_slices": ["#10", "#11"],
        "subtasks": {
            "api": {"reviewed_head": "aaa111"},
            "ui": {"reviewed_head": "bbb222"},
            "integration": {"reviewed_head": "ccc333"},
        },
    }
    return {**document, **over}


def test_slices_landed_heads_are_the_units_heads_without_the_integration_unit():
    assert rules.slices_landed_heads(_sliced()) == ("aaa111", "bbb222")


# --- GH-344 close-after-merge ---


@pytest.mark.parametrize("outcome", ["merged", "merged_with_changes", "auto_merged"])
def test_a_merged_outcome_with_a_merge_commit_closes_the_issue(outcome):
    assert rules.close_after_merge({"delivery_outcome": outcome, "merge_commit": "a" * 40})


@pytest.mark.parametrize("outcome", ["merged", "merged_with_changes", "auto_merged"])
@pytest.mark.parametrize("commit", [None, "", 7])
def test_a_merged_outcome_without_a_merge_commit_does_not_close_the_issue(outcome, commit):
    document = {"delivery_outcome": outcome, **({} if commit is None else {"merge_commit": commit})}
    assert not rules.close_after_merge(document)


@pytest.mark.parametrize(
    "document",
    [
        _sliced(closed_by_slices=[]),
        {k: v for k, v in _sliced().items() if k != "closed_by_slices"},
        _sliced(subtasks={}),
        _sliced(subtasks={"integration": {"reviewed_head": "ccc333"}}),
        _sliced(subtasks={"api": {"reviewed_head": "aaa111"}, "ui": {}}),
        _sliced(subtasks={"api": {"reviewed_head": "aaa111"}, "ui": {"reviewed_head": ""}}),
    ],
)
def test_slices_landed_heads_is_none_without_a_recorded_close_or_a_head_per_unit(document):
    assert rules.slices_landed_heads(document) is None


def test_a_blocker_report_is_truthy_when_any_field_is_non_empty():
    assert not rules.BlockerReport((), (), ())
    assert rules.BlockerReport((3,), (), ())
    assert rules.BlockerReport((), ((3, "no_merge_recorded"),), ())
    assert rules.BlockerReport((), (), (3,))


def _closed(number, reason):
    return rules.BlockerReport((), ((number, reason),), ())


def test_the_queue_blocked_line_names_each_closed_blocker_with_its_reason_code_text():
    reports = [
        _closed(9, "merge_not_in_upstream"),
        _closed(4, "no_merge_recorded"),
        _closed(7, "slices_not_in_upstream"),
    ]
    assert rules.queue_blocked_line(reports) == (
        "agentic: poll: queue blocked by closed issues it cannot resolve: "
        "#4 (no merge recorded), #7 (slices not in upstream), #9 (merge not in upstream)"
    )


def test_the_queue_blocked_line_names_a_shared_blocker_once():
    reports = [_closed(4, "no_merge_recorded"), _closed(4, "no_merge_recorded")]
    line = rules.queue_blocked_line(reports)
    assert line is not None and line.count("#4") == 1


def test_the_queue_blocked_line_is_silent_when_a_candidate_could_launch_or_none_exist():
    assert rules.queue_blocked_line([]) is None
    assert (
        rules.queue_blocked_line([_closed(4, "no_merge_recorded"), rules.BlockerReport()]) is None
    )


def test_the_queue_blocked_line_is_silent_when_no_blocker_is_a_closed_one():
    assert rules.queue_blocked_line([rules.BlockerReport((3,), (), ())]) is None
    assert rules.queue_blocked_line([rules.BlockerReport((), (), (3,))]) is None


def test_an_unknown_only_candidate_adds_nothing_and_does_not_suppress_the_line():
    reports = [_closed(4, "no_merge_recorded"), rules.BlockerReport((), (), (8,))]
    line = rules.queue_blocked_line(reports)
    assert line is not None and "#4" in line and "#8" not in line


@pytest.mark.parametrize(
    "document",
    [
        {"delivery_outcome": "closed", "merge_commit": "a" * 40},
        {"merge_commit": "a" * 40},
        {"status": "tracker_only", "closed_at": "t"},
        {"status": "split", "merge_commit": "a" * 40},
        {"closed_by_slices": []},
        {"closed_by_slices": None},
        {},
    ],
)
def test_anything_but_a_merge_or_closed_slices_does_not_close_the_issue(document):
    assert not rules.close_after_merge(document)


def test_closed_slices_close_the_issue_without_a_merge_commit():
    assert rules.close_after_merge({"closed_by_slices": ["https://github.com/o/r/pull/3"]})


def test_a_pass_before_the_pull_request_does_not_make_the_task_delivered():
    state = {
        "id": "T",
        "subtasks": {"api": {"status": "returned"}},
        "landing": [{"step": "fix_important", "before_pr": True}],
    }
    assert rules.CLOSENESS[rules.closeness(state)] != "delivered"
    assert rules.CLOSENESS[rules.closeness({**state, "pull_request": "u"})] == "delivered"


# --- GH-381: an account_limit pause is retaken at the reset its failure stated -----------

BA = timezone(timedelta(hours=-3))
ESCALATED_0105 = datetime(2026, 10, 27, 1, 5, tzinfo=BA)
RESET_0540 = datetime(2026, 10, 27, 5, 40, tzinfo=BA)


def _reset_candidate(
    *, resets_at: datetime | None = RESET_0540, retaken: bool = False, prior: int = 0, **more: Any
) -> rules.ResumeCandidate:
    return rules.ResumeCandidate(
        5,
        "account_limit",
        ESCALATED_0105,
        prior,
        24,
        more.pop("chase_prior", prior),
        resets_at=resets_at,
        retaken=retaken,
        **more,
    )


def _reset_plan(resume: rules.ResumeCandidate, now: datetime, launches=()):
    return rules.poll_plan(
        closes=[], resumes=[resume], launches=list(launches), available_slots=2, now=now
    )


def test_account_limit_due_is_the_hint_when_no_retake_was_made_yet():
    due = rules.account_limit_due(
        ESCALATED_0105,
        0,
        24,
        RESET_0540,
        schedule=rules.ACCOUNT_LIMIT_SCHEDULE,
        resets_at=RESET_0540,
        retaken=False,
    )
    assert due == RESET_0540


def test_account_limit_due_is_none_a_second_before_the_hint_even_past_the_first_slot():
    # 04:39:59 is hours past the 15-minute slot after the 01:05 comment: the hint rules.
    assert (
        rules.account_limit_due(
            ESCALATED_0105,
            0,
            24,
            RESET_0540 - timedelta(seconds=1),
            schedule=rules.ACCOUNT_LIMIT_SCHEDULE,
            resets_at=RESET_0540,
            retaken=False,
        )
        is None
    )


def test_account_limit_due_without_a_hint_is_next_attempt_at_exactly():
    now = ESCALATED_0105 + timedelta(minutes=16)
    kwargs = {"schedule": rules.ACCOUNT_LIMIT_SCHEDULE}
    assert rules.account_limit_due(
        ESCALATED_0105, 0, 24, now, resets_at=None, retaken=False, **kwargs
    ) == rules.next_attempt_at(ESCALATED_0105, 0, 24, now, **kwargs)
    early = ESCALATED_0105 + timedelta(minutes=14)
    assert (
        rules.account_limit_due(
            ESCALATED_0105, 0, 24, early, resets_at=None, retaken=False, **kwargs
        )
        is None
    )


def test_account_limit_due_after_a_retake_follows_the_calendar_not_the_hint():
    # Escalated again five minutes before the hint's time: the hint (05:40) would say due at
    # 05:40, the calendar's second slot (+15 min) says 05:50.
    since = RESET_0540 - timedelta(minutes=5)
    kwargs = {"schedule": rules.ACCOUNT_LIMIT_SCHEDULE, "resets_at": RESET_0540, "retaken": True}
    assert rules.account_limit_due(since, 1, 24, RESET_0540, **kwargs) is None
    assert rules.account_limit_due(since, 1, 24, since + timedelta(minutes=15), **kwargs) == (
        since + timedelta(minutes=15)
    )
    # An exhausted calendar stays exhausted: spacing and exhaustion always apply to a retake.
    assert rules.account_limit_due(since, 24, 24, RESET_0540 + timedelta(days=1), **kwargs) is None


def test_poll_plan_holds_every_round_before_the_reset_and_resumes_at_it():
    waiting = _reset_candidate()
    launch = rules.LaunchCandidate(issue=9, blocked=False, since=None, prior=0, limit=6)
    for now in (
        ESCALATED_0105 + timedelta(minutes=16),  # past the first calendar slot
        datetime(2026, 10, 27, 3, 0, tzinfo=BA),
        RESET_0540 - timedelta(seconds=1),
    ):
        assert _reset_plan(waiting, now, [launch]).actions == []  # no retake, no new launch
        assert rules.account_paused([waiting], now)
    assert rules.PollAction("resume", 5) in _reset_plan(waiting, RESET_0540, [launch]).actions


def test_a_hint_governed_pause_is_not_exhausted_by_the_calendar_it_skips():
    spent = _reset_candidate(prior=24)
    assert not rules.resume_exhausted(spent)
    assert _reset_plan(spent, RESET_0540).actions == [rules.PollAction("resume", 5)]


def test_after_the_retake_at_the_reset_the_pause_is_not_due_again_on_the_hint():
    since = RESET_0540 - timedelta(minutes=5)
    retaken = replace(_reset_candidate(retaken=True, prior=1), since=since)
    assert _reset_plan(retaken, RESET_0540).actions == []
    assert rules.account_paused([retaken], RESET_0540)
    assert _reset_plan(retaken, since + timedelta(minutes=15)).actions == [
        rules.PollAction("resume", 5)
    ]


def test_a_persisted_account_limit_is_not_governed_by_a_hint():
    persisted = _reset_candidate(
        prior=2, chase_prior=rules.ACCOUNT_LIMIT_CHASE_MAX + len(rules.ACCOUNT_LIMIT_HOURLY)
    )
    assert rules.account_limit_persisted(persisted)
    assert _reset_plan(persisted, RESET_0540).actions == []


# GH-391: the free-space floor and what a held round plans.
_AMPLE = SpaceReading(free_bytes=10**12, free_inodes=10**7)
_FLOOR = 2048 * 1024 * 1024


def _readings(**by_name: SpaceReading) -> dict[str, SpaceReading]:
    """All three volumes ample, except the ones named by `scratch`, `product` and `tmp`."""
    names = {
        "scratch": rules.SCRATCH_VOLUME,
        "product": rules.PRODUCT_VOLUME,
        "tmp": rules.TMP_VOLUME,
    }
    readings = {name: _AMPLE for name in names.values()}
    readings.update({names[key]: reading for key, reading in by_name.items()})
    return readings


def test_space_holds_names_each_volume_under_the_byte_floor_or_the_inode_floor():
    low_bytes = SpaceReading(free_bytes=_FLOOR - 1, free_inodes=10**7)
    low_inodes = SpaceReading(free_bytes=10**12, free_inodes=INODE_FLOOR - 1)
    assert rules.PRODUCT_VOLUME == "product"
    assert rules.space_holds(_readings(), _FLOOR) == ()
    assert rules.space_holds(_readings(tmp=low_bytes), _FLOOR) == ("/tmp",)
    assert rules.space_holds(_readings(scratch=low_inodes), _FLOOR) == ("scratch",)
    assert rules.space_holds(_readings(product=low_bytes), _FLOOR) == ("product",)
    assert rules.space_holds(_readings(product=low_inodes), _FLOOR) == ("product",)


def test_space_holds_names_every_volume_under_the_floor_in_a_stable_order():
    low = SpaceReading(free_bytes=0, free_inodes=0)
    everything = _readings(tmp=low, product=low, scratch=low)
    assert rules.space_holds(everything, _FLOOR) == ("scratch", "product", "/tmp")
    # The order is the rule's, not the mapping's.
    reversed_ = dict(reversed(list(everything.items())))
    assert rules.space_holds(reversed_, _FLOOR) == ("scratch", "product", "/tmp")


def test_space_holds_at_exactly_the_floor_is_not_a_hold():
    exact = SpaceReading(free_bytes=_FLOOR, free_inodes=INODE_FLOOR)
    assert (
        rules.space_holds({rules.SCRATCH_VOLUME: exact, rules.PRODUCT_VOLUME: exact}, _FLOOR) == ()
    )


@pytest.mark.parametrize(
    ("held", "sweeps"),
    [
        ((), False),
        (("scratch",), False),
        (("/tmp",), False),
        (("scratch", "/tmp"), False),
        (("product",), True),
        (("scratch", "product"), True),
        (("product", "/tmp"), True),
        (("scratch", "product", "/tmp"), True),
    ],
)
def test_sweeps_when_held_is_true_only_when_the_product_volume_is_among_the_holds(
    held: tuple[str, ...], sweeps: bool
):
    assert rules.sweeps_when_held(held) is sweeps


def _busy_plan(held: tuple[str, ...]) -> rules.PollPlan:
    return rules.poll_plan(
        closes=[9, 4],
        resumes=[],
        launches=[rules.LaunchCandidate(5, False, None, 0, 3)],
        available_slots=6,
        now=datetime(2026, 10, 27, tzinfo=UTC),
        retakes=[6],
        crash_retakes=[7],
        merges=[8],
        lands=[rules.LandCandidate(10, "land_model"), rules.LandCandidate(11, "land_checks")],
        held=held,
    )


def test_a_held_plan_is_the_closes_alone_and_defers_only_the_launches_by_space():
    open_plan = _busy_plan(())
    assert {a.kind for a in open_plan.actions} >= {"close", "launch", "retake", "merge", "land"}
    held = _busy_plan(("/tmp",))
    assert held.actions == [rules.PollAction("close", 4), rules.PollAction("close", 9)]
    assert held.deferred == [rules.Deferred("launch", 5, "space_held")]


# --- GH-391: `disk_full`, the external reason a measured full disk narrows a failure to ---

FLOOR = 2 * 1024**3
AMPLE = SpaceReading(free_bytes=FLOOR * 10, free_inodes=INODE_FLOOR * 100)


def test_space_narrowed_names_a_disk_under_the_byte_floor():
    low = SpaceReading(free_bytes=FLOOR - 1, free_inodes=AMPLE.free_inodes)
    assert rules.space_narrowed("schema", low, FLOOR, False) == "disk_full"


def test_space_narrowed_names_a_disk_under_the_inode_floor():
    low = SpaceReading(free_bytes=AMPLE.free_bytes, free_inodes=INODE_FLOOR - 1)
    assert rules.space_narrowed("other", low, FLOOR, False) == "disk_full"


def test_space_narrowed_names_an_enospc_caught_as_data_whatever_the_reading_says():
    assert rules.space_narrowed("sdk", AMPLE, FLOOR, True) == "disk_full"
    assert rules.space_narrowed("sdk", None, FLOOR, True) == "disk_full"


def test_space_narrowed_keeps_the_reason_when_space_is_ample_or_unread():
    assert rules.space_narrowed("schema", AMPLE, FLOOR, False) == "schema"
    assert rules.space_narrowed("schema", None, FLOOR, False) == "schema"
    exactly = SpaceReading(free_bytes=FLOOR, free_inodes=INODE_FLOOR)
    assert rules.space_narrowed("schema", exactly, FLOOR, False) == "schema"


def test_space_narrowed_never_narrows_limit_whatever_it_is_given():
    # Rejected input: our own per-attempt cap, with a full disk and an ENOSPC beside it.
    low = SpaceReading(free_bytes=0, free_inodes=0)
    assert rules.space_narrowed("limit", low, FLOOR, True) == "limit"
    assert rules.space_narrowed("limit", low, FLOOR, False) == "limit"


def test_disk_full_is_an_external_reason_a_pause_is_retaken_for():
    assert "disk_full" in rules.EXTERNAL_REASONS
    state = _paused_by(_failure_entry("disk_full"), _escalation_entry("failure"))
    assert rules.auto_resumable(state) == "disk_full"


def test_a_disk_full_pause_keeps_the_label_and_follows_the_retake_calendar():
    state = _paused_by(_failure_entry("disk_full"), _escalation_entry("failure"))
    assert rules.needs_a_human(cast(Any, state))
    assert rules.schedule_for("disk_full") == rules.RETAKE_SCHEDULE


def test_a_disk_full_beside_an_own_failure_is_not_auto_resumable():
    # Rejected input: the epoch also holds a failure of the role's own.
    state = _paused_by(
        _failure_entry("disk_full"), _failure_entry("schema"), _escalation_entry("failure")
    )
    assert rules.auto_resumable(state) is None


def test_poll_plan_retakes_a_disk_full_pause_on_the_retake_calendar():
    due = rules.ResumeCandidate(
        issue=5, reason="disk_full", since=NOW - timedelta(minutes=16), prior=0, limit=6
    )
    early = rules.ResumeCandidate(
        issue=6, reason="disk_full", since=NOW - timedelta(minutes=5), prior=0, limit=6
    )
    actions = rules.poll_plan(
        closes=[], resumes=[due, early], launches=[], available_slots=2, now=NOW
    ).actions
    assert actions == [rules.PollAction("resume", 5)]


def test_the_integration_brief_gains_the_docs_conflict_line_only_when_the_product_declares_docs():
    docs = Docs(generate="make docs", paths=("docs/architecture/generated/**",))
    without = rules.integration_work("Wire it.", ["agentic/GH-1.api"])
    assert rules.integration_work("Wire it.", ["agentic/GH-1.api"], None) == without
    declared = rules.integration_work("Wire it.", ["agentic/GH-1.api"], docs)
    assert declared["brief"] == without["brief"] + conflict_line(docs)
    assert "run `make docs` and commit its output" in declared["brief"]
    assert rules.integration_work("", [], docs) == rules.integration_work("", [])
    assert rules.integration_subtask("", ["b"], docs)["brief"].endswith(conflict_line(docs))


# --- GH-403: Corrida huérfana ---------------------------------------------------------

ORPHAN_NOW = datetime(2026, 10, 28, 12, 0, tzinfo=UTC)


def _orphan(raw: dict[str, Any] | None = None, **over: Any) -> str:
    facts: dict[str, Any] = {
        "live": False,
        "has_lock": False,
        "quiet": True,
        "used": retakes.Budget(0, None, None),
        "now": ORPHAN_NOW,
    }
    return rules.orphaned_run(cast(Any, {"status": "planned", **(raw or {})}), **{**facts, **over})


def test_the_orphan_statuses_are_the_non_terminal_non_waiting_ones_of_task_status():
    ended_or_waiting = {
        "ready_for_review",
        "waiting_on_human",
        "discarded",
        "split",
        "tracker_only",
        "evaluated",
        "rerooted",
    }
    expected = set(get_args(task.Status)) - ended_or_waiting
    assert set(rules.ORPHANED_STATUSES) == expected
    for status in get_args(task.Status):
        verdict = _orphan({"status": status})
        assert verdict == ("retake" if status in expected else "none"), status


@pytest.mark.parametrize(
    "raw",
    [
        {"closed_at": "2026-10-28"},
        {"escalated": "Developer failed"},
        {"pull_request": "https://x/pull/3"},
        {"status": None},
        {"status": "bogus"},
    ],
)
def test_orphaned_run_ignores_a_task_that_is_ended_escalated_delivered_or_unreadable(raw):
    assert _orphan(raw) == "none"
    assert _orphan({"status": "planned", **raw}) == "none"  # an extra field changes nothing


def test_orphaned_run_ignores_a_document_with_no_status():
    assert rules.orphaned_run({}, **_orphan_facts()) == "none"


def _orphan_facts(**over: Any) -> dict[str, Any]:
    return {
        "live": False,
        "has_lock": False,
        "quiet": True,
        "used": retakes.Budget(0, None, None),
        "now": ORPHAN_NOW,
        **over,
    }


def test_orphaned_run_is_never_a_verdict_for_a_live_run_or_a_lock_record():
    assert _orphan(live=True) == "none"
    assert _orphan(has_lock=True) == "none"
    assert _orphan(live=True, quiet=False) == "none"  # the cheaper check wins


def test_orphaned_run_waits_for_the_quiet_hour_only_for_the_first_retake():
    assert _orphan(quiet=False) == "quiet"
    assert _orphan() == "retake"


def _orphan_used(n: int, minutes_ago: int) -> retakes.Budget:
    last = ORPHAN_NOW - timedelta(minutes=minutes_ago)
    return retakes.Budget(n, last, last)


def test_orphaned_run_follows_the_retake_calendar_after_the_first_retake():
    assert _orphan(used=_orphan_used(1, 29)) == "calendar"
    assert _orphan(used=_orphan_used(1, 30)) == "retake"
    assert _orphan(used=_orphan_used(2, 59)) == "calendar"
    assert _orphan(used=_orphan_used(2, 60)) == "retake"


def test_orphaned_run_stops_at_the_shared_cap_whatever_the_calendar_says():
    old = 24 * 60
    assert _orphan(used=_orphan_used(retakes.RETAKE_MAX, old)) == "cap_spent"
    assert _orphan(used=_orphan_used(retakes.RETAKE_MAX - 1, old)) == "retake"
    assert rules.ORPHANED_QUIET == timedelta(hours=1)


def test_orphaned_line_says_how_to_hold_a_waiting_orphan():
    hold = "remove the agentic label to hold it"
    assert rules.orphaned_line(7, "quiet", "60 min") == (
        "agentic: poll: #7 orphaned (no lock): "
        f"not quiet yet (document written within 60 min); {hold}"
    )
    assert rules.orphaned_line(7, "calendar", "13:05") == (
        f"agentic: poll: #7 orphaned (no lock): due at 13:05; {hold}"
    )
    assert rules.orphaned_line(7, "no_slot") == (
        f"agentic: poll: #7 orphaned (no lock): no slot free; {hold}"
    )


def test_orphaned_line_hands_a_spent_or_unreadable_orphan_to_the_human():
    human = "left to the human: agentic resume --issue 7 --from-document"
    assert rules.orphaned_line(7, "cap_spent", "3 of 3") == (
        f"agentic: poll: #7 orphaned (no lock): retake cap spent (3 of 3); {human}"
    )
    assert rules.orphaned_line(7, "lock_unreadable", "bad json") == (
        f"agentic: poll: #7 orphaned (no lock): lock unreadable (bad json); {human}"
    )


def test_the_orphan_comment_prefix_is_a_system_comment_and_collides_with_no_other():
    from agentic.core.process.application import poll, resume

    prefix = poll.RETAKEN_ORPHANED
    assert prefix == "Retaken with no lock: "
    assert prefix in resume.SYSTEM_COMMENTS
    for other in (poll.RETAKEN, poll.RETAKEN_AFTER_CRASH):
        assert not prefix.startswith(other) and not other.startswith(prefix)


def _orphan_plan(**over: Any) -> rules.PollPlan:
    return rules.poll_plan(
        **{
            "closes": [],
            "resumes": [],
            "launches": [],
            "available_slots": 1,
            "now": ORPHAN_NOW,
            **over,
        }
    )


def test_poll_plan_starts_an_orphan_as_a_retake_with_its_own_reason():
    plan = _orphan_plan(orphan_retakes=[7])
    assert plan.actions == [rules.PollAction("retake", 7, reason="orphaned")]
    assert plan.deferred == []


def test_poll_plan_orders_an_orphan_beside_the_other_retakes_by_closeness_and_shares_the_cap():
    plan = _orphan_plan(available_slots=2, retakes=[9], orphan_retakes=[7, 8], closeness={9: 3})
    assert [(a.issue, a.reason) for a in plan.actions] == [(9, "reboot"), (7, "orphaned")]
    assert plan.deferred == [rules.Deferred("orphan", 8, "no_slot")]


def test_poll_plan_defers_every_orphan_when_no_slot_is_left_and_launches_nothing():
    launch = rules.LaunchCandidate(20, False, None, 0, len(rules.LAUNCH_SCHEDULE))
    plan = _orphan_plan(available_slots=0, orphan_retakes=[7], launches=[launch])
    assert plan.actions == []
    assert plan.deferred == [
        rules.Deferred("orphan", 7, "no_slot"),
        rules.Deferred("launch", 20, "no_slot"),
    ]
    assert not any(rules.holds_launches(d) for d in plan.deferred)


def test_a_held_or_land_waiting_round_starts_and_defers_no_orphan():
    assert _orphan_plan(orphan_retakes=[7], held=["scratch"]).actions == []
    assert _orphan_plan(orphan_retakes=[7], held=["scratch"]).deferred == []
    waiting = _orphan_plan(orphan_retakes=[7], others_landing=True)
    assert waiting.actions == [] and waiting.deferred == []


def _cut(reason: str) -> Any:
    return {
        "role": "r",
        "attempt": 1,
        "error": "e",
        "cost_usd": 0.0,
        "session_id": "",
        "reason": reason,
    }


@pytest.mark.parametrize(
    ("retries", "reason", "attempts"),
    [
        (0, "schema", 1),
        (0, "check", 1),
        (0, "stall", 1),
        (-1, "schema", 0),
        (1, "schema", 3),
        (1, "check", 3),
        (1, "stall", 2),
        (1, "max_turns", 2),
        (2, "schema", 3),
        (2, "other", 3),
        (4, "schema", 5),
        (4, "check", 5),
        (4, "stall", 5),
    ],
)
def test_attempts_for_gives_a_format_failure_at_least_three_and_every_other_retries_plus_one(
    retries, reason, attempts
):
    assert rules.attempts_for(reason, retries) == attempts


def test_a_format_failure_never_gets_fewer_attempts_than_any_other_reason():
    for retries in range(0, 8):
        for reason in get_args(FailureReason):
            other = rules.attempts_for(reason, retries)
            assert rules.attempts_for("schema", retries) >= other
            assert rules.attempts_for("check", retries) >= other


def test_retry_turns_is_the_roles_own_cap_with_no_failure():
    assert rules.retry_turns(roles.LANDING_DIAGNOSER, []) == 24


def test_retry_turns_ignores_a_failure_that_is_not_a_max_turns_cut():
    assert rules.retry_turns(roles.LANDING_DIAGNOSER, [_cut("schema")]) == 24


def test_retry_turns_raises_a_listed_role_after_a_max_turns_cut():
    assert rules.retry_turns(roles.LANDING_DIAGNOSER, [_cut("max_turns")]) == 64
    # only the last failure counts
    assert rules.retry_turns(roles.LANDING_DIAGNOSER, [_cut("max_turns"), _cut("other")]) == 24


def test_retry_turns_leaves_an_unlisted_role_at_its_own_cap_after_a_cut():
    assert rules.retry_turns(roles.DEVELOPER, [_cut("max_turns")]) == roles.DEVELOPER.max_turns


@pytest.mark.parametrize("role", [roles.TECH_LEAD_REVIEWER, roles.TECH_LEAD_REVIEWER_LIGHT])
def test_retry_turns_gives_a_reviewer_48_only_after_a_max_turns_cut(role):
    assert rules.retry_turns(role, [_cut("max_turns")]) == 48
    assert rules.retry_turns(role, [_cut("sdk")]) == 20
    assert rules.retry_turns(role, [_cut("max_turns"), _cut("schema")]) == 20
    assert rules.retry_turns(role, []) == 20


def test_retry_turns_table_is_closed_and_read_only():
    assert dict(rules.RETRY_TURNS) == {
        "landing_diagnoser": 64,
        "tech_lead_review": 48,
        "tech_lead_review_light": 48,
    }
    with pytest.raises(TypeError):
        rules.RETRY_TURNS["developer"] = 1  # type: ignore[index]


def test_poll_plan_orders_a_spent_notice_after_the_closes_and_outside_the_cap():
    plan = rules.poll_plan(
        closes=[9],
        resumes=[],
        launches=[],
        available_slots=0,
        now=datetime(2026, 11, 3, tzinfo=UTC),
        retakes=[4],
        spent_retakes=[8, 5],
    )
    assert plan.actions == [
        rules.PollAction("close", 9),
        rules.PollAction("retakes_spent", 5),
        rules.PollAction("retakes_spent", 8),
    ]  # no slot: the retake of 4 starts nothing, the notices need none


def test_poll_plan_keeps_a_spent_notice_in_a_held_round():
    plan = rules.poll_plan(
        closes=[],
        resumes=[],
        launches=[],
        available_slots=2,
        now=datetime(2026, 11, 3, tzinfo=UTC),
        retakes=[4],
        spent_retakes=[5],
        held=["scratch"],
    )
    assert plan.actions == [rules.PollAction("retakes_spent", 5)]


# The instants of the pause log (GH-467, part A): `at` and `ci` are optional, omitted when
# unknown, and no reader of the epoch looks at them.

_AT = "2026-11-06T10:00:00+00:00"
_TIMING = {
    "pushed_at": "2026-11-06T09:00:00+00:00",
    "node_started_at": "2026-11-06T09:01:00+00:00",
    "run_started_at": None,
    "run_ended_at": None,
    "verdict": "no_verdict",
}


def test_resumed_entry_carries_the_instant_it_is_given():
    assert rules.resumed_entry(at=_AT) == {"kind": "resumed", "at": _AT}


def test_resumed_stamps_its_entry():
    state = {"status": "waiting_on_human", "escalated": "x"}
    assert rules.resumed(state, None, at=_AT)["pause_log"] == [{"kind": "resumed", "at": _AT}]


def test_logged_stamps_failures_and_the_escalation_but_never_a_lapse():
    patch = rules.escalation("failure", "Developer failed")
    failures = [{"role": "Developer", "attempt": 1, "error": "x", "reason": "sdk", "section": "s"}]
    got = rules.logged(patch, failures, ["step: Boom"], at=_AT)["pause_log"]
    assert got == [
        {"kind": "failure", "value": "sdk", "section": "s", "at": _AT},
        {"kind": "escalation", "value": "failure", "at": _AT},
        {"kind": "lapse", "value": "step: Boom"},
    ]


def test_logged_puts_the_ci_timing_on_a_ci_escalation_only():
    ci_patch = rules.escalation("ci", "CI gave no verdict")
    got = rules.logged(ci_patch, at=_AT, ci=cast(Any, _TIMING))["pause_log"]
    assert got == [{"kind": "escalation", "value": "ci", "at": _AT, "ci": _TIMING}]
    other = rules.logged(rules.escalation("cap", "stopped"), at=_AT, ci=cast(Any, _TIMING))
    assert other["pause_log"] == [{"kind": "escalation", "value": "cap", "at": _AT}]
    assert rules.logged(ci_patch, at=_AT)["pause_log"] == [
        {"kind": "escalation", "value": "ci", "at": _AT}
    ]


def test_auto_resumable_answers_the_same_with_and_without_at():
    bare = {
        "pause_log": [_failure_entry("account_limit"), _escalation_entry("failure")],
    }
    stamped = {"pause_log": [{**e, "at": _AT} for e in bare["pause_log"]]}
    assert rules.auto_resumable(bare) == rules.auto_resumable(stamped) == "account_limit"
    mixed = {"pause_log": [*bare["pause_log"], {"kind": "resumed", "at": _AT}]}
    assert rules.auto_resumable(mixed) is None


def test_a_part_below_the_cap_reads_the_slicing_rules_without_retyping_the_budget():
    text = rules.split_part_text(("GH-1", 2, 1))
    assert rules.SLICING_RULES in text and "kind: migration" in text
    assert "exactly one terminal part" not in text and "closes the parent" in text
    assert "15" not in text and "400" not in text and "600" not in text


# --- GH-616: a run stopped by a signal is retaken; no owed task is skipped silently ---


def test_an_unmarked_dead_same_boot_lock_is_retaken_and_a_marked_one_is_not():
    assert _interrupted(lock=SAME_BOOT) == "retake"
    assert _interrupted(lock=STOPPED) == "none"


def test_orphaned_and_not_interrupted_statuses_partition_every_status():
    every = set(get_args(task.Status))
    orphaned = set(rules.ORPHANED_STATUSES)
    not_interrupted = set(rules._NOT_INTERRUPTED_STATUSES)
    assert orphaned | not_interrupted == every
    assert not orphaned & not_interrupted
    assert not_interrupted == {
        "ready_for_review",
        "discarded",
        "split",
        "tracker_only",
        "evaluated",
        "rerooted",
        "waiting_on_human",
    }


_OWED = {
    "in_tray": True,
    "blocked": False,
    "alive": False,
    "taken": False,
    "already_reported": False,
}


@pytest.mark.parametrize("status", get_args(task.Status))
def test_owed_a_line_is_true_only_for_an_orphaned_status_with_every_flag_clear(status):
    raw = {"status": status}
    assert rules.owed_a_run(raw) is (status in rules.ORPHANED_STATUSES)
    assert rules.owed_a_line(raw, **_OWED) is (status in rules.ORPHANED_STATUSES)


@pytest.mark.parametrize("flag", ["blocked", "alive", "taken", "already_reported"])
def test_owed_a_line_is_false_when_any_flag_is_set_alone(flag):
    assert not rules.owed_a_line({"status": "open"}, **{**_OWED, flag: True})


def test_owed_a_line_is_false_outside_the_tray_or_with_a_closing_field():
    assert not rules.owed_a_line({"status": "open"}, **{**_OWED, "in_tray": False})
    for field in ("closed_at", "escalated", "pull_request"):
        assert not rules.owed_a_run({"status": "open", field: "x"})
    assert not rules.owed_a_run({})


def test_orphaned_line_names_a_stopped_and_an_unaccounted_task():
    assert rules.orphaned_line(7, "stopped") == (
        "agentic: poll: #7 stopped on purpose (agentic stop): not retaken; agentic resume --issue 7"
    )
    assert rules.orphaned_line(7, "unaccounted", "spent") == (
        "agentic: poll: #7 owed a run, not taken this round (spent); agentic resume --issue 7"
    )


def test_orphaned_line_names_an_interrupted_retake_waiting_on_its_calendar():
    assert rules.orphaned_line(7, "retake_calendar", "13:05") == (
        "agentic: poll: #7 interrupted (lock kept): retake due at 13:05; "
        "remove the agentic label to hold it"
    )


# --- GH-621: task_account_paused ---------------------------------------------------------

_TAP_NOW = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)


def _tap_state(*reasons: str, resets_at: datetime | None = None, **more: Any) -> dict:
    failures = [
        cast(
            Any,
            {"reason": r, "section": "Developer: api"}
            | ({"resets_at": resets_at.isoformat()} if resets_at and r == "account_limit" else {}),
        )
        for r in reasons
    ]
    patch = rules.logged(
        {"escalation_class": "failure"}, failures, at=(_TAP_NOW - timedelta(minutes=5)).isoformat()
    )
    return {"status": "open", "pause_log": patch["pause_log"], **more}


def _tap_resumed(state: dict) -> dict:
    entry = rules.resumed_entry(at=_TAP_NOW.isoformat())
    return {**state, "pause_log": [*state["pause_log"], entry]}


def test_an_open_account_limit_epoch_without_a_reset_is_paused():
    assert rules.task_account_paused(cast(Any, _tap_state("account_limit")), _TAP_NOW)


def test_a_reset_in_the_future_is_paused():
    state = _tap_state("account_limit", resets_at=_TAP_NOW + timedelta(hours=1))
    assert rules.task_account_paused(cast(Any, state), _TAP_NOW)


def test_a_reset_in_the_past_is_not_paused():
    state = _tap_state("account_limit", resets_at=_TAP_NOW - timedelta(minutes=1))
    assert not rules.task_account_paused(cast(Any, state), _TAP_NOW)


def test_an_epoch_closed_by_a_resume_is_not_paused():
    state = _tap_resumed(_tap_state("account_limit"))
    assert not rules.task_account_paused(cast(Any, state), _TAP_NOW)


def test_a_failure_other_than_account_limit_is_not_paused():
    assert not rules.task_account_paused(cast(Any, _tap_state("upstream")), _TAP_NOW)


def test_a_delivered_task_is_paused_until_it_is_resumed():
    state = _tap_state("account_limit", status="delivered")
    assert rules.task_account_paused(cast(Any, state), _TAP_NOW)
    assert not rules.task_account_paused(cast(Any, _tap_resumed(state)), _TAP_NOW)


def test_a_mixed_epoch_is_paused_whatever_its_last_failure_keys_the_retake_by():
    state = cast(Any, _tap_state("account_limit", "upstream"))
    assert rules.task_account_paused(state, _TAP_NOW)
    assert rules.auto_resumable(state) == "upstream"


def test_the_task_and_the_poller_disagree_after_a_retake_with_a_passed_reset():
    state = cast(Any, _tap_state("account_limit", resets_at=_TAP_NOW - timedelta(minutes=30)))
    reset = rules.stated_reset(state)

    def candidate(retaken: bool) -> rules.ResumeCandidate:
        return rules.ResumeCandidate(
            7,
            "account_limit",
            _TAP_NOW - timedelta(minutes=5),
            0,
            len(rules.ACCOUNT_LIMIT_SCHEDULE),
            resets_at=reset,
            retaken=retaken,
        )

    assert not rules.task_account_paused(state, _TAP_NOW)
    # `retaken` is the lever: after a retake the calendar governs the poller's candidate, while
    # the task's own stated reset has passed.
    assert rules.account_paused([candidate(retaken=True)], _TAP_NOW)
    assert not rules.account_paused([candidate(retaken=False)], _TAP_NOW)


TRACKER_ITEMS = [{"kind": "human", "question": "Ship it?", "recommendation": "Yes, ship."}]


def test_tracker_only_plan_is_true_for_items_only_checklist_only_and_both():
    assert rules.tracker_only_plan({"tracker_items": TRACKER_ITEMS})
    assert rules.tracker_only_plan({"tracker_checklist": CHECKLIST})
    assert rules.tracker_only_plan({"tracker_items": TRACKER_ITEMS, "tracker_checklist": CHECKLIST})


def test_tracker_only_plan_is_false_without_either_key_or_next_to_subtasks_or_parts():
    assert not rules.tracker_only_plan({})
    assert not rules.tracker_only_plan({"tracker_items": [], "tracker_checklist": []})
    subtasks = {"a": {"status": "pending"}}
    assert not rules.tracker_only_plan({"tracker_items": TRACKER_ITEMS, "subtasks": subtasks})
    assert not rules.tracker_only_plan({"tracker_items": TRACKER_ITEMS, "parts": PARTS})


def test_tracker_hash_and_marker_keep_their_values():
    assert rules.tracker_hash(["  a ", "b"]) == rules.tracker_hash(["a", "b"]) == "7e18f737311b"
    assert rules.tracker_marker("GH-1", ["a", "b"]) == "<!-- agentic-tracker: GH-1 7e18f737311b -->"


def test_escalation_with_tracker_human_writes_the_hashes_and_other_escalations_omit_the_key():
    patch = rules.escalation("questions", "Decide.", tracker_human=["aaa", "bbb"])
    assert patch["tracker_human"] == ["aaa", "bbb"]
    assert patch["escalation_cause"] is None
    assert "tracker_human" not in rules.escalation("questions", "Decide.")
    assert "tracker_human" not in rules.escalation("failure", "x", cause="delivery_transient")


def test_escalation_refuses_tracker_human_with_another_class_or_with_a_cause():
    with pytest.raises(ValueError, match="questions"):
        rules.escalation("failure", "x", tracker_human=["aaa"])
    with pytest.raises(ValueError, match="cause"):
        rules.escalation("questions", "x", cause="delivery_transient", tracker_human=["aaa"])


def test_a_tracker_human_escalation_is_a_human_pause_and_resuming_it_clears_the_hashes():
    patch = rules.logged(
        rules.escalation("questions", "Decide.", tracker_human=["aaa"]), at="2026-11-12T10:00:00Z"
    )
    state = {"pause_log": patch["pause_log"], "tracker_human": patch["tracker_human"]}
    assert rules.auto_resumable(state) is None
    assert rules.pause_kind(patch["pause_log"]) == "human"
    assert "tracker_human" not in get_args(task.MechanicalCause)
    resumed = rules.resumed(state, "Yes.", at="2026-11-12T11:00:00Z")
    assert resumed["tracker_human"] == []
    assert resumed["escalation_cause"] is None


def test_add_tracker_actions_adds_a_hash_keeps_the_first_record_and_adds_answered_once():
    first = {"aaa": {"at": "t1", "url": "u1"}}
    joined = task.add_tracker_actions(None, first)
    assert joined == first
    again = task.add_tracker_actions(
        joined, {"aaa": {"at": "t2", "url": "u2"}, "bbb": {"at": "t3"}}
    )
    assert again == {"aaa": {"at": "t1", "url": "u1"}, "bbb": {"at": "t3"}}
    answered = task.add_tracker_actions(again, {"aaa": {"at": "t9", "answered": "t4"}})
    assert answered["aaa"] == {"at": "t1", "url": "u1", "answered": "t4"}
    kept = task.add_tracker_actions(answered, {"aaa": {"at": "t9", "answered": "t5"}})
    assert kept["aaa"]["answered"] == "t4"
    assert task.apply(
        {"tracker_actions_done": first}, {"tracker_actions_done": {"bbb": {"at": "t"}}}
    )["tracker_actions_done"] == {**first, "bbb": {"at": "t"}}


def test_delta_of_tracker_actions_round_trips_through_apply():
    before = {"tracker_actions_done": {"aaa": {"at": "t1"}}}
    after = {"tracker_actions_done": {"aaa": {"at": "t1", "answered": "t2"}, "bbb": {"at": "t3"}}}
    assert task.apply(before, task.delta(before, after)) == after
    assert task.delta(after, after) == {}


# --- split_parent_state (GH-619 part 3): what the parts of a split parent come to ---

_RESOLVED_PART = ("CLOSED", "COMPLETED", "resolved")


@pytest.mark.parametrize(
    ("parts", "expected"),
    [
        ([], "waiting"),
        ([_RESOLVED_PART, _RESOLVED_PART], "done"),
        ([_RESOLVED_PART, ("OPEN", None, "open")], "waiting"),
        ([("CLOSED", "COMPLETED", "no_merge_recorded")], "waiting"),
        ([("CLOSED", "COMPLETED", "merge_not_in_upstream")], "waiting"),
        ([_RESOLVED_PART, ("CLOSED", "COMPLETED", "unknown")], "waiting"),
        ([("CLOSED", None, "resolved")], "waiting"),
        ([("CLOSED", "NOT_PLANNED", "resolved")], "abandoned"),
        ([("CLOSED", "NOT_PLANNED", "unknown")], "abandoned"),
        ([_RESOLVED_PART, ("CLOSED", "NOT_PLANNED", "resolved")], "abandoned"),
        ([("OPEN", None, "open"), ("CLOSED", "NOT_PLANNED", "resolved")], "abandoned"),
        ([("OPEN", "NOT_PLANNED", "resolved")], "waiting"),
    ],
)
def test_split_parent_state_reads_state_reason_before_the_verdict(parts, expected):
    assert rules.split_parent_state(parts) == expected


def test_resumed_without_tracker_items_keeps_todays_patch():
    patch = rules.resumed({"status": "waiting_on_human"}, "Yes.", at=_STAMP)
    assert patch == {
        "escalated": None,
        "escalation_class": None,
        "escalation_cause": None,
        "tracker_human": [],
        "status": rules.resumed_status({"status": "waiting_on_human"}),
        "questions_for_human": [],
        "pause_log": [rules.resumed_entry(at=_STAMP)],
        "sections": patch["sections"],
    }
    assert "tracker_actions_done" not in patch


def test_resumed_answers_every_tracker_hash():
    state = {"tracker_human": ["aaa", "bbb"]}
    patch = rules.resumed(state, "Yes to both.", at=_STAMP)
    assert patch["tracker_human"] == []
    assert patch["tracker_actions_done"] == {
        "aaa": {"at": _STAMP, "answered": _STAMP},
        "bbb": {"at": _STAMP, "answered": _STAMP},
    }


@pytest.mark.parametrize("decision", [None, "", "  \n "])
def test_resumed_without_a_decision_leaves_the_pending_items_alone(decision):
    patch = rules.resumed({"tracker_human": ["aaa"]}, decision, at=_STAMP)
    assert "tracker_human" not in patch
    assert "tracker_actions_done" not in patch


def test_tracker_item_pause_is_true_only_with_pending_hashes():
    assert rules.tracker_item_pause({"tracker_human": ["aaa"]})
    assert not rules.tracker_item_pause({"tracker_human": []})
    assert not rules.tracker_item_pause({})


# The text of `fit_question_text` before the remainder paragraph existed (GH-722): captured from
# the code as it was, one golden per branch of the figures.

_FIT_HEAD = (
    "GH-9 is part 2 of GH-316, at split depth 2; a split goes at most 2 levels deep, so it "
    "cannot split again. "
)
_FIT_TAIL = (
    "Choose one:\n"
    "- Narrow the task: comment on the issue what to cut and resume; the task is planned "
    "again with your comment and judged by the same budget.\n"
    "- Stop and release the parts that depend on it: close the issue as not planned.\n"
    "- Stop and hold them: leave it open and do not resume.\n"
    "Closing the issue as completed without a merge leaves the parts behind it blocked. "
    "No resume builds the plan as it stands."
)
_FIT_FIGURES_NONE = "The plan's figures are not known, so which limit it crossed is not either. "
_FIT_FIGURES_LEGACY = (
    "Its plan declares 400.00 USD and 90 files, and the history has no reference for this many "
    "subtasks. One task holds at most 150 USD and 40 files: the declared cost is over the 150 "
    "USD limit; the declared files are over the 40 file limit. "
)
_FIT_FIGURES_SIZED = (
    "Its plan declares 20.00 USD, 11 hand-written files, 120 hand-written lines and 700 test "
    "lines (judged 17 files and 180 lines after the floor), and the history has no reference "
    "for this many subtasks. One task holds at most 150 USD, 15 hand-written files, 400 "
    "hand-written lines and 600 test lines: the declared hand-written files are over the 15 "
    "file cap; the declared test lines are over the 600 line cap. "
)
_FIT_FIGURES_REFERENCE = (
    "Its plan declares 20.00 USD and 4 files, and the history's reference for this many "
    "subtasks is 200.00 USD. One task holds at most 150 USD and 40 files: the history's "
    "reference is over the 150 USD limit. "
)


def _sized_fit() -> FitDecision:
    declared = size_budget.PlanSize(11, 120, 700)
    judged = size_budget.judged(declared)
    return FitDecision(False, 20.0, 40, None, declared, judged, size_budget.crossed(judged))


@pytest.mark.parametrize(
    ("fit", "figures"),
    [
        (None, _FIT_FIGURES_NONE),
        (FitDecision(False, 400.0, 90, None), _FIT_FIGURES_LEGACY),
        (_sized_fit(), _FIT_FIGURES_SIZED),
        (GH_338_FIT, _FIT_FIGURES_REFERENCE),
    ],
    ids=["unknown", "legacy", "sized", "reference"],
)
def test_the_fit_question_without_a_remainder_is_byte_identical_to_the_one_before(fit, figures):
    assert rules.fit_question_text("GH-9", PART_OF, fit) == _FIT_HEAD + figures + _FIT_TAIL


def test_the_figures_helper_is_the_figures_sentence_of_the_question():
    assert rules.fit_figures_text(None) == _FIT_FIGURES_NONE
    assert rules.fit_figures_text(_sized_fit()) == _FIT_FIGURES_SIZED
    assert rules.fit_figures_text(GH_338_FIT) == _FIT_FIGURES_REFERENCE


def test_the_fit_question_after_a_carve_out_quotes_the_remainders_figures_and_its_limit():
    remainder = FitDecision(False, 180.0, 12, None)
    plain = rules.fit_question_text("GH-9", PART_OF, GH_338_FIT)
    text = rules.fit_question_text("GH-9", PART_OF, GH_338_FIT, remainder=remainder)
    assert text.startswith(_FIT_HEAD + _FIT_FIGURES_REFERENCE.rstrip() + "\n\n")
    assert text.endswith("\n\nChoose one:" + plain.split("Choose one:")[1])
    (paragraph,) = [p for p in text.split("\n\n") if "carve-out" in p]
    assert "carve-out" in paragraph and "remainder" in paragraph
    assert rules.fit_figures_text(remainder).rstrip() in paragraph
    assert "180.00 USD and 12 files" in paragraph
    assert "the declared cost is over the 150 USD limit" in paragraph
    # The plan's own figures are still quoted once, in their own sentence.
    assert text.count("200.00 USD") == 1
    assert "Narrow the task" in text and "do not resume" in text


# --- GH-594 part 4a: rules.spec_delivery and its agreement with rules.escalation -----------

_SPEC_CONTRACT = {
    "path": "docs/specs/a.md",
    "slice": "first",
    "commit": "a" * 40,
    "sha256": "b" * 64,
    "criteria": ["It works"],
    "screens": [],
    "risks": [],
    "touches_ui": False,
    "touches_copy": False,
}


@pytest.mark.parametrize(
    ("state", "expected"),
    [({}, False), ({"spec": {}}, False), ({"spec": _SPEC_CONTRACT}, True)],
)
def test_spec_delivery_is_a_non_empty_spec(state, expected):
    assert rules.spec_delivery(cast(Any, state)) is expected


def test_spec_delivery_and_escalation_read_the_same_signal():
    with_spec = cast(Any, {"spec": _SPEC_CONTRACT})
    without = cast(Any, {"spec": {}})
    assert rules.spec_delivery(with_spec)
    patch = rules.escalation(
        "questions", "doubt", spec=with_spec["spec"], spec_cause="contradiction"
    )
    assert patch["spec_cause"] == "contradiction"
    assert not rules.spec_delivery(without)
    assert "spec_cause" not in rules.escalation("questions", "doubt", spec=without["spec"])
    assert "spec_cause" not in rules.escalation("questions", "doubt")
    with pytest.raises(ValueError):
        rules.escalation("questions", "doubt", spec=with_spec["spec"])


# GH-798: a decided resume owes a re-plan (`plan_due`), never a `tracker_only` ending.

_GH762_ITEMS = [
    {"kind": "open_issue", "title": "Follow-up: chain of spec-seam", "body": "b"},
    {"kind": "human", "question": "Chain the follow-up behind #790?", "recommendation": "Yes."},
]


def _gh762_paused() -> dict[str, Any]:
    """GH-762 at 16:23Z, trimmed: a part over the line, its plan out of `subtasks` and its
    tracker items still in the document, waiting on the owner (fit_question, class estimate)."""
    return {
        "id": "GH-762",
        "title": "t",
        "description": "d",
        "type": "platform_enhancement",
        "status": "waiting_on_human",
        "escalated": "part over the line",
        "escalation_class": "estimate",
        "fit_question": True,
        "subtasks": {},
        "tracker_items": _GH762_ITEMS,
    }


def test_the_real_gh762_pause_resumes_to_plan_and_not_to_tracker_only():
    paused = _gh762_paused()
    resumed = task.apply(paused, rules.resumed(paused, "yes", None, at="2026-11-06T16:29:17+00:00"))
    assert resumed["plan_due"] is True
    assert rules.tracker_only_plan(resumed) is False
    assert rules.resume_target(resumed) == "plan"


def test_a_narrowing_decision_on_a_depth_two_part_over_the_line_resumes_to_plan():
    paused = task.apply(
        {"id": "GH-789", "tracker_items": _GH762_ITEMS, "type": "platform_enhancement"},
        rules.part_over_line("GH-789", ("GH-700", 2, 2), None, at="2026-11-06T01:00:00+00:00"),
    )
    resumed = task.apply(
        paused, rules.resumed(paused, "moved steps to #791", at="2026-11-06T01:41:00+00:00")
    )
    assert rules.resume_target(resumed) == "plan"


def test_an_estimate_stop_with_parts_resumed_with_a_decision_owes_a_replan():
    paused = {
        "id": "GH-9",
        "status": "waiting_on_human",
        "escalated": "x",
        "escalation_class": "estimate",
        "parts": [{"title": "p"}],
        "tracker_items": _GH762_ITEMS,
    }
    resumed = task.apply(paused, rules.resumed(paused, "go on", at="2026-11-06T01:00:00+00:00"))
    assert resumed["plan_due"] is True and resumed["parts"] == []
    assert rules.resume_target(resumed) == "plan"


def test_plan_due_is_written_by_no_other_resume():
    paused = {
        "id": "GH-9",
        "status": "waiting_on_human",
        "escalated": "q",
        "questions_for_human": ["?"],
    }
    assert "plan_due" not in rules.resumed(paused, "a", at="2026-11-06T01:00:00+00:00")


_UNDELIVERED = [
    {"api": {"status": "pending"}},
    {"api": {"status": "delivered"}},
    {"api": {"status": "returned"}, "ui": {"status": "approved"}},
]


@pytest.mark.parametrize("subtasks", _UNDELIVERED)
@pytest.mark.parametrize("status", ["planned", "developing", "tracker_only", "waiting_on_human"])
@pytest.mark.parametrize("items", [[], _GH762_ITEMS])
def test_resume_target_never_ends_a_state_with_an_undelivered_subtask(subtasks, status, items):
    state = {"status": status, "subtasks": subtasks, "tracker_items": items}
    assert rules.resume_target(state) not in (None, "tracker_only")


@pytest.mark.parametrize("status", ["planned", "definition_ready", "tracker_only", "split", "open"])
@pytest.mark.parametrize("items", [[], _GH762_ITEMS])
@pytest.mark.parametrize("parts", [[], [{"title": "p"}]])
@pytest.mark.parametrize("subtasks", [{}, *_UNDELIVERED])
def test_resume_target_of_a_state_with_plan_due_is_always_plan(status, items, parts, subtasks):
    state = {
        "status": status,
        "tracker_items": items,
        "parts": parts,
        "subtasks": subtasks,
        "plan_due": True,
    }
    assert rules.resume_target(state) == "plan"
    assert rules.tracker_only_plan(state) is False
    # The two already-defined ends still win over a re-plan.
    assert rules.resume_target({**state, "escalated": "x"}) is None


def test_a_crash_after_resumed_reaches_plan_from_the_document():
    """The document the resume saved before the crash, rendered and read back as the
    from-document path reads it, reaches `plan`; only a document without `plan_due` ends."""
    saved = {
        "id": "GH-9",
        "title": "t",
        "description": "d",
        "type": "feature",
        "sections": {},
        "status": "planned",
        "plan_due": True,
        "tracker_items": _GH762_ITEMS,
    }
    loaded = resume.state_from(document.parse(document.render(saved)))
    assert loaded["plan_due"] is True and not loaded.get("subtasks")
    assert rules.resume_target(loaded) == "plan"
    without = resume.state_from(document.parse(document.render({**saved, "plan_due": False})))
    assert rules.resume_target(without) == "tracker_only"


def _stranded() -> dict[str, Any]:
    """The shape GH-798 flags: a tracker_only end after an estimate escalation and a resume,
    with no Tech Lead run since the resume."""
    return {
        "id": "GH-9",
        "status": "tracker_only",
        "tracker_items": _GH762_ITEMS,
        "pause_log": [
            {"kind": "escalation", "value": "estimate", "at": "2026-11-06T16:23:35+00:00"},
            {"kind": "resumed", "at": "2026-11-06T16:29:17+00:00"},
        ],
        "runs": [{"role": "Tech Lead", "started_at": "2026-11-06T16:00:00+00:00"}],
    }


def test_stranded_tracker_only_is_true_on_an_estimate_resume_with_no_replan_after_it():
    assert rules.stranded_tracker_only(_stranded()) is True


def test_stranded_tracker_only_is_false_when_the_tech_lead_planned_after_the_resume():
    doc = _stranded()
    doc["runs"].append({"role": "Tech Lead", "started_at": "2026-11-06T16:30:00+00:00"})
    assert rules.stranded_tracker_only(doc) is False


def test_stranded_tracker_only_ignores_a_run_of_another_role_after_the_resume():
    doc = _stranded()
    doc["runs"].append({"role": "Developer", "started_at": "2026-11-06T16:30:00+00:00"})
    assert rules.stranded_tracker_only(doc) is True


def test_stranded_tracker_only_is_false_without_an_estimate_escalation():
    doc = _stranded()
    doc["pause_log"][0] = {"kind": "escalation", "value": "questions", "at": "x"}
    assert rules.stranded_tracker_only(doc) is False


def test_stranded_tracker_only_is_false_when_the_estimate_was_never_resumed():
    doc = _stranded()
    doc["pause_log"] = doc["pause_log"][:1]
    assert rules.stranded_tracker_only(doc) is False


def test_stranded_tracker_only_is_false_when_a_resume_came_before_the_estimate():
    doc = _stranded()
    doc["pause_log"].reverse()
    assert rules.stranded_tracker_only(doc) is False


def test_stranded_tracker_only_counts_a_run_without_started_at_as_a_replan():
    doc = _stranded()
    doc["runs"].append({"role": "Tech Lead"})
    assert rules.stranded_tracker_only(doc) is False


def test_stranded_tracker_only_is_false_for_another_status():
    assert rules.stranded_tracker_only({**_stranded(), "status": "planned"}) is False


def test_stranded_tracker_only_is_false_when_the_resume_has_no_readable_instant():
    doc = _stranded()
    doc["pause_log"][1] = {"kind": "resumed"}
    assert rules.stranded_tracker_only(doc) is False


def test_stranded_tracker_only_reads_the_last_estimate_resume_pair():
    doc = _stranded()
    doc["pause_log"] = [
        {"kind": "escalation", "value": "estimate", "at": "2026-11-06T10:00:00+00:00"},
        {"kind": "resumed", "at": "2026-11-06T10:05:00+00:00"},
        {"kind": "escalation", "value": "estimate", "at": "2026-11-06T16:23:35+00:00"},
        {"kind": "resumed", "at": "2026-11-06T16:29:17+00:00"},
    ]
    doc["runs"] = [{"role": "Tech Lead", "started_at": "2026-11-06T10:10:00+00:00"}]
    assert rules.stranded_tracker_only(doc) is True


def test_stranded_tracker_only_stays_false_after_a_questions_resume_following_a_replan():
    doc = _stranded()
    doc["pause_log"].extend(
        [
            {"kind": "escalation", "value": "questions", "at": "2026-11-06T16:40:00+00:00"},
            {"kind": "resumed", "at": "2026-11-06T16:45:00+00:00"},
        ]
    )
    doc["runs"].append({"role": "Tech Lead", "started_at": "2026-11-06T16:30:00+00:00"})
    assert rules.stranded_tracker_only(doc) is False


def test_part_over_line_with_a_remainder_carries_its_figures_and_keeps_the_fit_question():
    remainder = FitDecision(False, 61.5, 9, None)
    patch = rules.part_over_line("GH-338", PART_OF, GH_338_FIT, at=_STAMP, remainder=remainder)
    assert patch["escalated"] == rules.fit_question_text(
        "GH-338", PART_OF, GH_338_FIT, remainder=remainder
    )
    assert "61.50 USD and 9 files" in patch["escalated"] and patch["fit_question"] is True
    assert patch["escalation_class"] == "estimate"


# GH-836: several launches per round, in the Orden de lanzamiento, and the journal of the rest.
def _cand(issue: int, *, blocked: bool = False, due: bool = True) -> rules.LaunchCandidate:
    since = None if due else NOW - timedelta(seconds=1)
    return rules.LaunchCandidate(issue, blocked, since, 3, 6)


def _launch_round(**kwargs) -> rules.PollPlan:
    base: dict = {"closes": [], "resumes": [], "launches": [], "now": NOW}
    return rules.poll_plan(**{**base, **kwargs})


def _launched(plan: rules.PollPlan) -> list[int]:
    return [a.issue for a in plan.actions if a.kind == "launch"]


def _launch_deferred(plan: rules.PollPlan) -> list[tuple[int, str]]:
    return [(d.issue, d.reason) for d in plan.deferred if d.kind == "launch"]


def test_a_round_launches_one_ready_issue_per_free_slot_in_dependents_order():
    plan = _launch_round(
        launches=[_cand(4), _cand(5), _cand(6), _cand(7)],
        available_slots=3,
        dependents={6: 2, 7: 2, 5: 1},
    )
    assert _launched(plan) == [6, 7, 5]
    assert _launch_deferred(plan) == [(4, "no_slot")]


def test_a_tie_in_dependents_goes_to_the_lowest_issue():
    plan = _launch_round(launches=[_cand(8), _cand(3)], available_slots=2)
    assert _launched(plan) == [3, 8]


def test_the_launches_come_after_the_resumes_and_take_what_they_leave():
    due = rules.ResumeCandidate(
        issue=2, reason="upstream", since=NOW - timedelta(days=1), prior=1, limit=5
    )
    plan = _launch_round(resumes=[due], launches=[_cand(4), _cand(5)], available_slots=2)
    assert [(a.kind, a.issue) for a in plan.actions] == [("resume", 2), ("launch", 4)]
    assert _launch_deferred(plan) == [(5, "no_slot")]


def test_others_landing_holds_the_due_resumes_but_not_the_launches():
    due = rules.ResumeCandidate(
        issue=2, reason="upstream", since=NOW - timedelta(days=1), prior=1, limit=5
    )
    plan = _launch_round(
        resumes=[due], launches=[_cand(4), _cand(5)], available_slots=2, others_landing=True
    )
    assert [(a.kind, a.issue) for a in plan.actions] == [("launch", 4), ("launch", 5)]


def test_a_land_on_the_headroom_starts_with_no_plain_slot_and_no_launch_takes_it():
    plan = _launch_round(
        launches=[_cand(4)],
        available_slots=0,
        land_slots=1,
        lands=[rules.LandCandidate(7, "land_model")],
    )
    assert [(a.kind, a.issue) for a in plan.actions] == [("land", 7)]
    assert _launch_deferred(plan) == [(4, "no_slot")]


def test_a_pending_resume_of_the_product_defers_every_ready_launch():
    waiting = rules.ResumeCandidate(
        issue=5, reason="account_limit", since=NOW - timedelta(minutes=1), prior=1, limit=24
    )
    plan = _launch_round(resumes=[waiting], launches=[_cand(4), _cand(6)], available_slots=2)
    assert _launched(plan) == []
    assert _launch_deferred(plan) == [(4, "resume_waiting"), (6, "resume_waiting")]


def test_the_spend_pace_is_asked_for_each_launch_and_the_rest_wait_for_it():
    pace = rules.SpendPace(spent_usd=100.0, covered_s=3600.0, live_runs=0, pace_usd_per_h=10.0)
    plan = _launch_round(launches=[_cand(4), _cand(5), _cand(6)], available_slots=3, pace=pace)
    assert _launched(plan) == [4]
    assert _launch_deferred(plan) == [(5, "pacing"), (6, "pacing")]


def test_the_launches_of_the_same_round_count_as_live_for_the_pace():
    # 10 USD/h spent against a 20 USD/h pace: the first run fits, and with it live the ceiling
    # of 2 is reached, so the second does not.
    pace = rules.SpendPace(spent_usd=10.0, covered_s=3600.0, live_runs=0, pace_usd_per_h=20.0)
    plan = _launch_round(launches=[_cand(4), _cand(5)], available_slots=1, pace=pace)
    assert _launched(plan) == [4]
    two = _launch_round(launches=[_cand(4), _cand(5), _cand(6)], available_slots=2, pace=pace)
    assert _launched(two) == [4, 5]
    assert _launch_deferred(two) == [(6, "no_slot")]


def test_a_candidate_whose_calendar_has_not_come_is_deferred_by_schedule():
    plan = _launch_round(launches=[_cand(4, due=False), _cand(5)], available_slots=2)
    assert _launched(plan) == [5]
    assert _launch_deferred(plan) == [(4, "schedule")]


def test_a_held_round_keeps_its_actions_and_defers_each_unblocked_launch_by_space():
    plan = _launch_round(
        closes=[1],
        launches=[_cand(4), _cand(5, blocked=True), _cand(6, due=False)],
        available_slots=2,
        held=["scratch"],
    )
    assert [(a.kind, a.issue) for a in plan.actions] == [("close", 1)]
    assert sorted(_launch_deferred(plan)) == [(4, "space_held"), (6, "space_held")]


@pytest.mark.parametrize(
    ("extra", "slots"),
    [
        ({}, 0),
        ({}, 2),
        ({}, 9),
        ({"others_landing": True}, 1),
        ({"held": ["scratch"]}, 3),
        (
            {
                "resumes": [
                    rules.ResumeCandidate(
                        issue=2, reason="account_limit", since=NOW, prior=1, limit=24
                    )
                ]
            },
            3,
        ),
        ({"pace": rules.SpendPace(100.0, 3600.0, 0, 10.0)}, 3),
    ],
)
def test_every_unblocked_candidate_is_launched_or_deferred_once_and_never_both(extra, slots):
    candidates = [_cand(4), _cand(5, blocked=True), _cand(6, due=False), _cand(7), _cand(8)]
    plan = _launch_round(launches=candidates, available_slots=slots, **extra)
    launched = _launched(plan)
    deferred = [issue for issue, _ in _launch_deferred(plan)]
    blocked = {c.issue for c in candidates if c.blocked}
    assert len(deferred) == len(set(deferred))
    assert set(launched).isdisjoint(deferred)
    assert set(launched) | set(deferred) | blocked == {c.issue for c in candidates}
    assert blocked.isdisjoint(set(launched) | set(deferred))
    closed = {"space_held", "schedule", "resume_waiting", "pacing", "no_slot", "footprint_overlap"}
    assert {reason for _, reason in _launch_deferred(plan)} <= closed


# GH-1255: `poll_plan(footprints=...)` adds the footprint_overlap launch deferral.
_DUE_RESUME = rules.ResumeCandidate(
    issue=2, reason="upstream", since=NOW - timedelta(days=1), prior=1, limit=5
)
_WAITING_RESUME = rules.ResumeCandidate(
    issue=5, reason="account_limit", since=NOW - timedelta(minutes=1), prior=1, limit=24
)
_MIX = [_cand(4), _cand(5, blocked=True), _cand(6, due=False), _cand(7), _cand(8)]
_PACE_SPENT = rules.SpendPace(spent_usd=100.0, covered_s=3600.0, live_runs=0, pace_usd_per_h=10.0)
_PACE_BUSY = rules.SpendPace(spent_usd=100.0, covered_s=3600.0, live_runs=1, pace_usd_per_h=10.0)
_PACE_ROOM = rules.SpendPace(spent_usd=10.0, covered_s=3600.0, live_runs=0, pace_usd_per_h=20.0)

# The launch-loop poll_plan cases above, one entry each (cuts at no_slot and at pacing included).
CASES: list[dict[str, Any]] = [
    {
        "launches": [_cand(4), _cand(5), _cand(6), _cand(7)],
        "available_slots": 3,
        "dependents": {6: 2, 7: 2, 5: 1},
    },
    {"launches": [_cand(8), _cand(3)], "available_slots": 2},
    {"resumes": [_DUE_RESUME], "launches": [_cand(4), _cand(5)], "available_slots": 2},
    {
        "resumes": [_DUE_RESUME],
        "launches": [_cand(4), _cand(5)],
        "available_slots": 2,
        "others_landing": True,
    },
    {
        "launches": [_cand(4)],
        "available_slots": 0,
        "land_slots": 1,
        "lands": [rules.LandCandidate(7, "land_model")],
    },
    {"resumes": [_WAITING_RESUME], "launches": [_cand(4), _cand(6)], "available_slots": 2},
    {"launches": [_cand(4), _cand(5), _cand(6)], "available_slots": 3, "pace": _PACE_SPENT},
    {"launches": [_cand(4), _cand(5)], "available_slots": 1, "pace": _PACE_ROOM},
    {"launches": [_cand(4), _cand(5), _cand(6)], "available_slots": 2, "pace": _PACE_ROOM},
    {"launches": [_cand(4, due=False), _cand(5)], "available_slots": 2},
    {
        "closes": [1],
        "launches": [_cand(4), _cand(5, blocked=True), _cand(6, due=False)],
        "available_slots": 2,
        "held": ["scratch"],
    },
    {"launches": _MIX, "available_slots": 0},
    {"launches": _MIX, "available_slots": 2},
    {"launches": _MIX, "available_slots": 9},
    {"launches": _MIX, "available_slots": 1, "others_landing": True},
    {"launches": _MIX, "available_slots": 3, "held": ["scratch"]},
    {"launches": _MIX, "available_slots": 3, "resumes": [_WAITING_RESUME]},
    {"launches": _MIX, "available_slots": 3, "pace": _PACE_SPENT},
]
assert len(CASES) == 18

_IN_FLIGHT: list[tuple[int, footprint.Holder, frozenset[str]]] = [
    (90, "live", frozenset({"a.py"})),
    (91, "external", frozenset({"b.py"})),
]
_ADMISSIONS = {
    "empty": footprint.Admission(),
    "rows_no_candidates": footprint.Admission(rows=_IN_FLIGHT),
}


@pytest.mark.parametrize("admission", sorted(_ADMISSIONS))
@pytest.mark.parametrize("case", range(len(CASES)))
def test_an_admission_without_candidate_footprints_changes_no_plan(case, admission):
    plain = _launch_round(**CASES[case])
    with_admission = _launch_round(**CASES[case], footprints=_ADMISSIONS[admission])
    assert with_admission == plain
    assert _launch_round(**CASES[case], footprints=None) == plain


@pytest.mark.parametrize("case", range(len(CASES)))
def test_without_footprints_no_footprint_function_is_called(case, monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("a footprint function was called with footprints=None")

    for name in ("blockers", "blocker", "admitted"):
        monkeypatch.setattr(footprint, name, boom)
    _launch_round(**CASES[case])


def test_an_idle_or_empty_round_with_an_admission_equals_the_plain_plan():
    idle: dict[str, Any] = {"available_slots": 0}
    assert _launch_round(**idle, footprints=footprint.Admission()) == _launch_round(**idle)
    empty: dict[str, Any] = {"available_slots": 3}
    assert _launch_round(**empty, footprints=footprint.Admission()) == _launch_round(**empty)


def _overlap_admission(**candidates: frozenset[str] | None) -> footprint.Admission:
    """Tasks 90 (live), 91 (external) and 92 (human) hold a.py, b.py and c.py; `cN` is
    candidate N's footprint."""
    return footprint.Admission(
        rows=[
            (90, "live", frozenset({"a.py"})),
            (91, "external", frozenset({"b.py"})),
            (92, "human", frozenset({"c.py"})),
        ],
        candidates={int(name[1:]): paths for name, paths in candidates.items()},
    )


def _deferred_launches(plan: rules.PollPlan) -> list[rules.Deferred]:
    return [d for d in plan.deferred if d.kind == "launch"]


def test_the_five_candidate_table_launches_overlaps_and_closes_the_pace(monkeypatch):
    calls: list[int] = []
    answers = iter([True, False])

    def fits(**kwargs: Any) -> bool:
        calls.append(kwargs["live_runs"])
        return next(answers)

    monkeypatch.setattr(rules, "paced_launch_fits", fits)
    admission = _overlap_admission(
        c10=frozenset({"x.py"}),
        c11=frozenset({"a.py"}),
        c12=frozenset({"y.py"}),
        c13=frozenset({"b.py"}),
        c14=frozenset({"z.py"}),
    )
    plan = _launch_round(
        launches=[_cand(i) for i in range(10, 15)],
        available_slots=5,
        pace=_PACE_ROOM,
        footprints=admission,
    )
    assert _launched(plan) == [10]
    assert plan.deferred == [
        rules.Deferred("launch", 11, "footprint_overlap", blocker=90),
        rules.Deferred("launch", 12, "pacing"),
        rules.Deferred("launch", 13, "footprint_overlap", blocker=91),
        rules.Deferred("launch", 14, "pacing"),
    ]
    assert calls == [0, 1]


def test_a_launched_candidate_blocks_a_later_one_that_overlaps_it():
    admission = footprint.Admission(
        candidates={4: frozenset({"x.py"}), 5: frozenset({"x.py"}), 6: frozenset({"y.py"})}
    )
    plan = _launch_round(
        launches=[_cand(4), _cand(5), _cand(6)], available_slots=3, footprints=admission
    )
    assert _launched(plan) == [4, 6]
    assert _deferred_launches(plan) == [rules.Deferred("launch", 5, "footprint_overlap", blocker=4)]


def test_footprint_overlap_spends_no_slot_no_pace_and_no_cut(monkeypatch):
    calls: list[int] = []

    def fits(**kwargs: Any) -> bool:
        calls.append(kwargs["live_runs"])
        return True

    monkeypatch.setattr(rules, "paced_launch_fits", fits)
    admission = _overlap_admission(c4=frozenset({"a.py"}), c5=frozenset({"x.py"}))
    plan = _launch_round(
        launches=[_cand(4), _cand(5), _cand(6)],
        available_slots=1,
        pace=_PACE_ROOM,
        footprints=admission,
    )
    assert _launched(plan) == [5]
    assert _launch_deferred(plan) == [(4, "footprint_overlap"), (6, "no_slot")]
    assert calls == [0]


def test_no_slot_wins_over_footprint_overlap_for_the_rest_of_the_round():
    admission = _overlap_admission(c4=frozenset({"x.py"}), c5=frozenset({"a.py"}))
    plan = _launch_round(launches=[_cand(4), _cand(5)], available_slots=1, footprints=admission)
    assert _launched(plan) == [4]
    assert _launch_deferred(plan) == [(5, "no_slot")]


def test_only_the_retakes_and_resumes_the_plan_starts_join_the_live_set(monkeypatch):
    seen: list[int] = []
    real = footprint.admitted

    def spy(admission: footprint.Admission, issue: int) -> footprint.Admission:
        seen.append(issue)
        return real(admission, issue)

    monkeypatch.setattr(footprint, "admitted", spy)
    other = rules.ResumeCandidate(
        issue=3, reason="upstream", since=NOW - timedelta(days=1), prior=1, limit=5
    )
    plan = _launch_round(
        resumes=[_DUE_RESUME, other],
        launches=[_cand(4)],
        orphan_retakes=[6],
        available_slots=1,
        closeness={2: 1},
        footprints=footprint.Admission(candidates={2: frozenset({"p.py"}), 3: frozenset({"q.py"})}),
    )
    assert [(a.kind, a.issue) for a in plan.actions] == [("resume", 2)]
    assert [d.reason for d in plan.deferred if d.kind == "orphan"] == ["no_slot"]
    assert seen == [2]


def test_a_started_resume_blocks_a_candidate_through_the_live_set():
    admission = footprint.Admission(
        candidates={2: frozenset({"p.py"}), 4: frozenset({"p.py"}), 5: frozenset({"r.py"})}
    )
    plan = _launch_round(
        resumes=[_DUE_RESUME],
        launches=[_cand(4), _cand(5)],
        available_slots=3,
        footprints=admission,
    )
    assert [(a.kind, a.issue) for a in plan.actions] == [("resume", 2), ("launch", 5)]
    assert _deferred_launches(plan) == [rules.Deferred("launch", 4, "footprint_overlap", blocker=2)]


def test_a_resume_still_waiting_keeps_resume_waiting_and_calls_no_footprint_function(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("a footprint function was called")

    for name in ("blockers", "blocker", "admitted"):
        monkeypatch.setattr(footprint, name, boom)
    plan = _launch_round(
        resumes=[_WAITING_RESUME],
        launches=[_cand(4), _cand(6)],
        available_slots=2,
        footprints=_overlap_admission(c4=frozenset({"a.py"})),
    )
    assert _launch_deferred(plan) == [(4, "resume_waiting"), (6, "resume_waiting")]


def test_the_fallback_launches_the_lowest_blocked_only_by_humans():
    admission = _overlap_admission(c4=frozenset({"c.py"}), c5=frozenset({"c.py"}))
    plan = _launch_round(launches=[_cand(4), _cand(5)], available_slots=2, footprints=admission)
    assert _launched(plan) == [4]
    assert _deferred_launches(plan) == [
        rules.Deferred("launch", 5, "footprint_overlap", blocker=92)
    ]


def test_the_fallback_takes_the_lowest_number_not_the_one_with_most_dependents():
    admission = _overlap_admission(c4=frozenset({"c.py"}), c5=frozenset({"c.py"}))
    plan = _launch_round(
        launches=[_cand(4), _cand(5)],
        available_slots=2,
        dependents={5: 3},
        footprints=admission,
    )
    assert _launched(plan) == [4]
    assert _launch_deferred(plan) == [(5, "footprint_overlap")]


def test_the_fallback_keeps_the_deferred_order_of_the_round():
    admission = _overlap_admission(
        c4=frozenset({"c.py"}), c5=frozenset({"c.py"}), c6=frozenset({"c.py"})
    )
    plan = _launch_round(
        launches=[_cand(4), _cand(5), _cand(6)],
        available_slots=3,
        dependents={6: 3, 5: 2, 4: 1},
        footprints=admission,
    )
    assert _launched(plan) == [4]
    assert _launch_deferred(plan) == [(6, "footprint_overlap"), (5, "footprint_overlap")]


def test_a_fallback_pace_rejection_makes_it_pacing_in_its_place():
    admission = _overlap_admission(c4=frozenset({"c.py"}), c5=frozenset({"c.py"}))
    plan = _launch_round(
        launches=[_cand(4), _cand(5)],
        available_slots=2,
        dependents={5: 1},
        pace=_PACE_BUSY,
        footprints=admission,
    )
    assert _launched(plan) == []
    assert plan.deferred == [
        rules.Deferred("launch", 5, "footprint_overlap", blocker=92),
        rules.Deferred("launch", 4, "pacing"),
    ]


def test_the_fallback_launches_nobody_when_the_lowest_has_an_external_holder():
    admission = _overlap_admission(c4=frozenset({"b.py"}), c5=frozenset({"c.py"}))
    plan = _launch_round(launches=[_cand(4), _cand(5)], available_slots=2, footprints=admission)
    assert _launched(plan) == []
    assert plan.deferred == [
        rules.Deferred("launch", 4, "footprint_overlap", blocker=91),
        rules.Deferred("launch", 5, "footprint_overlap", blocker=92),
    ]


def test_the_fallback_launches_nobody_when_one_blocker_is_not_human():
    admission = footprint.Admission(
        rows=[(90, "live", frozenset({"a.py"})), (92, "human", frozenset({"c.py"}))],
        candidates={4: frozenset({"a.py", "c.py"})},
    )
    plan = _launch_round(launches=[_cand(4)], available_slots=2, footprints=admission)
    assert _launched(plan) == []
    assert _launch_deferred(plan) == [(4, "footprint_overlap")]


def test_the_fallback_is_not_tried_when_a_candidate_is_deferred_for_pacing():
    admission = _overlap_admission(c4=frozenset({"c.py"}), c5=frozenset({"x.py"}))
    plan = _launch_round(
        launches=[_cand(4), _cand(5)], available_slots=2, pace=_PACE_BUSY, footprints=admission
    )
    assert _launched(plan) == []
    assert _launch_deferred(plan) == [(4, "footprint_overlap"), (5, "pacing")]


def test_the_fallback_is_not_tried_when_a_launch_already_went_out():
    admission = _overlap_admission(c4=frozenset({"c.py"}), c5=frozenset({"x.py"}))
    plan = _launch_round(launches=[_cand(4), _cand(5)], available_slots=2, footprints=admission)
    assert _launched(plan) == [5]
    assert _launch_deferred(plan) == [(4, "footprint_overlap")]


@pytest.mark.parametrize("blocker", [True, 0, -3, 7, None])
def test_a_footprint_overlap_deferral_refuses_a_blocker_that_is_not_a_positive_other_issue(
    blocker,
):
    with pytest.raises(ValueError, match="blocker"):
        rules.Deferred("launch", 7, "footprint_overlap", blocker=blocker)


@pytest.mark.parametrize("reason", sorted(rules.DEFERRED_REASONS["launch"] - {"footprint_overlap"}))
def test_every_other_reason_refuses_a_blocker(reason):
    with pytest.raises(ValueError, match="no blocker"):
        rules.Deferred("launch", 7, reason, blocker=3)


def test_a_footprint_overlap_deferral_is_only_a_launch_one():
    for kind in get_args(rules.DeferredKind):
        legal = "footprint_overlap" in rules.DEFERRED_REASONS[kind]
        assert legal is (kind == "launch")


def test_a_valid_footprint_overlap_deferral_carries_its_blocker():
    deferred = rules.Deferred("launch", 7, "footprint_overlap", blocker=3)
    assert deferred.blocker == 3
    assert rules.Deferred("launch", 7, "pacing").blocker is None


@pytest.mark.parametrize(
    ("kind", "reason"),
    [(k, r) for k, rs in rules.DEFERRED_REASONS.items() for r in sorted(rs)],
)
def test_holds_launches_answers_every_legal_pair(kind, reason):
    blocker = 3 if reason == "footprint_overlap" else None
    deferred = rules.Deferred(kind, 7, reason, blocker=blocker)
    assert rules.holds_launches(deferred) is (
        kind == "land" and reason in ("no_slot", "land_queued")
    )


def test_interview_retake_delta_adds_the_drawing_departures_only_when_there_are_rows():
    from agentic.core.process.domain import drawing, task

    row = task.departure_records(
        None,
        [
            drawing.Departure(
                drawing="design/home.png",
                element="date",
                shows="DD/MM",
                would_ship="MM/DD",
                recommendation="keep DD/MM",
                reason="the drawing says so",
                raised_by="pm_interviewee",
            )
        ],
        "T0",
    )
    without = rules.interview_retake_delta({}, INTERVIEW_DEFINITION, "agentic/GH-1", "abc123")
    assert "Drawing departures" not in without
    state = {"sections": {"Human": "### Decision 1\n\nUSD."}, "drawing_departures": row}
    delta = rules.interview_retake_delta(state, INTERVIEW_DEFINITION, "agentic/GH-1", "abc123")
    assert delta.startswith(without.split("\n\n")[0])
    assert "## Drawing departures\n\n" in delta
    assert "#1 · shows: DD/MM" in delta and row[0]["key"] not in delta
    no_rows = rules.interview_retake_delta(
        {"sections": {"Human": "### Decision 1\n\nUSD."}, "drawing_departures": []},
        INTERVIEW_DEFINITION,
        "agentic/GH-1",
        "abc123",
    )
    assert no_rows.endswith("USD.")


def _resumed(i: int) -> Any:
    return rules.resumed_entry(at=f"2026-11-0{i}T00:00:00+00:00")


def _escalated(cls: Any, at: str | None) -> Any:
    return rules.escalation_entry(cls, at)


def test_current_epoch_is_public_and_the_private_name_is_gone():
    assert callable(rules.current_epoch)
    assert not hasattr(rules, "_current_epoch")
    first, second = _escalated("questions", None), _escalated("cap", None)
    state: Any = {"pause_log": [first, _resumed(1), second]}
    assert rules.current_epoch(state) == [second]


def test_previous_epoch_with_zero_one_and_two_resumed():
    assert not hasattr(rate_limit, "_previous_epoch")
    a, b, c = (_escalated(cls, None) for cls in ("questions", "cap", "failure"))
    assert rules.previous_epoch({}) == []
    assert rules.previous_epoch({"pause_log": [a, b]}) == []
    one: Any = {"pause_log": [a, b, _resumed(1), c]}
    assert rules.previous_epoch(one) == [a, b]
    two: Any = {"pause_log": [a, _resumed(1), b, _resumed(2), c]}
    assert rules.previous_epoch(two) == [b]
    back_to_back: Any = {"pause_log": [a, _resumed(1), _resumed(2), c]}
    assert rules.previous_epoch(back_to_back) == []


def test_escalation_at_none_unreadable_offset_to_utc_and_last_of_several():
    assert rules.escalation_at([]) is None
    assert rules.escalation_at([rules.resumed_entry(at="2026-11-01T00:00:00+00:00")]) is None
    assert rules.escalation_at([_escalated("cap", None)]) is None
    assert rules.escalation_at([_escalated("cap", "not a date")]) is None
    assert rules.escalation_at([_escalated("cap", "2026-11-01T10:00:00")]) is None
    converted = rules.escalation_at([_escalated("cap", "2026-11-01T10:00:00-03:00")])
    assert converted == datetime(2026, 11, 1, 13, tzinfo=UTC)
    assert converted is not None and converted.utcoffset() == timedelta(0)
    several = [
        _escalated("cap", "2026-11-01T10:00:00+00:00"),
        _escalated("cap", "2026-11-02T10:00:00+00:00"),
        _failure_entry("stall"),
    ]
    assert rules.escalation_at(several) == datetime(2026, 11, 2, 10, tzinfo=UTC)
    last_unreadable = [_escalated("cap", "2026-11-01T10:00:00+00:00"), _escalated("cap", None)]
    assert rules.escalation_at(last_unreadable) is None


def test_run_ends_reads_an_offset_instant_as_aware_and_a_naive_one_as_unreadable():
    naive = {"ended_at": "2026-10-05T08:00:00"}
    assert rules.run_ends({"runs": [naive]}) is None
    offset = rules.run_ends({"runs": [{"ended_at": "2026-10-05T10:00:00+02:00"}]})
    assert offset == [datetime(2026, 10, 5, 8, 0, tzinfo=UTC)]


def test_escalation_at_reads_a_naive_instant_as_none_and_an_offset_one_in_utc():
    assert rules.escalation_at([_escalated("cap", "2026-11-01T10:00:00")]) is None
    at = rules.escalation_at([_escalated("cap", "2026-11-01T10:00:00+02:00")])
    assert at == datetime(2026, 11, 1, 8, tzinfo=UTC)
    assert at is not None and at.utcoffset() == timedelta(0)


# -- poller_retakes: what the board says retakes itself (GH-877) ----------------------------------


def _delivery_transient() -> dict:
    return {"kind": "escalation", "value": "delivery", "cause": "delivery_transient"}


def test_poller_retakes_is_true_for_a_live_external_pause():
    state = _paused_by(_failure_entry("account_limit"), _escalation_entry("failure"))
    assert rules.poller_retakes(cast(Any, state))


def test_poller_retakes_is_false_for_a_pause_that_needs_a_human():
    assert not rules.poller_retakes(cast(Any, _paused_by(_escalation_entry("questions"))))
    assert not rules.poller_retakes(cast(Any, {}))


def test_poller_retakes_is_false_while_held_on_format_retakes():
    state = _paused_by(_failure_entry("account_limit"), _escalation_entry("failure"))
    assert not rules.poller_retakes(cast(Any, {**state, "format_hold": True}))


def test_poller_retakes_is_false_for_a_format_pause_whose_hold_is_due():
    failure = {**_failure_entry("schema"), "rule": "schema_invalid"}
    pause = _paused_by(failure, _escalation_entry("failure"))
    assert rules.poller_retakes(cast(Any, pause))
    due = {**pause, "format_retakes": {"schema_invalid": 2}}
    assert not rules.poller_retakes(cast(Any, due))


def test_spent_mechanical_retakes_still_read_resumes_itself_known_limit():
    """Known limit (GH-877): the `Auto-resumed:` count (`MECHANICAL_RETAKE_MAX`) lives in the
    issue's comments, which the mirror does not read, so a mechanical pause after three spent
    retakes still says it retakes itself (`board.RETAKES_ITSELF`). The outside follow-up issue
    ("Board mirror: record spent mechanical retakes in the task document") closes it: whoever
    does inverts this test."""
    epochs = [_delivery_transient(), {"kind": "resumed"}] * 3 + [_delivery_transient()]
    state = {"pause_log": epochs, "escalated": "delivery failed"}
    assert rules.poller_retakes(cast(Any, state))


def test_the_objects_step_is_worded_apart_and_writes_the_typed_pause():
    from datetime import UTC, datetime, timedelta

    from agentic.core.process.domain import git_objects
    from agentic.core.process.domain.roles import DEVELOPER

    at = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    patch = rules.setup_unprepared(
        DEVELOPER,
        "agentic/GH-1",
        rules.OBJECTS_STEP,
        "git fsck --connectivity-only",
        "checkout: /p/.git\nmissing blob",
        common_dir="/p/.git",
        at=at,
    )
    assert patch["escalation_class"] == "setup" and patch["status"] == "waiting_on_human"
    assert "power cut" in patch["escalated"] and "Repair it by hand" in patch["escalated"]
    assert "$ git fsck --connectivity-only\nmissing blob" in patch["escalated"]
    assert patch["objects_pause"] == {"common_dir": "/p/.git", "at": at.isoformat()}
    state = {"objects_pause": patch["objects_pause"]}
    retry = timedelta(seconds=git_objects.HEAL_CORRUPT_RETRY_S)
    assert rules.objects_escalated(state, at + retry - timedelta(seconds=1))
    assert not rules.objects_escalated(state, at + retry)


def test_another_setup_step_keeps_its_text_and_writes_no_pause():
    from agentic.core.process.domain.roles import DEVELOPER

    patch = rules.setup_unprepared(DEVELOPER, "b", "deps", "uv sync", "boom")
    assert patch["escalated"].startswith("the product's setup step 'deps' failed on 'b'")
    assert "objects_pause" not in patch


@pytest.mark.parametrize(
    "state",
    [
        {},
        {"objects_pause": "x"},
        {"objects_pause": {"common_dir": "/p", "at": "nope"}},
        {"objects_pause": {"common_dir": 3, "at": "2026-11-30T12:00:00+00:00"}},
    ],
)
def test_objects_escalated_is_false_without_a_readable_pause(state):
    from datetime import UTC, datetime

    assert not rules.objects_escalated(state, datetime(2026, 11, 30, 12, 0, tzinfo=UTC))


def test_reopened_under_pr_is_the_heads_pass_or_the_lanes_open_entry():
    """GH-1430: the one place `landing_pass_live` and `lane_open` are joined."""
    lane = {"step": "sync_master", "head": "a" * 40, "at": "t", "conflict_lane": True}
    base = {
        "id": "GH-1",
        "title": "t",
        "description": "d",
        "pull_request": "https://github.com/o/r/pull/1",
        "subtasks": {"integration": {"id": "integration", "status": "returned"}},
    }
    assert rules.reopened_under_pr({**base, "landing": [lane]})
    approved = {"integration": {"id": "integration", "status": "approved"}}
    assert not rules.reopened_under_pr(
        {**base, "subtasks": approved, "landing": [{**lane, "closed_at": "x"}]}
    )


# --- GH-1455: the one predicate of a silent account-limit pause with a stated reset ------

_SLR_RESET = datetime(2026, 12, 21, 12, 0, tzinfo=BA)


def _slr_failure(value: str, section: str, resets_at: datetime | None = _SLR_RESET) -> dict:
    entry: dict[str, Any] = {"kind": "failure", "value": value, "section": section}
    if resets_at is not None and value in ("account_limit", "github_rate_limit"):
        entry["resets_at"] = resets_at.isoformat()
    return entry


def _slr_state(*log: dict, **more: Any) -> Any:
    escalation = {"kind": "escalation", "value": "failure"}
    return {"status": "open", "pause_log": [*log, escalation], **more}


_SLR_RESUMED = {"kind": "resumed", "value": "auto"}


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        pytest.param(
            _slr_state(_slr_failure("account_limit", "Developer")), _SLR_RESET, id="plain"
        ),
        pytest.param(
            _slr_state(
                _slr_failure("account_limit", "Developer", _SLR_RESET - timedelta(days=1)),
                _slr_failure("account_limit", "Tech Lead"),
            ),
            _SLR_RESET,
            id="the-latest-of-the-epoch",
        ),
        pytest.param(
            {
                "status": "open",
                "pause_log": [
                    _slr_failure("account_limit", "Developer"),
                    {"kind": "escalation", "value": "failure"},
                    _SLR_RESUMED,
                ],
            },
            None,
            id="retaken-without-a-new-429",
        ),
        pytest.param(
            # the new epoch's reset governs, even though the earlier epoch stated a later one
            _slr_state(
                _slr_failure("account_limit", "Developer", _SLR_RESET + timedelta(days=1)),
                {"kind": "escalation", "value": "failure"},
                _SLR_RESUMED,
                _slr_failure("account_limit", "Developer"),
            ),
            _SLR_RESET,
            id="a-second-429-after-a-retake",
        ),
        pytest.param(
            _slr_state(
                _slr_failure("account_limit", "Developer"),
                escalated=rules.ACCOUNT_LIMIT_PERSISTED,
            ),
            None,
            id="persisted",
        ),
        pytest.param(
            _slr_state(
                _slr_failure("account_limit", "Developer"), _slr_failure("sdk", "Tech Lead")
            ),
            None,
            id="mixed-with-an-own-failure",
        ),
        pytest.param(
            _slr_state(_slr_failure("account_limit", "Developer", None)), None, id="no-reset"
        ),
        pytest.param(
            _slr_state(_slr_failure("github_rate_limit", "Developer")),
            None,
            id="github-rate-limit",
        ),
    ],
)
def test_silent_limit_reset_is_the_stated_reset_of_a_silent_account_limit_pause_only(
    state, expected
):
    assert rules.silent_limit_reset(state) == expected
    if expected is not None:
        assert not rules.needs_a_human(state)
        assert rules.auto_resumable(state) == "account_limit"


# --- GH-1455: the board's pause-until, the silent reset while it is still ahead ---------


@pytest.mark.parametrize(
    ("state", "now", "expected"),
    [
        pytest.param(
            _slr_state(_slr_failure("account_limit", "Developer")),
            _SLR_RESET - timedelta(hours=3),
            _SLR_RESET,
            id="before-the-reset",
        ),
        pytest.param(
            _slr_state(_slr_failure("account_limit", "Developer")),
            _SLR_RESET,
            None,
            id="at-the-reset",
        ),
        pytest.param(
            _slr_state(_slr_failure("account_limit", "Developer")),
            _SLR_RESET + timedelta(minutes=1),
            None,
            id="after-the-reset",
        ),
        pytest.param(
            _slr_state(_slr_failure("github_rate_limit", "Developer")),
            _SLR_RESET - timedelta(hours=3),
            None,
            id="github-rate-limit",
        ),
        pytest.param(
            _slr_state(
                _slr_failure("account_limit", "Developer"),
                escalated=rules.ACCOUNT_LIMIT_PERSISTED,
            ),
            _SLR_RESET - timedelta(hours=3),
            None,
            id="persisted",
        ),
        pytest.param(
            _slr_state(
                _slr_failure("account_limit", "Developer"), _slr_failure("sdk", "Tech Lead")
            ),
            _SLR_RESET - timedelta(hours=3),
            None,
            id="mixed",
        ),
    ],
)
def test_limit_paused_until_is_the_silent_reset_only_while_it_is_ahead(state, now, expected):
    assert rules.limit_paused_until(state, now) == expected


# --- a repeated return (GH-1489) ------------------------------------------------------------


def test_change_entry_writes_the_review_pass_only_above_one():
    pair = pair_for("api")
    assert "version" not in rules.change_entry(pair, "spec-behaviour", "r", version=1)
    assert rules.change_entry(pair, "spec-behaviour", "r", version=2)["version"] == 2


@pytest.mark.parametrize("unit", ["api", INTEGRATION])
def test_return_repeated_names_each_key_once_and_resolves_to_its_pair(unit):
    pair = pair_for(unit)
    keys = [("x.py", "spec-behaviour"), ("y.py", "spec-scope"), ("x.py", "spec-behaviour")]
    reason = f"{pair.key} hit 2 returns: quoted"

    text = rules.return_repeated(pair, keys, reason)

    assert text == (
        f"{pair.key} returned the same findings again: x.py (spec-behaviour), "
        f"y.py (spec-scope). {reason}"
    )
    assert rules.returns_pair({"escalated": text, "escalation_class": "returns"}) == pair.key
    limit = rules.limit_reached(pair, 2, "it returned the same findings again: x", rows=())
    assert rules.pair_at_limit(limit) == pair.key


def _reviewed_once(location: str) -> Any:
    """`api` reviewed once, holding a row another verifier numbered 3; `ui` never reviewed."""
    row = {
        "subtask": "api",
        "version": 3,
        "location": location,
        "claim": "c",
        "severity": "blocking",
        "scope": "plan",
        "category": "spec-behaviour",
        "status": "open",
    }
    return {
        "subtasks": {"api": {"id": "api"}, "ui": {"id": "ui"}},
        "runs": [{"role": "Tech Lead", "section": "Tech Lead: review api", "version": 1}],
        "findings": [row],
    }


@pytest.mark.parametrize("location", ["QA Performance", "full_checks:tests"])
def test_a_decision_writes_the_repeat_floor_from_each_units_review_runs(location):
    patch = rules.resumed(_reviewed_once(location), "go on", at=_STAMP)
    assert patch["repeat_floor"] == {"api": 1}


def test_a_resume_writes_no_repeat_floor_without_a_decision_or_a_review():
    assert "repeat_floor" not in rules.resumed(_reviewed_once("x.py:1"), "  ", at=_STAMP)
    unreviewed: Any = {"subtasks": {"api": {"id": "api"}}}
    assert "repeat_floor" not in rules.resumed(unreviewed, "go on", at=_STAMP)


def attacked(severity="blocking", **path):
    """A security finding as `SecurityReview` yields it, with a complete attack path."""
    return {
        "location": "app/secret_route.py:7",
        "claim": "the export skips the owner filter",
        "evidence": "$ curl\n200 OK",
        "severity": severity,
        "scope": "subtask",
        "area": "permissions",
        "attacker": "a signed-in stranger",
        "sends": "another tenant's id",
        "gets": "their invoices",
        **path,
    }


@pytest.mark.parametrize("severity", ["blocking", "important", "observation"])
@pytest.mark.parametrize("blank", ["", "  \n "])
@pytest.mark.parametrize("name", ["attacker", "sends", "gets"])
def test_a_finding_without_an_attack_path_is_at_most_an_observation(name, blank, severity):
    item = attacked(severity, **{name: blank})
    before = dict(item)

    (settled,), lines = rules.lower_unattacked([item])

    assert item == before
    if severity == "observation":
        assert settled == before
        assert lines == []
    else:
        assert settled == {**before, "severity": "observation", "reported_severity": severity}
        assert lines == [
            f"security (permissions) {severity} lowered to observation: no attack path ({name})"
        ]


@pytest.mark.parametrize("severity", ["blocking", "important", "observation"])
def test_a_complete_attack_path_is_left_untouched(severity):
    item = attacked(severity)

    assert rules.lower_unattacked([item]) == ([item], [])


def test_lowering_for_a_missing_path_keeps_what_the_reviewer_first_said():
    item = attacked("important", reported_severity="blocking", sends="")

    (settled,), _ = rules.lower_unattacked([item])

    assert settled["severity"] == "observation"
    assert settled["reported_severity"] == "blocking"


def test_a_lowered_line_names_every_blank_field_and_no_private_detail():
    item = attacked(attacker="", gets=" ")

    _, lines = rules.lower_unattacked([item])

    assert lines == [
        "security (permissions) blocking lowered to observation: no attack path (attacker, gets)"
    ]
    for private in ("location", "claim", "evidence", "sends"):
        assert item[private] not in lines[0]


def test_a_finding_record_keeps_the_security_area_and_adds_none_of_its_own():
    secured = {**found(), "category": "security", "security_area": "secrets"}

    with_area, without = rules.finding_records("api", 1, [secured, found()])

    assert with_area["security_area"] == "secrets"
    assert "security_area" not in without


@pytest.mark.parametrize("status", ["split", "running", None])
def test_a_task_is_rerooted_when_its_document_says_where_whatever_its_status(status):
    state = cast(task.TaskState, {"id": "GH-1", "status": status} if status else {"id": "GH-1"})
    assert rules.rerooted(state) is False
    moved = cast(task.TaskState, {**state, "rerooted_as": {"issue": 40, "at": "t"}})
    assert rules.rerooted(moved) is True
