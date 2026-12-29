"""The score set of one finished task, its identity and its time (GH-273): pure functions
over the task document, shared by the live path and the backfill."""

from datetime import UTC, datetime
from typing import get_args

import pytest

from agentic.core.measurement.domain import task_scores as ts
from agentic.core.process.domain import rules, task_path
from agentic.core.process.domain.landing import FOLLOWUP_TITLE_PREFIX
from agentic.core.process.domain.roles import ROLES
from agentic.core.process.domain.schemas import TaskType
from agentic.core.process.domain.task import ChangeCategory, EscalationClass, FailureReason


def flat(alias):
    """The strings of a `Literal` or of a union of `Literal`s, flattened by hand."""
    out = []
    for arg in get_args(alias):
        out.extend(flat(arg) if get_args(arg) else [arg])
    return out


START = datetime(2026, 10, 1, 9, 0, tzinfo=UTC)


def run(started="2026-10-01T09:00:00+00:00", ended="2026-10-01T10:00:00+00:00", **extra):
    record = {"role": "Developer", "cost_usd": 1.0}
    if started is not None:
        record["started_at"] = started
    if ended is not None:
        record["ended_at"] = ended
    return {**record, **extra}


def document(**over):
    base = {
        "id": "GH-1",
        "title": "Add the thing",
        "type": "feature",
        "status": "ready_for_review",
        "cost_usd": 2.5,
        "changes_requested": {"a→b": 1, "c→d": 2},
        "failures": [{"cost_usd": 0.25}, {"cost_usd": 0.5}],
        "runs": [run()],
    }
    return {**base, **over}


END = datetime(2026, 10, 1, 10, 0, tzinfo=UTC)
TASK_TIME = ts.TaskTime(START, END)


def scores_of(doc, **kwargs):
    """`task_scores` with the task's own time, which every call needs for its stamps."""
    return ts.task_scores(doc, task_time=kwargs.pop("task_time", TASK_TIME), **kwargs)


def by_name(scores):
    return {s.name: s for s in scores}


def test_a_finished_document_gives_every_score_it_has_inputs_for():
    got = by_name(scores_of(document()))
    assert set(got) == {
        "cost_usd",
        "active_h",
        "returns",
        "failed_cost_usd",
        "origin",
        "type",
        "cost_usd.origin.original",
        "path",
    }
    assert got["cost_usd"].value == 2.5
    assert got["returns"].value == 3
    assert got["failed_cost_usd"].value == pytest.approx(0.75)
    assert got["type"].value == "feature"
    assert got["type"].data_type == "CATEGORICAL"
    assert got["cost_usd"].data_type == "NUMERIC"


def test_the_base_names_follow_the_closed_list_in_order():
    got = scores_of(
        document(delivery_outcome="merged"),
        pr_merged_at="2026-10-02T09:00:00Z",
        issue_created_at="2026-10-01T08:00:00Z",
    )
    names = tuple(s.name for s in got)
    assert set(ts.BASE_SCORE_NAMES) <= set(names)
    assert names == tuple(n for n in ts.SCORE_NAMES if n in names)


def test_a_score_outside_the_closed_list_is_refused():
    with pytest.raises(ValueError):
        ts.Score(name="made_up", value=1.0, data_type="NUMERIC", timestamp=END)


def test_active_h_is_run_time_minus_queue_wait_in_hours():
    runs = [run(queue_wait_s=1800.0), run("2026-10-01T11:00:00Z", "2026-10-01T11:30:00Z")]
    got = by_name(scores_of(document(runs=runs)))
    assert got["active_h"].value == pytest.approx(0.5 + 0.5)


def test_active_h_is_absent_for_a_document_with_no_timestamps():
    got = by_name(scores_of(document(runs=[run(started=None, ended=None)])))
    assert "active_h" not in got


def test_active_h_is_absent_when_any_run_lacks_or_garbles_a_timestamp():
    assert "active_h" not in by_name(scores_of(document(runs=[run(), run(ended=None)])))
    assert "active_h" not in by_name(scores_of(document(runs=[run(started="not a date")])))
    assert "active_h" not in by_name(scores_of(document(runs=[])))


def test_cycle_h_runs_from_the_issue_to_the_merge():
    got = by_name(
        scores_of(
            document(delivery_outcome="merged"),
            pr_merged_at="2026-10-02T12:00:00Z",
            issue_created_at="2026-10-01T09:00:00Z",
        )
    )
    assert got["cycle_h"].value == pytest.approx(27.0)


def test_cycle_h_is_absent_for_a_closed_unmerged_pr_or_a_failed_read():
    closed = document(delivery_outcome="closed")
    assert "cycle_h" not in by_name(
        scores_of(closed, pr_merged_at=None, issue_created_at="2026-10-01T09:00:00Z")
    )
    assert "cycle_h" not in by_name(
        scores_of(closed, pr_merged_at="2026-10-02T12:00:00Z", issue_created_at=None)
    )


@pytest.mark.parametrize("outcome", ["merged", "merged_with_changes", "auto_merged"])
def test_a_merged_outcome_is_delivered(outcome):
    got = by_name(scores_of(document(delivery_outcome=outcome)))
    assert got["delivered"].value == 1.0
    assert got["delivered"].data_type == "BOOLEAN"


def test_a_closed_outcome_is_not_delivered():
    got = by_name(scores_of(document(delivery_outcome="closed")))
    assert got["delivered"].value == 0.0


def test_delivered_is_absent_without_a_delivery_outcome():
    assert "delivered" not in by_name(scores_of(document()))
    assert "delivered" not in by_name(scores_of(document(delivery_outcome="unheard-of")))


def test_origin_tells_a_followup_from_an_original():
    follow = by_name(scores_of(document(title=f"{FOLLOWUP_TITLE_PREFIX}12: more")))
    assert follow["origin"].value == "followup"
    assert by_name(scores_of(document()))["origin"].value == "original"


def test_origin_is_absent_without_a_title():
    assert "origin" not in by_name(scores_of(document(title="")))
    assert "origin" not in by_name(scores_of({k: v for k, v in document().items() if k != "title"}))


def test_scores_carry_the_ids_of_the_identity_they_are_given():
    who = ts.identity("shop", "GH-1", START)
    got = scores_of(document(), identity=who)
    assert {s.id for s in got} == {who.score_id(s.name) for s in got}
    assert len({s.id for s in got}) == len(got)


def test_task_time_takes_the_earliest_start_and_the_latest_end_of_the_runs():
    runs = [
        run("2026-10-01T09:00:00Z", "2026-10-01T10:00:00Z"),
        run("2026-10-01T08:00:00Z", "2026-10-01T09:30:00Z"),
        run("2026-10-02T08:00:00Z", "2026-10-02T11:00:00Z"),
    ]
    got = ts.task_time(document(runs=runs), "2026-09-01T00:00:00Z", "2026-08-01T00:00:00Z")
    assert got == ts.TaskTime(
        datetime(2026, 10, 1, 8, tzinfo=UTC), datetime(2026, 10, 2, 11, tzinfo=UTC)
    )


def test_task_time_falls_back_to_the_pr_then_the_issue_then_nothing():
    old = document(runs=[run(started=None, ended=None)])
    pr = datetime(2026, 9, 1, tzinfo=UTC)
    issue = datetime(2026, 8, 1, tzinfo=UTC)
    assert ts.task_time(old, "2026-09-01T00:00:00Z", "2026-08-01T00:00:00Z") == ts.TaskTime(pr, pr)
    assert ts.task_time(old, None, "2026-08-01T00:00:00Z") == ts.TaskTime(issue, issue)
    assert ts.task_time(old, None, None) is None
    assert ts.task_time(old, "garbage", None) is None


def test_task_time_is_always_timezone_aware():
    got = ts.task_time(
        document(runs=[run("2026-10-01T09:00:00", "2026-10-01T10:00:00")]), None, None
    )
    assert got is not None
    assert got.start.tzinfo is not None and got.end.tzinfo is not None


def test_a_fresh_rerun_has_another_identity_and_a_close_shares_the_finish_one():
    first = ts.identity("shop", "GH-1", START)
    again = ts.identity("shop", "GH-1", START)
    fresh = ts.identity("shop", "GH-1", datetime(2026, 10, 3, tzinfo=UTC))
    other = ts.identity("shop", "GH-2", START)
    assert first == again
    assert fresh.trace_id != first.trace_id
    assert other.trace_id != first.trace_id
    assert ts.identity("blog", "GH-1", START).trace_id != first.trace_id


def test_the_same_instant_in_another_offset_is_the_same_identity():
    shifted = datetime.fromisoformat("2026-10-01T11:00:00+02:00")
    assert ts.identity("shop", "GH-1", shifted) == ts.identity("shop", "GH-1", START)


def test_every_id_is_hex_of_the_right_length():
    who = ts.identity("shop", "GH-1", START)
    for value, size in [
        (who.trace_id, 32),
        (who.span_id, 16),
        (who.score_id("cost_usd"), 32),
        (who.event_id(who.score_id("cost_usd")), 32),
    ]:
        assert len(value) == size
        int(value, 16)
    assert who.score_id("cost_usd") != who.score_id("returns")
    assert who.event_id(who.score_id("cost_usd")) != who.score_id("cost_usd")


@pytest.mark.parametrize("status", ["ready_for_review", "discarded"])
def test_a_finished_status_is_scoreable(status):
    assert ts.scoreable({"status": status})


@pytest.mark.parametrize("status", ["waiting_on_human", "developing", "crashed", "open"])
def test_an_unfinished_status_is_not_scoreable(status):
    assert not ts.scoreable({"status": status})
    assert not ts.scoreable({})


def test_dimensions_come_from_the_document():
    got = ts.dimensions(
        document(
            system_version="v1.2",
            system_baseline="bl-1",
            experiment={"review_mode": "light", "skip_ephemeral": "True"},
        )
    )
    assert got == ts.Dimensions(
        release="v1.2",
        baseline="bl-1",
        arm="review_mode=light,skip_ephemeral=True,plan_review=interview",
    )


def test_dimensions_fall_back_when_the_document_is_silent():
    assert ts.dimensions(document()) == ts.Dimensions(
        release="unknown", baseline="unknown", arm="default"
    )


# --- GH-274: per-task score families derived from the closed domain sets -----------------


def test_every_closed_set_member_yields_a_score_name():
    expected = {
        *(f"returns.{c}" for c in flat(ChangeCategory)),
        *(f"failures.{r}" for r in flat(FailureReason)),
        *(f"escalations.{e}" for e in flat(EscalationClass)),
        *(f"cost_usd.role.{r.slug}" for r in ROLES),
        *(f"delivered_cost_usd.type.{t}" for t in flat(TaskType)),
        *(f"cost_usd.origin.{o}" for o in ("original", "followup")),
    }
    assert expected <= set(ts.SCORE_NAMES)
    assert set(ts.BASE_SCORE_NAMES) <= set(ts.SCORE_NAMES)
    assert {"delivered_cost_usd", "findings_important", "followups", "checks_red"} <= set(
        ts.SCORE_NAMES
    )
    assert len(ts.SCORE_NAMES) == len(set(ts.SCORE_NAMES))


def test_the_base_names_keep_their_order_at_the_head():
    assert ts.SCORE_NAMES[: len(ts.BASE_SCORE_NAMES)] == ts.BASE_SCORE_NAMES
    assert ts.BASE_SCORE_NAMES[0] == "cost_usd" and ts.BASE_SCORE_NAMES[-1] == "type"


def test_adding_a_member_to_a_closed_set_adds_a_name():
    members = ("a", "b")
    assert ts.family_names("returns", members) == ("returns.a", "returns.b")
    assert ts.family_names("returns", (*members, "c")) == ("returns.a", "returns.b", "returns.c")
    assert ts.FAMILIES["returns"] == ts.family_names("returns", flat(ChangeCategory))


def test_a_name_no_family_builds_is_refused():
    with pytest.raises(ValueError):
        ts.Score(name="returns.not_a_category", value=1.0, data_type="NUMERIC", timestamp=END)
    with pytest.raises(ValueError):
        ts.Score(name="cost_usd.role.nobody", value=1.0, data_type="NUMERIC", timestamp=END)


def history(*categories, by=None):
    return [
        {"pair": "a→b", "category": c, "reason": "r", **({"by": by} if by else {})}
        for c in categories
    ]


def test_returns_equals_the_sum_of_its_categories():
    doc = document(
        changes_requested={"a→b": 2, "c→d": 1},
        change_history=history("spec-behaviour", "spec-behaviour", "definition"),
    )
    got = by_name(scores_of(doc))
    parts = {n: s.value for n, s in got.items() if n.startswith("returns.")}
    assert parts == {"returns.spec-behaviour": 2.0, "returns.definition": 1.0}
    assert got["returns"].value == sum(parts.values())
    assert "returns.definition" in ts.SCORE_NAMES


def test_a_landing_reopen_is_not_a_return_category():
    doc = document(
        changes_requested={"a→b": 1},
        change_history=history("spec-behaviour") + history("definition", by="landing"),
    )
    assert "returns.definition" not in by_name(scores_of(doc))


def test_a_category_nobody_returned_is_omitted_not_zero():
    got = by_name(scores_of(document(change_history=[])))
    assert not [n for n in got if n.startswith("returns.")]


def test_failures_count_by_reason_and_skip_an_unknown_reason():
    doc = document(
        failures=[
            {"reason": "account_limit", "cost_usd": 0.1},
            {"reason": "account_limit", "cost_usd": 0.1},
            {"reason": "schema", "cost_usd": 0.1},
            {"cost_usd": 0.1},
            {"reason": "from_the_future", "cost_usd": 0.1},
        ]
    )
    got = by_name(scores_of(doc))
    assert got["failures.account_limit"].value == 2.0
    assert got["failures.schema"].value == 1.0
    assert {n for n in got if n.startswith("failures.")} == {
        "failures.account_limit",
        "failures.schema",
    }


def test_escalations_count_by_class_from_the_pause_log_only():
    doc = document(
        pause_log=[
            {"kind": "escalation", "value": "returns"},
            {"kind": "failure", "value": "schema", "section": "x"},
            {"kind": "resumed"},
            {"kind": "escalation", "value": "returns"},
            {"kind": "escalation", "value": "cap"},
        ]
    )
    got = by_name(scores_of(doc))
    assert got["escalations.returns"].value == 2.0
    assert got["escalations.cap"].value == 1.0
    assert {n for n in got if n.startswith("escalations.")} == {
        "escalations.returns",
        "escalations.cap",
    }


def test_escalations_score_the_same_with_and_without_at():
    bare = [
        {"kind": "escalation", "value": "returns"},
        {"kind": "failure", "value": "schema", "section": "x"},
        {"kind": "resumed"},
        {"kind": "escalation", "value": "cap"},
    ]
    stamped = [{**e, "at": "2026-11-06T10:00:00+00:00"} for e in bare]
    assert scores_of(document(pause_log=stamped)) == scores_of(document(pause_log=bare))


def test_cost_by_role_sums_the_runs_of_a_slug():
    doc = document(
        runs=[
            run(slug="developer", cost_usd=1.0),
            run(slug="developer", cost_usd=0.5),
            run(slug="pm", cost_usd=0.25),
            run(cost_usd=9.0),
            run(slug="removed_role", cost_usd=9.0),
        ]
    )
    got = by_name(scores_of(doc))
    assert got["cost_usd.role.developer"].value == 1.5
    assert got["cost_usd.role.pm"].value == 0.25
    assert len([n for n in got if n.startswith("cost_usd.role.")]) == 2


def test_delivered_cost_is_the_task_cost_only_when_delivered():
    got = by_name(scores_of(document(delivery_outcome="merged")))
    assert got["delivered_cost_usd"].value == 2.5
    assert got["delivered_cost_usd.type.feature"].value == 2.5
    closed = by_name(scores_of(document(delivery_outcome="closed")))
    undecided = by_name(scores_of(document()))
    for absent in (closed, undecided):
        assert not [n for n in absent if n.startswith("delivered_cost_usd")]


def test_delivered_cost_by_type_needs_a_known_type():
    got = by_name(scores_of(document(delivery_outcome="merged", type="mystery")))
    assert "delivered_cost_usd" in got
    assert not [n for n in got if n.startswith("delivered_cost_usd.type.")]


def test_cost_by_origin_follows_the_title():
    original = by_name(scores_of(document()))
    assert original["cost_usd.origin.original"].value == 2.5
    assert "cost_usd.origin.followup" not in original
    follow = by_name(scores_of(document(title=f"{FOLLOWUP_TITLE_PREFIX}12: more")))
    assert follow["cost_usd.origin.followup"].value == 2.5
    assert not [n for n in by_name(scores_of(document(title=""))) if "origin." in n]


def finding(location, severity="important", subtask="s", claim="c", status="open"):
    return {
        "subtask": subtask,
        "version": 1,
        "location": location,
        "claim": claim,
        "severity": severity,
        "scope": "subtask",
        "status": status,
        "category": "spec-behaviour",
    }


def test_findings_important_counts_each_folded_important_row_once():
    doc = document(
        findings=[
            finding("a.py:1"),
            finding("a.py:1", subtask="t"),
            finding("b.py:2"),
            finding("c.py:3", severity="observation"),
        ]
    )
    assert by_name(scores_of(doc))["findings_important"].value == 2.0


def test_findings_important_is_zero_with_an_empty_register_and_absent_without_one():
    assert by_name(scores_of(document(findings=[])))["findings_important"].value == 0.0
    assert "findings_important" not in by_name(scores_of(document()))


def test_followups_is_one_when_filed_zero_after_a_landing_and_unknown_before_it():
    assert by_name(scores_of(document(followups_filed=True)))["followups"].value == 1.0
    assert by_name(scores_of(document(landing=[{"step": "merge"}])))["followups"].value == 0.0
    assert "followups" not in by_name(scores_of(document()))


def test_checks_red_counts_the_failed_merge_checks_and_is_absent_without_a_record():
    record = {
        "passed": False,
        "checks": [
            {"name": "tests", "passed": False, "tail": []},
            {"name": "lint", "passed": True},
            {"name": "types", "passed": False},
            "not an entry",
        ],
    }
    assert by_name(scores_of(document(merge_checks=record)))["checks_red"].value == 2.0
    green = {"passed": True, "checks": [{"name": "tests", "passed": True}]}
    assert by_name(scores_of(document(merge_checks=green)))["checks_red"].value == 0.0
    assert "checks_red" not in by_name(scores_of(document()))


def test_a_malformed_register_reads_as_unknown_not_zero():
    got = by_name(
        scores_of(document(findings="x", merge_checks={"checks": "x"}, pause_log=None, runs=None))
    )
    assert "findings_important" not in got and "checks_red" not in got


# The distinct `cost_by_model` keys of every task document of agentic-system, apostrophe and
# gym-saas on 2026-10-17, frozen. Collected read-only with:
#   grep -rhE -A8 "^\s*cost_by_model:" <product>/.agentic/tasks \
#     | grep -E "^\s{4,}[^ :]+: [0-9.e-]+$" | sed -E "s/^\s+([^:]+):.*/\1/" \
#     | grep -E "^(claude|<|opus|sonnet|haiku|[a-z]+-)" | sort | uniq -c
#   3899 claude-haiku-4-5-20251001 / 624 claude-opus-5 / 2253 claude-opus-5-5
#   1067 claude-sonnet-5 / 1731 claude-sonnet-5-5
REAL_MODEL_KEYS = {
    "claude-opus-5": "opus",
    "claude-opus-5-5": "opus",
    "claude-sonnet-5": "sonnet",
    "claude-sonnet-5-5": "sonnet",
    "claude-haiku-4-5-20251001": "haiku",
}


@pytest.mark.parametrize(("key", "family"), REAL_MODEL_KEYS.items())
def test_every_real_model_key_maps_to_its_named_family(key, family):
    assert ts.model_family(key) == family


@pytest.mark.parametrize("key", ["<synthetic>", "opus", "claude-foo-9", "", "gpt-5", "claude-"])
def test_a_key_that_is_no_claude_family_is_other(key):
    assert ts.model_family(key) == "other"


def test_no_real_model_key_lands_in_other():
    runs = [
        run(cost_by_model={key: 1.0 + i}, slug="developer") for i, key in enumerate(REAL_MODEL_KEYS)
    ]
    got = by_name(scores_of(document(runs=runs)))
    assert "cost_usd.model.other" not in got
    assert sum(s.value for n, s in got.items() if n.startswith("cost_usd.model.")) == pytest.approx(
        sum(1.0 + i for i in range(len(REAL_MODEL_KEYS)))
    )


def test_the_model_families_are_a_closed_family_of_scores():
    assert ts.FAMILIES["cost_usd.model"] == (
        "cost_usd.model.opus",
        "cost_usd.model.sonnet",
        "cost_usd.model.haiku",
        "cost_usd.model.other",
    )
    assert set(ts.FAMILIES["cost_usd.model"]) <= set(ts.SCORE_NAMES)


def test_cost_by_model_sums_every_run_into_its_family_and_a_run_without_it_adds_nothing():
    doc = document(
        runs=[
            run(cost_by_model={"claude-opus-5-5": 1.25, "claude-haiku-4-5-20251001": 0.0125}),
            run(cost_by_model={"claude-opus-5": 0.75, "<synthetic>": 0.5}),
            run(),
        ]
    )
    got = by_name(scores_of(doc))
    assert got["cost_usd.model.opus"].value == pytest.approx(2.0)
    assert got["cost_usd.model.haiku"].value == pytest.approx(0.0125)
    assert got["cost_usd.model.other"].value == pytest.approx(0.5)
    assert "cost_usd.model.sonnet" not in got
    total = sum(s.value for n, s in got.items() if n.startswith("cost_usd.model."))
    assert total == pytest.approx(1.25 + 0.0125 + 0.75 + 0.5, abs=0.005)
    assert all(s.data_type == "NUMERIC" for n, s in got.items() if n.startswith("cost_usd.model."))


def test_a_document_without_cost_by_model_emits_no_model_score():
    got = by_name(scores_of(document(runs=[run(), run(cost_by_model={})])))
    assert not [n for n in got if n.startswith("cost_usd.model.")]


def test_a_pass_written_before_the_pull_request_is_no_landing_run_for_the_followups_score():
    before = document(landing=[{"step": "fix_important", "before_pr": True}])
    assert "followups" not in by_name(scores_of(before))
    both = document(landing=[{"step": "fix_important", "before_pr": True}, {"step": "merge"}])
    assert by_name(scores_of(both))["followups"].value == 0.0


def test_assignment_alone_gives_one_arm_to_arm_of_eligibility_and_the_score_label():
    """A document with an `assignment` and no `experiment` snapshot is the same arm for the
    three readers (GH-470): `arm_of`, the playbook window's refusal and the `arm` label of
    the per-task scores. A document with neither is `default` for all three."""
    from agentic.core.measurement.domain import metrics, playbook_window

    light = {"review_mode": "light", "skip_ephemeral": "False"}
    assigned = document(
        closed_at="2026-10-02T00:00:00+00:00",
        assignment={"experiment": "e", "arm": "fast", "switches": light},
    )
    assert "experiment" not in assigned
    label = "review_mode=light,skip_ephemeral=False,plan_review=interview"
    assert metrics.arm_of(assigned) == label
    assert ts.dimensions(assigned).arm == label
    assert playbook_window._eligible(assigned, "developer") is False

    plain = document(closed_at="2026-10-02T00:00:00+00:00")
    assert metrics.arm_of(plain) == "default"
    assert ts.dimensions(plain).arm == "default"
    assert playbook_window._eligible(plain, "developer") is True


# --- stage_h.* (GH-752) ----------------------------------------------------------------------

ISSUE_AT = "2026-10-01T09:00:00+00:00"
PR_AT = "2026-10-01T12:30:00+00:00"
MERGED_AT = "2026-10-01T13:00:00+00:00"
STAGE_NAMES = ts.FAMILIES["stage_h"]


def stage_names(scores):
    return {s.name for s in scores if s.name.startswith("stage_h.")}


def staged_document(resumed=True):
    """A run, a failure, a human pause (closed unless `resumed` is false) and a CI wait."""
    pause_log = rules.logged(rules.escalation("questions", "q"), [], at="2026-10-01T11:00:00Z")
    if resumed:
        pause_log["pause_log"].append(rules.resumed_entry(at="2026-10-01T11:20:00Z"))
    return document(
        runs=[
            run(
                started="2026-10-01T09:30:00+00:00",
                ended="2026-10-01T10:30:00+00:00",
                slug="developer",
            )
        ],
        failures=[
            {
                "cost_usd": 0.25,
                "slug": "developer",
                "started_at": "2026-10-01T10:30:00+00:00",
                "ended_at": "2026-10-01T10:40:00+00:00",
            }
        ],
        ci_timing={
            "pushed_at": "2026-10-01T12:00:00Z",
            "node_started_at": "2026-10-01T12:00:00Z",
            "run_started_at": "2026-10-01T12:05:00Z",
            "run_ended_at": "2026-10-01T12:25:00Z",
            "verdict": "green",
        },
        **pause_log,
    )


def staged_scores(doc=None, **times):
    return scores_of(
        doc if doc is not None else staged_document(),
        issue_created_at=times.get("issue", ISSUE_AT),
        pr_created_at=times.get("pr", PR_AT),
        pr_merged_at=times.get("merged", MERGED_AT),
    )


def test_the_stage_family_is_the_eleven_cycle_stages_and_follows_the_base_names():
    assert [n.removeprefix("stage_h.") for n in STAGE_NAMES] == [
        "queue",
        "definition",
        "plan",
        "development",
        "review",
        "checks",
        "human_wait",
        "account_limit",
        "held",
        "landing",
        "other",
    ]
    assert ts.SCORE_NAMES[: len(ts.BASE_SCORE_NAMES)] == ts.BASE_SCORE_NAMES


def test_a_merged_document_emits_the_eleven_stage_hours_numeric_under_the_identity():
    ids = ts.identity("p", "GH-1", START)
    scores = scores_of(
        staged_document(),
        issue_created_at=ISSUE_AT,
        pr_created_at=PR_AT,
        pr_merged_at=MERGED_AT,
        identity=ids,
    )
    staged = [s for s in scores if s.name in STAGE_NAMES]
    assert [s.name for s in staged] == list(STAGE_NAMES)
    assert {s.data_type for s in staged} == {"NUMERIC"}
    assert all(s.id == ids.score_id(s.name) for s in staged)


def test_the_stage_hours_sum_to_the_cycle_and_other_is_the_sum_of_its_causes():
    doc = staged_document()
    got = by_name(staged_scores(doc))
    assert sum(got[n].value for n in STAGE_NAMES) == pytest.approx(got["cycle_h"].value, abs=1e-9)
    assert got["stage_h.human_wait"].value == pytest.approx(20 / 60)
    split = ts.stage_outcome(
        doc, issue_created_at=ISSUE_AT, pr_created_at=PR_AT, pr_merged_at=MERGED_AT
    )
    assert got["stage_h.other"].value == pytest.approx(sum(split.other_by_cause.values()) / 3600)


def test_no_merge_or_no_pr_creation_emits_no_stage_hours_never_zero():
    for times in ({"merged": None}, {"pr": None}, {"issue": None}):
        scores = staged_scores(**times)
        assert stage_names(scores) == set()


def test_an_open_pause_is_unknown_and_emits_none_of_the_family():
    scores = staged_scores(staged_document(resumed=False))
    assert stage_names(scores) == set()


def test_the_emitted_stage_names_are_the_whole_family_or_none():
    for scores in (staged_scores(), staged_scores(merged=None), scores_of(document())):
        assert stage_names(scores) in (set(STAGE_NAMES), set())


def test_the_close_and_the_backfill_calls_give_equal_stage_hours():
    """`_write_scores` and `_backfill_one` both pass the three timestamps the same way."""
    first = {s.name: s.value for s in staged_scores() if s.name in STAGE_NAMES}
    second = {
        s.name: s.value
        for s in scores_of(
            staged_document(),
            pr_merged_at=MERGED_AT,
            issue_created_at=ISSUE_AT,
            pr_created_at=PR_AT,
        )
        if s.name in STAGE_NAMES
    }
    assert first == second and len(first) == 11


def test_stage_outcome_reads_the_strings_only_with_parse():
    unreadable = ts.stage_outcome(
        staged_document(), issue_created_at="nope", pr_created_at=PR_AT, pr_merged_at=MERGED_AT
    )
    assert unreadable.cause == "no_issue_created"


def test_stage_row_never_raises_on_a_legacy_document():
    for runs in ("oops", ["x"], {"a": 1}, [{"started_at": 3, "queue_wait_s": "x"}]):
        row = ts.stage_row(
            "GH-1",
            document(runs=runs),
            issue_created_at=ISSUE_AT,
            pr_created_at=PR_AT,
            pr_merged_at=MERGED_AT,
        )
        assert row.task_id == "GH-1" and row.active_h is None


def test_stage_row_carries_the_active_hours_of_a_readable_document():
    row = ts.stage_row(
        "GH-1",
        staged_document(),
        issue_created_at=ISSUE_AT,
        pr_created_at=PR_AT,
        pr_merged_at=MERGED_AT,
    )
    assert row.active_h == pytest.approx(1.0)


# --- merge-dated scores and the stage-derived ones (GH-819) ----------------------------------

MERGE_DATED = (
    "cycle_h",
    *ts.FAMILIES["stage_h"],
    "cycle_active_h",
    "stage_split_known",
    *ts.FAMILIES["slowest_stage"],
    *ts.WORK_SCORE_NAMES,
    *ts.FAMILIES["cycle_h_by_path"],
)
MERGE_INSTANT = datetime(2026, 10, 1, 13, 0, tzinfo=UTC)


def merged_scores(doc=None, identity=None, **times):
    return scores_of(
        doc if doc is not None else staged_document(),
        identity=identity,
        issue_created_at=times.get("issue", ISSUE_AT),
        pr_created_at=times.get("pr", PR_AT),
        pr_merged_at=times.get("merged", MERGED_AT),
    )


def test_score_time_is_the_merge_for_the_merge_dated_names_and_the_task_end_otherwise():
    for name in MERGE_DATED:
        assert ts.score_time(name, TASK_TIME, MERGED_AT) == MERGE_INSTANT
    for name in ts.SCORE_NAMES:
        if name not in MERGE_DATED:
            assert ts.score_time(name, TASK_TIME, MERGED_AT) == END
            assert ts.score_time(name, TASK_TIME, None) == END


def test_score_time_has_no_instant_for_a_merge_dated_name_without_a_readable_merge():
    for merge in (None, "", "not a date"):
        assert all(ts.score_time(name, TASK_TIME, merge) is None for name in MERGE_DATED)


def test_score_time_reads_the_merge_in_any_offset_as_the_same_instant():
    assert ts.score_time("cycle_h", TASK_TIME, "2026-10-01T15:00:00+02:00") == MERGE_INSTANT
    assert ts.score_time("cycle_h", TASK_TIME, "2026-10-01T13:00:00") == MERGE_INSTANT


def test_every_emitted_score_is_stamped_by_score_time():
    for merge in (MERGED_AT, None):
        for score in merged_scores(merged=merge):
            assert score.timestamp == ts.score_time(score.name, TASK_TIME, merge)


def test_a_merged_document_is_dated_at_the_merge_for_cycle_and_stages():
    got = by_name(merged_scores())
    assert got["cycle_h"].timestamp == MERGE_INSTANT
    assert {got[n].timestamp for n in STAGE_NAMES} == {MERGE_INSTANT}
    assert got["cost_usd"].timestamp == END


def test_the_finish_write_has_no_merge_and_emits_no_merge_dated_score():
    names = {s.name for s in scores_of(staged_document(), pr_created_at=PR_AT)}
    assert names.isdisjoint(MERGE_DATED)


def test_the_new_scores_follow_the_existing_names_and_the_fixed_ones_keep_their_place():
    assert ts.FAMILIES["slowest_stage"] == tuple(f"slowest_stage.{n[8:]}" for n in STAGE_NAMES)
    assert ts.SCORE_NAMES[: len(ts.BASE_SCORE_NAMES)] == ts.BASE_SCORE_NAMES
    fixed = ts.SCORE_NAMES.index(ts.FIXED_SCORE_NAMES[-1])
    assert ts.SCORE_NAMES[fixed + 1 :] == (
        "cycle_active_h",
        "stage_split_known",
        *ts.WORK_SCORE_NAMES,
    )
    assert len(set(ts.SCORE_NAMES)) == len(ts.SCORE_NAMES)


def test_cycle_active_h_is_the_cycle_without_the_two_waits():
    got = by_name(merged_scores())
    expected = (
        got["cycle_h"].value - got["stage_h.human_wait"].value - got["stage_h.account_limit"].value
    )
    assert got["cycle_active_h"].value == pytest.approx(expected)
    assert got["cycle_active_h"].data_type == "NUMERIC"
    assert got["cycle_active_h"].value < got["cycle_h"].value


def test_stage_split_known_is_true_with_a_split():
    got = by_name(merged_scores())["stage_split_known"]
    assert (got.value, got.data_type) == (1.0, "BOOLEAN")


def test_a_split_that_is_unknown_emits_only_stage_split_known_false_among_the_new_scores():
    scores = merged_scores(staged_document(resumed=False))
    got = by_name(scores)
    assert got["stage_split_known"].value == 0.0
    assert got["stage_split_known"].timestamp == MERGE_INSTANT
    assert "cycle_active_h" not in got
    assert not any(n.startswith("slowest_stage.") for n in got)
    assert stage_names(scores) == set()


def test_no_merge_emits_no_stage_split_known_either():
    assert "stage_split_known" not in by_name(merged_scores(merged=None))


def test_slowest_stage_is_one_score_valued_the_cycle_under_the_stage_with_most_hours():
    got = by_name(merged_scores())
    slowest = [s for s in got.values() if s.name.startswith("slowest_stage.")]
    assert len(slowest) == 1
    hours = {n: got[n].value for n in STAGE_NAMES}
    top = max(hours, key=lambda n: hours[n])
    assert slowest[0].name == "slowest_stage." + top.removeprefix("stage_h.")
    assert slowest[0].value == got["cycle_h"].value
    assert slowest[0].data_type == "NUMERIC"
    assert slowest[0].timestamp == MERGE_INSTANT


def test_a_tie_for_the_slowest_stage_goes_to_the_first_in_cycle_stage_order(monkeypatch):
    flat_hours = {name.removeprefix("stage_h."): 1.0 for name in STAGE_NAMES}
    monkeypatch.setattr(ts.stage_report, "hours", lambda split: flat_hours)
    got = by_name(merged_scores())
    assert [n for n in got if n.startswith("slowest_stage.")] == ["slowest_stage.queue"]


def test_the_stage_hours_the_active_cycle_and_the_slowest_stage_agree():
    got = by_name(merged_scores())
    waits = got["stage_h.human_wait"].value + got["stage_h.account_limit"].value
    assert got["cycle_active_h"].value == pytest.approx(
        sum(got[n].value for n in STAGE_NAMES) - waits
    )
    assert merged_scores() == merged_scores()


def test_two_calls_over_the_same_document_give_the_same_ids_and_timestamps():
    ids = ts.identity("p", "GH-1", START)
    first = [(s.id, s.timestamp) for s in merged_scores(identity=ids)]
    again = [(s.id, s.timestamp) for s in merged_scores(identity=ids)]
    assert first == again and all(i for i, _ in first)


def _held_doc(hold_to, *, account_pause=False):
    """A merged document with no runs: a hold from the creation to `hold_to`, and either the
    landing to the merge or, with `account_pause`, an account-limit pause from `hold_to` to it."""
    hold = {"intervals": [{"start": "2026-10-01T09:00:00+00:00", "end": hold_to}]}
    if not account_pause:
        return document(runs=[], failures=[], holds=hold)
    failed = {
        "reason": "account_limit",
        "cost_usd": 0.0,
        "slug": "developer",
        "started_at": hold_to,
        "ended_at": hold_to,
    }
    logged = rules.logged({}, [failed], at=hold_to)
    logged["pause_log"].append(rules.resumed_entry(at="2026-10-01T10:00:00Z"))
    return document(runs=[], failures=[failed], holds=hold, **logged)


@pytest.mark.parametrize(
    ("doc", "pr_at", "expected"),
    [
        # held and landing last 30 minutes each: the tie goes to the earlier stage, `held`.
        (_held_doc("2026-10-01T09:30:00+00:00"), "2026-10-01T09:30:00+00:00", "held"),
        # account_limit and held last 30 minutes each: `account_limit` comes first.
        (
            _held_doc("2026-10-01T09:30:00+00:00", account_pause=True),
            "2026-10-01T10:00:00+00:00",
            "account_limit",
        ),
    ],
    ids=["held-over-landing", "account_limit-over-held"],
)
def test_the_slowest_stage_ties_go_to_the_first_stage_in_family_order(doc, pr_at, expected):
    got = by_name(
        scores_of(
            doc,
            issue_created_at=ISSUE_AT,
            pr_created_at=pr_at,
            pr_merged_at="2026-10-01T10:00:00+00:00",
        )
    )
    assert got["stage_h.held"].value == pytest.approx(0.5)
    assert got[f"stage_h.{expected}"].value == pytest.approx(0.5)
    assert [n for n in got if n.startswith("slowest_stage.")] == [f"slowest_stage.{expected}"]


# --- a GitHub rate-limit pause is the account-limit stage (GH-989) ---------------------------


def paused_by(reason):
    """A developer run, then a failure of `reason` ending at 10:10 whose pause the poller's retake
    closes at 12:10: a closed external pause of exactly 2 h, in a cycle of 4 h."""
    failure = {
        "role": "Developer",
        "attempt": 1,
        "error": "boom",
        "cost_usd": 0.25,
        "session_id": "s",
        "reason": reason,
        "section": "s",
        "slug": "developer",
        "started_at": "2026-10-01T10:00:00+00:00",
        "ended_at": "2026-10-01T10:10:00+00:00",
    }
    log = rules.logged(rules.escalation("failure", "text"), [failure], at="2026-10-01T10:10:00Z")
    log["pause_log"].append(rules.resumed_entry(at="2026-10-01T12:10:00Z"))
    return document(
        runs=[run(started="2026-10-01T09:30:00+00:00", ended="2026-10-01T10:00:00+00:00")],
        failures=[failure],
        **log,
    )


def paused_scores(reason):
    return by_name(
        scores_of(
            paused_by(reason),
            issue_created_at=ISSUE_AT,
            pr_created_at="2026-10-01T12:30:00+00:00",
            pr_merged_at="2026-10-01T13:00:00+00:00",
        )
    )


def test_a_silent_github_rate_limit_pause_is_account_limit_hours_outside_the_active_cycle():
    got = paused_scores("github_rate_limit")
    assert got["cycle_h"].value == pytest.approx(4.0)
    assert got["stage_h.account_limit"].value == pytest.approx(2.0)
    assert got["cycle_active_h"].value == pytest.approx(got["cycle_h"].value - 2.0)
    split = ts.stage_outcome(
        paused_by("github_rate_limit"),
        issue_created_at=ISSUE_AT,
        pr_created_at="2026-10-01T12:30:00+00:00",
        pr_merged_at="2026-10-01T13:00:00+00:00",
    )
    assert split.other_by_cause["outage_pause"] == 0.0
    assert got["stage_h.other"].value == pytest.approx(sum(split.other_by_cause.values()) / 3600)


def test_the_same_pause_by_an_outage_reason_stays_in_other_and_inside_the_active_cycle():
    got = paused_scores("upstream")
    assert got["stage_h.account_limit"].value == 0.0
    assert got["cycle_active_h"].value == pytest.approx(got["cycle_h"].value)
    assert got["stage_h.other"].value >= 2.0


def test_a_lane_entry_and_a_lanes_seen_stamp_leave_the_landing_scores_as_they_were():
    """GH-1347: the follow-ups score reads the `landing` list for a landing run; an entry with
    `lanes_seen` and a conflict-lane entry change nothing."""
    plain = by_name(scores_of(document(landing=[{"step": "merge"}])))
    stamped = {"step": "merge", "lanes_seen": 1}
    lane = {"step": "sync_master", "conflict_lane": True}

    with_both = by_name(scores_of(document(landing=[stamped, lane])))
    only_lane = by_name(scores_of(document(landing=[lane])))

    assert with_both["followups"].value == plain["followups"].value == 0.0
    assert only_lane["followups"].value == 0.0
    assert {n: s.value for n, s in with_both.items()} == {n: s.value for n, s in plain.items()}


# --- share, cost, cycle and promotions per initial path ---------------------------------------

PATH_FAMILIES = ("cost_usd_by_path", "cycle_h_by_path", "promoted_by_path")


def by_path(got):
    return {n: s.value for n, s in got.items() if n.split(".")[0] in PATH_FAMILIES}


def routed_document(initial, **over):
    return document(initial_path=initial, path=initial, path_routed=True, **over)


def test_the_path_families_have_one_name_per_path():
    for family in PATH_FAMILIES:
        assert ts.FAMILIES[family] == tuple(f"{family}.{p}" for p in get_args(task_path.Path))


@pytest.mark.parametrize("path", get_args(task_path.Path))
def test_a_routed_merged_task_is_scored_under_its_initial_path(path):
    routing = {"initial_path": path, "path": "full", "path_routed": True}
    got = by_name(merged_scores({**staged_document(), **routing}))
    assert (got["path"].value, got["path"].data_type) == (path, "CATEGORICAL")
    assert by_path(got) == {
        f"cost_usd_by_path.{path}": got["cost_usd"].value,
        f"cycle_h_by_path.{path}": got["cycle_h"].value,
        f"promoted_by_path.{path}": 0.0,
    }
    assert got[f"cycle_h_by_path.{path}"].timestamp == MERGE_INSTANT
    for name in ("path", f"cost_usd_by_path.{path}", f"promoted_by_path.{path}"):
        assert got[name].timestamp == END


def test_a_promoted_task_counts_under_the_path_it_started_on():
    doc = routed_document("light", promotion={"kind": "owner", "text": "t"})
    got = by_name(scores_of({**doc, "path": "full", "status": "discarded"}))
    assert got["path"].value == "light"
    assert by_path(got) == {"cost_usd_by_path.light": 2.5, "promoted_by_path.light": 1.0}


@pytest.mark.parametrize(
    "doc",
    [document(initial_path="light"), routed_document("made-up"), document()],
    ids=["before-the-router", "outside-the-closed-set", "no-path"],
)
def test_a_task_without_a_recorded_path_is_scored_unrecorded_and_in_no_family(doc):
    got = by_name(scores_of(doc))
    assert got["path"].value == "unrecorded"
    assert by_path(got) == {}
