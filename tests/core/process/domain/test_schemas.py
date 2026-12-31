import json
import re
from pathlib import Path
from typing import Any, cast, get_args

import pytest
import yaml

from agentic.core.process.domain import carve_out, rules, schemas, size_budget
from agentic.core.process.domain.schemas import (
    PRD,
    Answers,
    CarveOutOutput,
    Classification,
    TechAnswers,
    TechPlan,
    Verdict,
)
from agentic.core.process.domain.security_surface import SECURITY_AREAS
from agentic.core.process.domain.task import (
    SYSTEM_CATEGORIES,
    UNOFFERED_CATEGORIES,
    FindingCategory,
    OutputRefusal,
)
from tests.fakes import PART_DEFAULTS

ZERO_SIZE = {"hand_files": 0, "hand_lines": 0, "test_lines": 0}
VOCAB = {"touches_ui": "UI", "touches_copy": "copy"}


def _plan(markdown: str, *ids: str) -> dict:
    return {
        "subtasks": [
            {"id": i, "title": i, "brief": "b", "seams": ["x"], "depends_on": []} for i in ids
        ],
        "markdown": markdown,
        "ci_required": [],
        "ci_none_reason": "The issue requires no external check.",
        "security_surfaces": [],
    }


def test_json_schema_closes_flags_over_vocabulary():
    out = schemas.json_schema(PRD, VOCAB)
    flags = out["properties"]["flags"]
    assert set(flags["properties"]) == set(VOCAB)
    assert flags["required"] == list(VOCAB)
    assert flags["additionalProperties"] is False
    # Schemas without flags are untouched.
    assert "flags" not in schemas.json_schema(Classification, VOCAB)["properties"]


def test_prd_json_schema_is_pinned():
    # `json_schema` rewrites only `flags` and the line-list fields (schemas.py), so
    # Pydantic's own `title` -- the class name -- passes through unchanged into the
    # `output_format` the CLI enforces. `prompts.fingerprint` cannot see it, so a
    # rename of the class is the one thing that must be pinned by a test instead
    # (ADR-0026): this is that pin, title included.
    assert schemas.json_schema(PRD, VOCAB) == {
        "properties": {
            "markdown": {
                "description": "The role's Markdown section, free text, `###` headings",
                "title": "Markdown",
                "type": "string",
            },
            "flags": {
                "type": "object",
                "properties": {
                    "touches_ui": {"type": "boolean", "description": "UI"},
                    "touches_copy": {"type": "boolean", "description": "copy"},
                },
                "required": ["touches_ui", "touches_copy"],
                "additionalProperties": False,
            },
        },
        "required": ["markdown", "flags"],
        "title": "PRD",
        "type": "object",
    }


def test_validate_accepts_exact_vocabulary():
    data = schemas.validate(
        PRD, {"markdown": "x", "flags": {"touches_ui": True, "touches_copy": False}}, VOCAB
    )
    assert data["flags"] == {"touches_ui": True, "touches_copy": False}


def test_validate_rejects_invented_or_missing_flags():
    match = "unknown: \\['ui_change'\\], missing: \\['touches_copy'\\]"
    with pytest.raises(ValueError, match=match):
        schemas.validate(
            PRD, {"markdown": "x", "flags": {"touches_ui": True, "ui_change": True}}, VOCAB
        )


def test_verdict_carries_the_consolidation():
    out = schemas.json_schema(Verdict, VOCAB)
    assert {"definitions", "glossary"} <= set(out["required"])

    data = schemas.validate(
        Verdict,
        {
            "markdown": "x",
            "verdict": "approved",
            "reason": "r",
            "flags": {"touches_ui": True, "touches_copy": False},
            "definitions": [{"capability": "metrics", "content": "# Metrics"}],
            "glossary": [{"term": "Churn", "definition": "Members who leave.", "avoid": ""}],
        },
        VOCAB,
    )
    assert data["definitions"][0]["capability"] == "metrics"
    assert data["glossary"][0]["term"] == "Churn"


def test_top_level_string_lists_reach_the_model_as_lines():
    # In GH-12 every unparseable structured output came from a role whose schema had
    # a top-level `list[str]`: the model wrote the items as bare text or `<item>` tags
    # instead of a JSON array (issue #8). So the model gets one string, a line per
    # item, and the system still gets the list.
    out = schemas.json_schema(TechAnswers, VOCAB)
    field = out["properties"]["questions_for_pm"]
    assert field["type"] == "string" and "items" not in field
    assert "One per line" in field["description"] and "empty" in field["description"].lower()
    # Nested lists stay arrays: the plan's `seams` never failed.
    plan = schemas.json_schema(TechPlan, VOCAB)
    assert plan["$defs"]["Subtask"]["properties"]["seams"]["type"] == "array"

    raw = {"markdown": "x", "questions_for_pm": "Which day counts?\n\n  Is null a value? \n"}
    assert schemas.validate(TechAnswers, raw, VOCAB)["questions_for_pm"] == [
        "Which day counts?",
        "Is null a value?",
    ]
    assert (
        schemas.validate(TechAnswers, {"markdown": "x", "questions_for_pm": ""}, VOCAB)[
            "questions_for_pm"
        ]
        == []
    )
    # A list, as the fakes and an older run send it, still validates.
    raw = {"markdown": "x", "questions_for_pm": ["a", "b"]}
    assert schemas.validate(TechAnswers, raw, VOCAB)["questions_for_pm"] == ["a", "b"]


def test_validate_rejects_bad_type_as_value_error():
    with pytest.raises(ValueError):
        raw = {"markdown": "x", "type": "chore", "confidence": "high", "reason": "r"}
        schemas.validate(Classification, raw, VOCAB)


def test_withdrawn_may_be_left_out():
    # Most rounds have nothing with the human, so a model that skips the field instead
    # of writing `[]` is not a role failure (issue #12); the numbers stay an array.
    raw = {"markdown": "x", "questions_for_human": ""}
    assert schemas.validate(Answers, raw, VOCAB)["withdrawn"] == []
    raw = {"markdown": "x", "questions_for_human": "", "withdrawn": [2, 1]}
    assert schemas.validate(Answers, raw, VOCAB)["withdrawn"] == [2, 1]
    assert schemas.json_schema(Answers, VOCAB)["properties"]["withdrawn"]["type"] == "array"


def finding(severity="blocking", **more) -> dict:
    return {
        "location": "src/x.py:12",
        "claim": "returns None for an empty list",
        "evidence": "$ pytest tests/test_x.py::test_empty\nFAILED ... AssertionError",
        "severity": severity,
        "scope": "subtask",
        "category": "spec-behaviour",
        **more,
    }


def test_review_findings_are_typed_and_the_categories_closed():
    out = schemas.json_schema(schemas.Review, VOCAB)
    assert "verdict" not in out["properties"]  # derived from the findings (ADR-0016)
    assert out["properties"]["findings"]["type"] == "array"
    data = schemas.validate(
        schemas.Review, {"markdown": "x", "reason": "r", "findings": [finding()]}, VOCAB
    )
    assert data["findings"][0]["category"] == "spec-behaviour"
    with pytest.raises(ValueError):
        schemas.validate(
            schemas.Review,
            {"markdown": "x", "reason": "r", "findings": [finding(category="style")]},
            VOCAB,
        )


def test_a_reviewer_finding_with_a_system_category_is_refused_with_its_rule_and_field():
    raw = {
        "markdown": "x",
        "reason": "r",
        "findings": [finding(), finding(category="process-check-timeout")],
    }
    with pytest.raises(OutputRefusal) as refused:
        schemas.validate(schemas.Review, raw, VOCAB)
    assert (refused.value.rule, refused.value.field) == ("system_category", "findings[1].category")


def test_the_reviewer_is_never_offered_a_system_category():
    out = schemas.json_schema(schemas.Review, VOCAB)
    offered = json.dumps(out)
    assert "process-check-timeout" not in offered
    withheld = SYSTEM_CATEGORIES | UNOFFERED_CATEGORIES
    assert set(schemas.CATEGORIES) == set(get_args(FindingCategory)) - withheld
    assert set(get_args(schemas.ReviewerCategory)) == set(schemas.CATEGORIES)


def review_of(*findings: dict) -> dict:
    return {"markdown": "x", "reason": "r", "findings": list(findings)}


def test_a_finding_without_needs_owner_validates_with_none():
    data = schemas.validate(schemas.Review, review_of(finding()), VOCAB)
    assert data["findings"][0]["needs_owner"] is None


@pytest.mark.parametrize("missing", ["question", "options", "cites"])
def test_a_needs_owner_with_a_field_missing_does_not_make_the_review_invalid(missing):
    marker = {"question": "which one?", "options": ["a", "b"], "cites": ["invariant:1"]}
    del marker[missing]
    data = schemas.validate(schemas.Review, review_of(finding(needs_owner=marker)), VOCAB)
    assert data["findings"][0]["needs_owner"][missing] in ("", [])


def test_a_needs_owner_with_a_wrong_json_type_fails_the_schema():
    with pytest.raises(ValueError):
        schemas.validate(
            schemas.Review, review_of(finding(needs_owner={"options": "a or b"})), VOCAB
        )


def test_the_categories_offered_to_reviewers_are_unchanged_by_the_security_category():
    offered = (
        "standard-architecture",
        "standard-typing-silenced",
        "standard-seams",
        "standard-other",
        "standard-design",
        "spec-behaviour",
        "spec-missing-test",
        "spec-scope",
        "process-uncommitted",
        "process-suite-red",
        "plan-calibration",
        "plan-invariant",
        "integration-crosscut",
    )
    assert schemas.CATEGORIES == offered
    assert get_args(schemas.ReviewerCategory) == offered


def test_plan_check_accepts_a_plan_with_no_subtasks_heading():
    # issue #152: the markdown's own shape is no longer `plan_check`'s concern -- the
    # plan stage repairs it afterwards (`plan_view.with_subtasks_block`). This plan is
    # otherwise valid (one slug, one seam, no bad dependency), so nothing is left to
    # reject.
    data = _plan("### Solution\n\nHex.\n\n### Invariants\n\n1. x.", "a")
    schemas.plan_check(data)  # does not raise


def test_plan_check_accepts_a_heading_with_fewer_h4_than_subtasks():
    markdown = "### Solution\n\nHex.\n\n### Subtasks\n\n#### a\n\nbrief a"
    data = _plan(markdown, "a", "b")
    schemas.plan_check(data)  # does not raise


def test_plan_check_accepts_subtasks_colon_as_the_heading():
    markdown = "### Solution\n\nHex.\n\n### Subtasks:\n\n#### a\n\nbrief a"
    data = _plan(markdown, "a")
    schemas.plan_check(data)  # does not raise


def test_plan_check_accepts_the_heading_only_inside_a_fence():
    markdown = "### Solution\n\nHex.\n\n```\n### Subtasks\n\n#### a\n```"
    data = _plan(markdown, "a")
    schemas.plan_check(data)  # does not raise


def test_plan_check_accepts_extra_internal_h4_headings():
    markdown = (
        "### Solution\n\nHex.\n\n### Subtasks\n\n#### a\n\n#### Design\n\nnote\n\n#### b\n\nbrief"
    )
    data = _plan(markdown, "a", "b")
    schemas.plan_check(data)  # does not raise


# Every structural rule still rejects, with today's exact message, regardless of the
# markdown's own shape (issue #152: only the heading stopped being a `plan_check`
# motive) -- each built with NO `### Subtasks` heading, to prove the structural rule
# alone is what raises.
_NO_HEADING = "### Solution\n\nHex, no heading here."


def test_plan_check_rejects_an_empty_subtasks_list():
    data = _plan(_NO_HEADING)
    with pytest.raises(ValueError, match="a plan needs at least one subtask"):
        schemas.plan_check(data)


def test_plan_check_rejects_a_non_slug_id():
    data = _plan(_NO_HEADING, "Not A Slug")
    with pytest.raises(ValueError, match=r"must be a slug \(lower-case, hyphens\)"):
        schemas.plan_check(data)


def test_plan_check_rejects_integration_as_an_id():
    data = _plan(_NO_HEADING, "integration")
    with pytest.raises(ValueError, match="is reserved for the integration"):
        schemas.plan_check(data)


def test_plan_check_rejects_a_subtask_with_no_seams():
    data = _plan(_NO_HEADING, "a")
    data["subtasks"][0]["seams"] = []
    with pytest.raises(ValueError, match="declares no seams; tests need them"):
        schemas.plan_check(data)


def test_plan_check_rejects_an_unknown_dependency():
    data = _plan(_NO_HEADING, "a")
    data["subtasks"][0]["depends_on"] = ["ghost"]
    with pytest.raises(ValueError, match="depends on unknown subtask 'ghost'"):
        schemas.plan_check(data)


def test_plan_check_rejects_duplicate_ids():
    data = _plan(_NO_HEADING, "a", "a")
    with pytest.raises(ValueError, match="subtask ids must be unique"):
        schemas.plan_check(data)


def test_delivery_carries_a_coverage_map_that_reaches_the_model_as_lines():
    out = schemas.json_schema(schemas.Delivery, VOCAB)
    field = out["properties"]["coverage"]
    assert field["type"] == "string" and "items" not in field
    assert "lines_required" not in field
    # The one line-list field that is never "none" when there are invariants: its suffix
    # does not invite an empty string.
    assert field["description"].endswith(". One per line")
    assert "invariant N: <path>:<line>" in field["description"]
    assert "unsatisfiable, see Decisions" in field["description"]
    assert "not touched by this subtask" in field["description"]
    assert "brief: <item> -> <path>:<line>" in field["description"]
    assert "integration" in field["description"]


def test_every_other_line_list_keeps_its_suffix_byte_for_byte():
    out = schemas.json_schema(schemas.Delivery, VOCAB)
    assert out["properties"]["assumptions"] == {
        "type": "string",
        "description": "Decisions taken where the brief was silent. "
        "One per line; an empty string if none",
    }
    assert out["properties"]["summary"] == {
        "type": "string",
        "title": "Summary",
        "description": "What changed, in a few lines, for the reviewer",
    }
    review = schemas.json_schema(schemas.Review, VOCAB)["properties"]["settled"]["description"]
    assert review.endswith("One per line; an empty string if none")
    answers = schemas.json_schema(TechAnswers, VOCAB)["properties"]["questions_for_pm"]
    assert answers["description"].endswith(". One per line; an empty string if none")


def test_a_delivery_written_before_the_coverage_field_still_validates():
    data = schemas.validate(
        schemas.Delivery, {"markdown": "x", "summary": "s", "assumptions": []}, VOCAB
    )
    assert data["coverage"] == []


def test_a_coverage_string_validates_as_its_lines():
    raw = {
        "markdown": "x",
        "summary": "s",
        "assumptions": "",
        "coverage": "invariant 1: a.py:1\n\n brief: x -> b.py:2 \n",
    }
    assert schemas.validate(schemas.Delivery, raw, VOCAB)["coverage"] == [
        "invariant 1: a.py:1",
        "brief: x -> b.py:2",
    ]


def test_the_coverage_description_quotes_the_forms_from_the_one_module_byte_for_byte():
    from agentic.core.process.domain import coverage

    description = schemas.json_schema(schemas.Delivery, VOCAB)["properties"]["coverage"][
        "description"
    ]
    for form in (
        coverage.MAPPED_FORM,
        coverage.UNSATISFIABLE_FORM,
        coverage.NOT_TOUCHED_FORM,
        coverage.BRIEF_FORM,
    ):
        assert f"`{form}`" in description
    # The forms use the typographic ellipsis the prompts quote, never an ASCII stand-in.
    assert "..." not in description
    assert "…" in coverage.MAPPED_FORM and "…" in coverage.BRIEF_FORM


# The estimate check (ADR-0054): `plan_check_for(history, spent_usd)` is the plan check
# plus three refusals that read the cost history and what the task already spent.


def _estimated(cost, files, *subtask_ids):
    data = _plan("### Solution", *(subtask_ids or ("a",)))
    return {**data, "estimated_cost_usd": cost, "estimated_files": files}


def _history(n_subtasks, costs):
    from agentic.core.process.domain import cost_history

    return cost_history.build(
        [
            {"cost_usd": c, "subtasks": {f"s{i}": {} for i in range(n_subtasks)}, "closed_at": "x"}
            for c in costs
        ]
    )


def test_plan_check_for_accepts_a_plan_that_clears_the_floors():
    check = schemas.plan_check_for(_history(1, []), 5.0)
    check(_estimated(20.0, 3))  # does not raise


def test_plan_check_for_still_applies_what_plan_check_validates():
    check = schemas.plan_check_for(_history(1, []), 0.0)
    with pytest.raises(ValueError, match="at least one"):
        check({**_estimated(20.0, 3), "subtasks": []})


def test_plan_check_for_rejects_less_than_one_file():
    check = schemas.plan_check_for(_history(1, []), 0.0)
    with pytest.raises(ValueError, match="at least one file"):
        check(_estimated(20.0, 0))


def test_plan_check_for_accepts_an_estimate_below_what_was_already_spent():
    # The system raises it (GH-529): the check no longer refuses the floor.
    check = schemas.plan_check_for(_history(1, []), 30.0)
    check(_estimated(20.0, 3))  # does not raise


def test_plan_check_for_accepts_an_estimate_below_half_the_median_of_a_bucket_of_five():
    check = schemas.plan_check_for(_history(1, [40, 40, 40, 40, 40]), 0.0)
    check(_estimated(19.0, 3))  # does not raise
    check(_estimated(20.0, 3))


def test_a_raised_estimate_is_judged_for_fit_and_a_declared_one_that_fits_is_not_refused():
    # Declared 20 fits; raised to spent + declared = 140 it still fits under 150 USD.
    schemas.plan_check_for(_history(1, []), 120.0)(_estimated(20.0, 3))  # does not raise


def test_a_raise_across_the_line_is_refused_as_not_fitting_with_the_raised_figure_and_cause():
    check = schemas.plan_check_for(_history(1, []), 140.0)
    with pytest.raises(ValueError) as refused:
        check(_estimated(20.0, 3))  # 20 declared fits; 140 + 20 = 160 does not
    message = str(refused.value)
    assert "raised by the system from 20.00 to 160.00 USD" in message
    assert "below what the task already spent 140.00" in message
    assert "does not fit one task" in message


def test_a_raise_to_the_median_across_the_line_is_refused_with_its_cause():
    check = schemas.plan_check_for(_history(1, [400] * 5), 0.0)
    with pytest.raises(
        ValueError, match="raised by the system from 20.00 to 400.00 USD"
    ) as refused:
        check(_estimated(20.0, 3))  # 20 declared fits; the median 400 does not
    assert "below half the median 400.00 of closed tasks with this many subtasks" in str(
        refused.value
    )


def test_plan_check_for_does_not_apply_the_floor_to_a_bucket_below_five():
    check = schemas.plan_check_for(_history(1, [40, 40, 40, 40]), 0.0)
    check(_estimated(1.0, 3))  # does not raise


def test_plan_check_for_looks_at_the_bucket_of_the_plans_own_subtask_count():
    from agentic.core.process.domain import cost_history

    history = _history(2, [40] * 5)
    assert not cost_history.raised_estimate(
        1.0, 0.0, history, schemas.floor_size(_estimated(1.0, 3))
    )
    assert cost_history.raised_estimate(
        1.0, 0.0, history, schemas.floor_size(_estimated(1.0, 3, "a", "b"))
    )
    check = schemas.plan_check_for(history, 0.0)
    check(_estimated(1.0, 3, "a"))  # a different bucket: no floor
    check(_estimated(1.0, 3, "a", "b"))  # the floor raises it; the raised 40 fits


# The two shapes of a plan (ADR-0054): (A) subtasks and a fitting estimate, (B) parts and an
# estimate that does not fit. `rules.estimate_fits` decides; the check only applies it.


def _split(cost, files, parts=None, **more):
    two = [
        {**PART_DEFAULTS, "title": "One", "body": "First slice.", "depends_on": []},
        {
            **PART_DEFAULTS,
            "title": "Two",
            "body": "Second slice.",
            "depends_on": [1],
            "depends_on_reasons": ["calls what part 1 creates"],
        },
    ]
    data = _plan("### Solution", "a")
    return {
        **data,
        "estimated_cost_usd": cost,
        "estimated_files": files,
        "subtasks": [],
        "parts": two if parts is None else parts,
        **more,
    }


def _part(depends_on=(), title="T", body="B", **more):
    reasons = [f"needs what part {dep} creates" for dep in depends_on]
    return {
        **PART_DEFAULTS,
        "title": title,
        "body": body,
        "depends_on": list(depends_on),
        "depends_on_reasons": reasons,
        **more,
    }


def test_a_plan_that_does_not_fit_and_builds_whole_is_refused_with_the_split_reason():
    check = schemas.plan_check_for(_history(1, []), 0.0)
    with pytest.raises(ValueError, match="does not fit.*parts"):
        check(_estimated(151.0, 3))
    with pytest.raises(ValueError, match="does not fit.*parts"):
        check(_estimated(20.0, 41))
    check(_estimated(150.0, 40))  # the thresholds themselves fit


def test_the_bucket_p90_makes_a_declared_fit_not_fit():
    check = schemas.plan_check_for(_history(1, [200] * 5), 0.0)
    with pytest.raises(ValueError, match="does not fit"):
        check(_estimated(100.0, 3))


def test_a_waived_fit_lets_a_plan_that_does_not_fit_build_whole_and_refuses_parts():
    check = schemas.plan_check_for(_history(1, []), 0.0, fit_waived=True)
    check(_estimated(400.0, 90))
    with pytest.raises(ValueError, match="waived"):
        check(_split(400.0, 90))


def test_a_plan_with_parts_and_an_estimate_that_does_not_fit_is_accepted():
    check = schemas.plan_check_for(_history(1, []), 0.0)
    check(_split(400.0, 90))
    check(_split(100.0, 41))


def test_the_split_shape_skips_the_half_median_floor():
    # 5 tasks of 400 USD: the bucket median is 400, half of it 200; a split estimate of 160
    # would be under the floor in the build shape.
    check = schemas.plan_check_for(_history(2, [400] * 5), 0.0)
    check(_split(160.0, 3))


def test_a_split_that_fits_is_refused_because_nothing_needs_splitting():
    check = schemas.plan_check_for(_history(1, []), 0.0)
    with pytest.raises(ValueError, match="fits"):
        check(_split(20.0, 3))


def test_a_split_is_judged_on_the_declared_estimate_when_the_bucket_is_too_thin():
    # No bucket with enough tasks: only the declared estimate speaks.
    check = schemas.plan_check_for(_history(2, [10] * 4), 0.0)
    with pytest.raises(ValueError, match="fits"):
        check(_split(100.0, 3))


def test_a_plan_with_both_subtasks_and_parts_is_refused():
    check = schemas.plan_check_for(_history(1, []), 0.0)
    with pytest.raises(ValueError, match="subtasks or parts, never both") as e:
        check({**_split(400.0, 90), "subtasks": _plan("x", "a")["subtasks"]})
    # It names the field to drop and where tracker work goes, so the retry can comply.
    assert "drop `subtasks`" in str(e.value)
    assert rules.TRACKER_WITH_PARTS in str(e.value)


def test_a_split_needs_at_least_two_parts():
    check = schemas.plan_check_for(_history(1, []), 0.0)
    with pytest.raises(ValueError, match="at least two parts"):
        check(_split(400.0, 90, [_part()]))


@pytest.mark.parametrize(
    ("parts", "reason"),
    [
        ([_part(), _part([3])], "unknown part 3"),
        ([_part(), _part([0])], "unknown part 0"),
        ([_part(), _part([2])], "earlier"),
        ([_part([2]), _part()], "earlier"),
        ([_part(), _part([1, 1])], "twice"),
        ([_part(title=" "), _part()], "title"),
        ([_part(), _part(body="")], "body"),
    ],
)
def test_every_violation_of_a_split_has_its_own_reason(parts, reason):
    check = schemas.plan_check_for(_history(1, []), 0.0)
    with pytest.raises(ValueError, match=reason):
        check(_split(400.0, 90, parts))


def test_a_split_still_answers_for_the_files_and_not_for_the_spend():
    with pytest.raises(ValueError, match="at least one file"):
        schemas.plan_check_for(_history(1, []), 0.0)(_split(400.0, 0))
    schemas.plan_check_for(_history(1, []), 500.0)(_split(400.0, 90))  # raised, never refused


def test_the_plan_schema_leaves_subtasks_and_parts_optional_for_the_model():
    plan = schemas.json_schema(schemas.TechPlan, VOCAB)
    assert "parts" in plan["properties"]
    assert "subtasks" not in plan.get("required", []) and "parts" not in plan.get("required", [])


# --- The third shape: work that only touches the tracker (GH-336, GH-663) -------------------

ITEMS = [
    {
        "kind": "human",
        "question": "Post the verdict table on #307?",
        "recommendation": "Yes, post it.",
    },
    {
        "kind": "human",
        "question": "Close the follow-ups that are done?",
        "recommendation": "Close them.",
    },
]
WAY_OUT = "{kind: human, question, recommendation}"


def _tracker_only(files=0, cost=2.0, items=None, **more):
    return {
        "markdown": "### Solution",
        "estimated_cost_usd": cost,
        "estimated_files": files,
        "subtasks": [],
        "parts": [],
        "tracker_items": ITEMS if items is None else items,
        "ci_required": [],
        "ci_none_reason": "The work is on the tracker.",
        "security_surfaces": [],
        **more,
    }


def test_a_plan_whose_only_work_is_on_the_tracker_is_accepted_without_the_estimate_checks():
    # A bucket with a high median and a reference that would refuse a tiny estimate: none of
    # the fit, the reference or the median is consulted for the zero-file shape.
    check = schemas.plan_check_for(_history(1, [400] * 5), 0.0)
    check(_tracker_only(cost=0.5))  # does not raise


def test_a_tracker_only_plan_with_items_validates_through_the_tech_plan():
    data = schemas.validate(schemas.TechPlan, {**ZERO_SIZE, **_tracker_only()}, {})
    assert data["tracker_items"] == ITEMS
    assert "tracker_checklist" not in data
    schemas.plan_check_for(_history(1, []), 0.0)(data)  # does not raise


def test_the_tracker_shape_refuses_a_positive_file_count():
    check = schemas.plan_check_for(_history(1, []), 0.0)
    with pytest.raises(ValueError, match="tracker.*estimated_files must be 0"):
        check(_tracker_only(files=2))


def test_the_tracker_shape_no_longer_refuses_a_cost_below_what_the_task_spent():
    schemas.plan_check_for(_history(1, []), 5.0)(_tracker_only(cost=2.0))  # raised, not refused
    with pytest.raises(ValueError, match="estimated_files must be 0"):
        schemas.plan_check_for(_history(1, []), 5.0)(_tracker_only(files=2, cost=2.0))


def test_items_next_to_parts_are_refused_through_the_tech_plan_and_through_validate():
    plan = _split(400.0, 90, tracker_items=ITEMS)
    with pytest.raises(ValueError, match="parts") as error:
        schemas.TechPlan.model_validate({**ZERO_SIZE, **plan})
    assert "tracker_items" in str(error.value)
    with pytest.raises(ValueError, match="never together"):
        schemas.validate(schemas.TechPlan, {**ZERO_SIZE, **plan}, {})
    plain = _split(400.0, 90, tracker_items=[])
    assert schemas.validate(schemas.TechPlan, {**ZERO_SIZE, **plain}, {})["tracker_items"] == []


def test_a_bad_item_is_refused_through_validate_and_names_the_way_out():
    plan = _tracker_only(items=[{**ITEMS[0], "question": "ping @bob"}])
    with pytest.raises(ValueError, match="mention") as error:
        schemas.validate(schemas.TechPlan, {**ZERO_SIZE, **plan}, {})
    assert WAY_OUT in str(error.value)


def test_a_plan_with_no_subtasks_no_parts_and_no_items_is_still_refused():
    check = schemas.plan_check_for(_history(1, []), 0.0)
    with pytest.raises(ValueError, match="at least one subtask"):
        check(_tracker_only(items=[]))
    with pytest.raises(ValueError, match="at least one subtask"):
        check({**_tracker_only(), "tracker_items": None})


def test_zero_files_stay_refused_for_a_plan_with_subtasks_even_with_items():
    check = schemas.plan_check_for(_history(1, []), 0.0)
    with pytest.raises(ValueError, match="at least one file"):
        check({**_estimated(20.0, 0), "tracker_items": ITEMS})
    check({**_estimated(20.0, 3), "tracker_items": ITEMS})  # does not raise


def test_none_validates_as_no_items():
    plan = _tracker_only(items=[])
    plan["tracker_items"] = None
    assert schemas.validate(schemas.TechPlan, {**ZERO_SIZE, **plan}, {})["tracker_items"] == []


def test_an_item_must_be_one_line():
    for bad in ("", "two\nlines"):
        with pytest.raises(ValueError, match="one non-empty line"):
            schemas.TechPlan.model_validate(
                {**ZERO_SIZE, **_tracker_only(items=[{**ITEMS[0], "question": bad}])}
            )


@pytest.mark.parametrize("legacy", [["Close #12"], "Close #12"])
def test_a_fresh_plan_with_the_legacy_key_is_refused_naming_tracker_items(legacy):
    plan = {**_tracker_only(items=[]), "tracker_checklist": legacy}
    with pytest.raises(ValueError, match="tracker_items") as error:
        schemas.validate(schemas.TechPlan, {**ZERO_SIZE, **plan}, {})
    assert WAY_OUT in str(error.value)


@pytest.mark.parametrize("empty", [[], None, ""])
def test_an_empty_legacy_key_is_no_news_and_validates(empty):
    plan = {**_tracker_only(items=[]), "tracker_checklist": empty}
    assert schemas.validate(schemas.TechPlan, {**ZERO_SIZE, **plan}, {})["tracker_items"] == []


def test_the_plan_schema_has_tracker_items_and_no_legacy_checklist():
    plan = schemas.json_schema(schemas.TechPlan, VOCAB)
    assert "tracker_items" in plan["properties"]
    assert "tracker_items" not in plan.get("required", [])
    assert "tracker_checklist" not in plan["properties"]
    described = plan["properties"]["tracker_items"]["description"]
    assert "5" in described and "240" in described  # built from tracker_items' constants


# --- QA Performance convening (GH-318, ADR-0060) ---------------------------------------


def _scenario(**over) -> dict:
    return {
        "name": "list",
        "volume": 50000,
        "volume_unit": "rows",
        "basis": "the issue's largest account",
        **over,
        "budgets": over.get(
            "budgets",
            [
                {
                    "metric": "list_ms",
                    "limit": 300,
                    "unit": "ms",
                    "source": "issue",
                    "basis": "the issue says 300 ms",
                },
                {
                    "metric": "list_queries",
                    "limit": 3,
                    "unit": "queries",
                    "source": "proposed",
                    "basis": "one query per level plus the page",
                },
            ],
        ),
    }


def test_an_old_plan_without_performance_parses_with_it_empty():
    old = _plan("m", "api")
    assert "performance" not in old
    assert (
        schemas.validate(
            TechPlan, {**old, "estimated_cost_usd": 3, "estimated_files": 4, **ZERO_SIZE}, {}
        )["performance"]
        == []
    )


def test_an_old_task_document_parses_with_its_runs_unchanged():
    from pathlib import Path

    from agentic.core.process.domain import document

    raw = (Path(__file__).parents[3] / "fixtures" / "pre_performance_document.md").read_text()
    state = document.parse(raw)
    assert "performance" not in state
    assert state["runs"] and all(
        "perf_verdict" not in run and "perf_head" not in run for run in state["runs"]
    )
    assert document.parse(document.render(state))["runs"] == state["runs"]


def test_a_convened_plan_round_trips_through_validate():
    raw = {
        **_plan("m", "perf"),
        "estimated_cost_usd": 3,
        "estimated_files": 4,
        **ZERO_SIZE,
        "performance": [_scenario()],
    }
    data = schemas.validate(TechPlan, raw, {})
    assert data["performance"] == raw["performance"]
    assert schemas.validate(TechPlan, {**raw, "performance": data["performance"]}, {}) == data


@pytest.mark.parametrize(
    "bad",
    [
        {"volume_unit": "weeks"},
        {
            "budgets": [
                {"metric": "m_ms", "limit": 1, "unit": "seconds", "source": "issue", "basis": "b"}
            ]
        },
        {
            "budgets": [
                {"metric": "m_ms", "limit": 1, "unit": "ms", "source": "guess", "basis": "b"}
            ]
        },
        {"budgets": []},
        {"volume": 0},
        {"volume": float("nan")},
        {"basis": "two\nlines"},
    ],
)
def test_a_scenario_with_a_bad_unit_source_volume_or_basis_is_refused(bad):
    raw = {**_plan("m", "perf"), "estimated_cost_usd": 3, "estimated_files": 4, **ZERO_SIZE}
    with pytest.raises(ValueError):
        schemas.validate(TechPlan, {**raw, "performance": [_scenario(**bad)]}, {})


def test_a_plan_cannot_name_a_scenario_or_a_metric_twice():
    raw = {**_plan("m", "perf"), "estimated_cost_usd": 3, "estimated_files": 4, **ZERO_SIZE}
    with pytest.raises(ValueError, match="twice"):
        schemas.validate(TechPlan, {**raw, "performance": [_scenario(), _scenario()]}, {})
    budget = _scenario()["budgets"][0]
    with pytest.raises(ValueError, match="twice"):
        schemas.validate(
            TechPlan, {**raw, "performance": [_scenario(budgets=[budget, budget])]}, {}
        )


def test_plan_limits_gives_the_volume_the_unit_and_the_limits_the_measurement_uses():
    from agentic.core.process.domain.performance import Limit

    scenario = schemas.PerfScenario.model_validate(_scenario())
    assert schemas.plan_limits(scenario) == (
        50000.0,
        "rows",
        {"list_ms": Limit(300.0, "ms"), "list_queries": Limit(3.0, "queries")},
    )


def _budget(**over) -> dict:
    return {
        "metric": "list_ms",
        "limit": 300,
        "unit": "ms",
        "source": "issue",
        "basis": "the issue says 300 ms",
        **over,
    }


@pytest.mark.parametrize(
    ("scenario", "message"),
    [
        (_scenario(budgets=[_budget(unit="queries")]), "must end with"),
        (_scenario(budgets=[_budget(metric="list_queries")]), "must end with"),
        (_scenario(budgets=[_budget(limit=-1)]), "finite number, 0 or more"),
        (_scenario(budgets=[_budget(limit=float("inf"))]), "finite number, 0 or more"),
        (_scenario(budgets=[_budget(limit=float("nan"))]), "finite number, 0 or more"),
        (_scenario(budgets=[_budget(basis="one\ntwo")]), "one non-empty line"),
        (_scenario(budgets=[_budget(basis="  ")]), "one non-empty line"),
        (_scenario(name="List Page"), "slug"),
        (_scenario(volume=float("inf")), "positive finite"),
        (_scenario(volume=-5), "positive finite"),
    ],
)
def test_the_budget_and_scenario_checks_refuse_what_they_guard(scenario, message):
    raw = {**_plan("m", "perf"), "estimated_cost_usd": 3, "estimated_files": 4, **ZERO_SIZE}
    with pytest.raises(ValueError, match=message):
        schemas.validate(TechPlan, {**raw, "performance": [scenario]}, {})


def test_a_convened_plan_reaches_the_document_and_a_plan_without_one_leaves_no_trace():
    from pathlib import Path

    from agentic.core.process.domain import document

    fixture = Path(__file__).parents[3] / "fixtures" / "pre_performance_document.md"
    state = document.parse(fixture.read_text())
    plan = schemas.validate(
        TechPlan,
        {
            **_plan("m", "perf"),
            "estimated_cost_usd": 3,
            "estimated_files": 4,
            **ZERO_SIZE,
            "performance": [_scenario()],
        },
        {},
    )
    convened = document.parse(document.render({**state, "performance": plan["performance"]}))
    assert convened["performance"] == plan["performance"]
    assert "performance" not in document.render(state)
    assert "performance" not in document.render({**state, "performance": []})


# A task that is itself a part (GH-338, GH-346): never split again, so `parts` is refused
# first with the rule and no remedy that names parts, and an over-the-line subtask plan is
# left to the plan stage, which asks the human once.

PART_OF = ("GH-316", 2, 2)
PART_AT_DEPTH_ONE = ("GH-316", 2, 1)
# Median 10, p90 200: a declared 20 USD is over the line by the reference alone.
HIGH_REFERENCE = [10, 10, 10, 10, 200, 200, 200]


def test_a_part_that_writes_parts_and_items_is_told_to_write_subtasks_only():
    # The GH-346 shape: the items refusal is never reached.
    check = schemas.plan_check_for(_history(1, []), 0.0, part_of=PART_OF)
    with pytest.raises(
        ValueError, match="part 2 of GH-316.*depth 2.*at most 2 levels.*subtasks only"
    ) as e:
        check(_split(400.0, 90, tracker_items=ITEMS))
    assert "write parts" not in str(e.value)
    with pytest.raises(ValueError, match="subtasks only"):
        check(_split(20.0, 3))  # parts that would fit too: refused all the same
    with pytest.raises(ValueError, match="subtasks only"):
        check({**_estimated(20.0, 3), "parts": _split(20.0, 3)["parts"]})  # both shapes


@pytest.mark.parametrize(
    ("ratio", "judged_lines", "fits"),
    [(size_budget.NO_MARGIN, None, True), ((1.0, 1.0), 340, True), (1.5, 510, False)],
)
def test_plan_fits_quotes_no_judged_size_when_the_figures_are_judged_as_written(
    ratio, judged_lines, fits
):
    data = {**_estimated(20.0, 8), "hand_files": 8, "hand_lines": 340, "test_lines": 10}
    fit = schemas.plan_fits(data, _history(1, []), size_ratio=ratio)

    assert fit.fits is fits and fit.size == size_budget.PlanSize(8, 340, 10)
    assert (None if fit.judged_size is None else fit.judged_size.hand_lines) == judged_lines
    assert ("judged" in rules.fit_figures_text(fit)) is (judged_lines is not None)


def test_plan_fits_still_names_what_an_unscaled_size_crosses():
    data = {**_estimated(20.0, 8), "hand_files": 16, "hand_lines": 401, "test_lines": 601}
    fit = schemas.plan_fits(data, _history(1, []), size_ratio=size_budget.NO_MARGIN)

    assert not fit.fits and fit.crossed == ("hand_files", "hand_lines", "test_lines")


def test_a_split_of_a_part_at_depth_one_still_judges_its_children_with_the_margin():
    ratio = rules.part_size_ratio(_history(1, []), PART_AT_DEPTH_ONE)
    check = schemas.plan_check_for(
        _history(1, []), 0.0, part_of=PART_AT_DEPTH_ONE, size_ratio=ratio
    )
    plan = _split(400.0, 90)
    plan["parts"][0].update(hand_files=8, hand_lines=340, test_lines=10)

    with pytest.raises(ValueError, match="hand_lines declared 340, judged 510"):
        check(plan)


def test_a_part_at_depth_one_splits_again_like_any_task():
    check = schemas.plan_check_for(_history(1, []), 0.0, part_of=PART_AT_DEPTH_ONE)
    check(_split(400.0, 90))  # parts over the line are accepted
    with pytest.raises(ValueError, match="does not fit.*write parts"):
        check(_estimated(400.0, 90))  # subtasks over the line are refused, as for a task
    with pytest.raises(ValueError, match="fits: write subtasks"):
        check(_split(20.0, 3))  # parts that would fit are refused, as for a task


def test_a_part_with_subtasks_over_the_line_by_the_reference_alone_passes_the_check():
    # The GH-338 shape: 20 USD, 4 files, refused only by the history's reference.
    history = _history(1, HIGH_REFERENCE)
    plan = _estimated(20.0, 4)
    with pytest.raises(ValueError, match="does not fit.*write parts"):
        schemas.plan_check_for(history, 0.0)(plan)  # today's text, with part_of=None
    schemas.plan_check_for(history, 0.0, part_of=PART_OF)(plan)  # does not raise
    # A cost of 400 USD and 90 files pass on a part as well: the stage asks, the check does not.
    schemas.plan_check_for(history, 0.0, part_of=PART_OF)(_estimated(400.0, 90))


def test_a_part_keeps_every_other_refusal():
    schemas.plan_check_for(_history(1, HIGH_REFERENCE), 30.0, part_of=PART_OF)(_estimated(20.0, 4))
    schemas.plan_check_for(_history(1, [400] * 5), 0.0, part_of=PART_OF)(_estimated(20.0, 4))
    with pytest.raises(ValueError, match="at least one file"):
        schemas.plan_check_for(_history(1, []), 0.0, part_of=PART_OF)(_estimated(20.0, 0))


def test_plan_fits_carries_the_figures_it_decided_on():
    history = _history(1, HIGH_REFERENCE)
    fit = schemas.plan_fits(_estimated(20.0, 4), history)
    assert fit == schemas.FitDecision(False, 20.0, 4, 200.0)
    own = schemas.plan_fits(_estimated(20.0, 4), _history(1, []))
    assert own == schemas.FitDecision(True, 20.0, 4, None)
    assert schemas.plan_fits(_estimated(20.0, 41), _history(1, [])).fits is False
    # The size is the number of parts when the plan has them.
    assert schemas.plan_fits(_split(400.0, 90), _history(2, [10] * 5)).reference_usd == 10.0


def test_the_plan_schema_does_not_offer_parts_to_a_task_that_is_a_part():
    # GH-340 invariant 2: the schema reaches every Tech Lead, a part's included, so
    # its descriptions may not name `parts` as the answer to a plan over the line
    # without saying that a part never uses it.
    props = schemas.json_schema(schemas.TechPlan, VOCAB)["properties"]
    for name in ("subtasks", "parts"):
        text = props[name]["description"]
        assert "never" in text and "part of a split" in text, name
    assert "Empty ONLY when" not in props["subtasks"]["description"]


# The plan names the checks the issue needs (GH-371): exactly one of a non-empty list with
# no reason, or an empty list with a one-line reason.


def _ci_plan(**more):
    base = {
        key: value
        for key, value in _plan("m", "api").items()
        if key not in ("ci_required", "ci_none_reason")
    }
    return {**base, "estimated_cost_usd": 3, "estimated_files": 4, **ZERO_SIZE, **more}


def test_a_plan_with_checks_and_no_reason_is_valid():
    data = schemas.validate(TechPlan, _ci_plan(ci_required=["web", "e2e"], ci_none_reason=""), {})
    assert data["ci_required"] == ["web", "e2e"]
    assert data["required_paths"] == []


def test_a_plan_with_no_checks_and_a_reason_is_valid_and_keeps_its_required_paths():
    data = schemas.validate(
        TechPlan,
        _ci_plan(
            ci_required=[], ci_none_reason="Docs only.", required_paths=[".agentic/stack.yaml"]
        ),
        {},
    )
    assert data["ci_none_reason"] == "Docs only."
    assert data["required_paths"] == [".agentic/stack.yaml"]


@pytest.mark.parametrize(
    ("more", "message"),
    [
        ({"ci_required": ["web"], "ci_none_reason": "not needed"}, "must be empty"),
        ({"ci_required": [], "ci_none_reason": ""}, "one non-empty line"),
        ({"ci_required": [], "ci_none_reason": "two\nlines"}, "one non-empty line"),
        ({"ci_required": ["web\ne2e"], "ci_none_reason": ""}, "one non-empty line"),
        (
            {"ci_required": [], "ci_none_reason": "x", "required_paths": ["a\nb"]},
            "one non-empty line",
        ),
    ],
)
def test_a_plan_that_neither_names_checks_nor_excuses_them_is_refused(more, message):
    with pytest.raises(ValueError, match=message):
        schemas.validate(TechPlan, _ci_plan(**more), {})


@pytest.mark.parametrize("missing", ["ci_required", "ci_none_reason"])
def test_a_plan_missing_a_ci_key_is_refused(missing):
    raw = _ci_plan(ci_required=[], ci_none_reason="Docs only.")
    del raw[missing]
    with pytest.raises(ValueError, match=missing):
        schemas.validate(TechPlan, raw, {})


def test_the_plan_schema_requires_the_ci_keys_and_leaves_required_paths_optional():
    plan = schemas.json_schema(TechPlan, VOCAB)
    assert {"ci_required", "ci_none_reason"} <= set(plan["required"])
    assert "required_paths" not in plan["required"]


def test_a_plan_keeps_a_clean_api_break_trimmed_and_defaults_to_none():
    kept = schemas.validate(
        TechPlan,
        _ci_plan(ci_required=["web"], ci_none_reason="", api_break="  drops the v1 route "),
        {},
    )
    assert kept["api_break"] == "drops the v1 route"
    assert (
        schemas.validate(TechPlan, _ci_plan(ci_required=["web"], ci_none_reason=""), {})[
            "api_break"
        ]
        == ""
    )
    assert (
        schemas.validate(
            TechPlan, _ci_plan(ci_required=["web"], ci_none_reason="", api_break="   "), {}
        )["api_break"]
        == ""
    )
    assert "api_break" not in schemas.json_schema(TechPlan, VOCAB)["required"]


@pytest.mark.parametrize(
    ("reason", "why"),
    [
        ("two\nlines", "multiline"),
        ("x" * 241, "too_long"),
        ("uses `code`", "forbidden_char"),
        ("see https://example.com/x", "forbidden_char"),
        ("see [x](y)", "forbidden_char"),
        ("{{ template }}", "forbidden_char"),
    ],
)
def test_a_plan_whose_api_break_does_not_sanitize_is_refused_with_the_closed_reason(reason, why):
    with pytest.raises(ValueError, match=why):
        schemas.validate(
            TechPlan, _ci_plan(ci_required=["web"], ci_none_reason="", api_break=reason), {}
        )


# --- One fit verdict per estimate, whatever the plan's shape (GH-462) --------------------
# `FitBucket` pins, for one plan run, the largest subtask count seen: the history's reference
# no longer depends on whether the output carries parts or subtasks.

SEVEN = ("a", "b", "c", "d", "e", "f", "g")


def _two_bucket_history():
    """Bucket of 7 subtasks (the last bucket) refuses 38 USD; bucket of 2 accepts it."""
    from agentic.core.process.domain import cost_history

    def doc(cost, n):
        return {"cost_usd": cost, "subtasks": {f"s{i}": {} for i in range(n)}, "closed_at": "x"}

    return cost_history.build([doc(200, 7)] * 5 + [doc(10, 2)] * 5)


def test_fit_bucket_pins_the_largest_subtask_count_for_parts():
    bucket = schemas.FitBucket()
    bucket.observe(7)
    assert bucket.size(_split(1.0, 1)) == 7


def test_fit_bucket_gives_parts_their_own_count_when_nothing_was_observed():
    assert schemas.FitBucket().size(_split(1.0, 1)) == 2


def test_fit_bucket_never_lowers_the_size_of_subtasks():
    bucket = schemas.FitBucket()
    bucket.observe(7)
    bucket.observe(3)
    assert bucket.size(_estimated(1.0, 1, "a", "b", "c")) == 7
    assert bucket.size(_estimated(1.0, 1, *SEVEN, "h")) == 8


def test_a_plan_that_does_not_fit_as_subtasks_is_judged_the_same_as_parts():
    check = schemas.plan_check_for(_two_bucket_history(), 0.0)
    with pytest.raises(ValueError, match="does not fit"):
        check(_estimated(38.0, 21, *SEVEN))
    check(_split(38.0, 21))  # parts: judged against the pinned bucket, so accepted


def test_parts_that_fit_by_their_own_bucket_then_subtasks_that_do_not_are_both_refused():
    # The one order where the two refusals differ in kind (brief case b): with nothing pinned,
    # parts are judged at their own count and the subtasks that follow at their own, and the
    # two buckets disagree on this estimate. No rule can know the subtask count before it is
    # written; from the second output on the bucket is pinned (see the run's Decisions).
    check = schemas.plan_check_for(_two_bucket_history(), 0.0)
    with pytest.raises(ValueError, match=r"\bfits\b"):
        check(_split(38.0, 21))
    with pytest.raises(ValueError, match="does not fit"):
        check(_estimated(38.0, 21, *SEVEN))


def test_the_issue_case_parts_that_fit_then_subtasks_are_refused_then_accepted():
    from agentic.core.process.domain import cost_history

    history = cost_history.build(
        [{"cost_usd": 10, "subtasks": {f"s{i}": {} for i in range(7)}, "closed_at": "x"}] * 5
    )
    check = schemas.plan_check_for(history, 0.0)
    with pytest.raises(ValueError, match=r"\bfits\b"):
        check(_split(38.0, 21))
    check(_estimated(38.0, 21, *SEVEN))  # does not raise


def test_an_invalid_output_does_not_pin_the_bucket():
    check = schemas.plan_check_for(_two_bucket_history(), 0.0)
    with pytest.raises(ValueError, match="at least one file"):
        check(_estimated(38.0, 0, *SEVEN, "h", "i"))
    check(_estimated(38.0, 21, "a", "b", "c"))  # judged on its own bucket (3): fits
    with pytest.raises(ValueError, match=r"\bfits\b"):
        check(_split(38.0, 21))  # the pin is 3, not 9


def test_the_does_not_fit_refusal_gives_the_action_first_and_the_fixed_sentence():
    check = schemas.plan_check_for(_history(1, []), 0.0)
    with pytest.raises(ValueError, match="does not fit") as e:
        check(_estimated(151.0, 3))
    text = str(e.value)
    assert "write parts, at least two tasks, each a task of its own, and no subtasks" in text
    assert "chained" not in text
    assert text.index("write parts") < text.index(schemas.SPLIT_NOT_WAIVED)
    assert text.endswith(schemas.SPLIT_NOT_WAIVED)
    assert "ADR-0054" in schemas.SPLIT_NOT_WAIVED


def test_plan_fits_without_a_bucket_judges_by_the_shape_of_the_output():
    history = _two_bucket_history()
    assert schemas.plan_fits(_estimated(38.0, 21, *SEVEN), history).fits is False
    assert schemas.plan_fits(_split(38.0, 21), history).fits is True
    assert schemas.plan_fits(_split(38.0, 21), history, None).reference_usd == 10.0


def test_the_pin_never_accepts_subtasks_that_their_own_bucket_refuses():
    from agentic.core.process.domain import cost_history

    def doc(cost, n):
        return {"cost_usd": cost, "subtasks": {f"s{i}": {} for i in range(n)}, "closed_at": "x"}

    # The bucket of 7 is cheap, the bucket of 2 is dear: pinned to 7, two subtasks still
    # answer to their own reference.
    history = cost_history.build([doc(10, 7)] * 5 + [doc(200, 2)] * 5)
    check = schemas.plan_check_for(history, 0.0)
    check(_estimated(38.0, 21, *SEVEN))
    with pytest.raises(ValueError, match="does not fit"):
        check(_estimated(38.0, 21, "a", "b"))


# The plan sizer and the plan critic (GH-472): the pre-estimate and the adversarial review.
def _finding(**more):
    return {
        "place": "plan.py:60",
        "claim": "the draft reads the switch itself",
        "evidence": "`grep -n critic plan.py` prints line 60",
        "severity": "blocking",
        **more,
    }


def test_a_plan_size_is_a_non_negative_cost_and_file_count():
    ok = schemas.validate(
        schemas.PlanSize,
        {"markdown": "", "estimated_cost_usd": 12.5, "estimated_files": 4, **ZERO_SIZE},
        {},
    )
    assert ok["estimated_cost_usd"] == 12.5 and ok["estimated_files"] == 4
    for bad in (
        {"estimated_cost_usd": -1.0, "estimated_files": 1},
        {"estimated_cost_usd": 1.0, "estimated_files": -1},
        {"estimated_cost_usd": 1.0},
    ):
        with pytest.raises(ValueError):
            schemas.validate(schemas.PlanSize, {"markdown": "", **bad}, {})


def test_a_plan_critique_carries_findings_with_evidence_and_proposed_invariants():
    raw = {"markdown": "m", "findings": [_finding()], "invariants_proposed": "one\ntwo"}
    data = schemas.validate(schemas.PlanCritique, raw, {})
    assert data["invariants_proposed"] == ["one", "two"]
    assert data["findings"][0]["severity"] == "blocking"
    assert (
        schemas.validate(
            schemas.PlanCritique, {"markdown": "m", "findings": [], "invariants_proposed": ""}, {}
        )["findings"]
        == []
    )


def test_a_plan_critique_rejects_an_unknown_severity_and_a_finding_without_a_claim():
    for bad in (_finding(severity="fatal"), {k: v for k, v in _finding().items() if k != "claim"}):
        with pytest.raises(ValueError):
            schemas.validate(
                schemas.PlanCritique,
                {"markdown": "m", "findings": [bad], "invariants_proposed": ""},
                {},
            )


# GH-538: a plan never requires a path the system does not version on a delivery branch.
GH_538 = yaml.safe_load(
    (Path(__file__).parent / "fixtures" / "GH-538.yaml").read_text(encoding="utf-8")
)


def _requiring(*paths: str) -> dict:
    return {
        "markdown": "m",
        "estimated_cost_usd": 1,
        "estimated_files": 0,
        **ZERO_SIZE,
        "ci_required": [],
        "ci_none_reason": "The work is on the tracker.",
        "security_surfaces": [],
        "tracker_items": [ITEMS[0]],
        "required_paths": list(paths),
    }


def test_a_plan_requiring_the_gh_538_paths_is_refused_naming_them():
    with pytest.raises(ValueError) as refused:
        TechPlan.model_validate(_requiring(*GH_538["plan_required_paths"]))
    reason = str(refused.value)
    for path in GH_538["plan_required_paths"]:
        assert path in reason
    assert "never versions" in reason and "outside" in reason


@pytest.mark.parametrize(
    "path",
    [
        ".agentic/tasks/",
        ".agentic/tasks",
        "./.agentic/tasks/x.md",
        ".agentic/runs/x",
        ".agentic/logs/x",
        ".agentic/worktrees/x",
    ],
)
def test_a_plan_requiring_an_unstageable_path_is_refused(path):
    with pytest.raises(ValueError, match="never versions"):
        TechPlan.model_validate(_requiring(path))


def test_a_plan_requiring_a_versioned_path_is_accepted():
    paths = [".agentic/stack.yaml", ".agentic/index/x.md", "docs/adr/x.md"]
    assert TechPlan.model_validate(_requiring(*paths)).required_paths == paths


def test_forbidden_paths_keeps_the_refused_entries_in_input_order():
    entries = [
        "docs/a.md",
        ".agentic/worktrees/",
        ".agentic/stack.yaml",
        ".agentic/tasks",
        "scripts/design/evidence/GH-491/x.json",
        ".agentic/logs/y",
    ]
    assert rules.forbidden_paths(entries) == (
        ".agentic/worktrees/",
        ".agentic/tasks",
        ".agentic/logs/y",
    )
    assert rules.forbidden_paths([]) == ()
    assert rules.forbidden_paths(GH_538["touched"]) == ()


def _review(**revision) -> dict:
    return {"markdown": "m", "reason": "r", "findings": [], "settled": [], **revision}


def test_a_review_without_a_revision_validates_and_a_cited_one_needs_a_one_line_quote():
    assert schemas.Review.model_validate(_review()).revision_decision == 0
    ok = schemas.Review.model_validate(
        _review(revised_required_paths=["a/"], revision_decision=1, revision_reason="moved it")
    )
    assert ok.revised_required_paths == ["a/"]
    for bad in (
        {"revision_decision": 1},
        {"revision_decision": 1, "revision_reason": "a\nb"},
        {"revision_decision": -1},
        {
            "revision_decision": 1,
            "revision_reason": "q",
            "revised_required_paths": [".agentic/tasks/x"],
        },
    ):
        with pytest.raises(ValueError):
            schemas.Review.model_validate(_review(**bad))


@pytest.mark.parametrize("schema", [TechPlan, schemas.Review, schemas.Delivery])
def test_promote_is_optional_one_line_of_at_most_240_characters(schema):
    """GH-591: the plan, the review and the Developer may ask for a promotion; one line."""
    bases = {
        TechPlan: {
            **_plan("x", "api"),
            "estimated_cost_usd": 5.0,
            "estimated_files": 3,
            **ZERO_SIZE,
        },
        schemas.Review: {"markdown": "x", "reason": "r", "findings": []},
        schemas.Delivery: {"markdown": "x", "summary": "s", "assumptions": []},
    }
    base = bases[schema]
    assert schemas.validate(schema, base, VOCAB)["promote"] is None
    asked = schemas.validate(schema, {**base, "promote": "touches a data conversion"}, VOCAB)
    assert asked["promote"] == "touches a data conversion"
    assert schemas.validate(schema, {**base, "promote": "x" * 240}, VOCAB)["promote"] == "x" * 240
    assert schemas.validate(schema, {**base, "promote": "  "}, VOCAB)["promote"] is None
    for bad in ("x" * 241, "two\nlines", "carriage\rreturn"):
        with pytest.raises(ValueError):
            schemas.validate(schema, {**base, "promote": bad}, VOCAB)


def test_plan_check_for_refuses_a_revised_plan_that_omits_an_existing_subtask():
    check = schemas.plan_check_for(_history(2, []), 0.0, existing_ids=("a", "b", "c"))
    with pytest.raises(ValueError, match="keeps every subtask id; rescope its brief instead"):
        check(_estimated(20.0, 3, "a", "b"))


def test_plan_check_for_accepts_a_revised_plan_that_keeps_every_id_and_adds_one():
    check = schemas.plan_check_for(_history(3, []), 0.0, existing_ids=("a", "b"))
    check(_estimated(20.0, 3, "a", "b", "c"))  # does not raise


def test_plan_check_for_without_existing_ids_is_a_first_plan_and_unaffected():
    check = schemas.plan_check_for(_history(2, []), 0.0)
    check(_estimated(20.0, 3, "a", "b"))  # does not raise


# The size budget in the plan check (GH-592): a plan that declares its hand-written size is
# judged on it, through `rules.estimate_fits`; one written before the fields is judged as before.


def _sized(cost, hand_files, hand_lines, test_lines=0, files=3):
    return {
        **_estimated(cost, files),
        "hand_files": hand_files,
        "hand_lines": hand_lines,
        "test_lines": test_lines,
    }


def test_a_plan_with_no_size_fields_fits_and_is_refused_exactly_as_before():
    check = schemas.plan_check_for(_history(1, []), 0.0)
    check(_estimated(150.0, size_budget.LEGACY_FILES))
    with pytest.raises(ValueError, match="does not fit.*parts"):
        check(_estimated(150.0, size_budget.LEGACY_FILES + 1))
    assert schemas.declared_size(_estimated(20.0, 3)) is None


def test_a_declared_size_is_judged_times_the_floor_and_the_total_files_no_longer_count():
    check = schemas.plan_check_for(_history(1, []), 0.0)
    check(_sized(20.0, 10, 100, files=90))  # 10 x 1.5 = 15 hand-written files: on the cap
    with pytest.raises(ValueError, match="does not fit.*parts"):
        check(_sized(20.0, 11, 100))  # 11 x 1.5 = 16.5, judged 17
    with pytest.raises(ValueError, match="does not fit.*parts"):
        check(_sized(20.0, 5, 267))  # 267 x 1.5 = 400.5, judged 401
    check(_sized(20.0, 5, 266))
    with pytest.raises(ValueError, match="does not fit.*parts"):
        check(_sized(20.0, 5, 100, size_budget.TEST_LINES + 1))


def test_the_floor_factor_is_a_parameter_of_the_check():
    check = schemas.plan_check_for(_history(1, []), 0.0, size_ratio=1.0)
    check(_sized(20.0, 15, 400, size_budget.TEST_LINES))


def test_a_waived_fit_still_lets_an_oversized_plan_build_whole():
    check = schemas.plan_check_for(_history(1, []), 0.0, fit_waived=True)
    check(_sized(20.0, 30, 900))


def test_plan_fits_reports_the_declared_and_the_judged_size_and_what_was_crossed():
    fit = schemas.plan_fits(_sized(20.0, 11, 100, 700), _history(1, []))
    assert not fit.fits
    assert fit.size == size_budget.PlanSize(11, 100, 700)
    assert fit.judged_size == size_budget.PlanSize(17, 150, 700)
    assert fit.crossed == ("hand_files", "test_lines")
    old = schemas.plan_fits(_estimated(20.0, 3), _history(1, []))
    assert (old.size, old.judged_size, old.crossed) == (None, None, ())


def test_a_fresh_plan_output_without_the_size_fields_is_refused_by_the_schema():
    sized = _sized(20.0, 3, 50)
    good = {**sized, "invariants": [], "integration": "", "markdown": "### Solution"}
    assert schemas.validate(TechPlan, good, {})["hand_files"] == 3
    for field in ("hand_files", "hand_lines", "test_lines"):
        without = {k: v for k, v in good.items() if k != field}
        with pytest.raises(ValueError, match=field):
            schemas.validate(TechPlan, without, {})
    with pytest.raises(ValueError, match="hand_lines"):
        schemas.validate(TechPlan, {**good, "hand_lines": -1}, {})


def test_the_size_field_descriptions_are_rendered_from_the_budget():
    fields = schemas.TechPlan.model_fields
    assert str(size_budget.HAND_FILES) in (fields["hand_files"].description or "")
    assert str(size_budget.HAND_LINES) in (fields["hand_lines"].description or "")
    assert str(size_budget.TEST_LINES) in (fields["test_lines"].description or "")


def test_a_size_field_description_does_not_retype_the_classification_rule():
    # The rule of what counts (tests, generated paths, lockfiles, docs) lives in
    # `size_budget.budget_text`; a description that spells it out is a second copy.
    rule = ("generated", "lockfile", "readme", "adr", "docs", *size_budget.LOCKFILES)
    for name in ("hand_files", "hand_lines", "test_lines"):
        description = (schemas.TechPlan.model_fields[name].description or "").lower()
        assert [word for word in rule if word.lower() in description] == [], name


# The parts of a split carry a size, a kind and a guard (GH-592).


def _piece(hand_files=1, hand_lines=10, test_lines=10, kind="change", depends_on=(), title="T"):
    return {
        **_part(depends_on, title=title),
        "hand_files": hand_files,
        "hand_lines": hand_lines,
        "test_lines": test_lines,
        "kind": kind,
    }


def test_a_part_over_the_size_budget_is_refused_by_name_and_field():
    parts = [_piece(), _piece(hand_files=11, depends_on=[1])]  # 11 x 1.5 files is over 15
    with pytest.raises(ValueError, match=r"part 2 does not fit.*hand_files"):
        schemas.parts_check(parts)


def test_the_floor_ratio_judges_a_part_as_it_judges_the_plan():
    parts = [_piece(), _piece(hand_files=6, depends_on=[1])]
    schemas.parts_check(parts)  # 6 x 1.5 is 9, within 15
    with pytest.raises(ValueError, match="part 2 does not fit"):
        schemas.parts_check(parts, 3.0)  # 6 x 3 is 18


def test_a_part_with_no_declared_size_is_judged_as_before():
    schemas.parts_check([_part(), _part([1])])


def test_a_migration_with_no_neighbour_is_refused_and_one_with_a_neighbour_is_not():
    alone = [_piece(), _piece(kind="migration"), _piece(depends_on=[1])]
    with pytest.raises(ValueError, match="part 2 is a migration with no neighbour"):
        schemas.parts_check(alone)
    after = [_piece(), _piece(kind="migration", depends_on=[1])]
    schemas.parts_check(after)
    before = [_piece(kind="migration"), _piece(depends_on=[1])]
    schemas.parts_check(before)


def test_several_sinks_pass_for_a_part_of_a_split_and_for_any_other_task():
    sinks = [_piece(), _piece(depends_on=[1]), _piece(depends_on=[1])]
    schemas.parts_check(sinks)
    data = _split(400.0, 90, sinks, **ZERO_SIZE)
    schemas.plan_check_for(_history(1, []), 0.0)(data)
    schemas.plan_check_for(_history(1, []), 0.0, part_of=("GH-1", 1, 1))(data)


def test_a_part_of_a_part_plan_of_three_independent_parts_passes():
    data = _split(400.0, 90, [_piece(), _piece(), _piece()], **ZERO_SIZE)
    schemas.plan_check_for(_history(1, []), 0.0, part_of=("GH-1", 1, 1))(data)


def test_parts_without_edges_pass():
    schemas.parts_check([_part(), _part(), _part()])


def test_an_edge_with_its_reason_passes():
    schemas.parts_check([_part(), _part([1])])


def test_a_part_without_the_new_fields_never_raises_key_error():
    old = {k: v for k, v in _part().items() if k not in ("depends_on_reasons", "overlap_risk")}
    schemas.parts_check([old, {**old}])
    with pytest.raises(ValueError, match="part 2 has 1 depends_on and 0 depends_on_reasons"):
        schemas.parts_check([old, {**old, "depends_on": [1]}])


def test_an_edge_without_a_reason_is_refused_and_advises_removing_the_edge():
    text = _refusal([_part(), _part([1], depends_on_reasons=[])])
    assert "part 2 has 1 depends_on and 0 depends_on_reasons" in text
    assert "write the missing reason, naming what that part creates" in text
    assert "remove the edge if this part can start alone" in text


def test_surplus_reasons_are_refused_with_the_other_fix():
    text = _refusal([_part(), _part(depends_on_reasons=["x"])])
    assert "part 2 has 0 depends_on and 1 depends_on_reasons" in text
    assert "remove the extra reason" in text


def test_a_misaligned_list_is_refused_by_count():
    text = _refusal([_part(), _part(), _part([1, 2], depends_on_reasons=["only one"])])
    assert "part 3 has 2 depends_on and 1 depends_on_reasons" in text


def test_a_migration_edge_without_a_reason_never_advises_removing_the_edge():
    text = _refusal(
        [_piece(), _piece(kind="migration", depends_on=[1], title="m")][:1]
        + [{**_piece(kind="migration", depends_on=[1]), "depends_on_reasons": []}]
    )
    assert "part 2 has 1 depends_on and 0 depends_on_reasons" in text
    assert "keeps its edge" in text
    assert "remove the edge" not in text


@pytest.mark.parametrize(
    ("reason", "broken"),
    [
        (" blocked BY: #3", "starts with `Blocked by:`"),
        ("Blocked by: #3", "starts with `Blocked by:`"),
        ("two\nlines", "has a newline"),
        ("one\rline", "has a newline"),
        ("uses {{placeholder", "has `{{` or `}}`"),
        ("closes }} here", "has `{{` or `}}`"),
        ("x" * 241, "has 241 characters, over 240"),
        ("   ", "is empty"),
    ],
)
def test_a_bad_reason_is_refused_naming_the_part_and_the_field(reason, broken):
    text = _refusal([_part(), _part([1], depends_on_reasons=[reason])])
    assert f"part 2 depends_on_reasons[0] {broken}" in text
    assert "one plain line naming what the other part creates" in text


def test_backticks_a_tracker_number_and_240_characters_pass_in_a_reason():
    schemas.parts_check(
        [_part(), _part([1], depends_on_reasons=["calls `parts_check` from #4 " + "x" * 200])]
    )
    schemas.parts_check([_part(), _part([1], depends_on_reasons=["x" * 240])])


def test_a_bad_overlap_risk_is_refused_and_an_empty_one_passes():
    schemas.parts_check([_part(), _part(overlap_risk="")])
    schemas.parts_check([_part(), _part(overlap_risk="touches `rules.py` and #4")])
    for risk, broken in [
        ("a\nb", "has a newline"),
        ("{{x}}", "has `{{` or `}}`"),
        ("x" * 241, "has 241 characters"),
        ("blocked by: #2", "starts with `Blocked by:`"),
    ]:
        text = _refusal([_part(), _part(overlap_risk=risk)])
        assert f"part 2 overlap_risk {broken}" in text
        assert "the files another independent part also touches, or empty" in text


def test_every_part_missing_a_reason_is_named_in_one_message():
    text = _refusal(
        [
            _part(),
            _part([1], depends_on_reasons=[]),
            _part([1, 2], depends_on_reasons=[]),
            _part([3], depends_on_reasons=[]),
        ]
    )
    assert text.index("part 2 has") < text.index("part 3 has") < text.index("part 4 has")


def test_a_reason_fault_and_a_migration_fault_come_in_one_message():
    parts = [_piece(), _piece(kind="migration"), _piece(depends_on=[1], title="t")]
    parts[2]["depends_on_reasons"] = []
    text = _refusal(parts)
    assert "part 3 has 1 depends_on and 0 depends_on_reasons" in text
    assert "part 2 is a migration with no neighbour" in text


def test_the_tech_plan_exposes_tracker_items_and_no_longer_the_checklist():
    # GH-663 flips the guard of GH-620 part 1 on purpose: the writer is on.
    assert "tracker_items" in schemas.TechPlan.model_fields
    assert "tracker_checklist" not in schemas.TechPlan.model_fields


# The refusals name the figures (GH-691): the text is `size_budget.over_text`, never written here.


def _refusal(parts, ratio=size_budget.UNPROVEN_RATIO):
    with pytest.raises(ValueError) as caught:
        schemas.parts_check(parts, ratio)
    return str(caught.value)


def test_a_part_over_hand_lines_is_refused_with_its_figures():
    text = _refusal([_piece(), _piece(hand_lines=270, depends_on=[1])])
    assert text.startswith("part 2 does not fit the size budget: ")
    assert "hand_lines declared 270, judged 405 at x1.5, cap 400" in text
    assert "fits only at 266 or less" in text


def test_a_part_over_test_lines_is_refused_with_its_figures():
    text = _refusal([_piece(test_lines=700), _piece(depends_on=[1])])
    assert text.startswith("part 1 does not fit the size budget: ")
    assert "test_lines declared 700, judged 700 (not scaled), cap 600" in text
    assert "fits only at 600 or less" in text


def test_every_oversized_part_is_named_in_one_reason_in_part_order():
    text = _refusal(
        [_piece(hand_lines=270), _piece(depends_on=[1]), _piece(test_lines=700, depends_on=[1])]
    )
    assert text.index("part 1 does not fit") < text.index("part 3 does not fit")
    assert "part 2 does not fit" not in text
    assert "hand_lines declared 270" in text and "test_lines declared 700" in text


def test_a_structural_fault_is_reported_before_a_size_fault():
    text = _refusal([_piece(hand_lines=270), _piece(title=" ", depends_on=[1])])
    assert text == "part 2 has no title"
    assert _refusal([_piece(), _piece(depends_on=[2])]).startswith("part 2 depends on part 2")


def test_a_migration_fault_is_still_refused_when_the_sizes_pass():
    with pytest.raises(ValueError, match="part 2 is a migration with no neighbour"):
        schemas.parts_check([_piece(), _piece(kind="migration"), _piece(depends_on=[1])])


def test_a_plan_over_the_size_budget_is_refused_with_its_figures_and_no_target():
    check = schemas.plan_check_for(_history(1, []), 0.0)
    with pytest.raises(ValueError) as caught:
        check(_sized(20.0, 5, 270))
    text = str(caught.value)
    assert "hand_lines judged 405 (declared 270 at x1.5), cap 400" in text
    assert "no more than 266 declared hand-written lines" in text
    assert "fits only at" not in text
    assert schemas.SPLIT_NOT_WAIVED in text


def test_a_plan_within_its_size_caps_but_over_on_cost_gets_no_figures():
    check = schemas.plan_check_for(_history(1, []), 0.0)
    with pytest.raises(ValueError) as caught:
        check(_sized(200.0, 5, 100))
    text = str(caught.value)
    assert "within its caps" in text
    assert "fits only at" not in text and "266" not in text and "judged" not in text


def test_a_plan_with_no_size_fields_gets_no_added_text():
    check = schemas.plan_check_for(_history(1, []), 0.0)
    with pytest.raises(ValueError) as caught:
        check(_estimated(150.0, size_budget.LEGACY_FILES + 1))
    assert "within its caps" not in str(caught.value) and "cap" not in str(caught.value)


# --- GH-689, GH-705: a comment item is posted from a delivery and from a tracker-only plan ------

NOTE_ITEM = {"kind": "comment", "text": "Superseded by the newer item."}


def test_a_tracker_only_plan_accepts_comment_items_with_or_without_human_ones():
    check = schemas.plan_check_for(_history(1, []), 0.0)
    check(_tracker_only(items=[ITEMS[0], NOTE_ITEM]))  # does not raise
    check(_tracker_only(items=[NOTE_ITEM]))
    check(_tracker_only(items=ITEMS))


def test_a_tracker_only_plan_with_a_comment_item_still_changes_no_file():
    check = schemas.plan_check_for(_history(1, []), 0.0)
    with pytest.raises(ValueError, match="estimated_files must be 0"):
        check({**_tracker_only(items=[NOTE_ITEM]), "estimated_files": 2})


def test_the_same_comment_item_is_accepted_in_a_plan_with_subtasks():
    check = schemas.plan_check_for(_history(1, []), 0.0)
    check({**_estimated(20.0, 3), "tracker_items": [NOTE_ITEM]})  # does not raise
    data = schemas.validate(schemas.TechPlan, {**ZERO_SIZE, **_tracker_only(items=[NOTE_ITEM])}, {})
    assert data["tracker_items"] == [NOTE_ITEM]


def test_the_plan_schema_describes_the_comment_shape_and_what_it_may_not_hold():
    plan = schemas.json_schema(schemas.TechPlan, VOCAB)
    described = plan["properties"]["tracker_items"]["description"]
    assert "{kind: comment, text}" in described and "#N" in described and "GH-N" in described


# --- a spec delivery's plan (GH-594): no `human` item, and the `spec_conflict` door ---------------


def _human_plan():
    return {**_estimated(20.0, 3), "tracker_items": ITEMS}


def test_plan_check_for_refuses_a_human_item_under_a_spec():
    check = schemas.plan_check_for(_history(1, []), 0.0, has_spec=True)
    with pytest.raises(ValueError, match="spec_human_item"):
        check(_human_plan())


def test_plan_check_for_accepts_the_same_plan_without_a_spec():
    schemas.plan_check_for(_history(1, []), 0.0)(_human_plan())
    schemas.plan_check_for(_history(1, []), 0.0, has_spec=False)(_human_plan())


def test_plan_check_for_accepts_a_human_item_when_the_plan_sets_a_spec_conflict():
    check = schemas.plan_check_for(_history(1, []), 0.0, has_spec=True)
    check({**_human_plan(), "spec_conflict": "contradiction"})


def test_plan_check_for_under_a_spec_accepts_a_plan_without_a_human_item():
    check = schemas.plan_check_for(_history(1, []), 0.0, has_spec=True)
    check(_estimated(20.0, 3))


def test_the_spec_conflict_field_is_in_the_spec_plan_schema_and_not_in_the_plain_one():
    field = "spec_conflict"
    spec = schemas.TechPlanWithAssumptions.model_json_schema()["properties"]
    assert "cannot be built as written" in spec[field]["description"]
    assert field not in schemas.TechPlan.model_json_schema()["properties"]


_CARVE: dict = {
    "markdown": "### Carve",
    "steps": ["b"],
    "title": "Carved steps",
    "body": "Does the rest.",
    "kind": "change",
    "moved_criteria": ["it works"],
    "estimated_cost_usd": 10.0,
    "estimated_files": 5,
    "hand_files": 3,
    "hand_lines": 100,
    "test_lines": 50,
    "required_paths": ["src/a.py"],
    "ci_required": ["tests"],
    "integration": "wire a",
    "remainder_green": "the app still builds",
    "guard": "nothing calls it",
}


def test_the_carve_out_output_has_the_fields_of_the_carve_out_and_nothing_else():
    assert set(CarveOutOutput.model_fields) - {"markdown"} == set(
        carve_out.CarveOut.__annotations__
    )


def test_a_valid_carve_out_output_validates_and_its_line_lists_come_back_as_lists():
    assert schemas.validate(CarveOutOutput, _CARVE, {}) == _CARVE
    as_text = {**_CARVE, "steps": "b\nc", "required_paths": "src/a.py\nsrc/b.py"}
    out = schemas.validate(CarveOutOutput, as_text, {})
    assert out["steps"] == ["b", "c"] and out["required_paths"] == ["src/a.py", "src/b.py"]
    assert {"steps", "moved_criteria", "required_paths", "ci_required"} <= set(
        schemas.line_lists(CarveOutOutput)
    )


@pytest.mark.parametrize("kind", carve_out.KINDS)
def test_every_kind_the_carve_out_module_allows_validates(kind):
    assert schemas.validate(CarveOutOutput, {**_CARVE, "kind": kind}, {})["kind"] == kind


@pytest.mark.parametrize(
    "broken",
    [
        {k: v for k, v in _CARVE.items() if k != "guard"},
        {**_CARVE, "kind": "refactor"},
        {**_CARVE, "hand_lines": -1},
        {**_CARVE, "estimated_cost_usd": -0.5},
    ],
    ids=["missing field", "unknown kind", "negative size", "negative cost"],
)
def test_an_invalid_carve_out_output_is_refused(broken):
    with pytest.raises(ValueError):
        schemas.validate(CarveOutOutput, broken, {})


# --- the spec is protected: no unit and no required path names it (GH-594 part 4b-3) -------------

SPEC_PATH = "docs/specs/a.md"


def _naming(*, files=None, required=None):
    data = _estimated(20.0, 3)
    if files is not None:
        data["subtasks"] = [{**data["subtasks"][0], "files": files}]
    if required is not None:
        data["required_paths"] = required
    return data


def test_plan_check_for_refuses_a_subtask_that_names_the_spec():
    check = schemas.plan_check_for(_history(1, []), 0.0, spec_path=SPEC_PATH)
    with pytest.raises(ValueError, match="spec_protected"):
        check(_naming(files=["src/a.py", SPEC_PATH]))


def test_plan_check_for_refuses_a_required_path_that_is_the_spec():
    check = schemas.plan_check_for(_history(1, []), 0.0, spec_path=SPEC_PATH)
    with pytest.raises(ValueError, match="spec_protected"):
        check(_naming(required=[SPEC_PATH]))


def test_plan_check_for_under_a_spec_accepts_a_plan_that_names_other_files():
    check = schemas.plan_check_for(_history(1, []), 0.0, spec_path=SPEC_PATH)
    check(_naming(files=["src/a.py"], required=["docs/specs/b.md"]))
    check(_estimated(20.0, 3))


@pytest.mark.parametrize("spec_path", [None, ""], ids=["none", "empty"])
def test_plan_check_for_without_a_spec_accepts_a_plan_that_names_the_path(spec_path):
    check = schemas.plan_check_for(_history(1, []), 0.0, spec_path=spec_path)
    check(_naming(files=[SPEC_PATH], required=[SPEC_PATH]))


# The plan gate's rejected departures (GH-766 part 4a): a plan that declares again a departure
# the owner rejected is refused, and the reason names the path, the element and `#n`.


def _departure(drawing="designs/home.png", element="Sales line"):
    return {
        "drawing": drawing,
        "element": element,
        "shows": "a line chart",
        "would_ship": "a single figure",
        "recommendation": "draw the chart",
        "reason": "cheaper",
        "raised_by": "tech_lead",
    }


def _with_departures(*departures):
    return {**_estimated(20.0, 3), "drawing_departures": list(departures)}


def test_plan_check_for_rejects_a_departure_the_owner_rejected_without_naming_the_key():
    from agentic.core.process.domain import drawing

    key = drawing.departure_key("designs/home.png", "Sales line")
    check = schemas.plan_check_for(_history(1, []), 0.0, rejected={key: 2})
    with pytest.raises(ValueError) as refused:
        check(_with_departures(_departure(element="  sales   LINE ")))
    reason = str(refused.value)
    assert "designs/home.png" in reason
    assert "Sales line" in reason or "sales   LINE" in reason
    assert "#2" in reason
    assert key not in reason


def test_plan_check_for_accepts_a_departure_that_was_not_rejected():
    from agentic.core.process.domain import drawing

    key = drawing.departure_key("designs/home.png", "Sales line")
    check = schemas.plan_check_for(_history(1, []), 0.0, rejected={key: 2})
    check(_with_departures(_departure(element="Other element")))  # does not raise


def test_plan_check_for_with_an_empty_rejected_map_changes_nothing():
    plain = schemas.plan_check_for(_history(1, []), 0.0)
    check = schemas.plan_check_for(_history(1, []), 0.0, rejected={})
    check(_with_departures(_departure()))  # does not raise
    plain(_estimated(20.0, 3))  # a plan without the field passes too
    check(_estimated(20.0, 3))


def test_plan_check_for_default_rejected_map_is_one_immutable_object():
    default = schemas._NO_REJECTED
    assert len(default) == 0
    with pytest.raises(TypeError):
        cast(Any, default)["a:b"] = 1


def test_a_tech_plan_declares_drawing_departures_and_validates_with_them():
    for model in (schemas.TechPlan, schemas.TechPlanWithAssumptions):
        field = schemas.json_schema(model, {"touches_ui": "a", "touches_copy": "b"})["properties"][
            "drawing_departures"
        ]
        assert "simplification" in field["description"]
        assert "numbers" in field["description"]
    sizes = {"hand_files": 1, "hand_lines": 10, "test_lines": 10}
    parsed = schemas.validate(schemas.TechPlan, {**_with_departures(_departure()), **sizes}, VOCAB)
    assert parsed["drawing_departures"][0]["element"] == "Sales line"
    bare = schemas.validate(schemas.TechPlan, {**_estimated(20.0, 3), **sizes}, VOCAB)
    assert bare["drawing_departures"] == []


def test_plan_check_for_finds_a_rejected_departure_among_several_and_keys_by_drawing():
    from agentic.core.process.domain import drawing

    key = drawing.departure_key("designs/home.png", "Sales line")
    check = schemas.plan_check_for(_history(1, []), 0.0, rejected={key: 4})
    other_drawing = _departure(drawing="designs/report.png")  # same element, another drawing
    check(_with_departures(other_drawing))  # does not raise
    with pytest.raises(ValueError, match="#4"):
        check(_with_departures(other_drawing, _departure()))


# The early split's parts (GH-999): `early_parts_check` is the only judge of them.

PRD_TEXT = """## Jobs

- As an owner I can export the monthly report as a CSV file.
- As an owner I can pick the month to export.

## Screens

Export screen: a month picker and an Export button.
"""
QUOTE = "> As an owner I can export the monthly report as a CSV file."


def _early(body_one, body_two, **sizes):
    return [
        {**_piece(**sizes), "body": body_one},
        {**_piece(depends_on=[1]), "body": body_two},
    ]


def _body(quote=QUOTE, issue="#10"):
    return f"Export the report, {issue}.\n\n{quote}\n\nFlags: touches_ui=true touches_copy=false"


def _early_check(parts, issue=10, ratio=size_budget.UNPROVEN_RATIO):
    schemas.early_parts_check(parts, issue, PRD_TEXT, ratio)


def test_early_parts_check_accepts_a_real_quote():
    _early_check(_early(_body(), _body()))


def test_early_parts_check_accepts_a_real_quote_with_other_line_breaks_and_spacing():
    wrapped = "> As an owner I can\n>   export the monthly\n> report   as a CSV file."
    _early_check(
        _early(
            _body(wrapped), _body("  > As an owner I can export the monthly report as a CSV file.")
        )
    )


def test_early_parts_check_pins_one_real_block_next_to_invented_prose_as_accepted():
    invented = f"{QUOTE}\n\n> As an owner I can fly to the moon."
    _early_check(_early(_body(invented), _body()))


@pytest.mark.parametrize(
    "quote",
    [
        "> As an owner I can export the yearly report as a CSV file.",
        "> as an owner i can export the monthly report as a csv file.",
        ">\n>   \nplain prose, no real block",
        "no quote at all",
    ],
    ids=["fabricated", "case", "empty-block", "no-block"],
)
def test_early_parts_check_refuses_a_body_with_no_real_quote(quote):
    with pytest.raises(ValueError, match="part 2 quotes nothing of the PRD"):
        _early_check(_early(_body(), _body(quote)))


def test_early_parts_check_refuses_a_body_without_the_issue_number():
    with pytest.raises(ValueError, match=r"part 1 does not reference the original issue #10"):
        _early_check(_early(_body(issue="the original"), _body()))


def test_early_parts_check_does_not_count_a_longer_number_as_the_issue():
    with pytest.raises(ValueError, match="part 1 does not reference"):
        _early_check(_early(_body(issue="#100"), _body()), issue=10)
    _early_check(_early(_body(issue="#100"), _body(issue="#100")), issue=100)


def test_early_parts_check_refuses_fewer_than_two_parts():
    with pytest.raises(ValueError, match="at least two parts"):
        _early_check([{**_piece(), "body": _body()}])


def test_early_parts_check_says_every_refusal_of_every_part_in_one_message():
    parts = _early(_body("> invented", issue="none"), _body("> invented too"))
    with pytest.raises(ValueError) as refused:
        _early_check(parts)
    message = str(refused.value)
    assert message.count("; ") == 2  # three refusals
    assert message.index("part 1 quotes") < message.index("part 1 does not reference")
    assert message.index("part 1 does not reference") < message.index("part 2 quotes")
    assert "part 2 does not reference" not in message


def test_early_parts_check_judges_the_size_at_the_ratio_it_is_given():
    parts = _early(_body(), _body())
    parts[1]["hand_files"] = 6  # 6 x 1.5 is 9, within 15; 6 x 3 is 18
    _early_check(parts)
    with pytest.raises(ValueError, match="part 2 does not fit the size budget"):
        _early_check(parts, ratio=3.0)
    parts[1]["hand_files"] = 11  # over at 1.5; within at a ratio of 1.0
    with pytest.raises(ValueError, match="part 2 does not fit the size budget"):
        _early_check(parts)
    _early_check(parts, ratio=1.0)


def test_early_parts_check_keeps_the_structure_check_of_parts_check():
    parts = _early(_body(), _body())
    parts[1]["depends_on"] = [2]
    with pytest.raises(ValueError, match="depends only on earlier parts"):
        _early_check(parts)


def test_definition_size_validates_with_parts_absent_and_with_parts_present():
    base = {
        "markdown": "m",
        "estimated_cost_usd": 3.0,
        "estimated_files": 4,
        "hand_files": 2,
        "hand_lines": 80,
        "test_lines": 120,
    }
    assert schemas.validate(schemas.DefinitionSize, base, {})["parts"] == []
    parts = [{**_piece(), "body": _body()}, {**_piece(depends_on=[1]), "body": _body()}]
    sized = schemas.validate(schemas.DefinitionSize, {**base, "parts": parts}, {})
    assert [part["title"] for part in sized["parts"]] == ["T", "T"]
    with pytest.raises(ValueError):
        schemas.validate(schemas.DefinitionSize, {**base, "estimated_files": -1}, {})


# --- the design question of the UI Designer (GH-1357) ---


def _option(letter: str, **over: Any) -> dict:
    return {
        "letter": letter,
        "text": f"option {letter}",
        "references": ["https://example.com/a"],
        "bans_checked": True,
        **over,
    }


def _question(letters: str = "AB", **over: Any) -> dict:
    return {
        "choice": "Which tone for the home?",
        "options": [_option(letter) for letter in letters],
        "recommended": "A",
        **over,
    }


def _ui_draft(**question_over: Any) -> dict:
    return {"markdown": "### Screens", "design_question": _question(**question_over)}


@pytest.mark.parametrize("letters", ["AB", "ABC"])
def test_a_ui_draft_accepts_a_question_of_two_or_three_options(letters):
    out = schemas.validate(schemas.UiDesignDraft, _ui_draft(letters=letters), VOCAB)
    assert [o["letter"] for o in out["design_question"]["options"]] == list(letters)


@pytest.mark.parametrize("extra", [{}, {"design_question": None}])
def test_a_ui_draft_accepts_no_question(extra):
    out = schemas.validate(schemas.UiDesignDraft, {"markdown": "m", **extra}, VOCAB)
    assert out["design_question"] is None


@pytest.mark.parametrize(
    "over",
    [
        {"letters": "AC"},
        {"letters": "BA"},
        {"letters": "A"},
        {"letters": "ABCD"},
        {"recommended": "C"},
        {"recommended": "D"},
        {"choice": "line one\nline two"},
        {"choice": "  "},
        {"options": [_option("A"), _option("B", references=[])]},
        {"options": [_option("A"), _option("B", references=["a\nb"])]},
        {"options": [_option("A"), _option("B", references=[" "])]},
        {"options": [_option("A"), _option("B", bans_checked=False)]},
        {"options": [_option("A"), _option("B", text=" ")]},
    ],
    ids=[
        "letters-A-C",
        "letters-B-A",
        "one-option",
        "four-options",
        "recommended-not-offered",
        "recommended-not-a-letter",
        "choice-with-newline",
        "choice-blank",
        "empty-references",
        "reference-with-newline",
        "blank-reference",
        "bans-not-checked",
        "blank-text",
    ],
)
def test_a_ui_draft_refuses_a_malformed_question(over):
    with pytest.raises(ValueError):
        schemas.validate(schemas.UiDesignDraft, _ui_draft(**over), VOCAB)


def test_a_string_of_references_is_refused_as_schema_invalid_not_coerced():
    bad = _option("B", references="- a\n- b")
    with pytest.raises(ValueError):
        schemas.validate(schemas.UiDesignDraft, _ui_draft(options=[_option("A"), bad]), VOCAB)


def test_the_ui_draft_schema_builds_with_an_optional_question():
    out = schemas.json_schema(schemas.UiDesignDraft, VOCAB)
    json.dumps(out)
    assert "design_question" in out["properties"]
    assert "design_question" not in out["required"]
    assert {"DesignQuestion", "DesignOption"} <= set(out["$defs"])


def test_the_ux_designers_schema_is_still_the_base_draft():
    from agentic.core.process.domain.roles import UX_DESIGNER

    assert UX_DESIGNER.schema is schemas.DesignDraft
    assert "design_question" not in schemas.json_schema(UX_DESIGNER.schema, VOCAB)["properties"]
    assert schemas.UiDesignDraft.__mro__[1] is schemas.DesignDraft


def _security_review(**path) -> dict:
    item = {
        "location": "a.py:1",
        "claim": "c",
        "evidence": "e",
        "severity": "blocking",
        "scope": "subtask",
        "area": "secrets",
        "attacker": "a",
        "sends": "s",
        "gets": "g",
        **path,
    }
    return {"markdown": "m", "reason": "r", "findings": [], "security_findings": [item]}


def test_a_security_finding_with_a_blank_attack_path_is_valid_output():
    raw = _security_review(attacker="", sends="  ", gets="")

    data = schemas.validate(schemas.SecurityReview, raw, VOCAB)

    assert data["security_findings"] == raw["security_findings"]


@pytest.mark.parametrize("missing", ["attacker", "sends", "gets"])
def test_a_security_finding_without_a_path_key_is_refused(missing):
    raw = _security_review()
    del raw["security_findings"][0][missing]

    with pytest.raises(ValueError, match=missing):
        schemas.validate(schemas.SecurityReview, raw, VOCAB)


def test_a_security_review_without_its_list_is_refused():
    raw = _security_review()
    del raw["security_findings"]

    with pytest.raises(ValueError, match="security_findings"):
        schemas.validate(schemas.SecurityReview, raw, VOCAB)


def test_a_security_finding_of_an_unknown_area_is_refused():
    with pytest.raises(ValueError, match="area"):
        schemas.validate(schemas.SecurityReview, _security_review(area="weather"), VOCAB)


def test_the_security_review_schema_is_the_review_schema_plus_its_list():
    review = schemas.json_schema(schemas.Review, VOCAB)
    security = schemas.json_schema(schemas.SecurityReview, VOCAB)

    assert "security_findings" not in review["properties"]
    security["properties"].pop("security_findings")
    security["required"].remove("security_findings")
    security["$defs"].pop("SecurityFinding")
    for schema in (review, security):
        schema.pop("title")
        schema.pop("description", None)
    assert security == review


def _field_names_and_values(node: Any) -> set[str]:
    if isinstance(node, dict):
        found = set(node.get("properties", {})) | set(node.get("enum", []))
        return found.union(*(_field_names_and_values(v) for v in node.values()))
    if isinstance(node, list):
        return set().union(*(_field_names_and_values(v) for v in node))
    return set()


def _shipped_security_checklist() -> str:
    shipped = Path(schemas.__file__).parent / "prompts" / "spec" / "security_review.md"
    return shipped.read_text(encoding="utf-8")


def _names_outside_the_security_schema(checklist: str) -> set[str]:
    """The backticked names that are neither an area nor in the `SecurityReview` schema."""
    named = set(re.findall(r"`([^`\n]+)`", checklist))
    schema = schemas.json_schema(schemas.SecurityReview, VOCAB)
    return named - set(SECURITY_AREAS) - _field_names_and_values(schema)


def test_the_security_checklist_names_only_areas_and_fields_of_its_schema():
    checklist = _shipped_security_checklist()

    assert _names_outside_the_security_schema(checklist) == set()
    for name in ("security_findings", "attacker", "sends", "gets"):
        assert f"`{name}`" in checklist


def test_a_name_the_security_review_schema_does_not_have_is_reported():
    checklist = f"{_shipped_security_checklist()}\nFill `invented_field` too."

    assert _names_outside_the_security_schema(checklist) == {"invented_field"}


def _surfaced(**more: object) -> dict[str, object]:
    base = {key: value for key, value in _plan("m", "a").items() if key != "security_surfaces"}
    return {**base, **ZERO_SIZE, "estimated_cost_usd": 3, "estimated_files": 4, **more}


@pytest.mark.parametrize("schema", [TechPlan, schemas.TechPlanWithAssumptions])
def test_a_plan_without_security_surfaces_is_refused(schema):
    with pytest.raises(ValueError, match="security_surfaces"):
        schemas.validate(schema, _surfaced(), {})


@pytest.mark.parametrize("schema", [TechPlan, schemas.TechPlanWithAssumptions])
def test_a_plan_naming_an_unknown_security_area_is_refused(schema):
    with pytest.raises(ValueError, match="security_surfaces"):
        schemas.validate(schema, _surfaced(security_surfaces=["billing"]), {})


@pytest.mark.parametrize("schema", [TechPlan, schemas.TechPlanWithAssumptions])
@pytest.mark.parametrize("areas", [[], ["secrets", "ci-permissions"], list(SECURITY_AREAS)])
def test_a_plan_declares_its_security_surfaces(schema, areas):
    data = schemas.validate(schema, _surfaced(security_surfaces=areas), {})
    assert data["security_surfaces"] == areas


def test_the_security_surfaces_description_says_what_every_area_covers():
    description = TechPlan.model_fields["security_surfaces"].description or ""
    assert [a for a in SECURITY_AREAS if f"`{a}`" not in description] == []
    assert "inside an existing file" in description
