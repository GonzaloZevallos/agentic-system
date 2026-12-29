"""The plan's estimate at the `plan.plan` seam (ADR-0054): the history reaches the Tech
Lead as a placeholder value only, the check that refuses a bad estimate is injected on
both arms, and a plan that fits is delivered with its `estimate`."""

from dataclasses import replace

import pytest

from agentic.core.process.application.plan import plan, plan_repair
from agentic.core.process.domain import document, rules
from agentic.core.process.domain.output_repair import REPAIRS, RepairContext
from agentic.core.process.domain.size_budget import PROVEN_PAIRS, ActualSize, PlanSize
from agentic.core.process.domain.task import OutputRefusal, apply
from agentic.shared.configuration import Configuration
from tests.core.process.application.test_preflight import ORIGINAL_PARTS_WORDING
from tests.core.process.domain.test_tracker_item_kinds_prompt import PARAGRAPH_WITH_OPEN_ISSUE
from tests.fakes import (
    IssueState,
    MemoryInbox,
    MemoryTracker,
    RawResult,
    ScriptedRunner,
    memory_ports,
    planned,
    planned_parts,
    planned_tracker_only,
    questions,
    tech_answers,
)

pytestmark = pytest.mark.anyio

ASK, ANSWER = "tech_lead_ephemeral", "tech_lead_interviewee"
TASK = {
    "id": "GH-12",
    "title": "Dashboard",
    "description": "How is my gym doing.",
    "type": "feature",
    "sections": {"PM": "### Consolidated definition\n\nSix numbers."},
}


def closed(task_id, cost, subtasks=1, **more):
    return {
        "id": task_id,
        "title": task_id,
        "description": "d",
        "closed_at": "2026-10-01",
        "cost_usd": cost,
        "subtasks": {f"s{i}": {"id": f"s{i}"} for i in range(subtasks)},
        **more,
    }


def cold(tmp_path):
    return Configuration(product_dir=tmp_path, skip_ephemeral=True)


def interviewed(tmp_path):
    return Configuration(product_dir=tmp_path)


def interview_runner(*plans, **more):
    return ScriptedRunner(
        **{ASK: [questions(1, session="e1"), questions(done=True, session="e1")]},
        **{ANSWER: [tech_answers(1, session="t1")]},
        tech_lead=list(plans),
        **more,
    )


async def test_a_plan_that_fits_is_delivered_with_its_estimate_on_both_arms(tmp_path):
    cold_patch = await plan(
        TASK,
        cold(tmp_path),
        memory_ports(ScriptedRunner(tech_lead=[planned()])),
    )
    interview_patch = await plan(
        TASK, interviewed(tmp_path), memory_ports(interview_runner(planned()))
    )
    for patch in (cold_patch, interview_patch):
        assert patch["status"] == "planned"
        assert patch["estimate"] == {"cost_usd": 20.0, "files": 5}


async def test_the_history_enters_the_prompt_but_never_the_recorded_hash(tmp_path):
    cheap, dear = (
        memory_ports(ScriptedRunner(tech_lead=[planned(estimated_cost_usd=100.0)])),
        memory_ports(ScriptedRunner(tech_lead=[planned(estimated_cost_usd=100.0)])),
    )
    dear.documents.saved.extend(closed(f"OLD-{i}", 90.0 + i) for i in range(6))
    cheap_patch = await plan(TASK, cold(tmp_path), cheap)
    dear_patch = await plan(TASK, cold(tmp_path), dear)

    assert cheap_patch["prompts"]["tech_lead"] == dear_patch["prompts"]["tech_lead"]
    cheap_prompt = cheap.runner.calls[0]["system_prompt"]
    dear_prompt = dear.runner.calls[0]["system_prompt"]
    assert "No closed task has a recorded cost yet" in cheap_prompt
    assert "1 subtasks: n=6" in dear_prompt and "No closed task" not in dear_prompt


async def test_the_history_is_also_given_on_the_interview_arm(tmp_path):
    ports = memory_ports(interview_runner(planned(estimated_cost_usd=100.0)))
    ports.documents.saved.extend(closed(f"OLD-{i}", 50.0) for i in range(5))
    await plan(TASK, interviewed(tmp_path), ports)
    assert "1 subtasks: n=5" in ports.runner.calls[-1]["system_prompt"]


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_an_estimate_below_what_was_spent_is_raised_in_one_attempt_on_both_arms(
    arm, tmp_path
):
    spent = {**TASK, "cost_usd": 50.0}
    scripted = [planned(estimated_cost_usd=20.0)]
    if arm == "cold":
        runner, cfg = ScriptedRunner(tech_lead=scripted), cold(tmp_path)
    else:
        runner, cfg = interview_runner(*scripted), interviewed(tmp_path)
    patch = await plan(spent, cfg, memory_ports(runner))

    assert runner.slugs.count("tech_lead") == 1
    assert patch["status"] == "planned"
    assert patch["estimate"]["declared_usd"] == 20.0
    assert patch["estimate"]["cost_usd"] >= 70.0
    assert not patch.get("failures")


async def test_an_estimate_below_half_the_bucket_median_is_raised_to_the_median(tmp_path):
    ports = memory_ports(ScriptedRunner(tech_lead=[planned(estimated_cost_usd=10.0)]))
    ports.documents.saved.extend(closed(f"OLD-{i}", 80.0) for i in range(5))
    patch = await plan(TASK, cold(tmp_path), ports)
    assert patch["estimate"] == {"cost_usd": 80.0, "files": 5, "declared_usd": 10.0}
    assert not patch.get("failures")


# The two shapes of a plan at the `plan.plan` seam (ADR-0054): a plan that does not fit is
# delivered as parts and builds nothing; a plan that fits is delivered as subtasks.


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_a_plan_that_does_not_fit_is_delivered_as_parts_and_routes_to_split(arm, tmp_path):
    if arm == "cold":
        runner, cfg = ScriptedRunner(tech_lead=[planned_parts()]), cold(tmp_path)
    else:
        runner, cfg = interview_runner(planned_parts()), interviewed(tmp_path)
    patch = await plan(TASK, cfg, memory_ports(runner))

    assert patch["status"] == "planned"
    assert [p["title"] for p in patch["parts"]] == ["Catalogue", "Screens"]
    assert patch["estimate"] == {"cost_usd": 400.0, "files": 90}
    assert patch["invariants"] == ["Every part ships alone."]
    assert "subtasks" not in patch
    assert "### Parts" in patch["sections"]["Tech Lead"]
    assert "### Subtasks" not in patch["sections"]["Tech Lead"]
    assert rules.after_plan(apply(TASK, patch)) == "split"


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_a_plan_that_fits_carries_no_parts_and_routes_to_the_fan_in(arm, tmp_path):
    if arm == "cold":
        runner, cfg = ScriptedRunner(tech_lead=[planned()]), cold(tmp_path)
    else:
        runner, cfg = interview_runner(planned()), interviewed(tmp_path)
    patch = await plan(TASK, cfg, memory_ports(runner))

    assert "parts" not in patch and list(patch["subtasks"]) == ["api"]
    assert rules.after_plan(apply(TASK, patch)) == "integrate"


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_a_fit_that_does_not_hold_is_refused_as_subtasks_and_retried_as_parts(arm, tmp_path):
    scripted = [planned(estimated_cost_usd=400.0, estimated_files=90), planned_parts()]
    if arm == "cold":
        runner, cfg = ScriptedRunner(tech_lead=scripted), cold(tmp_path)
    else:
        runner, cfg = interview_runner(*scripted), interviewed(tmp_path)
    patch = await plan(TASK, cfg, memory_ports(runner))

    assert runner.slugs.count("tech_lead") == 2
    assert "parts" in patch
    assert "does not fit" in patch["failures"][0]["error"]


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_a_task_with_a_waived_fit_is_planned_whole_and_never_split(arm, tmp_path):
    waived = {**TASK, "fit_waived": True}
    scripted = [planned_parts(), planned(estimated_cost_usd=400.0, estimated_files=90)]
    if arm == "cold":
        runner, cfg = ScriptedRunner(tech_lead=scripted), cold(tmp_path)
    else:
        runner, cfg = interview_runner(*scripted), interviewed(tmp_path)
    patch = await plan(waived, cfg, memory_ports(runner))

    assert "parts" not in patch and list(patch["subtasks"]) == ["api"]
    assert "waived" in patch["failures"][0]["error"]


# One estimate, one verdict whatever the shape (GH-462): the history's reference bucket is
# pinned for the run, so the two attempts of one run never refuse each other's answer.


def seven_subtasks(**more):
    extra = [
        {"id": f"s{i}", "title": f"S{i}", "brief": "Build it.", "seams": ["GET /x"]}
        for i in range(6)
    ]
    return planned(*extra, estimated_cost_usd=38.0, estimated_files=21, **more)


def history_ports(runner, *, seven: float, two: float | None = None):
    ports = memory_ports(runner)
    ports.documents.saved.extend(closed(f"S7-{i}", seven, subtasks=7) for i in range(5))
    if two is not None:
        ports.documents.saved.extend(closed(f"S2-{i}", two, subtasks=2) for i in range(5))
    return ports


async def test_parts_that_fit_then_subtasks_produce_a_plan_with_subtasks(tmp_path):
    # The issue's literal case: the estimate fits the bucket of 7, the model still writes
    # parts, the refusal says to drop them, and the retry is accepted.
    runner = ScriptedRunner(
        tech_lead=[planned_parts(estimated_cost_usd=38.0, estimated_files=21), seven_subtasks()]
    )
    patch = await plan(TASK, cold(tmp_path), history_ports(runner, seven=10.0))

    assert runner.slugs.count("tech_lead") == 2
    assert "parts" not in patch and len(patch["subtasks"]) == 7
    assert "write subtasks and no parts" in patch["failures"][0]["error"]
    assert rules.after_plan(apply(TASK, patch)) == "integrate"


async def test_subtasks_over_the_bucket_then_parts_produce_parts_not_a_loop(tmp_path):
    # GH-462: the same estimate was refused as 7 subtasks (bucket of 7) and then as 2 parts
    # (bucket of 2, "fits"). With the bucket pinned, the parts are judged against the bucket
    # that refused the subtasks, and the run delivers them.
    runner = ScriptedRunner(
        tech_lead=[
            seven_subtasks(),
            planned_parts(estimated_cost_usd=38.0, estimated_files=21),
        ]
    )
    patch = await plan(TASK, cold(tmp_path), history_ports(runner, seven=200.0, two=10.0))

    assert runner.slugs.count("tech_lead") == 2
    assert [p["title"] for p in patch["parts"]] == ["Catalogue", "Screens"]
    assert "does not fit" in patch["failures"][0]["error"]
    assert "ADR-0054" in patch["failures"][0]["error"]


# The tracker-only rule reaches both rendered Tech Lead prompts (GH-336): the plan schema no
# longer says "every task changes a file", so the prompt is where the rule is taught.


@pytest.mark.parametrize("task_type", ["feature", "platform_enhancement"])
async def test_both_rendered_tech_lead_prompts_teach_the_tracker_only_rule(task_type, tmp_path):
    slug = "tech_lead_platform" if task_type == "platform_enhancement" else "tech_lead"
    runner = ScriptedRunner(**{slug: [planned()]})
    await plan({**TASK, "type": task_type}, cold(tmp_path), memory_ports(runner))

    prompt = " ".join(runner.calls[0]["system_prompt"].split())
    assert "task changes at least one file unless its only work is on the tracker" in prompt
    assert "`tracker_items`, no subtasks, no parts and `estimated_files: 0`" in prompt
    assert "Tracker work never becomes a subtask" in prompt
    assert "every task changes one" not in prompt


ITEM1 = {"kind": "human", "question": "Post the verdict on #307?", "recommendation": "Yes."}
ITEM2 = {"kind": "human", "question": "Close the done follow-ups?", "recommendation": "Close."}


async def test_a_tracker_only_plan_is_delivered_with_its_items_and_no_subtasks(tmp_path):
    runner = ScriptedRunner(tech_lead=[planned_tracker_only([ITEM1, ITEM2])])
    patch = await plan(TASK, cold(tmp_path), memory_ports(runner))

    assert patch["status"] == "planned"
    assert patch["tracker_items"] == [ITEM1, ITEM2]
    assert "tracker_checklist" not in patch
    assert patch["estimate"] == {"cost_usd": 2.0, "files": 0}
    assert "subtasks" not in patch and "parts" not in patch
    assert "### Decisions for the owner" in patch["sections"]["Tech Lead"]
    assert "### Subtasks" not in patch["sections"]["Tech Lead"]


async def test_items_next_to_subtasks_are_stored_and_the_subtasks_still_are(tmp_path):
    runner = ScriptedRunner(tech_lead=[planned(tracker_items=[ITEM1])])
    patch = await plan(TASK, cold(tmp_path), memory_ports(runner))

    assert patch["tracker_items"] == [ITEM1]
    assert list(patch["subtasks"]) == ["api"]
    assert "### Decisions for the owner" in patch["sections"]["Tech Lead"]
    assert "### Subtasks" in patch["sections"]["Tech Lead"]


async def test_a_plan_without_items_writes_an_empty_list_and_adds_no_block(tmp_path):
    patch = await plan(TASK, cold(tmp_path), memory_ports(ScriptedRunner(tech_lead=[planned()])))
    assert patch["tracker_items"] == []
    assert "tracker_checklist" not in patch
    assert "Decisions for the owner" not in patch["sections"]["Tech Lead"]


async def test_a_replan_without_items_clears_the_ones_an_earlier_plan_left(tmp_path):
    from agentic.core.process.domain import task, tracker_items

    state = task.apply(TASK, {"tracker_items": [ITEM1]})
    assert tracker_items.escalate_human(state, "t")  # the earlier plan would escalate
    patch = await plan(state, cold(tmp_path), memory_ports(ScriptedRunner(tech_lead=[planned()])))
    state = task.apply(state, patch)
    assert state["tracker_items"] == []
    assert "Decisions for the owner" not in state["sections"]["Tech Lead"]
    assert tracker_items.escalate_human(state, "t") == {}


async def test_a_fresh_plan_with_the_legacy_key_is_refused_naming_tracker_items(tmp_path):
    legacy = planned()
    legacy.structured_output["tracker_checklist"] = ["Close #9"]
    runner = ScriptedRunner(tech_lead=[legacy, planned()])
    patch = await plan(TASK, cold(tmp_path), memory_ports(runner))

    assert "tracker_items" in patch["failures"][0]["error"]
    assert "tracker_checklist" not in patch


# A task that is a part of a split (ADR-0054, GH-338 and GH-346): the Tech Lead is told so,
# a part never gets `parts` as a remedy, and a part over the line asks the human once.

PART = {
    **TASK,
    "id": "GH-346",
    "description": f"Second half.\n\n{rules.split_marker('GH-316', 2, 2)}",
}
PART_DEPTH_ONE = {
    **PART,
    "description": f"Second half.\n\n{rules.split_marker('GH-316', 2, 1)}",
}
PART_OLD_MARKER = {**PART, "description": "Second half.\n\n<!-- agentic-split: GH-316 part 2 -->"}


def declined():
    """The carve-out the system refuses (it extracts an id the plan does not hold): the part's
    plan stays over the line and the pause is the one it always was, after one declined try."""
    return carve_result(steps=["nope"])


def arm_of(arm, tmp_path, *scripted):
    carving = {"tech_lead_carve_out": [declined()]}
    if arm == "cold":
        return ScriptedRunner(tech_lead=list(scripted), **carving), cold(tmp_path)
    return interview_runner(*scripted, **carving), interviewed(tmp_path)


def over_the_line_by_reference(ports):
    """The GH-338 shape: the plan declares a small estimate, but the history of tasks with
    this many subtasks says one task of that size costs more than the limit."""
    ports.documents.saved.extend(closed(f"OLD-{i}", 400.0) for i in range(6))
    return ports


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_a_part_at_the_depth_cap_over_the_line_asks_once_and_keeps_its_plan(arm, tmp_path):
    runner, cfg = arm_of(arm, tmp_path, planned(estimated_cost_usd=200.0))
    patch = await plan(PART, cfg, over_the_line_by_reference(memory_ports(runner)))

    assert runner.slugs.count("tech_lead") == 1
    assert patch["escalation_class"] == "estimate"
    assert patch["fit_question"] is True
    assert "proposed_estimate" not in patch
    # The plan stays in the Tech Lead's section; nothing is queued to build.
    assert "subtasks" not in patch and "api" in patch["sections"]["Tech Lead"]
    assert "part 2 of GH-316" in patch["escalated"] and "not planned" in patch["escalated"]
    assert "Build it whole" not in patch["escalated"]
    assert [e["kind"] for e in patch["pause_log"]].count("escalation") == 1
    assert patch["failures"] == []


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_the_resume_of_a_part_over_the_line_does_not_waive_the_fit_and_plans_again(
    arm, tmp_path
):
    runner, cfg = arm_of(arm, tmp_path, planned(estimated_cost_usd=200.0))
    patch = await plan(PART, cfg, over_the_line_by_reference(memory_ports(runner)))
    paused = apply({**PART, "type": "platform_enhancement"}, patch)

    assert rules.auto_resumable(paused) is None
    resumed = apply(paused, rules.resumed(paused, "narrow it", at="2026-11-06T12:00:00+00:00"))

    assert "fit_waived" not in resumed and resumed["fit_question"] is False
    assert rules.resume_target(resumed) == "plan"


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_a_part_at_depth_one_over_the_line_is_told_to_write_parts_and_never_asked(
    arm, tmp_path
):
    runner, cfg = arm_of(arm, tmp_path, planned(estimated_cost_usd=200.0), planned_parts())
    patch = await plan(PART_DEPTH_ONE, cfg, over_the_line_by_reference(memory_ports(runner)))

    assert "does not fit" in patch["failures"][0]["error"]
    assert "write parts" in patch["failures"][0]["error"]
    assert "fit_question" not in patch and "escalated" not in patch
    assert patch["parts"] and "subtasks" not in patch


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_a_part_with_an_old_marker_is_read_at_depth_one_and_splits(arm, tmp_path):
    runner, cfg = arm_of(arm, tmp_path, planned_parts())
    patch = await plan(PART_OLD_MARKER, cfg, memory_ports(runner))

    assert patch["parts"] and "escalated" not in patch


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_a_part_whose_plan_fits_goes_on_with_no_escalation(arm, tmp_path):
    runner, cfg = arm_of(arm, tmp_path, planned())
    patch = await plan(PART, cfg, memory_ports(runner))

    assert "escalated" not in patch and "fit_question" not in patch
    assert rules.after_plan(apply(PART, patch)) == "integrate"


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_a_part_with_the_fit_waived_is_not_asked_again(arm, tmp_path):
    runner, cfg = arm_of(arm, tmp_path, planned(estimated_cost_usd=200.0))
    waived = {**PART, "fit_waived": True}
    patch = await plan(waived, cfg, over_the_line_by_reference(memory_ports(runner)))

    assert "escalated" not in patch and list(patch["subtasks"]) == ["api"]


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_a_task_that_is_not_a_part_over_the_line_by_reference_is_still_refused(arm, tmp_path):
    runner, cfg = arm_of(arm, tmp_path, planned(estimated_cost_usd=200.0), planned_parts())
    patch = await plan(TASK, cfg, over_the_line_by_reference(memory_ports(runner)))

    assert "fit_question" not in patch
    assert "does not fit" in patch["failures"][0]["error"]


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_the_refusal_of_parts_on_a_part_says_subtasks_only(arm, tmp_path):
    """GH-346: parts on a part. The retry reads the rule, not 'write parts'."""
    runner, cfg = arm_of(arm, tmp_path, planned_parts(), planned())
    patch = await plan(PART, cfg, memory_ports(runner))

    error = patch["failures"][0]["error"]
    assert "part 2 of GH-316" in error and "write subtasks only" in error
    assert runner.slugs.count("tech_lead") == 2
    assert list(patch["subtasks"]) == ["api"]


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_the_tech_lead_of_a_part_is_told_it_is_one(arm, tmp_path):
    part_runner, cfg = arm_of(arm, tmp_path, planned())
    await plan(PART, cfg, memory_ports(part_runner))
    whole_runner, cfg = arm_of(arm, tmp_path, planned())
    await plan(TASK, cfg, memory_ports(whole_runner))

    told = part_runner.calls[-1]["system_prompt"]
    assert "part 2 of task GH-316" in told and "deepest a split goes" in told
    assert "part 2" not in whole_runner.calls[-1]["system_prompt"]


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_the_tech_lead_of_a_task_that_is_not_a_part_reads_the_original_parts_wording(
    arm, tmp_path
):
    """The three passages the plan stage fills in for a task that is not a part are the
    ones the prompt carried before (typed in `ORIGINAL_PARTS_WORDING`, git 63d29be), and a
    part reads none of them."""
    whole_runner, cfg = arm_of(arm, tmp_path, planned())
    await plan(TASK, cfg, memory_ports(whole_runner))
    part_runner, cfg = arm_of(arm, tmp_path, planned())
    await plan(PART, cfg, memory_ports(part_runner))

    whole, part = whole_runner.calls[-1]["system_prompt"], part_runner.calls[-1]["system_prompt"]
    for wording in ORIGINAL_PARTS_WORDING.values():
        assert wording in whole
        assert wording not in part
    assert "{{" not in whole and "{{" not in part


@pytest.mark.parametrize("arm", ["cold", "interview"])
@pytest.mark.parametrize("cost", [160.0, 300.0, 400.0])
async def test_a_part_at_the_depth_cap_is_never_built_whole_over_the_line(arm, cost, tmp_path):
    runner, cfg = arm_of(arm, tmp_path, planned(estimated_cost_usd=cost))
    ports = memory_ports(runner)
    patch = await plan(PART, cfg, ports)

    assert patch["escalation_class"] == "estimate" and patch["fit_question"] is True
    assert "fit_waived" not in patch
    assert ports.tracker.comments == []


# -- the plan_shape: single arm (GH-471), on both paths of the plan node --------------------


def single_cfg(tmp_path, *, skip):
    return Configuration(product_dir=tmp_path, plan_shape="single", skip_ephemeral=skip)


EXTRA = {"id": "ui", "title": "UI", "brief": "Build the screen.", "seams": ["GET /y"]}


@pytest.mark.parametrize("skip", [True, False])
async def test_single_refuses_two_subtasks_and_accepts_the_retry_with_one(skip, tmp_path):
    scripted = [planned(EXTRA), planned()]
    runner = ScriptedRunner(tech_lead=scripted) if skip else interview_runner(*scripted)
    patch = await plan(TASK, single_cfg(tmp_path, skip=skip), memory_ports(runner))

    assert runner.slugs.count("tech_lead") == 2
    assert patch["status"] == "planned"
    assert [f["reason"] for f in patch["failures"]] == ["check"]
    assert "plan_shape single: you wrote 2 subtasks" in patch["failures"][0]["error"]
    first = runner.calls[runner.slugs.index("tech_lead")]
    assert "exactly one subtask" in first["system_prompt"]
    assert patch["experiment"]["plan_shape"] == "single"


@pytest.mark.parametrize("skip", [True, False])
async def test_single_refuses_an_integration_text(skip, tmp_path):
    scripted = [planned(integration="wire the CLI"), planned()]
    runner = ScriptedRunner(tech_lead=scripted) if skip else interview_runner(*scripted)
    patch = await plan(TASK, single_cfg(tmp_path, skip=skip), memory_ports(runner))
    assert "plan_shape single: write no `integration`" in patch["failures"][0]["error"]
    assert patch["status"] == "planned"


async def test_the_free_default_accepts_two_subtasks_and_says_nothing_of_the_shape(tmp_path):
    runner = ScriptedRunner(tech_lead=[planned(EXTRA)])
    patch = await plan(TASK, cold(tmp_path), memory_ports(runner))
    assert patch["failures"] == []
    assert len(patch["subtasks"]) == 2
    assert "exactly one subtask" not in runner.calls[0]["system_prompt"]
    assert "plan_shape" not in patch.get("experiment", {})


# The floor on the declared hand-written size (GH-592): 1.5 until ten closed tasks recorded both
# sizes, then the p90 of what they really were, in the prompt and in the fit.


def sized_closed(count, *, planned_files=2, actual_files=6):
    planned_size = PlanSize(planned_files, 20, 0).to_frontmatter()
    actual_size = ActualSize(actual_files, 100, 0, 0).to_frontmatter()
    return [closed(f"SZ-{i}", 10.0, **planned_size, **actual_size) for i in range(count)]


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_a_proven_ratio_judges_the_declared_files_and_tells_the_planner(arm, tmp_path):
    scripted = [planned(hand_files=6), planned_parts()]
    if arm == "cold":
        runner, cfg = ScriptedRunner(tech_lead=scripted), cold(tmp_path)
    else:
        runner, cfg = interview_runner(*scripted), interviewed(tmp_path)
    ports = memory_ports(runner)
    ports.documents.saved.extend(sized_closed(PROVEN_PAIRS))
    patch = await plan(TASK, cfg, ports)

    # 6 declared files x 3.0 is 18, over the 15 cap: refused as subtasks, retried as parts.
    assert runner.slugs.count("tech_lead") == 2 and "parts" in patch
    assert "does not fit" in patch["failures"][0]["error"]
    told = " ".join(runner.calls[-2]["system_prompt"].split())
    assert "judged x 3 files and x 5 lines" in told


async def test_an_unproven_ratio_is_the_fixed_factor(tmp_path):
    runner = ScriptedRunner(tech_lead=[planned(hand_files=6)])
    ports = memory_ports(runner)
    ports.documents.saved.extend(sized_closed(PROVEN_PAIRS - 1))
    patch = await plan(TASK, cold(tmp_path), ports)

    # 6 x 1.5 is 9, within the cap: one attempt, delivered as subtasks.
    assert runner.slugs == ["tech_lead"] and not patch.get("failures") and "parts" not in patch
    assert "judged x 1.5, rounded up" in " ".join(runner.calls[0]["system_prompt"].split())


async def test_a_part_at_the_depth_cap_is_never_judged_with_the_proven_ratio(tmp_path):
    # 6 declared files x 3.0 would be 18, over the cap; a part with no split left is not scaled.
    ports = memory_ports(ScriptedRunner(tech_lead=[planned(hand_files=6)]))
    ports.documents.saved.extend(sized_closed(PROVEN_PAIRS))
    patch = await plan(PART, cold(tmp_path), ports)

    assert "fit_question" not in patch and list(patch["subtasks"]) == ["api"]


# A part at the depth cap cannot split again, so its declared size is judged as written.


@pytest.mark.parametrize("arm", ["cold", "interview"])
@pytest.mark.parametrize(
    "size",
    [
        {"hand_files": 8, "hand_lines": 340},
        {"hand_files": 15, "hand_lines": 400, "test_lines": 600},
    ],
)
async def test_a_part_at_the_depth_cap_within_the_caps_as_written_is_built(arm, size, tmp_path):
    runner, cfg = arm_of(arm, tmp_path, planned(**size))
    patch = await plan(PART, cfg, memory_ports(runner))

    assert "fit_question" not in patch and "escalated" not in patch
    assert list(patch["subtasks"]) == ["api"] and patch["status"] == "planned"


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_a_part_built_without_the_margin_says_so_in_its_document(arm, tmp_path):
    runner, cfg = arm_of(arm, tmp_path, planned(hand_files=8, hand_lines=340))
    patch = await plan(PART, cfg, memory_ports(runner))
    state = apply(PART, patch)

    assert state["no_size_margin"] is True
    text = document.render(state)
    assert "no_size_margin: true" in text
    assert document.parse(text)["no_size_margin"] is True


@pytest.mark.parametrize("arm", ["cold", "interview"])
@pytest.mark.parametrize("task", [TASK, PART_DEPTH_ONE, {**PART, "fit_waived": True}])
async def test_a_plan_the_margin_was_not_lifted_for_does_not_say_so(arm, task, tmp_path):
    runner, cfg = arm_of(arm, tmp_path, planned())
    state = apply(task, await plan(task, cfg, memory_ports(runner)))

    assert state["subtasks"] and state["no_size_margin"] is False
    assert "no_size_margin" not in document.render(state)


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_a_replan_that_pauses_over_the_line_takes_back_no_size_margin(arm, tmp_path):
    runner, cfg = arm_of(arm, tmp_path, planned(hand_lines=401))
    earlier = {**PART, "no_size_margin": True}
    state = apply(earlier, await plan(earlier, cfg, memory_ports(runner)))

    assert state["fit_question"] is True and state["no_size_margin"] is False


@pytest.mark.parametrize("arm", ["cold", "interview"])
@pytest.mark.parametrize("size", [{"hand_lines": 401}, {"hand_files": 16}, {"test_lines": 601}])
async def test_a_part_at_the_depth_cap_over_a_cap_as_written_asks_quoting_no_judged_size(
    arm, size, tmp_path
):
    runner, cfg = arm_of(arm, tmp_path, planned(**size))
    patch = await plan(PART, cfg, memory_ports(runner))

    assert patch["fit_question"] is True and "subtasks" not in patch
    assert "cannot split again" in patch["escalated"] and "cap" in patch["escalated"]
    assert "judged" not in patch["escalated"].split("Choose one:")[0]


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_a_part_one_level_above_the_cap_with_the_same_size_is_still_split(arm, tmp_path):
    runner, cfg = arm_of(arm, tmp_path, planned(hand_files=8, hand_lines=340), planned_parts())
    patch = await plan(PART_DEPTH_ONE, cfg, memory_ports(runner))

    assert "hand_lines judged 510 (declared 340 at x1.5), cap 400" in patch["failures"][0]["error"]
    assert patch["parts"] and "subtasks" not in patch


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_only_the_tech_lead_of_a_part_at_the_depth_cap_is_told_of_no_margin(arm, tmp_path):
    told = []
    for task in (PART, TASK, PART_DEPTH_ONE):
        runner, cfg = arm_of(arm, tmp_path, planned())
        await plan(task, cfg, memory_ports(runner))
        told.append(" ".join(runner.calls[-1]["system_prompt"].split()))
    cap, whole, depth_one = told

    assert (
        "judged as written, with no margin: the most you can declare and still fit is 15 "
        "hand-written files, 400 hand-written lines and 600 test lines" in cap
    )
    assert "judged x" not in cap
    for other in (whole, depth_one):
        assert "judged x 1.5, rounded up" in other and "no margin" not in other


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_both_render_sites_tell_the_tech_lead_the_kinds_with_the_limits_filled_in(
    arm, tmp_path
):
    runner, cfg = arm_of(arm, tmp_path, planned())
    await plan(TASK, cfg, memory_ports(runner))
    told = runner.calls[-1]["system_prompt"]
    assert PARAGRAPH_WITH_OPEN_ISSUE in told and "tracker_item_kinds" not in told


# GH-798: a decided resume owes a re-plan (`plan_due`); only a delivered plan clears it.

AT = "2026-11-06T12:00:00+00:00"


async def test_a_part_over_the_line_leaves_no_tracker_items_alive_and_resumes_to_a_replan(tmp_path):
    runner, cfg = arm_of("cold", tmp_path, planned(estimated_cost_usd=200.0, tracker_items=[ITEM1]))
    patch = await plan(PART, cfg, over_the_line_by_reference(memory_ports(runner)))
    assert "tracker_items" not in patch and "plan_due" not in patch
    paused = apply({**PART, "type": "platform_enhancement"}, patch)
    assert not paused.get("tracker_items")

    resumed = apply(paused, rules.resumed(paused, "narrow it", at=AT))
    assert resumed["plan_due"] is True
    assert rules.tracker_only_plan(resumed) is False
    assert rules.resume_target(resumed) == "plan"


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_the_plan_that_stands_clears_plan_due_and_the_subtask_is_built_with_its_item(
    arm, tmp_path
):
    runner, cfg = arm_of(arm, tmp_path, planned(tracker_items=[ITEM1]))
    due = {**TASK, "status": "planned", "plan_due": True}
    patch = await plan(due, cfg, memory_ports(runner))
    state = apply(due, patch)

    assert state["plan_due"] is False
    assert list(state["subtasks"]) == ["api"] and state["tracker_items"] == [ITEM1]
    # GH-784: the item is asked at the end of the plan that stands, before the subtask is built.
    assert state["escalation_class"] == "questions" and rules.after_plan(state) is None
    answered = apply(state, rules.resumed(state, "yes", at=AT))
    assert rules.after_plan(answered) == "integrate"
    assert rules.resume_target(answered) == "integrate"


async def test_a_plan_node_that_escalates_leaves_plan_due_true(tmp_path):
    runner, cfg = arm_of("cold", tmp_path, planned(estimated_cost_usd=200.0))
    due = {**PART, "plan_due": True}
    patch = await plan(due, cfg, over_the_line_by_reference(memory_ports(runner)))

    assert patch["escalation_class"] == "estimate" and "plan_due" not in patch
    paused = apply(due, patch)
    assert paused["plan_due"] is True
    resumed = apply(paused, rules.resumed(paused, "narrow it", at=AT))
    assert rules.resume_target(resumed) == "plan"


# -- the depth-2 carve-out, wired into the three branches of the plan node (GH-722) -----------

ARMS = ["cold", "interview", "critic"]
CRITIC_ASSIGNMENT = {"experiment": "e1", "arm": "critic", "switches": {"plan_review": "critic"}}
FOLLOW_UP = 800
DEPENDENTS = {"_900": "Blocked by: #346", "_901": "Intro\n\nBlocked by: #5, #346\n"}


def carve_result(cost=0.2, **over):
    carve = {
        "steps": ["b"],
        "title": "Carved steps",
        "body": "Does the rest.",
        "kind": "change",
        "moved_criteria": ["it works"],
        "estimated_cost_usd": 10.0,
        "estimated_files": 3,
        "hand_files": 2,
        "hand_lines": 60,
        "test_lines": 40,
        "required_paths": ["src/a.py"],
        "ci_required": ["tests"],
        "integration": "wire a",
        "remainder_green": "the app builds",
        "guard": "nothing calls it",
    }
    return RawResult({**carve, **over, "markdown": "Moved b."}, cost, 2, "cv")


def two_steps(**more):
    """A plan of two subtasks whose declared hand-written size is over the size budget."""
    step = {"id": "b", "title": "B", "brief": "Build b.", "seams": ["GET /y"]}
    result = planned(step, hand_files=16, estimated_cost_usd=20.0, **more)
    data = result.structured_output
    data["ci_none_reason"] = ""
    data.update(required_paths=["src/a.py", "src/b.py"], ci_required=["tests", "docs"])
    return result


def depth_cap(arm, tmp_path, *, carve=(), spent=0.0):
    """`(task, runner, cfg)` of a part at the depth cap on `arm`, planning `two_steps()` and
    carving with the scripted `carve` results."""
    carving = {"tech_lead_carve_out": list(carve)} if carve else {}
    task = {**PART, "cost_usd": spent} if spent else PART
    if arm == "cold":
        return task, ScriptedRunner(tech_lead=[two_steps()], **carving), cold(tmp_path)
    if arm == "interview":
        return task, interview_runner(two_steps(), **carving), interviewed(tmp_path)
    sized = RawResult(
        {"markdown": "Small.", "estimated_cost_usd": 12.0, "estimated_files": 4}, 0.02
    )
    critique = RawResult({"markdown": "Fine.", "findings": [], "invariants_proposed": []}, 0.4, 3)
    runner = ScriptedRunner(
        plan_sizer=[sized],
        tech_lead=[two_steps(), two_steps()],
        tech_lead_critic=[critique],
        **carving,
    )
    return (
        {**task, "assignment": CRITIC_ASSIGNMENT},
        runner,
        Configuration(product_dir=tmp_path, plan_review="critic", plan_interview_min_usd=1000.0),
    )


def carve_ports(runner, *, labels=("bug", "path:x", "needs-human")):
    inbox = MemoryInbox(
        open_issues=[(f"https://github.com/o/r/issues/{n[1:]}", b) for n, b in DEPENDENTS.items()],
        **{
            n[1:]: {"id": f"GH-{n[1:]}", "title": "t", "description": b}
            for n, b in DEPENDENTS.items()
        },
    )
    tracker = MemoryTracker()
    tracker.issue_numbers_from = FOLLOW_UP
    tracker.inbox = inbox
    tracker.states[346] = IssueState("OPEN", "", None, None, labels)
    return memory_ports(runner=runner, tracker=tracker, inbox=inbox)


@pytest.mark.parametrize("arm", ARMS)
async def test_a_valid_carve_out_opens_the_follow_up_and_queues_the_narrowed_subtasks(
    arm, tmp_path
):
    task, runner, cfg = depth_cap(arm, tmp_path, carve=[carve_result(cost=0.2)])
    ports = carve_ports(runner)
    patch = await plan(task, cfg, ports)

    [(title, body)] = ports.tracker.opened_issues
    assert title == "Carved steps" and ports.tracker.opened_label_sets == [("agentic", "bug")]
    assert "Blocked by: #346" in body.splitlines()
    assert "<!-- agentic-carve-out: GH-346 of #346 -->" in body
    assert dict(ports.tracker.updated_bodies) == {
        900: "Blocked by: #346, #800",
        901: "Intro\n\nBlocked by: #5, #346, #800\n",
    }
    assert list(patch["subtasks"]) == ["api"] and patch["status"] == "planned"
    assert patch.get("escalation_class") is None and "fit_question" not in patch
    assert patch["carve_out"]["outcome"] == "applied"
    assert patch["required_paths"] == ["src/a.py"] and patch["ci_required"] == ["tests"]
    assert patch["estimate"]["cost_usd"] == 10.0
    section = patch["sections"]["Tech Lead"]
    assert "#### b" not in section and "### Carved out -> #800" in section
    assert "`src/b.py`" in section and "`docs`" in section
    # The plan role's cost and the carve role's, each once.
    paid = sum(r["cost_usd"] for r in patch["runs"])
    assert patch["cost_usd"] == pytest.approx(paid)
    assert [r["slug"] for r in patch["runs"]].count("tech_lead_carve_out") == 1
    assert patch["runs"][-1]["slug"] == "tech_lead_carve_out"
    assert runner.calls[-1]["slug"] == "tech_lead_carve_out" and runner.calls[-1]["resume"] is None


@pytest.mark.parametrize("arm", ARMS)
async def test_the_remainder_of_a_part_at_the_depth_cap_is_judged_as_written(arm, tmp_path):
    task, runner, cfg = depth_cap(arm, tmp_path, carve=[carve_result(hand_lines=340)])
    patch = await plan(task, cfg, carve_ports(runner))

    assert patch["carve_out"]["outcome"] == "applied" and list(patch["subtasks"]) == ["api"]
    assert patch["no_size_margin"] is True


@pytest.mark.parametrize("arm", ARMS)
async def test_a_failed_carve_out_takes_back_no_size_margin(arm, tmp_path):
    task, runner, cfg = depth_cap(arm, tmp_path, carve=[declined()])
    earlier = {**task, "no_size_margin": True}
    state = apply(earlier, await plan(earlier, cfg, carve_ports(runner)))

    assert state["carve_out"] == {"outcome": "failed"} and state["no_size_margin"] is False


@pytest.mark.parametrize("arm", ARMS)
async def test_a_carve_out_stopped_by_the_tracker_takes_back_no_size_margin(arm, tmp_path):
    class Cut(MemoryInbox):
        def open_issue_refs(self):
            raise OSError("boom")

    task, runner, cfg = depth_cap(arm, tmp_path, carve=[carve_result()])
    earlier = {**task, "no_size_margin": True}
    ports = replace(carve_ports(runner), inbox=Cut())
    state = apply(earlier, await plan(earlier, cfg, ports))

    assert state["escalation_class"] == "failure" and state["no_size_margin"] is False


@pytest.mark.parametrize(("marked", "queued"), [(PART, True), (TASK, False)])
async def test_a_pending_remainder_is_judged_at_the_ratio_of_the_tasks_own_marker(
    marked, queued, tmp_path
):
    # The carve-out of a task with no marker words itself as a part at the cap, but its
    # remainder of 340 lines keeps the history ratio (510 judged).
    plan_output = two_steps().structured_output
    for step in plan_output["subtasks"]:
        step["depends_on"] = []
    carve = carve_result(hand_lines=340).structured_output
    pending = {"data": {"carve": carve, "plan_output": plan_output}}
    task = {**marked, "id": PART["id"], "carve_out": pending}
    patch = await plan(task, cold(tmp_path), carve_ports(ScriptedRunner()))

    assert ("subtasks" in patch) is queued
    assert bool(patch.get("fit_question")) is not queued
    assert patch.get("no_size_margin", False) is queued


class NoTrackerWrites(MemoryTracker):
    """A tracker that fails the test on any write a carve-out makes."""

    def open_issue(self, *args, **kwargs):
        raise AssertionError("open_issue")

    def update_issue_body(self, *args, **kwargs):
        raise AssertionError("update_issue_body")

    def comment_on_issue(self, *args, **kwargs):
        raise AssertionError("comment_on_issue")


class NoIssueRead(MemoryInbox):
    def open_issue_refs(self):
        raise AssertionError("open_issue_refs")


@pytest.mark.parametrize("arm", ARMS)
async def test_a_remainder_that_fits_only_unfloored_escalates_with_both_figures_and_no_tracker_call(
    arm, tmp_path
):
    # 160 USD already spent: the remainder's 10 USD is raised above the 150 line by the floor.
    task, runner, cfg = depth_cap(arm, tmp_path, carve=[carve_result()], spent=160.0)
    ports = carve_ports(runner)
    patch = await plan(task, cfg, ports)

    tracker = ports.tracker
    assert (
        tracker.opened_issues == []
        and tracker.commented_issues == []
        and not tracker.updated_bodies
    )
    assert patch["escalation_class"] == "estimate" and patch["fit_question"] is True
    assert patch["carve_out"] == {"outcome": "failed"} and "subtasks" not in patch
    raised = patch["estimate"]["cost_usd"]
    assert (
        f"{raised:.2f}" in patch["escalated"] and f"{raised:.2f}" in patch["sections"]["Tech Lead"]
    )
    assert patch["estimate"]["declared_usd"] == 20.0
    # The remainder's own figure, over the line once floored, is quoted next to the plan's.
    assert patch["escalated"].count("USD") >= 2 and "10.00" not in patch["escalated"]


@pytest.mark.parametrize("arm", ARMS)
async def test_a_refused_carve_out_narrows_nothing(arm, tmp_path):
    task, runner, cfg = depth_cap(arm, tmp_path, carve=[declined()])
    ports = carve_ports(runner)
    patch = await plan(task, cfg, ports)

    assert patch["carve_out"] == {"outcome": "failed"} and "subtasks" not in patch
    assert patch["required_paths"] == ["src/a.py", "src/b.py"]
    assert patch["ci_required"] == ["tests", "docs"] and patch["invariants"] == []
    assert patch["escalation_class"] == "estimate" and patch["fit_question"] is True
    assert ports.tracker.opened_issues == []


@pytest.mark.parametrize("arm", ARMS)
async def test_a_repeated_run_opens_no_second_issue(arm, tmp_path):
    task, runner, cfg = depth_cap(arm, tmp_path, carve=[carve_result()])
    ports = carve_ports(runner)
    first = await plan(task, cfg, ports)
    again_task, again_runner, _ = depth_cap(arm, tmp_path)
    second = await plan(apply(task, first), cfg, replace(ports, runner=again_runner))

    assert len(ports.tracker.opened_issues) == 1
    assert "tech_lead_carve_out" not in again_runner.slugs
    assert second["escalation_class"] == "estimate" and "carve_out" not in second


@pytest.mark.parametrize("arm", ARMS)
async def test_an_evaluation_run_never_carves_and_escalates_as_before(arm, tmp_path):
    task, runner, cfg = depth_cap(arm, tmp_path)
    ports = carve_ports(runner)
    tracker, inbox = NoTrackerWrites(), NoIssueRead()
    patch = await plan(
        {**task, "evaluation": True}, cfg, replace(ports, tracker=tracker, inbox=inbox)
    )

    assert "tech_lead_carve_out" not in runner.slugs
    assert patch["escalation_class"] == "estimate" and patch["fit_question"] is True
    assert "carve_out" not in patch and "subtasks" not in patch
    assert "part 2 of GH-316" in patch["escalated"]


# --- GH-1016: the plan's raw output is repaired inside the attempt -------------------------

LONG_REASON = " ".join(f"word{i:03d}" for i in range(60))


def long_reason_parts():
    first = {"title": "Catalogue", "body": "Extract the strings.", "depends_on": []}
    second = {
        "title": "Screens",
        "body": "Translate the screens.",
        "depends_on": [1],
        "depends_on_reasons": [LONG_REASON],
    }
    return planned_parts(first, second)


@pytest.mark.parametrize("arm", ["cold", "interview"])
async def test_each_plan_call_site_repairs_a_long_reason_in_one_attempt(arm, tmp_path):
    if arm == "cold":
        runner, cfg = ScriptedRunner(tech_lead=[long_reason_parts()]), cold(tmp_path)
    else:
        runner, cfg = interview_runner(long_reason_parts()), interviewed(tmp_path)
    patch = await plan(TASK, cfg, memory_ports(runner))

    field = "parts[1].depends_on_reasons[0]"
    assert runner.slugs.count("tech_lead") == 1 and patch["failures"] == []
    assert patch["runs"][-1]["repairs"] == [{"rule": "depends_on_reason_too_long", "field": field}]
    assert f"System repair: depends_on_reason_too_long on {field}" in patch["sections"]["Tech Lead"]
    assert len(patch["parts"][1]["depends_on_reasons"][0]) <= 240


def test_the_plan_repair_is_the_registry_and_a_stale_closure_agrees_with_a_fresh_one():
    from agentic.core.process.domain import cost_history, schemas
    from agentic.core.process.domain.roles import TECH_LEAD

    assert plan_repair() is REPAIRS
    raw = long_reason_parts().structured_output
    history = cost_history.build([])

    def verdict(check, candidate):
        try:
            check(schemas.validate(TECH_LEAD.schema, candidate, {}))
        except OutputRefusal as exc:
            return exc.rule
        return None

    shared = schemas.plan_check_for(history, 0.0)
    assert verdict(shared, raw) == "depends_on_reason_too_long"
    repaired = REPAIRS["depends_on_reason_too_long"](raw, RepairContext())
    assert repaired is not None
    again = verdict(shared, repaired)
    assert again == verdict(schemas.plan_check_for(history, 0.0), repaired) is None


@pytest.mark.parametrize("arm", ARMS)
async def test_a_refused_remainder_is_never_repaired(arm, tmp_path):
    task, runner, cfg = depth_cap(arm, tmp_path, carve=[declined()])
    patch = await plan(task, cfg, carve_ports(runner))

    assert patch["carve_out"] == {"outcome": "failed"}
    assert all("repairs" not in f for f in patch.get("failures", []))
    assert all("repairs" not in r for r in patch.get("runs", []))
    assert "System repair" not in str(patch.get("sections", {}))
