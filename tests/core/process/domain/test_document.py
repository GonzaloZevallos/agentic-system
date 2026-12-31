import ast
import json
from pathlib import Path
from typing import get_args, get_type_hints

import pytest
import yaml

from agentic.core.measurement.domain import cycle
from agentic.core.process.application import resume
from agentic.core.process.domain import (
    document,
    format_retakes,
    landing_batch,
    legacy_names,
    presubmit,
    roles,
    rules,
    size_budget,
    task,
)
from agentic.core.process.domain import landing as landing_rules
from agentic.core.process.domain.landing_order import YieldReason
from agentic.core.process.domain.security_surface import SECURITY_AREAS
from agentic.core.process.domain.surface_derivation import derive
from agentic.core.process.domain.task import DrawingEscalation
from tests.gh150_stranded import GH150_STRANDED


def test_render_then_parse_roundtrip():
    state = {
        "id": "T-1",
        "title": "Export report",
        "description": "Users want CSV.",
        "type": "feature",
        "status": "definition_ready",
        "current_role": "PM",
        "flags": {"touches_ui": False},
        "changes_requested": {"PM→Product Analyst": 1},
        "failures": [
            {
                "role": "PM",
                "attempt": 1,
                "error": "x",
                "cost_usd": 0.01,
                "reason": "schema",
                "slug": "pm",
                "section": "PM",
                "denials": 3,
            }
        ],
        "runs": [
            {
                "role": "PjM",
                "version": 1,
                "session_id": "s1",
                "model": "m",
                "cost_usd": 0.1,
                "turns": 1,
            },
            {
                "role": "Product Analyst",
                "version": 1,
                "session_id": "s2",
                "model": "m",
                "cost_usd": 0.2,
                "cost_by_model": {"m": 0.15, "sub": 0.05000001},
                "turns": 2,
                "max_turns": 4,
                "tokens": {"input": 10, "output": 20, "cache_read": 30, "cache_write": 40},
                "calls": 3,
                "tool_calls": {"Read": 2, "Bash": 1},
                "subagent_cost_usd": 0.05000001,
                "failed_cost_usd": 0.02000001,
                "slug": "product_analyst",
                "started_at": "2026-09-18T10:00:00.000Z",
                "ended_at": "2026-09-18T10:00:05.000Z",
                "queue_wait_s": 1.5,
                "denials": 2,
                "main_thread_turns": 45,
            },
        ],
        "escalated": "PjM stopped by the task cap: 50.00 of 50.00 USD spent",
        "escalation_class": "cap",
        "proposed_invariants": ["Every subscription query folds duplicates."],
        "cost_usd": 0.12345,
        "prompts": {"pjm": "abcd1234"},
        "sections": {
            "PjM": "Clear feature.",
            # Sub-headings inside a section must not split it.
            "Product Analyst": "### Competitors\n\nNone.\n\n### For the next role\n\nValidate.",
        },
    }
    data = document.parse(document.render(state, "abc123"))
    assert data["id"] == "T-1"
    assert data["type"] == "feature"
    assert data["system_commit"] == "abc123"
    assert data["changes_requested"] == {"PM→Product Analyst": 1}
    assert data["failures"] == state["failures"]
    assert data["runs"][0] == state["runs"][0]
    assert data["runs"][1]["cost_by_model"] == {"m": 0.15, "sub": 0.05}  # rounded like costs
    # Tokens, calls, tool calls and the sub-agent split survive the round trip too
    # (issue #24): the forward direction, not only that an old document still parses.
    assert data["runs"][1]["tokens"] == {
        "input": 10,
        "output": 20,
        "cache_read": 30,
        "cache_write": 40,
    }
    assert data["runs"][1]["calls"] == 3
    assert data["runs"][1]["tool_calls"] == {"Read": 2, "Bash": 1}
    assert data["runs"][1]["subagent_cost_usd"] == 0.05  # rounded like cost_by_model
    assert data["runs"][1]["failed_cost_usd"] == 0.02  # rounded like the other money fields
    assert data["runs"][1]["max_turns"] == 4
    # The spine's own new per-run keys survive the round trip too (issue #24): the
    # forward direction, not only that a document written before they existed parses.
    assert data["runs"][1]["slug"] == "product_analyst"
    assert data["runs"][1]["started_at"] == "2026-09-18T10:00:00.000Z"
    assert data["runs"][1]["ended_at"] == "2026-09-18T10:00:05.000Z"
    assert data["runs"][1]["queue_wait_s"] == 1.5
    assert data["runs"][1]["denials"] == 2
    # `main_thread_turns` (ADR-0031, issue #117) survives the round trip like every
    # other per-run key added since #24: the forward direction, not only that an old
    # document without it still parses (`test_a_document_written_before_slug_and_
    # timing_existed_still_parses`, extended below).
    assert data["runs"][1]["main_thread_turns"] == 45
    assert data["failures"][0]["reason"] == "schema"
    assert data["failures"][0]["slug"] == "pm"
    assert data["failures"][0]["section"] == "PM"
    assert data["failures"][0]["denials"] == 3
    assert data["cost_usd"] == 0.1235
    assert data["prompts"] == {"pjm": "abcd1234"}
    assert data["description"] == "Users want CSV."
    assert data["sections"] == state["sections"]
    assert data["escalated"] == state["escalated"]
    assert data["escalation_class"] == "cap"
    assert data["proposed_invariants"] == ["Every subscription query folds duplicates."]


def test_render_omits_experiment_when_the_snapshot_is_empty():
    # Omit-at-default (Tech Lead plan): a document with the switches at their default
    # is byte-identical to one written before this task.
    with_key = document.render({"id": "T-1", "title": "t", "description": "d", "experiment": {}})
    without_key = document.render({"id": "T-1", "title": "t", "description": "d"})
    assert "experiment" not in with_key
    assert with_key == without_key


def test_render_writes_the_experiment_snapshot_when_non_empty():
    snapshot = {
        "review_mode": "light",
        "skip_ephemeral": "False",
        "reviewer_model": "claude-sonnet-5",
    }
    state = {"id": "T-1", "title": "t", "description": "d", "experiment": snapshot}
    rendered = document.render(state)
    assert "\nexperiment:" in rendered
    assert document.parse(rendered)["experiment"] == snapshot


GOLDEN_WITHOUT_ASSIGNMENT = """\
---
id: GH-9
title: Golden
type: feature
status: open
current_role: null
flags: {}
returns: {}
return_history: []
escalated: null
escalation_class: null
questions_for_human: []
proposed_invariants: []
discard_reason: null
branch: null
pull_request: null
subtasks: {}
invariants: []
integration_brief: ''
findings: []
settled_findings: []
cost_usd: 0.0
prompts: {}
experiment:
  review_mode: light
  skip_ephemeral: 'False'
  reviewer_model: m
plugins: {}
system_commit: null
runs: []
failures: []
pause_log: []
design_items: []
---

# Golden

## Original request

Body.

## Developer

done
"""
ASSIGNMENT = {
    "experiment": "light-review",
    "arm": "light",
    "switches": {"review_mode": "light"},
}


def golden_state(**extra):
    return {
        "id": "GH-9",
        "title": "Golden",
        "description": "Body.",
        "type": "feature",
        "status": "open",
        "experiment": {"review_mode": "light", "skip_ephemeral": "False", "reviewer_model": "m"},
        "sections": {"Developer": "done"},
        **extra,
    }


def test_a_document_without_assignment_renders_byte_identically_to_the_golden():
    assert document.render(golden_state()) == GOLDEN_WITHOUT_ASSIGNMENT
    assert document.render(golden_state(assignment={})) == GOLDEN_WITHOUT_ASSIGNMENT


def test_assignment_round_trips_through_the_frontmatter():
    rendered = document.render(golden_state(assignment=ASSIGNMENT))
    assert "\nassignment:" in rendered
    assert document.parse(rendered)["assignment"] == ASSIGNMENT
    assert "assignment" not in document.parse(document.render(golden_state()))


def test_assignment_is_the_only_difference_a_document_gains():
    plain = document.render(golden_state()).splitlines()
    assigned = document.render(golden_state(assignment=ASSIGNMENT)).splitlines()
    added = [line for line in assigned if line not in plain]
    assert added[0] == "assignment:"
    assert [line for line in plain if line not in assigned] == []


EARLY_SPLIT_ROWS = [
    {"verdict": "go", "cause": "sizer_failed", "at": "2026-11-19T10:00:00Z"},
    {
        "verdict": "split",
        "cause": "over",
        "at": "2026-11-19T10:05:00Z",
        "hand_files": 34,
        "hand_lines": 900,
        "test_lines": 1300,
        "estimated_cost_usd": 41.5,
    },
]


def test_early_split_rows_round_trip_through_the_frontmatter():
    rendered = document.render(golden_state(early_split=EARLY_SPLIT_ROWS))
    assert document.parse(rendered)["early_split"] == EARLY_SPLIT_ROWS


def test_a_document_without_early_split_reads_no_key_and_renders_as_the_golden():
    assert document.render(golden_state()) == GOLDEN_WITHOUT_ASSIGNMENT
    assert document.render(golden_state(early_split=[])) == GOLDEN_WITHOUT_ASSIGNMENT
    assert "early_split" not in document.parse(document.render(golden_state()))


SPLIT_TREE = {
    "nodes": [
        {
            "id": "1",
            "parent": "",
            "depth": 1,
            "title": "Store",
            "body": "Keep it.\n\nWith two paragraphs.",
            "depends_on": [],
            "depends_on_reasons": [],
            "leaf": False,
            "cause": "over",
            "hand_files": 12,
            "hand_lines": 340,
            "test_lines": 90,
            "cost_usd": 4.5,
        },
        {
            "id": "1.2",
            "parent": "1",
            "depth": 2,
            "title": "Read",
            "body": "Read it back.",
            "depends_on": ["1.1"],
            "depends_on_reasons": ["needs the store"],
            "leaf": True,
            "cause": "flatten_refused",
        },
    ],
    "complete": True,
}


def test_the_split_tree_keys_round_trip_through_the_frontmatter():
    posted = "2026-12-22T10:00:00Z"
    rendered = document.render(
        golden_state(split_tree=SPLIT_TREE, late_split=True, split_plan_posted_at=posted)
    )
    parsed = document.parse(rendered)
    assert parsed["split_tree"] == SPLIT_TREE
    assert parsed["late_split"] is True
    assert parsed["split_plan_posted_at"] == posted


@pytest.mark.parametrize(
    "unset",
    [
        {"split_tree": {}, "late_split": False, "split_plan_posted_at": ""},
        {"split_tree": {"nodes": [], "complete": False}},
        {"split_tree": {"nodes": [], "complete": True}},
    ],
)
def test_empty_split_tree_keys_write_nothing(unset: dict[str, object]):
    rendered = document.render(golden_state(**unset))
    assert rendered == GOLDEN_WITHOUT_ASSIGNMENT
    assert not {"split_tree", "late_split", "split_plan_posted_at"} & set(document.parse(rendered))


def test_an_old_document_without_the_split_tree_keys_is_byte_identical_after_a_load():
    assert document.render(document.parse(GOLDEN_WITHOUT_ASSIGNMENT)) == GOLDEN_WITHOUT_ASSIGNMENT


BEFORE_SECURITY = GOLDEN_WITHOUT_ASSIGNMENT.replace(
    "subtasks: {}\n",
    "subtasks:\n  api:\n    id: api\n    title: Api\n    status: approved\n",
).replace(
    "findings: []\nsettled",
    "findings:\n- subtask: api\n  version: 1\n  location: x.py:1\n  claim: c\n"
    "  severity: important\n  scope: subtask\n  category: spec-scope\n  status: open\nsettled",
)


def test_a_document_written_before_the_security_keys_is_byte_identical_after_a_load():
    assert document.render(document.parse(BEFORE_SECURITY)) == BEFORE_SECURITY


def test_the_security_keys_round_trip_through_the_frontmatter():
    unit = {"id": "api", "security_surface": ["sign-in", "secrets"], "security_axis": False}
    row = {
        "subtask": "api",
        "version": 1,
        "location": "x.py:1",
        "claim": "c",
        "severity": "blocking",
        "scope": "subtask",
        "category": "security",
        "status": "open",
        "security_area": "secrets",
    }

    parsed = document.parse(document.render(golden_state(subtasks={"api": unit}, findings=[row])))

    assert parsed["subtasks"] == {"api": unit}
    assert parsed["findings"] == [row]


EVALUATION = {"issue": 7, "base": "a" * 40, "ci": "local"}


def test_a_document_without_evaluation_renders_byte_identically_to_the_golden():
    assert document.render(golden_state()) == GOLDEN_WITHOUT_ASSIGNMENT
    assert document.render(golden_state(evaluation={})) == GOLDEN_WITHOUT_ASSIGNMENT


def test_evaluation_round_trips_through_the_frontmatter():
    rendered = document.render(golden_state(evaluation=EVALUATION))
    assert "\nevaluation:" in rendered
    assert document.parse(rendered)["evaluation"] == EVALUATION
    assert "evaluation" not in document.parse(document.render(golden_state()))


def test_interview_stats_never_reaches_the_document():
    """Measurement-only, like `subtask_id`: `interview()`'s own patch key
    (`InterviewStats`) never reaches the document, so a resumed task carries none of
    it and a panel reading `agentic.interview.*` is the only place it shows."""
    state = {
        "id": "T-1",
        "title": "Plan it",
        "description": "x.",
        "interview_stats": {
            "interview": "solution",
            "rounds": 2,
            "questions_to_pm": 1,
            "questions_to_human": 0,
            "invariants_proposed": 1,
        },
    }
    rendered = document.render(state)
    assert "interview_stats" not in rendered
    assert "questions_to_pm" not in rendered
    assert "interview_stats" not in document.parse(rendered)


def test_superseded_sections_are_written_before_the_current_one():
    state = {
        "id": "T-2",
        "title": "t",
        "description": "d",
        "sections": {
            "PjM": "classified",
            "Product Analyst": "v3 current",
            "PM": "approved",
            # Insertion order is the merge order; the writer must not rely on it.
            "Product Analyst (v2)": "second",
            "Product Analyst (v1)": "first",
            "PM (v1)": "returned",
        },
    }
    text = document.render(state)
    order = [line[3:] for line in text.splitlines() if line.startswith("## ")]
    assert order == [
        "Original request",
        "PjM",
        "Product Analyst (v1)",
        "Product Analyst (v2)",
        "Product Analyst",
        "PM (v1)",
        "PM",
    ]
    assert document.parse(text)["sections"] == document.ordered(state["sections"])


def test_request_headings_cannot_open_sections():
    """An issue body brings its own `##`; in the document they go one level down."""
    state = {
        "id": "T-3",
        "title": "t",
        "description": "## Current behaviour\n\nNone.\n\n### Notes\n\n#not a heading",
        "sections": {"PjM": "ok"},
    }
    data = document.parse(document.render(state))
    assert data["description"] == "### Current behaviour\n\nNone.\n\n#### Notes\n\n#not a heading"
    assert list(data["sections"]) == ["PjM"]


def test_parse_rejects_missing_frontmatter():
    with pytest.raises(ValueError, match="bad.md: missing frontmatter"):
        document.parse("# no frontmatter\n", "bad.md")


def test_relative_path():
    assert str(document.relative_path("GH-12")) == ".agentic/tasks/GH-12.md"


def test_render_writes_system_version_only_when_given_one():
    state = {"id": "T-1", "title": "t", "description": "d", "sections": {}}
    without = document.render(state)
    assert "system_version" not in without
    assert "system_version" not in document.parse(without)

    with_one = document.render(state, system_version="abc123+dirty")
    assert "system_version: abc123+dirty" in with_one
    assert document.parse(with_one)["system_version"] == "abc123+dirty"


def test_render_writes_no_system_version_for_an_empty_string_either():
    """The invariant is stated against every writer, not only the producer that never
    returns one (`telemetry.system_version`'s own fallback, `unknown`): an empty string
    is treated the same as no value at all."""
    state = {"id": "T-1", "title": "t", "description": "d", "sections": {}}
    rendered = document.render(state, system_version="")
    assert "system_version" not in rendered


def test_render_writes_system_baseline_only_when_given_one():
    state = {"id": "T-1", "title": "t", "description": "d", "sections": {}}
    without = document.render(state)
    assert "system_baseline" not in without
    assert "system_baseline" not in document.parse(without)

    with_one = document.render(state, system_baseline="bl-2026-09-23")
    assert "system_baseline: bl-2026-09-23" in with_one
    assert document.parse(with_one)["system_baseline"] == "bl-2026-09-23"


def test_render_writes_no_system_baseline_for_an_empty_string_either():
    state = {"id": "T-1", "title": "t", "description": "d", "sections": {}}
    rendered = document.render(state, system_baseline="")
    assert "system_baseline" not in rendered


def test_system_version_and_system_baseline_round_trip_without_swapping():
    """The two keys, at recognisably different shapes (a sha-shaped version, a
    `bl-`-shaped baseline), round-trip to the same key each -- a swapped `render`
    argument would write one under the other's key and this would catch it."""
    state = {"id": "T-1", "title": "t", "description": "d", "sections": {}}
    rendered = document.render(
        state, system_version="abc1234+dirty", system_baseline="bl-2026-09-23"
    )
    parsed = document.parse(rendered)
    assert parsed["system_version"] == "abc1234+dirty"
    assert parsed["system_baseline"] == "bl-2026-09-23"


def test_a_document_written_before_system_baseline_existed_parses_with_neither_key():
    """A document from before this task has `system_version` but no `system_baseline`
    at all -- not an empty string, absent -- and still parses (the resume seam is its
    own test in `test_resume.py`)."""
    state = {"id": "T-1", "title": "t", "description": "d", "sections": {}}
    rendered = document.render(state, system_version="abc1234")
    assert "system_baseline" not in rendered
    parsed = document.parse(rendered)
    assert parsed.get("system_baseline") is None
    assert parsed["system_version"] == "abc1234"


def test_the_frontmatter_keeps_the_names_the_metrics_keep():
    """A written document is data (issue #53): its keys do not follow the domain's
    rename, or a task paused before it would resume with an empty count."""
    text = document.render(
        {
            "id": "T-1",
            "title": "t",
            "description": "d",
            "changes_requested": {"PM→Product Analyst": 1},
            "change_history": [
                {"pair": "PM→Product Analyst", "category": "definition", "reason": "r"}
            ],
            "subtasks": {"api": {"id": "api", "change_category": "spec-behaviour"}},
        }
    )
    assert "\nreturns:" in text and "\nreturn_history:" in text
    assert "return_category: spec-behaviour" in text
    assert "changes_requested" not in text and "change_category" not in text


def test_a_document_written_before_the_rename_still_parses_into_the_state():
    old = (
        "---\n"
        "id: T-1\n"
        "title: t\n"
        "returns: {'PM→Product Analyst': 2}\n"
        "return_history: [{pair: 'PM→Product Analyst', category: definition, reason: r}]\n"
        "subtasks: {api: {id: api, return_category: spec-behaviour}}\n"
        "---\n"
        "\n# t\n\n## Original request\n\nd\n"
    )
    state = document.parse(old)
    assert state["changes_requested"] == {"PM→Product Analyst": 2}
    assert state["change_history"][0]["category"] == "definition"
    assert state["subtasks"]["api"]["change_category"] == "spec-behaviour"
    assert "returns" not in state and "return_history" not in state


def test_a_document_written_before_proposed_invariants_existed_still_parses():
    """A document from before this task has no `proposed_invariants` line at all (issue
    #42): `plan.py`'s migration branch reads that absence, not an empty list, so parsing
    an old document must not manufacture the key."""
    old = "---\nid: T-1\ntitle: t\n---\n\n# t\n\n## Original request\n\nd\n"
    state = document.parse(old)
    assert "proposed_invariants" not in state


def test_the_channel_survives_the_document():
    """The document is the rescue path (`resume.from_document`): what is not in the
    frontmatter is lost when the checkpoint is, silently and with every test green."""
    findings = rules.finding_records(
        "api",
        2,
        [
            {
                "location": "x.py:1",
                "claim": "counts twice",
                "evidence": "$ pytest\nFAILED",
                "severity": "important",
                "scope": "plan",
                "category": "spec-behaviour",
            }
        ],
    )
    state = {
        "id": "GH-1",
        "title": "T",
        "description": "d",
        "invariants": ["Every subscription query folds duplicates."],
        "integration_brief": "Wire the two ends.",
        "findings": findings,
        "settled_findings": ["y.py:3"],
        "proposed_invariants": ["Every subscription query folds duplicates."],
    }
    back = document.parse(document.render(state))
    for field in (
        "invariants",
        "integration_brief",
        "findings",
        "settled_findings",
        "proposed_invariants",
    ):
        assert field in resume.STATE_FIELDS, field
        assert back[field] == state[field], field


def test_a_document_written_before_slug_and_timing_existed_still_parses():
    """`RoleRun.slug/.started_at/.ended_at/.queue_wait_s/.tokens/.calls/.tool_calls/
    .subagent_cost_usd/.max_turns/.denials/.failed_cost_usd/.main_thread_turns` and
    `Failure.reason/.slug/.section/.denials/.main_thread_turns` are new keys inside
    entries `document.py` already rendered and parsed whole: no rename, so a run or a
    failure recorded before this task (or before ADR-0031, issue #117) carries on
    without them, exactly as written."""
    old = (
        "---\n"
        "id: T-1\n"
        "title: t\n"
        "runs:\n"
        "- {role: PjM, section: PjM, version: 1, session_id: '', model: m, cost_usd: 0.1,"
        " turns: 1}\n"
        "failures:\n"
        "- {role: PM, attempt: 1, error: e, cost_usd: 0.05, session_id: ''}\n"
        "---\n"
        "\n# t\n\n## Original request\n\nd\n"
    )
    state = document.parse(old)
    (run,) = state["runs"]
    assert run == {
        "role": "PjM",
        "section": "PjM",
        "version": 1,
        "session_id": "",
        "model": "m",
        "cost_usd": 0.1,
        "turns": 1,
    }
    assert "slug" not in run and "started_at" not in run and "queue_wait_s" not in run
    assert "tokens" not in run and "calls" not in run and "tool_calls" not in run
    assert "subagent_cost_usd" not in run and "failed_cost_usd" not in run
    assert "subagent_cost_usd" not in run
    assert "max_turns" not in run and "denials" not in run
    assert "main_thread_turns" not in run
    (failure,) = state["failures"]
    assert failure["error"] == "e" and "reason" not in failure and "slug" not in failure
    assert "denials" not in failure
    assert "main_thread_turns" not in failure


def test_record_closure_replaces_an_existing_scalar_key_leaving_everything_else_untouched():
    raw = document.render(
        {
            "id": "T-1",
            "title": "t",
            "description": "d",
            "status": "ready_for_review",
            "sections": {"Developer": "Built it."},
        },
        "abc123",
    )
    closed = document.record_closure(raw, {"closed_at": "2026-09-21T10:00:00Z"})
    # Only one line was inserted, right before the closing `---`: the rest is
    # byte-identical, body included.
    before = raw.splitlines()
    after = closed.splitlines()
    closing = before.index("---", 1)
    assert after == [*before[:closing], "closed_at: '2026-09-21T10:00:00Z'", *before[closing:]]
    assert document.parse(closed) == {**document.parse(raw), "closed_at": "2026-09-21T10:00:00Z"}


def test_record_closure_replaces_the_key_in_place_when_it_already_exists():
    raw = document.render({"id": "T-1", "title": "t", "description": "d", "sections": {}})
    once = document.record_closure(raw, {"closed_at": "2026-09-21T10:00:00Z"})
    twice = document.record_closure(once, {"closed_at": "2026-09-21T11:00:00Z"})
    assert twice.count("closed_at:") == 1
    assert "2026-09-21T11:00:00Z" in twice
    assert document.parse(twice)["closed_at"] == "2026-09-21T11:00:00Z"


def test_record_closure_raises_when_there_is_no_frontmatter():
    with pytest.raises(ValueError, match="missing frontmatter"):
        document.record_closure("# no frontmatter\n", {"closed_at": "x"})


def test_record_closure_raises_when_the_existing_key_is_not_a_single_scalar_line():
    raw = (
        "---\n"
        "id: T-1\n"
        "title: t\n"
        "returns:\n"
        "  PM→Product Analyst: 1\n"
        "---\n"
        "\n# t\n\n## Original request\n\nd\n"
    )
    with pytest.raises(ValueError, match="returns"):
        document.record_closure(raw, {"returns": "x"})


def test_record_closure_raises_when_the_existing_key_is_an_indentless_block_sequence():
    """`runs` and `failures` render as a block sequence with no indent (`yaml.safe_dump`'s
    own default, pinned by `test_a_document_written_before_slug_and_timing_existed_
    still_parses`): a `- ` item at column 0 must be caught as a continuation too, or
    the first line would be overwritten and the rest left orphaned."""
    raw = (
        "---\n"
        "id: T-1\n"
        "title: t\n"
        "runs:\n"
        "- {role: PjM, section: PjM, version: 1, session_id: '', model: m, cost_usd: 0.1,"
        " turns: 1}\n"
        "---\n"
        "\n# t\n\n## Original request\n\nd\n"
    )
    with pytest.raises(ValueError, match="runs"):
        document.record_closure(raw, {"runs": "x"})


def test_a_document_written_after_this_task_seeds_the_same_state_as_one_written_before_it():
    """The closure's four keys and `system_version` are new frontmatter, never new
    `TaskState` fields, so `resume.from_document`'s allow-list filter (`STATE_FIELDS`)
    drops every one of them: a document carrying them seeds the identical state as one
    that does not, inert by construction rather than by a filter this task edits."""
    state = {
        "id": "T-1",
        "title": "t",
        "description": "d",
        "status": "ready_for_review",
        "sections": {"Developer": "Built it."},
    }
    before = document.render(state)
    closed = document.record_closure(
        document.render(state, system_version="abc123+dirty"),
        {
            "closed_at": "2026-09-21T10:00:00Z",
            "delivery_outcome": "merged",
            "human_commits": "0",
            "human_lines_changed": "0",
        },
    )
    new_keys = (
        "system_version",
        "closed_at",
        "delivery_outcome",
        "human_commits",
        "human_lines_changed",
    )
    for key in new_keys:
        assert key not in resume.STATE_FIELDS
        assert key in document.parse(closed)  # present in the raw document...

    def seeded(raw: str) -> dict:
        return {k: v for k, v in document.parse(raw).items() if k in resume.STATE_FIELDS}

    assert seeded(before) == seeded(closed)  # ...but filtered out of what resume seeds


def test_record_closure_quotes_values_that_yaml_would_otherwise_retype():
    raw = document.render({"id": "T-1", "title": "t", "description": "d", "sections": {}})
    closed = document.record_closure(raw, {"human_commits": "3", "delivery_outcome": "merged"})
    data = document.parse(closed)
    assert data["human_commits"] == "3"  # a digit string stays a string, not an int
    assert data["delivery_outcome"] == "merged"


def test_a_document_with_old_role_names_parses_under_the_new_ones():
    """2026-10-05 rename: a document written before it names the old role everywhere
    the alias (`legacy_names`) translates; `parse` (via `from_frontmatter`) hands back
    the same sections, pairs and return counts under the new one instead, so a resume
    off this document reads them unchanged (ADR-0040's own role, renamed). The old name
    itself comes from `legacy_names`'s own constants, never typed again here (the
    invariant the whole rename keeps: the literal name lives in one module alone)."""
    old = (
        "---\n"
        "id: T-1\n"
        "title: t\n"
        f"current_role: {legacy_names.OLD_NAME}\n"
        f"returns: {{'{legacy_names.OLD_NAME}→UI Designer': 1}}\n"
        "return_history: "
        f"[{{pair: '{legacy_names.OLD_NAME}→UI Designer', category: definition, reason: r}}]\n"
        f"design_items: [{{role_slug: {legacy_names.OLD_SLUG}, kind: blocking, step: Pay, "
        "text: no button}]\n"
        "---\n"
        f"\n# t\n\n## Original request\n\nd\n\n## {legacy_names.OLD_NAME}\n\napproved\n"
    )
    state = document.parse(old, "T-1")
    assert state["current_role"] == legacy_names.NEW_NAME
    assert state["changes_requested"] == {f"{legacy_names.NEW_NAME}→UI Designer": 1}
    assert state["change_history"][0]["pair"] == f"{legacy_names.NEW_NAME}→UI Designer"
    assert state["design_items"][0]["role_slug"] == legacy_names.NEW_SLUG
    assert set(state["sections"]) == {legacy_names.NEW_NAME}
    assert state["sections"][legacy_names.NEW_NAME] == "approved"


def test_render_never_writes_an_old_role_name():
    """`render` only ever writes new names (Tech Lead plan): a state already carrying
    the new ones (what the domain produces from here on) round-trips with no old name
    reappearing, and `RECORDED_AS` stays the frontmatter-key rename alone."""
    state = {
        "id": "T-1",
        "title": "t",
        "description": "d",
        "current_role": legacy_names.NEW_NAME,
        "sections": {legacy_names.NEW_NAME: "approved"},
    }
    rendered = document.render(state)
    assert legacy_names.OLD_NAME not in rendered
    assert legacy_names.NEW_NAME in rendered


def test_a_document_written_before_escalation_class_existed_still_parses():
    """`escalation_class` is a new key inside the frontmatter `document.py` already
    rendered and parsed: no rename, so a document paused before this task carries on
    without it, and `rules.returns_pair`'s text fallback (ADR-0003, addendum) is what
    a resume of it still reads."""
    old = (
        "---\n"
        "id: T-1\n"
        "title: t\n"
        "escalated: 'PM→Product Analyst hit 2 returns: gap'\n"
        "---\n"
        "\n# t\n\n## Original request\n\nd\n"
    )
    state = document.parse(old)
    assert state["escalated"] == "PM→Product Analyst hit 2 returns: gap"
    assert "escalation_class" not in state
    assert rules.returns_pair(state) == "PM→Product Analyst"


def test_render_writes_the_playbook_keys_only_when_non_empty():
    base = {"id": "T-1", "title": "t", "description": "d"}
    bare = document.render(base)
    empty = document.render({**base, "playbooks": {}, "playbooks_changed": {}})
    assert "playbooks" not in bare
    assert empty == bare


def test_the_playbook_keys_round_trip():
    state = {
        "id": "T-1",
        "title": "t",
        "description": "d",
        "playbooks": {"developer": "abc123"},
        "playbooks_changed": {"developer": "def456"},
    }
    parsed = document.parse(document.render(state))
    assert parsed["playbooks"] == {"developer": "abc123"}
    assert parsed["playbooks_changed"] == {"developer": "def456"}


def test_an_old_document_without_the_playbook_keys_reads_as_empty():
    parsed = document.parse(document.render({"id": "T-1", "title": "t", "description": "d"}))
    assert parsed.get("playbooks", {}) == {}
    assert parsed.get("playbooks_changed", {}) == {}


def test_render_writes_decided_only_when_it_is_true():
    base = {"id": "T-1", "title": "t", "description": "d"}
    bare = document.render(base)
    assert "decided" not in bare
    assert document.render({**base, "decided": False}) == bare
    assert "\ndecided: true\n" in document.render({**base, "decided": True})


def test_decided_round_trips_and_gives_a_one_round_cap():
    state = {"id": "T-1", "title": "t", "description": "## Decided\n- a\n", "decided": True}
    rendered = document.render(state)
    parsed = document.parse(rendered)
    assert parsed["decided"] is True
    assert rules.interview_cap(parsed, roles.INTERVIEW_SOLUTION, 4) == 1
    # What a document records of the request is the demoted heading, readable at level 3.
    assert rules.decided(parsed["description"], level=3)


def test_a_document_without_the_key_parses_without_it_and_keeps_the_configured_cap():
    # The shape of a task that entered before this change, or ran with the cap off:
    # the heading is there, the key is not.
    state = {"id": "T-1", "title": "t", "description": "## Decided\n- a\n"}
    parsed = document.parse(document.render(state))
    assert "decided" not in parsed
    assert rules.decided(parsed["description"], level=3)
    assert rules.interview_cap(parsed, roles.INTERVIEW_SOLUTION, 4) == 4


def test_an_approval_settlement_survives_the_document_and_keeps_the_row_fixed():
    """GH-201: `approval_settled` is a `TaskState` field, so it is restored through
    `STATE_FIELDS`, and the fold over what was read back still closes the row."""
    records = rules.finding_records(
        "api",
        1,
        [
            {
                "location": "x.py:1",
                "claim": "double count",
                "evidence": "$ pytest\nF",
                "severity": "blocking",
                "scope": "subtask",
                "category": "spec-behaviour",
            }
        ],
    )
    state = {
        "id": "T-1",
        "title": "t",
        "description": "d",
        "findings": records,
        "approval_settled": [
            {"subtask": "api", "location": "x.py:1", "claim": "double count", "version": 2}
        ],
    }
    assert "approval_settled" in resume.STATE_FIELDS
    back = {
        k: v for k, v in document.parse(document.render(state)).items() if k in resume.STATE_FIELDS
    }
    assert back["approval_settled"] == state["approval_settled"]
    assert [row["status"] for row in rules.findings_rows(back)] == ["fixed"]
    assert rules.open_findings(back) == []


def test_a_state_without_a_settlement_renders_no_key_for_it():
    """Written only when non-empty: a document without it is byte-identical to one written
    before GH-201, whether the key is absent or empty."""
    state = {"id": "T-1", "title": "t", "description": "d"}
    plain = document.render(state)
    assert "approval_settled" not in plain
    assert document.render({**state, "approval_settled": []}) == plain
    assert "approval_settled" not in document.parse(plain)


def test_replaced_remote_tip_round_trips_and_is_absent_when_unset():
    """GH-204: the sha a replace overwrote is a `TaskState` field, so a resume restores
    it through `STATE_FIELDS`; a document without one is byte-identical to today's."""
    base = {"id": "T-1", "title": "t", "description": "d"}
    bare = document.render(base)
    assert "replaced_remote_tip" not in bare
    assert document.render({**base, "replaced_remote_tip": None}) == bare
    parsed = document.parse(document.render({**base, "replaced_remote_tip": "abc123"}))
    assert parsed["replaced_remote_tip"] == "abc123"
    assert "replaced_remote_tip" in resume.STATE_FIELDS
    assert "replaced_remote_tip" not in document.parse(bare)


_LANDED = [{"head": "a" * 40, "step": "fix", "refusal": "open_findings_blocking", "at": "t"}]


def _bare(**more):
    return {"id": "T-1", "title": "t", "description": "d", "sections": {}, **more}


def test_a_document_without_the_landing_keys_renders_byte_identical():
    assert document.render(_bare()) == document.render(
        _bare(landing=[], auto_merge_guarded=[], landing_restarts=0, landing_cost_carried=0.0)
    )
    assert "landing" not in document.render(_bare())


def test_the_landing_keys_render_and_parse_back_under_their_own_names():
    text = document.render(
        _bare(
            landing=_LANDED,
            auto_merge_guarded=[".agentic/stack.yaml"],
            landing_restarts=1,
            landing_cost_carried=2.5,
        )
    )
    state = document.parse(text)
    assert state["landing"] == _LANDED
    assert state["auto_merge_guarded"] == [".agentic/stack.yaml"]
    assert (state["landing_restarts"], state["landing_cost_carried"]) == (1, 2.5)


def test_record_closure_writes_a_list_on_one_line_and_replaces_it_in_place():
    raw = document.render(_bare())
    once = document.record_closure(raw, {"landing": _LANDED})
    twice = document.record_closure(once, {"landing": [*_LANDED, {**_LANDED[0], "step": "rerun"}]})
    assert document.parse(once)["landing"] == _LANDED
    assert [e["step"] for e in document.parse(twice)["landing"]] == ["fix", "rerun"]
    assert twice.count("\nlanding:") == 1


def test_record_closure_still_refuses_to_overwrite_a_block_key_with_a_list():
    raw = document.render(_bare(changes_requested={"PM→Product Analyst": 1}))
    with pytest.raises(ValueError, match="returns"):
        document.record_closure(raw, {"returns": ["x"]})


def _lines_but(text, key):
    return [ln for ln in text.split("\n") if not ln.startswith(f"{key}:")]


def test_render_writes_landing_as_one_flow_line_that_record_closure_replaces():
    """GH-242: `render` and `record_closure` write `landing` in one shape, so the one
    writes what the other can replace."""
    longer = [*_LANDED, {**_LANDED[0], "step": "rerun", "cost_base": 1.5}]
    raw = document.render(_bare(landing=_LANDED))
    assert [ln for ln in raw.split("\n") if ln.startswith("landing:")] == [
        document._scalar_line("landing", _LANDED)
    ]
    after = document.record_closure(raw, {"landing": longer})
    assert document.parse(after)["landing"] == longer
    assert _lines_but(after, "landing") == _lines_but(raw, "landing")
    assert after.count("\nlanding:") == 1


_BLOCK_LANDING = (
    "landing:\n"
    f"- head: {'e6a9fbde' + '0' * 32}\n"
    "  step: re_review\n"
    "  refusal: head_not_reviewed\n"
    "  at: '2026-10-14T12:23:27+00:00'\n"
    "  cost_base: 27.9541\n"
)
_BODY_LOOKALIKES = "intro\n\n- landing: a bullet\n\n    indented: code\nlanding: a body line\n"


@pytest.mark.parametrize(
    ("anchor", "injected", "next_line"),
    [
        ("\nsubtasks:", "\n{block}subtasks:", "subtasks:"),
        ("\nruns:", "\n{block}runs:", "runs:"),
        ("\n---\n", "\n{block}---\n", "---"),
    ],
    ids=["before_subtasks", "before_runs", "last_frontmatter_key"],
)
def test_a_block_landing_in_the_gh_227_shape_is_replaced_by_one_flow_line(
    anchor, injected, next_line
):
    run = {"role": "PjM", "section": "PjM", "version": 1, "session_id": "", "model": "m"}
    run.update(cost_usd=0.1, turns=1)
    failure = {"role": "PjM", "cost_usd": 0.1, "reason": "x"}
    sections = {"PM": _BODY_LOOKALIKES}
    rendered = document.render(_bare(runs=[run], failures=[failure], sections=sections))
    assert "\nlanding:" not in rendered.split("\n---\n")[0]
    raw = rendered.replace(anchor, injected.format(block=_BLOCK_LANDING), 1)
    assert raw.count(_BLOCK_LANDING) == 1
    after_block = raw.split(_BLOCK_LANDING)[1].split("\n")[0]
    assert after_block.startswith(next_line)
    block = document.parse(raw)["landing"]
    assert block[0]["step"] == "re_review" and block[0]["cost_base"] == 27.9541
    marked = [{**block[0], "resume_spawns": 1}]

    after = document.record_closure(raw, {"landing": marked})

    flow = document._scalar_line("landing", marked)
    assert after == raw.replace(_BLOCK_LANDING, flow + "\n")
    frontmatter = after.split("\n---\n")[0].split("\n")
    landing_lines = [ln for ln in frontmatter if ln.startswith("landing:")]
    assert len(landing_lines) == 1
    assert yaml.safe_load(landing_lines[0]) == {"landing": marked}
    assert document.parse(after)["landing"] == marked


def test_a_flow_and_a_block_landing_parse_to_the_same_list():
    flow = document.render(_bare(landing=_LANDED))
    block = flow.replace(
        document._scalar_line("landing", _LANDED),
        "landing:\n- {head: " + "a" * 40 + ", step: fix, refusal: open_findings_blocking, at: t}",
    )
    assert block != flow
    assert document.parse(block)["landing"] == document.parse(flow)["landing"] == _LANDED


@pytest.mark.parametrize("key", ["runs", "failures"])
def test_record_closure_still_refuses_to_replace_the_runs_and_failures_blocks(key):
    run = {"role": "PjM", "section": "PjM", "version": 1, "session_id": "", "model": "m"}
    run.update(cost_usd=0.1, turns=1)
    failure = {"role": "PjM", "cost_usd": 0.1, "reason": "x"}
    raw = document.render(_bare(runs=[run], failures=[failure]))
    assert f"\n{key}:\n- " in raw
    with pytest.raises(ValueError, match=key):
        document.record_closure(raw, {key: [{"x": 1}]})


def test_reviewed_head_carried_from_renders_and_parses_back_on_its_subtask():
    unit = {
        "id": "only",
        "status": "approved",
        "reviewed_head": "bbb",
        "reviewed_head_carried_from": "aaa",
    }
    state = document.parse(document.render(_bare(subtasks={"only": unit})))
    assert state["subtasks"]["only"]["reviewed_head_carried_from"] == "aaa"
    plain = dict(unit)
    del plain["reviewed_head_carried_from"]
    without = document.render(_bare(subtasks={"only": plain}))
    assert "reviewed_head_carried_from" not in without


def _one_flow_line(text, key):
    """The frontmatter line of `key`, after asserting there is exactly one, that it holds
    no newline and that it is in flow shape (`key: [` or `key: {`)."""
    frontmatter = text.split("\n---\n", 1)[0]
    found = [ln for ln in frontmatter.split("\n") if ln.startswith(f"{key}:")]
    assert len(found) == 1, found
    (line,) = found
    assert "\n" not in line
    assert line.startswith((f"{key}: [", f"{key}: {{")), line
    return line


def _assert_roundtrip_and_replace(key, value, other):
    """First write onto a document without `key`, then a replace with a value of a
    different length: the parsed value, the one flow line and every other line."""
    raw = document.render(_bare())
    assert not any(ln.startswith(f"{key}:") for ln in raw.split("\n"))
    once = document.record_closure(raw, {key: value})
    assert document.parse(once)[key] == value
    _one_flow_line(once, key)
    assert _lines_but(once, key) == _lines_but(raw, key)
    twice = document.record_closure(once, {key: other})
    assert len(repr(other)) != len(repr(value))
    assert document.parse(twice)[key] == other
    _one_flow_line(twice, key)
    assert _lines_but(twice, key) == _lines_but(raw, key)


_NEWLINE_DEFECT = (
    "production defect in document._flow_line: the input ['first\\nsecond'] is written as "
    "three lines, `auto_merge_guarded: ['first`, an empty one and `    second']` (yaml folds "
    "a plain flow scalar holding a newline), so the frontmatter is not one line per key"
)


@pytest.mark.parametrize(
    ("value", "other"),
    [
        pytest.param([], ["x"], id="empty"),
        pytest.param(["only"], ["only", "two"], id="one_item"),
        pytest.param(
            ["a, b", "k: v", "it's", 'say "hi"', "- dash", "# not a comment", "]}", "{["],
            ["a, b"],
            id="yaml_punctuation",
        ),
        pytest.param(["año → mañana"], ["año", "→"], id="non_ascii"),
        pytest.param(
            ["first\nsecond"],
            ["first\nsecond", "third"],
            id="embedded_newline",
            marks=pytest.mark.xfail(strict=True, reason=_NEWLINE_DEFECT),
        ),
        pytest.param(["col\tcol"], [], id="tab"),
        pytest.param(["\x1b[31mred\x1b[0m"], ["\x1b[31mred\x1b[0m", "plain"], id="escape_sequence"),
        pytest.param(["x" * 5000], ["x" * 5000, "y" * 4000], id="five_thousand_characters"),
    ],
)
def test_record_closure_round_trips_a_list_of_strings_on_one_flow_line(value, other):
    _assert_roundtrip_and_replace("auto_merge_guarded", value, other)


def test_one_flow_line_rejects_a_block_a_scalar_a_duplicate_and_a_missing_key():
    """The helper the round-trip tests lean on must refuse the shapes it exists to catch."""
    for text in (
        "k:\n- a\n- b\n---\nbody",
        "k: plain\n---\nbody",
        "k: [a]\nk: [b]\n---\nbody",
        "id: 1\n---\nbody",
    ):
        with pytest.raises(AssertionError):
            _one_flow_line(text, "k")
    assert _one_flow_line("id: 1\nk: {a: 1}\n---\nbody", "k") == "k: {a: 1}"


def _failing(output):
    return {"name": "tests", "command": "pytest", "passed": False, "output": output}


def _merge_checks(output, *, duration_s):
    return presubmit.merge_checks_record(
        head="a" * 40,
        master="b" * 40,
        duration_s=duration_s,
        declared={"tests": "pytest"},
        results=[_failing(output)],
        witness=None,
    )


def test_record_closure_round_trips_a_merge_checks_record_on_one_flow_line():
    long_line = "E   " + "assert " * 60 + "]} {["
    noisy = f"\x1b[31mFAILED\x1b[0m\tx ]}} {{[\n{long_line}\n" + "\n".join(
        f"l{i}" for i in range(5)
    )
    # `merge_checks_record` builds the whole record from a `CheckResult`; the tail is its own.
    record = _merge_checks(noisy, duration_s=1.5)
    stored = record["checks"][0]["tail"]
    assert max(len(ln) for ln in stored) >= 81
    assert all("\x1b" not in ln and "\t" not in ln for ln in stored)
    huge = _merge_checks("z" * (presubmit.MERGE_TAIL_CHARS * 2), duration_s=2.25)
    assert len(huge["checks"][0]["tail"][0]) == presubmit.MERGE_TAIL_CHARS
    other = _merge_checks("short", duration_s=0.5)
    _assert_roundtrip_and_replace("merge_checks", record, other)
    _assert_roundtrip_and_replace("merge_checks", other, huge)


def test_record_closure_round_trips_a_worktree_release_lapse_on_one_flow_line():
    first = {"at": "2026-11-15T10:00:00+00:00", "cause": "git_failed"}
    second = {"at": "2026-11-15T10:00:01+00:00", "cause": "os_error", "x": "y" * 40}
    _assert_roundtrip_and_replace("worktree_release_lapse", first, second)
    # the rejected input: a key outside RECORD_KEYS is not replaced over a block value
    block = document.render(_bare()).replace(
        "\n---\n", "\nworktree_release_lapse:\n  at: x\n---\n", 1
    )
    assert "worktree_release_lapse" in document.RECORD_KEYS
    assert (
        document.parse(document.record_closure(block, {"worktree_release_lapse": first}))[
            "worktree_release_lapse"
        ]
        == first
    )


def test_record_closure_round_trips_a_full_checks_record_run_on_ci_and_one_run_locally():
    """GH-376: `ran_on`, `ci_fallback` and a job's `link` survive the flow line."""
    ci_run = {
        "version": 1,
        "head": "a" * 40,
        "passed": False,
        "duration_s": 61.5,
        "declared": {"name": "ci"},
        "results": [
            {"name": "unit", "passed": True},
            {"name": "web", "passed": False, "link": "https://github.com/o/r/actions/runs/7"},
        ],
        "witness": None,
        "ran_on": "ci",
        "failed_step": "web",
    }
    local = {
        "version": 2,
        "head": "b" * 40,
        "passed": True,
        "duration_s": 3.0,
        "declared": {"tests": "pytest"},
        "results": [{"name": "tests", "passed": True}],
        "witness": None,
        "ran_on": "local",
        "ci_fallback": "no_run",
    }
    _assert_roundtrip_and_replace("full_checks", ci_run, local)
    _assert_roundtrip_and_replace("full_checks", local, ci_run)


def _top_key(line: str) -> str | None:
    """The top-level key a frontmatter line opens, `None` for a continuation (an indented line,
    a column-0 `- ` item of an indentless sequence, or a blank line inside a quoted scalar)."""
    if line == "" or line[:1] in (" ", "\t") or line.startswith("-"):
        return None
    return line.split(":", 1)[0]


def _key_lines(text: str, key: str) -> list[str]:
    """The raw frontmatter lines of `key`: its own line and every continuation after it."""
    lines = text.split("\n---\n")[0].split("\n")[1:]
    found: list[str] = []
    inside = False
    for line in lines:
        if (opened := _top_key(line)) is not None:
            inside = opened == key
        if inside:
            found.append(line)
    return found


def _keys(text: str) -> list[str]:
    lines = text.split("\n---\n")[0].split("\n")[1:]
    return [k for line in lines if (k := _top_key(line)) is not None]


def test_the_real_stranded_text_has_the_shape_the_migration_was_written_for():
    doc = document.parse(GH150_STRANDED)

    assert landing_rules.stranded_diagnose(doc, False) is True
    assert isinstance(doc["escalated"], str) and doc["escalated"]
    assert len(_key_lines(GH150_STRANDED, "escalated")) > 1
    assert _key_lines(GH150_STRANDED, "pause_log")[0] == "pause_log:"
    assert _key_lines(GH150_STRANDED, "failures")[0] == "failures:"
    log = doc["pause_log"]
    assert sum(1 for e in log if e["kind"] == "resumed") >= 2
    closing = log[max(i for i, e in enumerate(log) if e["kind"] == "resumed") + 1 :]
    assert closing[:-1] and all(
        e["kind"] == "failure"
        and e["section"] == "Landing Diagnoser"
        and e["value"] in rules.EXTERNAL_REASONS
        for e in closing[:-1]
    )
    assert closing[-1] == {"kind": "escalation", "value": "failure"}


def test_migration_written_through_record_closure_on_the_real_text_frees_it_and_nothing_else():
    values = landing_rules.migration(document.parse(GH150_STRANDED), at="2026-10-15T12:00:00+00:00")

    out = document.record_closure(GH150_STRANDED, values)

    for key in _keys(GH150_STRANDED):
        if key not in values:
            assert _key_lines(out, key) == _key_lines(GH150_STRANDED, key), key
    assert {"failures", "cost_usd", "title", "current_role", "subtasks", "pull_request"} <= set(
        _keys(out)
    ) - set(values)
    parsed = document.parse(out)
    for key, value in values.items():
        assert parsed[key] == value, key
    for key in values.keys() & document.RECORD_KEYS:
        assert len(_key_lines(out, key)) == 1, key
    # `resumed_status` of the fixture's own `subtasks` (approved) and `pull_request` (set).
    assert parsed["status"] == "ready_for_review"
    assert document.record_closure(out, values) == out
    assert landing_rules.stranded_diagnose(parsed, False) is False


def test_record_closure_clears_the_real_wrapped_escalation_and_replaces_the_pause_log_whole():
    """GH-257: freeing a stranded diagnose rewrites the keys a block or a wrapped line holds,
    and only them: everything else stays byte for byte."""
    before = document.parse(GH150_STRANDED)
    log = [*before["pause_log"], {"kind": "resumed"}]

    closed = document.record_closure(
        GH150_STRANDED,
        {
            "escalated": None,
            "escalation_class": None,
            "status": "ready_for_review",
            "pause_log": log,
        },
    )

    parsed = document.parse(closed)
    assert parsed["escalated"] is None and parsed["escalation_class"] is None
    assert parsed["pause_log"] == log
    assert parsed["cost_usd"] == before["cost_usd"]
    assert closed.count("\n") < GH150_STRANDED.count("\n")
    assert len(_key_lines(GH150_STRANDED, "escalated")) == 3
    assert _key_lines(closed, "escalated") == ["escalated: null"]


def test_record_closure_still_refuses_to_replace_a_wrapped_value_of_any_other_key():
    """The block `failures:` of the real text is the rejected input: only the record keys are
    rewritten whole."""
    with pytest.raises(ValueError, match="failures"):
        document.record_closure(GH150_STRANDED, {"failures": []})


def test_a_record_keys_set_without_the_wrapped_and_block_keys_refuses_the_real_text(monkeypatch):
    """The pre-GH-257 `RECORD_KEYS` is the rejected input: the real escalation and pause log
    are then not a single scalar line, and the migration cannot be written."""
    monkeypatch.setattr(document, "RECORD_KEYS", frozenset({"landing"}))
    values = landing_rules.migration(document.parse(GH150_STRANDED), at="2026-10-15T12:00:00+00:00")

    with pytest.raises(ValueError, match="escalated|pause_log"):
        document.record_closure(GH150_STRANDED, values)


def test_a_closed_unsynced_entry_roundtrips_and_leaves_an_old_entry_byte_identical():
    old = _LANDED[0]
    new = {
        "head": "b" * 40,
        "step": "sync_master",
        "upstream": "c" * 40,
        "closed_at": "t2",
        "lacks": "c" * 40,
        "cost_usd": 1.5,
    }
    after = document.render(_bare(landing=[old, new]))
    assert document.parse(after)["landing"] == [old, new]
    assert landing_rules.entry_of(new) == new
    assert document.render(_bare(landing=[old])) == document.render(_bare(landing=[dict(old)]))
    assert document.render(_bare(landing=[old])).count("closed_at") == 0


_REAPED = [
    {"pid": 7, "command": "uv run scripts/design/sample_app.py", "outcome": "kill"},
    {"pid": 9, "command": "bash /tmp/GH-224-evidence/cap.sh", "outcome": "survived"},
]


def test_a_state_without_reaped_at_cleanup_round_trips_byte_identical():
    """GH-282: the key is optional, so a document that never reaped anything is what it was."""
    bare = document.render(_bare())
    assert "reaped_at_cleanup" not in bare
    assert document.render(_bare(reaped_at_cleanup=[])) == bare
    assert document.render(document.parse(bare) | {"sections": {}}) == bare


def test_reaped_at_cleanup_renders_and_parses_back_equal():
    text = document.render(_bare(reaped_at_cleanup=_REAPED))
    assert document.parse(text)["reaped_at_cleanup"] == _REAPED
    assert document.render(document.parse(text) | {"sections": {}}) == text


_STALL_ROW = {
    "role": "Developer",
    "attempt": 1,
    "error": "stalled: no sign of life for 3000s, last event system",
    "cost_usd": 0.0,
    "session_id": "s-1",
    "reason": "stall",
}


def test_a_stall_failure_row_without_the_stall_key_loads_and_reads_unknown():
    """GH-978: an older row has no record; it loads, and reads as unknown, never as 0."""
    text = document.render(_bare(failures=[_STALL_ROW]))
    (row,) = document.parse(text)["failures"]
    assert row == _STALL_ROW and row.get("stall") is None


def test_a_stall_record_on_a_failure_row_round_trips():
    record = {"seconds": 3000, "last_event": "system", "in_hook": True}
    text = document.render(_bare(failures=[_STALL_ROW | {"stall": record}]))
    (row,) = document.parse(text)["failures"]
    assert row["stall"] == record
    assert type(row["stall"]["seconds"]) is int and row["stall"]["in_hook"] is True


def test_a_state_without_an_estimate_renders_without_the_estimate_keys():
    state = {"id": "T-1", "title": "t", "description": "d"}
    text = document.render(state)
    for key in ("estimate", "estimate_revisions", "proposed_estimate", "actual_files"):
        assert f"\n{key}:" not in text


def test_the_estimate_keys_round_trip_when_the_state_carries_them():
    state = {
        "id": "T-1",
        "title": "t",
        "description": "d",
        "estimate": {"cost_usd": 110.0, "files": 35},
        "estimate_revisions": [{"cost_usd": 150.0, "source": "human"}],
        "proposed_estimate": 180.0,
        "actual_files": 31,
    }
    parsed = document.parse(document.render(state))
    assert parsed["estimate"] == {"cost_usd": 110.0, "files": 35}
    assert parsed["estimate_revisions"] == [{"cost_usd": 150.0, "source": "human"}]
    assert parsed["proposed_estimate"] == 180.0
    assert parsed["actual_files"] == 31


def test_the_size_records_round_trip_through_the_document():
    planned = size_budget.PlanSize(9, 300, 450)
    actual = size_budget.ActualSize(11, 340, 500, 3)
    state = {"id": "T-1", "title": "t", "description": "d"}
    text = document.render({**state, "planned_size": planned, "actual_size": actual})
    assert yaml.safe_load(text.split("---")[1])[size_budget.PLANNED_KEY] == {
        "hand_files": 9,
        "hand_lines": 300,
        "test_lines": 450,
    }
    parsed = document.parse(text)
    assert parsed["planned_size"] == planned
    assert parsed["actual_size"] == actual


def test_a_document_without_size_records_renders_and_parses_without_them():
    state = {"id": "T-1", "title": "t", "description": "d"}
    text = document.render(state)
    for key in (size_budget.PLANNED_KEY, size_budget.ACTUAL_KEY):
        assert f"\n{key}:" not in text
        assert key not in document.parse(text)


def test_a_size_record_that_is_not_whole_is_dropped_on_parse_not_guessed():
    raw = document.render({"id": "T-1", "title": "t", "description": "d"}).replace(
        "\n---\n", "\nplanned_size:\n  hand_files: 3\n---\n", 1
    )
    assert "planned_size" not in document.parse(raw)


_SLICE = {"branch": "agentic/GH-9.slice-1", "units": ["api"], "head": "a" * 40, "pr": "u/pull/5"}


def test_a_document_without_landed_slices_renders_byte_identical():
    assert document.render(_bare()) == document.render(_bare(landed_slices=[]))
    assert "landed_slices" not in document.render(_bare())


def test_landed_slices_render_as_one_flow_line_and_parse_back():
    text = document.render(_bare(landed_slices=[_SLICE]))
    assert [ln for ln in text.split("\n") if ln.startswith("landed_slices:")] == [
        document._scalar_line("landed_slices", [_SLICE])
    ]
    assert document.parse(text)["landed_slices"] == [_SLICE]


def test_landed_slices_written_twice_through_record_closure_replace_in_place():
    raw = document.render(_bare(landed_slices=[_SLICE]))
    second = {**_SLICE, "units": ["db"], "branch": "agentic/GH-9.slice-2"}
    once = document.record_closure(raw, {"landed_slices": [_SLICE, second]})
    twice = document.record_closure(once, {"landed_slices": [_SLICE, second, second]})
    assert document.parse(once)["landed_slices"] == [_SLICE, second]
    assert len(document.parse(twice)["landed_slices"]) == 3
    assert twice.count("\nlanded_slices:") == 1
    assert _lines_but(twice, "landed_slices") == _lines_but(raw, "landed_slices")


# The keys the landing writes through `record_closure` that are not lists: every other key
# of those calls must be in `RECORD_KEYS`, or a second write of its block value raises.
_LANDING_SCALAR_KEYS = frozenset(
    {
        "followups_filed",
        "landing_restarts",
        "landing_cost_carried",
        "landing_queued_at",
        "head_since_at",
        "head_since_head",
        "head_turn_at",
        "head_charged_s",
        "head_seen_at",
        "head_yielded_at",
        "lane_recorded",
    }
)
_APPLICATION = Path(__file__).parents[4] / "agentic/core/process/application"
# A `record_closure` whose values are not a dict literal is checked through the keys its
# producer builds, never skipped: the expression as written -> a sample of what it returns.
_OPAQUE_PATCHES = {
    "landing_rules.migration(document, at=clock())": lambda: landing_rules.migration(
        {"status": "escalated", "pull_request": "u/pull/1", "pause_log": [], "landing": []},
        at="2026-10-15T12:00:00+00:00",
    ),
    "batch_patches[issue]": lambda: dict.fromkeys(landing_batch.BatchPatch.__annotations__),
}


def _keys_written_through_record_closure(source: str) -> set[str]:
    """The keys of the values handed to every `record_closure(task_id, values)` call: a dict
    literal's own keys, a producer's from `_OPAQUE_PATCHES`, and `<unreadable: ...>` for any
    other expression, so a write the guard cannot read fails it instead of passing."""
    keys: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        is_call = isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "record_closure"
        if not (is_call and isinstance(node, ast.Call)):
            continue
        values = node.args[1] if len(node.args) > 1 else node.keywords[0].value
        if isinstance(values, ast.Dict):
            keys.update(
                k.value if isinstance(k, ast.Constant) else f"<unreadable: {ast.unparse(k)}>"
                for k in values.keys
                if k is not None
            )
            continue
        text = ast.unparse(values)
        keys.update(
            _OPAQUE_PATCHES[text]() if text in _OPAQUE_PATCHES else {f"<unreadable: {text}>"}
        )
    return keys


_PRODUCED_SCALARS = frozenset({"status", "escalation_class"})


def _unrecorded(source: str) -> set[str]:
    return (
        _keys_written_through_record_closure(source)
        - _LANDING_SCALAR_KEYS
        - _PRODUCED_SCALARS
        - document.RECORD_KEYS
    )


def test_every_key_the_landing_writes_through_record_closure_is_a_scalar_or_a_record_key():
    found = {
        key
        for path in sorted(_APPLICATION.glob("landing*.py"))
        for key in _unrecorded(path.read_text(encoding="utf-8"))
    }
    assert found == set()


def test_the_guard_rejects_a_list_key_that_is_not_in_record_keys():
    source = 'ports.documents.record_closure(t, {"landing": [1], "new_list": [1]})'
    assert _unrecorded(source) == {"new_list"}
    assert _unrecorded('ports.documents.record_closure(t, {"landed_slices": [1]})') == set()


def test_the_guard_rejects_a_write_whose_values_it_cannot_read():
    assert _unrecorded("ports.documents.record_closure(t, build_patch(raw))") == {
        "<unreadable: build_patch(raw)>"
    }
    assert _unrecorded("ports.documents.record_closure(t, {key: [1]})") == {"<unreadable: key>"}
    assert (
        _unrecorded(
            "ports.documents.record_closure(t, landing_rules.migration(document, at=clock()))"
        )
        == set()
    )


def test_record_closure_refuses_a_list_key_missing_from_record_keys_when_it_is_a_block():
    """The rejected input: a list key outside `RECORD_KEYS` written as a block by the
    document is refused by the surgery, which is what the guard above protects against."""
    raw = document.render(_bare(findings=[{"id": "F1", "text": "x"}]))
    assert "findings" not in document.RECORD_KEYS
    with pytest.raises(ValueError, match="findings"):
        document.record_closure(raw, {"findings": [{"id": "F2"}]})


_CHECKLIST = ["Post the verdict table on #307", "Close the follow-ups that are done"]


def test_a_state_without_a_tracker_checklist_renders_byte_identical():
    """GH-336: the key is written only when non-empty."""
    bare = document.render(_bare())
    assert "tracker_checklist" not in bare
    assert document.render(_bare(tracker_checklist=[])) == bare


def test_the_tracker_checklist_renders_and_parses_back_equal():
    text = document.render(_bare(tracker_checklist=_CHECKLIST))
    assert document.parse(text)["tracker_checklist"] == _CHECKLIST
    assert document.render(document.parse(text) | {"sections": {}}) == text


def test_the_tracker_checklist_record_is_written_only_when_set_and_read_back():
    """GH-336: `tracker_checklist_posted` has the same discipline as the checklist."""
    bare = document.render(_bare())
    assert "tracker_checklist_posted" not in bare
    posted = {"at": "2026-10-24T10:00:00+00:00", "hash": "0123456789ab"}
    text = document.render(_bare(tracker_checklist=_CHECKLIST, tracker_checklist_posted=posted))
    assert document.parse(text)["tracker_checklist_posted"] == posted


def test_a_split_task_writes_and_reads_back_its_checklist_and_record():
    """GH-350: the split saves the composed list, then the record of its post; a resume
    reads both back from the document, equal."""
    parts = [
        {"title": "One", "body": "b", "depends_on": []},
        {"title": "Two", "body": "b", "depends_on": [1]},
    ]
    items = [*_CHECKLIST, "Retitle #77 after the split"]
    posted = {"at": "2026-10-25T10:00:00+00:00", "hash": rules.tracker_hash(items)}
    state = _bare(
        parts=parts,
        split_issues={"1": "https://github.com/o/r/issues/101"},
        status="planned",
    )
    saved = task.apply(state, {"split_issues": {"2": "https://github.com/o/r/issues/102"}})
    saved = task.apply(saved, {"tracker_checklist": items})
    saved = task.apply(saved, {"tracker_checklist_posted": posted})
    parsed = document.parse(document.render(saved))
    assert parsed["tracker_checklist"] == items
    assert parsed["tracker_checklist_posted"] == posted
    assert parsed["split_issues"] == saved["split_issues"]


def test_record_closure_replaces_the_tracker_record_the_document_wrote_as_a_block():
    """`render` writes `tracker_checklist_posted` as a block; the poller's closure replaces it
    with the flow line instead of refusing the surgery (GH-336)."""
    raw = document.render(
        _bare(tracker_checklist_posted={"at": "2026-10-24T00:00:00+00:00", "hash": "a" * 12})
    )
    assert "\ntracker_checklist_posted:\n" in raw
    newer = {"at": "2026-10-25T00:00:00+00:00", "hash": "b" * 12}
    once = document.record_closure(raw, {"tracker_checklist_posted": newer})
    assert document.parse(once)["tracker_checklist_posted"] == newer
    assert once.count("\ntracker_checklist_posted:") == 1


def test_the_document_of_a_part_over_the_line_round_trips_fit_question_until_it_is_resumed():
    """A part paused by `rules.part_over_line` writes `fit_question`; the resume writes it
    False, so the next document has no key and waives nothing (GH-592)."""
    base = {"id": "GH-9", "title": "t", "description": "d", "type": "feature", "sections": {}}
    paused = task.apply(
        base, rules.part_over_line("GH-9", ("GH-3", 2, 2), None, at="2026-11-06T12:00:00+00:00")
    )
    parsed = document.parse(document.render(paused))
    assert parsed["fit_question"] is True and "fit_question" in resume.STATE_FIELDS
    assert "fit_question" not in document.parse(document.render(base))
    answered = task.apply(
        paused, rules.resumed(paused, "Narrow it.", at="2026-11-06T12:00:00+00:00")
    )
    text = document.render(answered)
    assert "fit_question" not in text and "fit_waived" not in text


_PLAN_SETTLED = [
    {
        "location": "PM: final validation",
        "claim": "Nueva venta is 1037px wide",
        "version": 2,
        "by": "approved",
    }
]


def test_a_plan_settlement_survives_the_document_and_keeps_the_row_fixed():
    """GH-374: `plan_settled` is a `TaskState` field, restored through `STATE_FIELDS`, and the
    fold over what was read back still closes the PM row it settled."""
    records = [
        {
            "subtask": "api",
            "version": 1,
            "location": "PM: final validation",
            "claim": "Nueva venta is 1037px wide",
            "severity": "blocking",
            "scope": "plan",
            "category": "spec-behaviour",
            "status": "open",
        }
    ]
    state = {
        "id": "T-1",
        "title": "t",
        "description": "d",
        "findings": records,
        "plan_settled": _PLAN_SETTLED,
    }
    assert "plan_settled" in resume.STATE_FIELDS
    back = resume.state_from(document.parse(document.render(state)))
    assert back["plan_settled"] == _PLAN_SETTLED
    assert [row["status"] for row in rules.findings_rows(back)] == ["fixed"]
    assert rules.open_findings(back) == []


def test_a_state_without_plan_settled_renders_no_key_for_it():
    """Written only when non-empty: a document without it is byte-identical to one written
    before GH-374, whether the key is absent or empty."""
    state = {"id": "T-1", "title": "t", "description": "d"}
    plain = document.render(state)
    assert "plan_settled" not in plain
    assert document.render({**state, "plan_settled": []}) == plain
    assert "plan_settled" not in document.parse(plain)


def test_record_closure_round_trips_a_full_checks_record_judged_by_a_dispatched_run():
    """GH-462: `ran_on: ci_dispatch` and the dispatched `run_id` survive the flow line."""
    dispatched = {
        "version": 3,
        "head": "c" * 40,
        "passed": True,
        "duration_s": 240.0,
        "declared": {"check": "ci"},
        "results": [{"name": "check", "passed": True}],
        "witness": None,
        "ran_on": "ci_dispatch",
        "run_id": 123456789,
    }
    local = {
        "version": 4,
        "head": "d" * 40,
        "passed": True,
        "duration_s": 3.0,
        "declared": {"tests": "pytest"},
        "results": [{"name": "tests", "passed": True}],
        "witness": None,
        "ran_on": "local",
        "ci_fallback": "untrusted",
    }
    _assert_roundtrip_and_replace("full_checks", dispatched, local)
    _assert_roundtrip_and_replace("full_checks", local, dispatched)


def test_a_merge_ci_record_is_one_flow_line_written_by_record_closure_and_by_render():
    """GH-463: the merge gate's fresh-run pairs are replaced whole by a merge child with no
    state owner, and a later `render` of the state keeps them as the same one flow line."""
    pair = {
        "head": "a" * 40,
        "master": "b" * 40,
        "tested": "c" * 40,
        "mode": "push",
        "published_at": "2026-11-03T10:00:00+00:00",
        "republished": False,
        "superseded": [],
    }
    decided = {**pair, "outcome": "green", "run_id": "42", "superseded": ["d" * 40]}
    _assert_roundtrip_and_replace("merge_ci", [pair], [decided, {**pair, "master": "e" * 40}])
    state = {"id": "T-1", "title": "t", "description": "d", "merge_ci": [pair]}
    rendered = document.render(state)
    _one_flow_line(rendered, "merge_ci")
    assert document.parse(rendered)["merge_ci"] == [pair]
    assert "merge_ci" not in document.render({**state, "merge_ci": []})


_SPECULATION = {"head": "a" * 40, "pushed_at": "2026-11-03T12:00:00+00:00"}


def _speculative_state(**extra):
    return {"id": "T-9", "title": "Speculate", "description": "d", "sections": {}, **extra}


def test_ci_speculation_roundtrips_through_the_frontmatter():
    text = document.render(_speculative_state(ci_speculation=_SPECULATION))
    assert document.parse(text)["ci_speculation"] == _SPECULATION


def test_full_checks_speculative_roundtrips_inside_the_record():
    record = {
        "version": 1,
        "head": "a" * 40,
        "passed": True,
        "duration_s": 3.0,
        "declared": {"tests": "pytest"},
        "results": [],
        "witness": None,
        "ran_on": "ci",
        "speculative": True,
    }
    parsed = document.parse(document.render(_speculative_state(full_checks=record)))
    assert parsed["full_checks"] == record


@pytest.mark.parametrize("value", [None, {}])
def test_a_document_without_ci_speculation_is_as_before(value):
    plain = document.render(_speculative_state())
    absent = document.render(_speculative_state(ci_speculation=value))
    assert absent == plain
    assert "ci_speculation" not in plain
    assert "ci_speculation" not in document.parse(plain)


def test_ci_speculation_is_not_the_deliverys_anchor():
    parsed = document.parse(document.render(_speculative_state(ci_speculation=_SPECULATION)))
    assert "pushed_head" not in parsed
    assert "pushed_at" not in parsed


def test_record_closure_round_trips_a_merge_conflict_record_and_render_keeps_it():
    """GH-492: the one-row conflict record is a flow line `record_closure` replaces whole."""
    first = {"head": "a" * 40, "master": "b" * 40, "at": "2026-11-04T12:20:00Z"}
    second = {"head": "c" * 40, "master": "b" * 40, "at": "2026-11-04T12:21:30.123456Z"}
    _assert_roundtrip_and_replace("merge_conflict", first, second)
    assert (
        document.parse(document.render({**_bare(), "merge_conflict": first}))["merge_conflict"]
        == first
    )
    assert "merge_conflict" not in document.parse(document.render(_bare()))


PLAN_ROUTE = {
    "pre_estimate_usd": 12.5,
    "files": 4,
    "threshold_usd": 55.0,
    "route": "critic",
    "misrouted": False,
    "critic": "ran",
}


def test_a_document_without_plan_route_renders_byte_identically_to_the_golden():
    assert document.render(golden_state(plan_route={})) == GOLDEN_WITHOUT_ASSIGNMENT


def test_plan_route_round_trips_through_the_frontmatter():
    rendered = document.render(golden_state(plan_route=PLAN_ROUTE))
    assert "\nplan_route:" in rendered
    assert document.parse(rendered)["plan_route"] == PLAN_ROUTE
    assert "plan_route" not in document.parse(document.render(golden_state()))


def test_plan_route_keeps_a_sizer_that_failed_as_null():
    failed = {**PLAN_ROUTE, "pre_estimate_usd": None, "files": None, "route": "interview"}
    read = document.parse(document.render(golden_state(plan_route=failed)))["plan_route"]
    assert read["pre_estimate_usd"] is None and read["files"] is None


def test_a_document_without_the_new_instant_keys_round_trips_unchanged():
    state = {
        "id": "T-1",
        "title": "Export report",
        "description": "Users want CSV.",
        "type": "feature",
        "status": "waiting_on_human",
        "pause_log": [
            {"kind": "failure", "value": "sdk", "section": "Developer: api"},
            {"kind": "escalation", "value": "failure"},
            {"kind": "resumed"},
        ],
        "failures": [{"role": "Developer", "attempt": 1, "error": "x", "cost_usd": 0.1}],
    }
    text = document.render(state)
    assert document.render(document.parse(text)) == text
    parsed = document.parse(text)
    assert parsed["pause_log"] == state["pause_log"]
    assert "at" not in parsed["pause_log"][0] and "started_at" not in parsed["failures"][0]


def test_instants_and_a_ci_entry_without_jobs_round_trip_unchanged():
    ci = {
        "pushed_at": "2026-11-06T09:00:00+00:00",
        "node_started_at": "2026-11-06T09:01:00+00:00",
        "run_started_at": None,
        "run_ended_at": None,
        "verdict": "no_verdict",
    }
    state = {
        "id": "T-1",
        "title": "Export report",
        "description": "Users want CSV.",
        "type": "feature",
        "status": "waiting_on_human",
        "pause_log": [
            {"kind": "escalation", "value": "ci", "at": "2026-11-06T10:00:00+00:00", "ci": ci},
            {"kind": "resumed", "at": "2026-11-06T11:00:00+00:00"},
        ],
        "failures": [
            {
                "role": "Developer",
                "attempt": 1,
                "error": "x",
                "cost_usd": 0.1,
                "started_at": "2026-11-06T09:00:00+00:00",
                "ended_at": "2026-11-06T09:05:00+00:00",
            }
        ],
    }
    text = document.render(state)
    parsed = document.parse(text)
    assert parsed["pause_log"] == state["pause_log"]
    assert parsed["failures"] == state["failures"]
    assert document.render(parsed) == text


def test_declared_usd_round_trips_and_is_absent_when_the_estimate_was_not_raised():
    raised = {"cost_usd": 16.0, "declared_usd": 6.0, "files": 3}
    assert document.parse(document.render(golden_state(estimate=raised)))["estimate"] == raised
    plain = document.parse(document.render(golden_state(estimate={"cost_usd": 6.0, "files": 3})))
    assert "declared_usd" not in plain["estimate"]


def test_ci_cancel_rerun_roundtrips_through_the_frontmatter_and_is_absent_when_unset():
    # GH-539: `MemoryDocuments` never renders, so only this seam shows the key is serialised.
    rerun = {"head": "a" * 40, "run_id": "7", "rerun_at": "2026-11-07T17:00:00+00:00"}
    text = document.render(_speculative_state(ci_cancel_rerun=rerun))
    assert document.parse(text)["ci_cancel_rerun"] == rerun
    assert "ci_cancel_rerun" not in document.render(_speculative_state())


def test_required_paths_revisions_round_trip_and_are_omitted_when_absent():
    revision = {"revises": ["a"], "paths": ["b"], "decision": 1, "reason": "q", "at": "t"}
    state = {"id": "T-1", "title": "t", "description": "d", "required_paths": ["a"]}
    assert "required_paths_revisions" not in document.render(state)
    with_revision = {**state, "required_paths_revisions": [revision]}
    assert document.parse(document.render(with_revision))["required_paths_revisions"] == [revision]


def _base_state(**extra):
    return {"id": "T-1", "title": "t", "description": "d", **extra}


@pytest.mark.parametrize(
    "value",
    [
        {"labeled_at": "2026-11-01T10:00:00Z", "merged_at": "2026-11-02T10:00:00Z"},
        {"unknown": "no_merge"},
        {"unknown": "unreadable"},
    ],
)
def test_lead_time_round_trips_through_render_and_record_closure(value):
    rendered = document.render(_base_state(lead_time=value))
    assert document.parse(rendered)["lead_time"] == value
    # render -> parse -> render -> parse is stable
    again = document.render(_base_state(**{"lead_time": document.parse(rendered)["lead_time"]}))
    assert document.parse(again)["lead_time"] == value
    # the same value written by record_closure into a document with no key
    bare = document.render(_base_state())
    closed = document.record_closure(bare, {"lead_time": value})
    assert document.parse(closed)["lead_time"] == value
    assert closed.count("\nlead_time:") == 1


def test_a_document_without_lead_time_renders_byte_identically():
    assert document.render(_base_state()) == document.render(_base_state(lead_time={}))
    assert "lead_time" not in document.render(_base_state())


def test_record_closure_replaces_a_lead_time_written_in_block_style():
    block = (
        "---\nid: T-1\nlead_time:\n  unknown: no_merge\nstatus: x\n---\n\n# t\n\n"
        "## Original request\n\nd\n"
    )
    out = document.record_closure(block, {"lead_time": {"labeled_at": "a", "merged_at": "b"}})
    assert document.parse(out)["lead_time"] == {"labeled_at": "a", "merged_at": "b"}
    assert "unknown" not in out and "status: x" in out


def test_path_routed_is_written_only_when_set_and_parsed_back():
    assert "path_routed" not in document.render(_base_state())
    assert document.parse(document.render(_base_state(path_routed=True)))["path_routed"] is True


# --- GH-621: the head budget's keys -----------------------------------------------------

_HEAD_AT = "2026-11-12T10:00:00+00:00"


def _head_yield(n: int = 0, **over):
    return {"at": _HEAD_AT, "head": f"sha{n}", "reason": "budget_time", **over}


def _head_roundtrip(**head):
    return document.parse(document.render(golden_state(**head)))


def test_the_head_keys_round_trip_as_the_normalized_state():
    head = {
        "head_turn_at": _HEAD_AT,
        "head_charged_s": 90.0,
        "head_seen_at": "2026-11-12T10:05:00+00:00",
        "head_yielded_at": "2026-11-12T10:06:00+00:00",
        "head_yields": [_head_yield(1), _head_yield(2, reason="budget_steps")],
    }
    parsed = _head_roundtrip(**head)
    assert {k: parsed[k] for k in head} == head


def test_a_document_without_head_keys_renders_byte_identically_and_adds_none():
    rendered = document.render(golden_state())
    assert rendered == GOLDEN_WITHOUT_ASSIGNMENT
    assert not any(k.startswith("head_") for k in document.parse(rendered))


def test_zero_charge_and_an_empty_yield_list_survive_and_an_absent_key_stays_absent():
    parsed = _head_roundtrip(head_charged_s=0.0, head_yields=[])
    assert parsed["head_charged_s"] == 0.0
    assert parsed["head_yields"] == []
    assert "head_turn_at" not in parsed


def test_the_charge_is_whole_seconds_on_write_and_on_read():
    assert _head_roundtrip(head_charged_s=12.6)["head_charged_s"] == 13.0
    raw = document.render(golden_state()).replace("\n---\n", "\nhead_charged_s: 12.6\n---\n", 1)
    assert document.parse(raw)["head_charged_s"] == 13.0


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1.0, True, "12"])
def test_a_charge_that_is_not_a_finite_number_of_seconds_reads_back_absent(bad):
    assert "head_charged_s" not in _head_roundtrip(head_charged_s=bad)


@pytest.mark.parametrize("key", ["head_turn_at", "head_seen_at", "head_yielded_at"])
def test_a_head_instant_survives_only_when_aware_and_parsable(key):
    assert _head_roundtrip(**{key: _HEAD_AT})[key] == _HEAD_AT
    assert key not in _head_roundtrip(**{key: "2026-11-12T10:00:00"})
    assert key not in _head_roundtrip(**{key: "not a time"})


def test_twelve_yields_read_back_as_the_last_ten():
    yields = [_head_yield(n) for n in range(12)]
    assert _head_roundtrip(head_yields=yields)["head_yields"] == yields[2:]


@pytest.mark.parametrize("reason", get_args(YieldReason))
def test_every_yield_reason_survives(reason):
    assert _head_roundtrip(head_yields=[_head_yield(reason=reason)])["head_yields"] == [
        _head_yield(reason=reason)
    ]


@pytest.mark.parametrize(
    "bad",
    [
        _head_yield(9, reason="other"),
        _head_yield(9, head=123),
        _head_yield(9, at="2026-11-12T10:00:00"),
    ],
)
def test_a_malformed_yield_is_dropped_and_the_rest_are_kept(bad):
    kept = [_head_yield(1), _head_yield(2)]
    assert _head_roundtrip(head_yields=[kept[0], bad, kept[1]])["head_yields"] == kept


def test_add_head_yield_keeps_the_newest_ten():
    rows: list = []
    for n in range(12):
        rows = task.add_head_yield(rows, _head_yield(n))
    assert [r["head"] for r in rows] == [f"sha{n}" for n in range(2, 12)]


TRACKER_KEYS = {
    "tracker_items": [{"kind": "human", "question": "Ship it?", "recommendation": "Yes, ship."}],
    "tracker_actions_done": {"28383afe2b80": {"at": "2026-11-12T10:00:00+00:00", "url": "u"}},
    "tracker_human": ["28383afe2b80"],
}


def test_the_typed_tracker_keys_round_trip_through_the_document():
    state = {"id": "T-1", "title": "t", "description": "d", **TRACKER_KEYS}
    text = document.render(state)
    parsed = document.parse(text)
    for key, value in TRACKER_KEYS.items():
        assert parsed[key] == value
    assert document.render(parsed) == text


def test_the_owner_decision_marker_round_trips_and_is_absent_when_unset():
    # GH-784: `MemoryDocuments` never renders, so only this seam shows the key is serialised.
    marker = "2026-11-14T10:00:00+00:00"
    state = {"id": "T-1", "title": "t", "description": "d"}
    text = document.render({**state, "owner_decision_unbuilt": marker})
    assert document.parse(text)["owner_decision_unbuilt"] == marker
    assert "owner_decision_unbuilt" not in document.render(state)


def test_a_document_with_an_unknown_tracker_item_kind_fails_to_load_with_the_reason():
    bad = {**TRACKER_KEYS, "tracker_items": [{"kind": "comment", "question": "q"}]}
    text = document.render({"id": "T-1", "title": "t", "description": "d", **bad})
    with pytest.raises(ValueError, match="T-1.*write the item as"):
        document.parse(text, "T-1")


def test_a_document_without_typed_tracker_keys_is_byte_identical_after_a_load():
    raw = (Path(__file__).parent / "fixtures" / "GH-484.yaml").read_text()
    parsed = document.parse(f"---\n{raw}---\n\n# GH-484\n")
    text = document.render(parsed)
    assert "tracker_items" not in text
    assert "tracker_actions_done" not in text
    assert "tracker_human" not in text
    empties = {"tracker_items": [], "tracker_actions_done": {}, "tracker_human": []}
    assert document.render({**parsed, **empties}) == text
    assert document.render(document.parse(text)) == text


def test_head_yields_render_as_one_flow_line_that_record_closure_replaces():
    rendered = document.render(golden_state(head_yields=[_head_yield(1), _head_yield(2)]))
    lines = [line for line in rendered.split("\n") if line.startswith("head_yields:")]
    assert len(lines) == 1
    assert lines[0].startswith("head_yields: [")

    rewritten = document.record_closure(rendered, {"head_yields": [_head_yield(3)]})

    assert document.parse(rewritten)["head_yields"] == [_head_yield(3)]
    assert rewritten.count("head_yields:") == 1


def test_a_flow_line_with_only_invalid_yields_renders_without_the_key_as_a_line():
    rendered = document.render(golden_state(head_yields=[_head_yield(1, reason="nope")]))
    assert document.parse(rendered)["head_yields"] == []


def test_ci_ghost_dispatch_roundtrips_through_the_frontmatter_and_is_absent_when_unset():
    # GH-601: `MemoryDocuments` never renders, so only this seam shows the key is serialised.
    fact = {
        "head": "a" * 40,
        "ghost_run_ids": ["7", "8"],
        "dispatched_at": "2026-11-13T17:00:00+00:00",
        "escalated": False,
    }
    text = document.render(_speculative_state(ci_ghost_dispatch=fact))
    assert document.parse(text)["ci_ghost_dispatch"] == fact
    assert "ci_ghost_dispatch" not in document.render(_speculative_state())


_ESCALATED = {
    "escalated": "Interview stopped: 1 question for you",
    "escalation_class": "questions",
    "questions_for_human": ["Which plan?"],
    "tracker_human": ["0123456789ab"],
}


@pytest.mark.parametrize("state", [{}, _ESCALATED])
def test_a_document_without_assumptions_or_spec_cause_is_byte_identical(state):
    """GH-594: both keys are written only when set, so a document of any task without a spec
    renders and loads back unchanged."""
    text = document.render(_bare(**state))
    assert "assumptions" not in text and "spec_cause" not in text
    assert document.render(_bare(**state, assumptions=[], spec_cause=None)) == text
    loaded = document.parse(text)
    assert "assumptions" not in loaded and "spec_cause" not in loaded
    assert document.render(loaded | {"sections": {}}) == text


def test_assumptions_and_spec_cause_round_trip_through_the_document():
    rows = [
        {"role": "Developer", "text": "The empty state shows no table"},
        {"role": "Tech Lead", "text": "Dates use the local zone"},
    ]
    text = document.render(_bare(**_ESCALATED, assumptions=rows, spec_cause="conflict"))
    loaded = document.parse(text)
    assert loaded["assumptions"] == rows
    assert loaded["spec_cause"] == "conflict"
    assert document.render(loaded | {"sections": {}}) == text


def test_a_hand_edited_document_loads_without_its_bad_assumption_rows():
    """Rejected input: a row the rule refuses is dropped on load, and duplicates by canonical
    text keep the first row."""
    raw = document.render(_bare())
    edited = raw.replace(
        "\n---\n",
        "\nassumptions:\n"
        "- {role: Developer, text: keep me}\n"
        '- {role: Developer, text: "two\\nlines"}\n'
        f"- {{role: Developer, text: {'x' * 241}}}\n"
        "- {role: Tech Lead, text: '  keep   me '}\n"
        "- {role: Developer}\n"
        "- not a row\n"
        "---\n",
        1,
    )
    assert document.parse(edited)["assumptions"] == [{"role": "Developer", "text": "keep me"}]


# --- GH-681 part 2: the fast lane's keys -----------------------------------------------------

_LANE_ADMITTED = {
    "head_issue": 7,
    "pr_head": "a" * 40,
    "master": "b" * 40,
    "at": "2026-11-12T10:00:00+00:00",
}


def _lane_merge(n: int = 1, **over):
    return {
        "issue": n,
        "pr_head": f"{n:040x}",
        "master": "b" * 40,
        "merged_at": "2026-11-12T10:05:00+00:00",
        **over,
    }


def _lane_roundtrip(**lane):
    return document.parse(document.render(golden_state(**lane)))


def test_the_lane_keys_round_trip_as_the_normalized_state():
    lane = {
        "lane_admitted": _LANE_ADMITTED,
        "lane_recorded": "2026-11-12T10:06:00+00:00",
        "lane_merges": [_lane_merge(1), _lane_merge(2)],
    }
    parsed = _lane_roundtrip(**lane)
    assert {k: parsed[k] for k in lane} == lane
    assert _lane_roundtrip(lane_recorded="not_lane")["lane_recorded"] == "not_lane"


def test_a_document_without_lane_keys_renders_byte_identically_and_adds_none():
    rendered = document.render(golden_state())
    assert "lane_" not in rendered
    assert not {"lane_admitted", "lane_recorded", "lane_merges"} & set(document.parse(rendered))


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("lane_admitted", "x"),
        ("lane_admitted", {**_LANE_ADMITTED, "head_issue": True}),
        ("lane_admitted", {**_LANE_ADMITTED, "head_issue": "7"}),
        ("lane_admitted", {**_LANE_ADMITTED, "at": "2026-11-12T10:00:00"}),
        ("lane_admitted", {**_LANE_ADMITTED, "pr_head": 5}),
        ("lane_admitted", {k: v for k, v in _LANE_ADMITTED.items() if k != "master"}),
        ("lane_recorded", "yes"),
        ("lane_recorded", "2026-11-12T10:00:00"),
        ("lane_recorded", 5),
        ("lane_merges", "x"),
        ("lane_merges", [_lane_merge(merged_at="soon")]),
    ],
)
def test_a_malformed_lane_value_is_dropped_without_raising(key, bad):
    assert key not in _lane_roundtrip(**{key: bad})


def test_a_lane_merge_that_is_not_whole_is_dropped_and_the_others_stay():
    kept = [_lane_merge(1), _lane_merge(2)]
    bad = [_lane_merge(3, issue="3"), "x", _lane_merge(4, pr_head="")]
    assert _lane_roundtrip(lane_merges=[kept[0], *bad, kept[1]])["lane_merges"] == kept


def test_lane_merges_keep_the_last_twenty():
    merges = [_lane_merge(n) for n in range(1, 22)]
    assert _lane_roundtrip(lane_merges=merges)["lane_merges"] == merges[1:]


def test_the_lane_keys_render_as_flow_lines_that_record_closure_replaces():
    rendered = document.render(
        golden_state(lane_admitted=_LANE_ADMITTED, lane_merges=[_lane_merge(1)])
    )
    for key in ("lane_admitted", "lane_merges"):
        lines = [line for line in rendered.split("\n") if line.startswith(f"{key}:")]
        assert len(lines) == 1
    rewritten = document.record_closure(
        rendered, {"lane_merges": [_lane_merge(2)], "lane_recorded": "not_lane"}
    )
    parsed = document.parse(rewritten)
    assert parsed["lane_merges"] == [_lane_merge(2)]
    assert parsed["lane_recorded"] == "not_lane"
    assert rewritten.count("lane_merges:") == 1


def test_a_cleared_admission_reads_as_absent():
    rendered = document.render(golden_state(lane_admitted=_LANE_ADMITTED))
    cleared = document.record_closure(rendered, {"lane_admitted": None})
    assert "lane_admitted: null" in cleared
    assert "lane_admitted" not in document.parse(cleared)


_CARVE_OPEN = {
    "data": {"steps": ["b"], "title": "Follow-up", "estimated_cost_usd": 4.5},
    "fit": {"fits": False, "note": "over budget"},
    "at": "2026-11-14T10:00:00+00:00",
}
_CARVE_CLOSED = {
    **_CARVE_OPEN,
    "issue_url": "https://github.com/o/r/issues/731",
    "repointed_at": "2026-11-14T10:01:00+00:00",
    "commented_at": "2026-11-14T10:02:00+00:00",
    "outcome": "applied",
}


@pytest.mark.parametrize(
    "record",
    [
        _CARVE_CLOSED,
        _CARVE_OPEN,
        {**_CARVE_OPEN, "outcome": "refused", "cause": "no_issue"},
        {**_CARVE_OPEN, "labels_unread": True},
    ],
)
def test_the_carve_out_record_round_trips_and_a_second_render_is_identical(record):
    """GH-719: a complete record, a partial one (no outcome, no cause) and a refused one."""
    text = document.render(_bare(carve_out=record))
    parsed = document.parse(text)
    assert parsed["carve_out"] == record
    assert document.render({**_bare(), **parsed, "description": "d"}) == text


def test_a_carve_out_record_with_an_unknown_key_loads_and_loses_it_on_rerender():
    text = document.render(_bare(carve_out=_CARVE_OPEN))
    edited = text.replace("\ncarve_out:\n", "\ncarve_out:\n  future_key: x\n")
    assert "future_key" in edited
    parsed = document.parse(edited)
    assert parsed["carve_out"] == _CARVE_OPEN
    assert "future_key" not in document.render({**_bare(), **parsed})


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("outcome", "applied2"),
        ("cause", "other"),
        ("data", "text"),
        ("fit", ["x"]),
        ("issue_url", 7),
        ("labels_unread", "yes"),
    ],
)
def test_a_malformed_carve_out_record_fails_the_load_naming_the_source(key, value):
    text = document.render(_bare(carve_out={**_CARVE_OPEN, key: value}))
    with pytest.raises(ValueError, match=r"^T-1\.md: carve_out"):
        document.parse(text, "T-1.md")
    with pytest.raises(ValueError, match="carve_out"):
        document.parse(document.render(_bare(carve_out="text")), "T-1.md")


def test_a_state_without_a_carve_out_renders_no_carve_out_key():
    bare = document.render(_bare())
    assert "carve_out" not in bare
    assert document.render(_bare(carve_out={})) == bare
    assert "carve_out" not in document.parse(bare)


def test_plan_due_is_rendered_only_when_true_and_an_old_document_reads_it_false():
    base = {"id": "GH-9", "title": "t", "description": "d", "type": "feature", "sections": {}}
    old = document.render(base)
    assert "plan_due" not in old and "plan_due" not in document.render({**base, "plan_due": False})
    assert document.render(document.parse(old) | {"sections": {}}) == old
    owed = document.render({**base, "plan_due": True})
    assert document.parse(owed)["plan_due"] is True and "plan_due" in resume.STATE_FIELDS
    assert not document.parse(old).get("plan_due")


def _departure_row(number: int, element: str, answer: str | None = None) -> dict[str, object]:
    return {
        "number": number,
        "key": f"design/home.png:{element}",
        "drawing": "design/home.png",
        "element": element,
        "shows": "a blue button: with a colon",
        "would_ship": "a green button",
        "recommendation": "keep the drawing",
        "reason": "approved",
        "raised_by": "developer",
        "raised_at": "2026-11-15T10:00:00Z",
        "answer": (
            None if answer is None else {"verdict": answer, "by": "comment", "at": "2026-11-15"}
        ),
        "fix_passes": 1,
    }


def _departure_base() -> dict[str, object]:
    return {"id": "GH-1", "title": "t", "description": "d", "sections": {}}


def test_a_state_without_departures_writes_the_frontmatter_it_always_did():
    plain = document.render(_departure_base())
    assert "drawing_departures" not in plain
    assert document.render({**_departure_base(), "drawing_departures": []}) == plain


def test_a_document_without_departures_loads_without_the_key():
    assert "drawing_departures" not in document.parse(document.render(_departure_base()))


def test_a_non_empty_departure_record_round_trips_intact():
    rows = [_departure_row(1, "hero", "accept"), _departure_row(2, "footer")]
    parsed = document.parse(document.render({**_departure_base(), "drawing_departures": rows}))
    assert parsed["drawing_departures"] == rows


def _escalation_state(**record: object) -> dict[str, object]:
    return {**_departure_base(), "drawing_escalation": record}


def test_a_state_without_an_escalation_writes_the_frontmatter_it_always_did():
    plain = document.render(_departure_base())
    assert "drawing_escalation" not in plain
    assert document.render({**_departure_base(), "drawing_escalation": {}}) == plain
    assert "drawing_escalation" not in document.parse(plain)


@pytest.mark.parametrize("stage", [None, "plan"])
def test_an_escalation_round_trips_with_and_without_a_plan_stage(stage):
    record = {"round": 2, "numbers": [1, 3], "cause": "drawing_cap"}
    if stage:
        record["stage"] = stage
    text = document.render(_escalation_state(**record))
    parsed = document.parse(text)
    assert parsed["drawing_escalation"] == record
    assert ("stage: plan" in text) is bool(stage)
    assert document.render({**_departure_base(), **parsed}) == text


def test_a_delivery_stage_is_not_written_so_it_reads_back_as_absent():
    record = {"round": 1, "numbers": [1], "cause": "drawing_departure", "stage": "delivery"}
    text = document.render(_escalation_state(**record))
    assert "stage" not in text
    assert "stage" not in document.parse(text)["drawing_escalation"]


@pytest.mark.parametrize(
    "bad",
    [
        {"round": 0, "numbers": [1], "cause": "drawing_departure"},
        {"round": True, "numbers": [1], "cause": "drawing_departure"},
        {"round": 1, "numbers": ["1"], "cause": "drawing_departure"},
        {"round": 1, "numbers": 1, "cause": "drawing_departure"},
        {"round": 1, "numbers": [1], "cause": "other"},
        {"round": 1, "numbers": [1], "cause": "drawing_cap", "stage": "later"},
    ],
)
def test_an_invalid_escalation_record_is_dropped_on_load_and_never_written(bad):
    assert "drawing_escalation" not in document.render(_escalation_state(**bad))
    stored = document.render(_departure_base()).replace(
        "\n---\n", "\ndrawing_escalation: " + str(bad).replace("'", '"') + "\n---\n", 1
    )
    assert "drawing_escalation" in stored
    assert "drawing_escalation" not in document.parse(stored)


_UNVERIFIED_AT = "2026-11-18T10:00:00.001+00:00"
_FULL_ESCALATION = {
    "round": 2,
    "numbers": [1, 3],
    "cause": "drawing_cap",
    "stage": "plan",
    "unverified": ["pantallas/Home.png", ""],
    "unverified_at": _UNVERIFIED_AT,
}


def test_an_escalation_with_unverified_asks_round_trips_intact():
    text = document.render(_escalation_state(**_FULL_ESCALATION))
    parsed = document.parse(text)
    assert parsed["drawing_escalation"] == _FULL_ESCALATION
    assert document.render({**_departure_base(), **parsed}) == text


def test_every_key_of_the_escalation_record_has_a_sample_that_round_trips():
    assert set(_FULL_ESCALATION) == set(DrawingEscalation.__annotations__)
    parsed = document.parse(document.render(_escalation_state(**_FULL_ESCALATION)))
    assert parsed["drawing_escalation"] == _FULL_ESCALATION


@pytest.mark.parametrize(
    ("bad", "dropped"),
    [
        ({"unverified": "x"}, "unverified"),
        ({"unverified": [1]}, "unverified"),
        ({"unverified": ["a.png", 2]}, "unverified"),
        ({"unverified_at": 3}, "unverified_at"),
        ({"unverified_at": ["x"]}, "unverified_at"),
    ],
)
def test_a_malformed_unverified_field_is_dropped_and_the_record_survives(bad, dropped):
    base = {"round": 1, "numbers": [1], "cause": "drawing_departure"}
    assert document.parse(document.render(_escalation_state(**base, **bad)))[
        "drawing_escalation"
    ] == (base)
    stored = document.render(_escalation_state(**base)).replace(
        "\n---\n", "\ndrawing_escalation: " + json.dumps({**base, **bad}) + "\n---\n", 1
    )
    assert dropped in stored
    assert document.parse(stored)["drawing_escalation"] == base


@pytest.mark.parametrize("stage", [None, "plan"])
def test_a_record_without_the_new_fields_rewrites_identically_with_no_such_keys(stage):
    record = {"round": 2, "numbers": [1], "cause": "drawing_departure"}
    if stage:
        record["stage"] = stage
    text = document.render(_escalation_state(**record))
    assert "unverified" not in text
    parsed = document.parse(text)["drawing_escalation"]
    assert parsed == record
    assert document.render({**_departure_base(), "drawing_escalation": parsed}) == text


SPEC_REFUSAL = {"cause": "spec_unreadable", "detail": ["missing", "docs/specs/a.md"]}


def test_a_document_without_spec_refusal_renders_byte_identically_to_the_golden():
    assert document.render(golden_state(spec_refusal=None)) == GOLDEN_WITHOUT_ASSIGNMENT
    assert "spec_refusal" not in document.render(golden_state())


def test_spec_refusal_survives_render_parse_render_byte_for_byte():
    rendered = document.render(golden_state(spec_refusal=SPEC_REFUSAL))
    assert "\nspec_refusal:" in rendered
    parsed = document.parse(rendered)
    assert parsed["spec_refusal"] == SPEC_REFUSAL
    assert document.render({**golden_state(), **parsed}) == rendered


def _section_row(answer=None):
    return {
        "number": 1,
        "key": "design/home.png:hero",
        "drawing": "design/home.png",
        "element": "hero",
        "shows": "blue",
        "would_ship": "green",
        "recommendation": "keep",
        "reason": "approved",
        "raised_by": "developer",
        "raised_at": "T0",
        "answer": answer,
        "fix_passes": 0,
    }


def _plain_state():
    return {"id": "GH-1", "title": "t", "description": "d", "status": "open"}


def test_a_document_without_departure_rows_has_no_drawing_section():
    assert "Drawing departures" not in document.render(_plain_state())


def test_departure_rows_render_a_section_that_parse_drops_and_keeps_the_rows():
    rows = [_section_row({"verdict": "accept", "by": "flag", "at": "T1"})]
    text = document.render({**_plain_state(), "drawing_departures": rows})
    assert "## Drawing departures\n\n- #1 · design/home.png · hero · accept (flag, T1)" in text
    parsed = document.parse(text)
    assert parsed["drawing_departures"] == rows
    assert "Drawing departures" not in parsed["sections"]
    assert document.render({**_plain_state(), **parsed}) == text


def test_a_departure_row_with_a_bad_answer_is_refused_on_load():
    bad = [_section_row({"verdict": "maybe", "by": "flag", "at": "T1"})]
    text = document.render({**_plain_state(), "drawing_departures": bad})
    with pytest.raises(ValueError, match="bad answer"):
        document.parse(text)


# GH-885: `stack_unfetchable` is a record key: one flow line over every shape the key can be in.
_UNFETCHABLE = {"head": "a" * 40, "since": "2026-11-17T09:00:00+00:00"}


def _read_unfetchable(raw: str):
    from agentic.core.process.domain import stacking

    return stacking.parse_unfetchable(document.parse(raw))


def test_record_closure_writes_stack_unfetchable_over_an_absent_key():
    raw = document.render({"id": "T-1", "title": "t", "description": "d", "sections": {}})
    closed = document.record_closure(raw, {"stack_unfetchable": _UNFETCHABLE})
    assert closed.count("stack_unfetchable:") == 1
    assert _read_unfetchable(closed) == _UNFETCHABLE


def test_record_closure_replaces_a_block_style_stack_unfetchable_and_clears_it_with_null():
    base = document.render({"id": "T-1", "title": "t", "description": "d", "sections": {}})
    block = f"stack_unfetchable:\n  head: {'b' * 40}\n  since: '2026-11-16T09:00:00+00:00'\n"
    raw = base.replace("\n---\n", f"\n{block}---\n", 1)
    assert "stack_unfetchable:\n  head:" in raw
    assert _read_unfetchable(raw) == {"head": "b" * 40, "since": "2026-11-16T09:00:00+00:00"}
    written = document.record_closure(raw, {"stack_unfetchable": _UNFETCHABLE})
    assert written.count("stack_unfetchable:") == 1
    assert _read_unfetchable(written) == _UNFETCHABLE
    cleared = document.record_closure(written, {"stack_unfetchable": None})
    assert cleared.count("stack_unfetchable:") == 1
    assert _read_unfetchable(cleared) is None


_SPEC_STATE = {**_base_state(), "spec": {"path": "docs/specs/a.md", "slice": "s"}}


def test_a_document_with_a_spec_records_the_spec_delivery_and_without_one_does_not():
    assert "spec_delivery: true" in document.render(_SPEC_STATE)
    plain = document.render(_base_state())
    assert "spec_delivery" not in plain
    # The same state with the key false or null renders byte-identical to today.
    assert document.render(_base_state(spec_delivery=False)) == plain
    assert document.render(_base_state(spec={})) == plain


def test_the_spec_delivery_record_survives_a_rebuild_without_the_spec():
    # A state that holds the mark and no spec: the spec itself now round-trips
    # (`test_document_state_keys`), so the record is shown alone.
    text = document.render({**_base_state(), "spec_delivery": True})
    rebuilt = resume.state_from(document.parse(text))
    assert rebuilt["spec_delivery"] is True
    assert "spec" not in rebuilt
    # A patch through the reducer of the field cannot take the mark back.
    reducer = get_args(get_type_hints(task.TaskState, include_extras=True)["spec_delivery"])[1]
    assert reducer is task.sticky_true
    kept = {**rebuilt, "spec_delivery": reducer(rebuilt["spec_delivery"], False)}
    again = document.render({**_base_state(), **kept})
    assert "spec_delivery: true" in again
    assert cycle.path_facts(document.parse(again)).spec_delivery is True


def test_a_document_without_the_key_rebuilds_without_it_and_is_no_spec_delivery():
    parsed = document.parse(document.render(_base_state()))
    assert "spec_delivery" not in resume.state_from(parsed)
    assert cycle.path_facts(parsed).spec_delivery is False


def test_the_record_is_read_by_no_decision_and_survives_a_closure():
    assert rules.spec_delivery({"spec_delivery": True}) is False
    text = document.render(_SPEC_STATE)
    closed = document.record_closure(text, {"closed_at": "2026-09-21T10:00:00Z"})
    assert document.parse(closed)["spec_delivery"] is True


_WRITTEN_DRAFT = {"outcome": "written", "path": "docs/specs/2026-11-17-x.md", "sha256": "c" * 64}


def test_the_spec_draft_record_round_trips_and_is_distinct_from_the_spec():
    """GH-594 part 5a: `spec_draft` is written only when set, comes back as it was, and neither
    makes the task a spec delivery nor reads as `spec`."""
    plain = document.render(_base_state())
    assert document.render(_base_state(spec_draft=None)) == plain
    assert "spec_draft" not in plain
    with_commit = {**_WRITTEN_DRAFT, "commit": "d" * 40}
    for record in (with_commit, _WRITTEN_DRAFT, {"outcome": "invalid"}, {"outcome": "absent"}):
        text = document.render(_base_state(spec_draft=record))
        loaded = document.parse(text)
        assert loaded["spec_draft"] == record
        assert "spec" not in loaded and "spec_delivery" not in text
        assert document.render(_base_state(**loaded)) == text


# --- owner-decision groundwork (GH-960) -------------------------------------------------


def _round_trip(state):
    return document.parse(document.render(state))


def test_the_owner_decision_fields_round_trip_and_are_omitted_when_absent():
    base = {"id": "T-1", "title": "t", "description": "d", "type": "feature"}
    with_fields = {
        **base,
        "owner_decision_seen": "2026-11-18T10:00:00Z",
        "owner_decision_route": "pm",
    }
    back = _round_trip(with_fields)
    assert back["owner_decision_seen"] == "2026-11-18T10:00:00Z"
    assert back["owner_decision_route"] == "pm"
    plain = document.render(base)
    assert "owner_decision_seen" not in plain and "owner_decision_route" not in plain


def test_an_absent_task_head_and_empty_subtasks_come_back_as_the_state_without_them():
    base = {"id": "T-1", "title": "t", "description": "d", "type": "feature"}
    assert _round_trip({**base, "task_head": None, "subtasks": {}}) == _round_trip(base)
    assert "task_head" not in document.render({**base, "task_head": None})


def test_a_hand_written_null_task_head_reads_falsy():
    raw = document.render({"id": "T-1", "title": "t", "description": "d", "type": "feature"})
    raw = raw.replace("---\n", "---\ntask_head: null\n", 1)
    assert not document.parse(raw).get("task_head")


def test_an_owner_decision_restart_settled_row_round_trips():
    row = {
        "subtask": "integration",
        "version": 3,
        "outcome": "discarded",
        "reason": "owner_decision",
    }
    state = {
        "id": "T-1",
        "title": "t",
        "description": "d",
        "type": "feature",
        "restart_settled": [row],
    }
    assert _round_trip(state)["restart_settled"] == [row]


def _held() -> dict[str, object]:
    # Two equal rows, never one object twice: yaml would write the second as an anchor.
    return {
        "plan": {
            "estimated_cost_usd": 12.5,
            "summary": "Plan ñandú",
            "drawing_departures": [{"key": "hero", "reason": "añadí un héroe"}],
        },
        "departures": [{"key": "hero", "reason": "añadí un héroe"}],
        "round": 2,
        "estimate": {"cost_usd": 12.5, "files": 3, "declared_usd": 8.25},
    }


def test_a_held_plan_renders_after_the_escalation_and_round_trips():
    state = {
        **_departure_base(),
        "drawing_escalation": {"round": 2, "numbers": [1], "cause": "drawing_departure"},
        "plan_held": _held(),
    }
    text = document.render(state)
    assert text.split("drawing_escalation:\n", 1)[1].split("subtasks: {}", 1)[0] == (
        "  round: 2\n  numbers:\n  - 1\n  cause: drawing_departure\n"
        "plan_held:\n"
        "  plan:\n"
        "    estimated_cost_usd: 12.5\n"
        "    summary: Plan ñandú\n"
        "    drawing_departures:\n"
        "    - key: hero\n"
        "      reason: añadí un héroe\n"
        "  departures:\n"
        "  - key: hero\n"
        "    reason: añadí un héroe\n"
        "  round: 2\n"
        "  estimate:\n"
        "    cost_usd: 12.5\n"
        "    files: 3\n"
        "    declared_usd: 8.25\n"
    )
    parsed = document.parse(text)
    assert parsed["plan_held"] == _held()
    assert document.render({**_departure_base(), **parsed}) == text


@pytest.mark.parametrize("extra", [{}, {"plan_held": None}])
def test_a_state_without_a_held_plan_writes_the_frontmatter_it_always_did(extra):
    text = document.render({**_departure_base(), **extra})
    assert text == document.render(_departure_base())
    assert "plan_held" not in text
    assert "plan_held" not in document.parse(text)


@pytest.mark.parametrize(
    "bad",
    [
        "text",
        {**_held(), "plan": "x"},
        {**_held(), "departures": "x"},
        {**_held(), "departures": ["x"]},
        {**_held(), "round": "2"},
        {**_held(), "round": True},
        {**_held(), "estimate": {"files": 3}},
        {**_held(), "estimate": {"cost_usd": "9", "files": 3}},
        {**_held(), "estimate": 9},
    ],
)
def test_a_malformed_held_plan_loads_as_absent_and_never_raises(bad):
    stored = document.render(_departure_base()).replace(
        "\n---\n", "\nplan_held: " + json.dumps(bad) + "\n---\n", 1
    )
    assert "plan_held" in stored
    assert "plan_held" not in document.parse(stored)


@pytest.mark.parametrize("stored", ["not a list", 7, None, {"rule": "unmapped"}, ["x", 3]])
def test_a_format_issue_value_that_is_not_a_list_of_records_reads_as_none(stored):
    """GH-1011: a hand-edited `format_issue` never fails the load; it reads as no records."""
    assert document.from_frontmatter({"format_issue": stored})["format_issue"] == []


def test_failure_repairs_survive_the_document_round_trip_and_are_counted():
    from agentic.core.measurement.domain import metrics

    repairs = [{"rule": "depends_on_reason_too_long", "field": "parts[1].depends_on_reasons[0]"}]
    failure = {
        "role": "Tech Lead",
        "attempt": 1,
        "error": "structured output invalid: too big",
        "cost_usd": 0.5,
        "session_id": "s",
        "reason": "check",
        "rule": "part_over_budget",
        "field": "parts",
        "repairs": repairs,
    }
    loaded = document.parse(document.render(golden_state(failures=[failure])))

    assert loaded["failures"][0]["repairs"] == repairs
    assert metrics.refusals_by_rule(loaded["failures"], loaded.get("runs", [])) == {
        "depends_on_reason_too_long": {"refused": 0, "repaired": 1},
        "part_over_budget": {"refused": 1, "repaired": 0},
    }


HOLD = {
    "rule": "schema_invalid",
    "cause": "rule_spent",
    "at": "2026-11-21T10:00:00Z",
    "issue_url": "https://example.test/issues/9",
    "noted_at": "2026-11-21T11:00:00Z",
}


def _stored(**extra):
    """The state a document of `golden_state` reads back as, with `extra` written raw."""
    text = document.render(golden_state())
    head, _, rest = text.partition("\n---\n")
    frontmatter = yaml.safe_load(head.removeprefix("---\n"))
    frontmatter.update(extra)
    return document.parse(f"---\n{yaml.safe_dump(frontmatter, sort_keys=False)}---\n{rest}")


def test_format_retakes_and_the_hold_round_trip_through_the_frontmatter():
    state = golden_state(
        format_retakes={"schema_invalid": 2, "part_over_budget": 1}, format_hold=HOLD
    )
    parsed = document.parse(document.render(state))
    assert parsed["format_retakes"] == {"schema_invalid": 2, "part_over_budget": 1}
    assert parsed["format_hold"] == HOLD


def test_format_retakes_render_in_the_declaration_order_of_the_rules():
    state = golden_state(
        format_retakes={"unmapped": 1, "part_over_budget": 2, "parts_when_fits": 1}
    )
    rendered = document.render(state)
    assert rendered.index("  parts_when_fits") < rendered.index("  part_over_budget")
    assert rendered.index("  part_over_budget") < rendered.index("  unmapped")


def test_an_absent_or_none_key_renders_nothing_and_a_legacy_document_is_unchanged():
    legacy = document.render(golden_state())
    assert document.render(golden_state(format_retakes=None, format_hold=None)) == legacy
    assert document.render(golden_state(format_retakes={})) == legacy
    assert "format_" not in legacy
    parsed = document.parse(legacy)
    assert "format_retakes" not in parsed
    assert "format_hold" not in parsed
    assert document.render(parsed | {"id": "GH-9"}) == legacy


RELEASED_URL = "https://github.com/acme/shop/issues/9"
RELEASED_SHA = "c" * 40


def _released(url: str = RELEASED_URL, commit: object = None, at: str = "2026-11-22T10:00:00Z"):
    return {"issue_url": url, "closing_commit": commit, "at": at}


def test_format_released_round_trips_with_a_null_closing_commit_in_order():
    entries = [_released(), _released(commit=RELEASED_SHA, at="2026-11-22T11:00:00Z")]
    text = document.render(golden_state(format_released=entries))
    assert "closing_commit: null" in text
    assert text.index("issue_url") < text.index("closing_commit") < text.index("at: ")
    assert document.parse(text)["format_released"] == entries


@pytest.mark.parametrize(
    "corrupt",
    [
        _released(commit=5),
        _released(commit=""),
        _released(url=""),
        {"issue_url": RELEASED_URL, "closing_commit": None},
        "not a map",
    ],
)
def test_a_corrupt_format_released_entry_is_dropped_between_two_valid_ones(corrupt):
    first, last = _released(), _released(commit=RELEASED_SHA, at="2026-11-22T11:00:00Z")
    parsed = _stored(format_released=[first, corrupt, last])
    assert parsed["format_released"] == [first, last]


@pytest.mark.parametrize("raw", ["x", {"issue_url": RELEASED_URL}, 3, [], ["x"]])
def test_a_format_released_that_is_not_a_list_with_a_whole_entry_reads_as_no_key(raw):
    assert "format_released" not in _stored(format_released=raw)


def test_a_format_released_entry_without_a_closing_commit_key_reads_as_null():
    parsed = _stored(format_released=[{"issue_url": RELEASED_URL, "at": "2026-11-22T10:00:00Z"}])
    assert parsed["format_released"] == [_released()]


def test_no_format_released_leaves_a_document_byte_identical():
    legacy = document.render(golden_state())
    assert document.render(golden_state(format_released=[])) == legacy
    assert document.render(golden_state(format_released=None)) == legacy
    assert "format_released" not in legacy


def test_a_release_saved_and_reloaded_still_blocks_the_same_pair():
    hold = {**HOLD, "issue_url": RELEASED_URL}
    state = golden_state(format_hold=hold, format_retakes={"schema_invalid": 2})
    patch = format_retakes.fixed_release_patch(state, "2026-11-22T10:00:00Z", RELEASED_SHA)
    reloaded = document.parse(document.render(task.apply(state, patch)))
    assert "format_hold" not in reloaded
    assert format_retakes.released_before(reloaded, RELEASED_URL, RELEASED_SHA)
    assert not format_retakes.released_before(reloaded, RELEASED_URL, None)


LEGACY_FAILURE = [
    {"kind": "failure", "value": "schema", "section": "Developer", "at": "2026-11-21T10:00:00Z"},
    {"kind": "escalation", "value": "failure", "at": "2026-11-21T10:00:00Z"},
]


def test_a_legacy_schema_failure_with_no_rule_round_trips_byte_for_byte():
    rendered = document.render(golden_state(pause_log=LEGACY_FAILURE))
    assert "rule" not in rendered
    parsed = document.parse(rendered)
    assert parsed["pause_log"] == LEGACY_FAILURE
    assert document.render(parsed) == rendered


def test_a_rule_on_a_failure_pause_entry_round_trips():
    log = [{**LEGACY_FAILURE[0], "rule": "part_over_budget"}, LEGACY_FAILURE[1]]
    parsed = document.parse(document.render(golden_state(pause_log=log)))
    assert parsed["pause_log"] == log


def test_a_bad_rule_on_a_pause_entry_is_dropped_from_that_entry_only():
    good = {**LEGACY_FAILURE[0], "rule": "unmapped"}
    for bad_rule in ("not_a_rule", 7, None, ["unmapped"]):
        stored = _stored(
            pause_log=[{**LEGACY_FAILURE[0], "rule": bad_rule}, good, LEGACY_FAILURE[1]]
        )
        assert stored["pause_log"] == [LEGACY_FAILURE[0], good, LEGACY_FAILURE[1]]


@pytest.mark.parametrize(
    "stored",
    [
        {"not_a_rule": 1},
        {"unmapped": True},
        {"unmapped": "1"},
        {"unmapped": 1.5},
        {"unmapped": -1},
        {},
        ["unmapped"],
        "unmapped",
        None,
    ],
)
def test_a_malformed_retake_count_is_dropped_and_an_empty_map_reads_as_absent(stored):
    assert "format_retakes" not in _stored(format_retakes=stored)


def test_a_retake_map_keeps_its_good_counts_when_one_is_bad():
    stored = _stored(format_retakes={"unmapped": 1, "bogus": 2, "part_over_budget": -3, "x": True})
    assert stored["format_retakes"] == {"unmapped": 1}
    assert _stored(format_retakes={"unmapped": 0})["format_retakes"] == {"unmapped": 0}


@pytest.mark.parametrize(
    "bad",
    [
        "held",
        ["rule"],
        None,
        {},
        {**HOLD, "rule": "not_a_rule"},
        {**HOLD, "rule": None},
        {**HOLD, "cause": "other"},
        {k: v for k, v in HOLD.items() if k != "cause"},
        {k: v for k, v in HOLD.items() if k != "at"},
        {**HOLD, "at": ""},
        {**HOLD, "at": 5},
    ],
)
def test_a_malformed_hold_reads_as_absent(bad):
    assert "format_hold" not in _stored(format_hold=bad)


def test_a_hold_keeps_its_optional_fields_only_when_they_are_non_empty_strings():
    base = {k: HOLD[k] for k in ("rule", "cause", "at")}
    assert _stored(format_hold={**base, "noted_at": HOLD["noted_at"]})["format_hold"] == {
        **base,
        "noted_at": HOLD["noted_at"],
    }
    assert _stored(format_hold={**base, "issue_url": "", "noted_at": 3})["format_hold"] == base
    assert _stored(format_hold={**base, "extra": "x"})["format_hold"] == base


def _surface_after_a_resume(rendered: str) -> list[str]:
    """What a resume derives from the stored declaration, with no path hit."""
    state = resume.state_from(document.parse(rendered))
    return derive(state.get("security_surfaces", []), [])


def _with_stored_surfaces(written: str) -> str:
    return GOLDEN_WITHOUT_ASSIGNMENT.replace(
        "subtasks: {}\n", f"security_surfaces: {written}\nsubtasks: {{}}\n"
    )


def test_a_stored_surface_declaration_survives_a_save_and_a_load():
    rendered = document.render(golden_state(security_surfaces=["sign-in", "secrets"]))

    assert _surface_after_a_resume(rendered) == ["sign-in", "secrets"]


@pytest.mark.parametrize("written", ["null", "", "''", "secrets", "{}", "[billing]"])
def test_a_malformed_stored_declaration_is_every_area_after_every_resume(written):
    text = _with_stored_surfaces(written)
    saved_again = document.render(golden_state(**resume.state_from(document.parse(text))))

    assert _surface_after_a_resume(text) == list(SECURITY_AREAS)
    assert _surface_after_a_resume(saved_again) == list(SECURITY_AREAS)


def test_a_none_in_the_state_is_written_and_read_back_as_every_area():
    rendered = document.render(golden_state(security_surfaces=None))

    assert _surface_after_a_resume(rendered) == list(SECURITY_AREAS)


def test_an_absent_declaration_is_no_area_and_an_empty_one_is_not_rendered():
    assert _surface_after_a_resume(GOLDEN_WITHOUT_ASSIGNMENT) == []
    assert document.render(golden_state(security_surfaces=[])) == GOLDEN_WITHOUT_ASSIGNMENT
