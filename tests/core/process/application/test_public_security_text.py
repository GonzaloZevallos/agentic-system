"""The landing, merge and return texts name only the area of a `security` finding (GH-1580):
never its claim, evidence, location or proposed text. Seams: the functions that build each
text, and the `review` node for the escalation it writes."""

import pytest

from agentic.core.process.application import landing_fix, merge
from agentic.core.process.application.design import consolidate, design_review, ux_walk
from agentic.core.process.application.final_validation import final_validation
from agentic.core.process.application.landing_plan import LandingContext
from agentic.core.process.application.ports import Upstream
from agentic.core.process.application.validate_prd import validate_prd
from agentic.core.process.domain import landing as landing_rules
from agentic.core.process.domain import rules
from agentic.core.process.domain.roles import (
    PAIR_PM_PA,
    PAIR_PM_TECH_LEAD,
    PAIR_QA_PERFORMANCE_TECH_LEAD,
    PAIR_UI_LEAD,
    PAIR_UX_LEAD,
)
from agentic.core.process.domain.task import INTEGRATION, TaskState
from agentic.shared.configuration import Configuration
from tests.core.process.application.test_landing_fix import _land
from tests.core.process.application.test_poll import _cfg
from tests.core.process.application.test_poll_merge import HEAD, MASTER, _ports
from tests.core.process.application.test_qa_performance import go, measured, state_of
from tests.core.process.application.test_restart_review import PAIR, at_limit, row, run
from tests.core.process.application.test_return_limit_sites import TASK, single_subtask
from tests.core.process.domain.test_landing import _facts
from tests.fakes import (
    ScriptedRunner,
    consolidation,
    design_findings,
    finding,
    memory_ports,
    reviewed,
    verdict,
)
from tests.fakes import final_validation as final_verdict

AREA_TEXT = "security (secrets): detail in the task document of GH-7"
MARKERS = ("CLAIM-MARK", "EVIDENCE-MARK", "LOCATION-MARK", "PROPOSED-MARK")


def secret(severity="important", area="secrets", location="LOCATION-MARK.py:3", **more):
    return {
        "subtask": "only",
        "version": 1,
        "category": "security",
        "security_area": area,
        "location": location,
        "claim": "CLAIM-MARK",
        "evidence": "EVIDENCE-MARK",
        "proposed": "PROPOSED-MARK",
        "severity": severity,
        "scope": "subtask",
        "status": "open",
        **more,
    }


def ordinary(severity="important", **more):
    return {
        "subtask": "only",
        "version": 1,
        "category": "standard-other",
        "location": "plain.py:1",
        "claim": "plain claim",
        "severity": severity,
        "scope": "subtask",
        "status": "open",
        **more,
    }


def document(*rows, **more) -> TaskState:
    return {
        "id": "GH-7",
        "subtasks": {"only": {"id": "only", "status": "approved"}},
        "findings": list(rows),
        **more,
    }


def leaked(text):
    return [mark for mark in MARKERS if mark in text]


# --- landing: the blocking reason -----------------------------------------------------------


def test_the_blocking_reason_names_the_area_and_keeps_the_ordinary_lines():
    text, category = landing_fix._blocking_reason(
        document(secret("blocking"), ordinary("blocking"))
    )

    assert text == f"Open blocking findings:\n- {AREA_TEXT}\n- plain.py:1: plain claim"
    assert category == "security"
    assert not leaked(text)


def test_the_blocking_reason_of_a_document_with_no_id():
    raw = document(secret("blocking"))
    del raw["id"]

    text, _ = landing_fix._blocking_reason(raw)

    assert "security (secrets): detail in the task document of " in text
    assert not leaked(text)


# --- landing: the important reason ----------------------------------------------------------


def test_the_important_reason_names_the_area_and_keeps_the_ordinary_lines():
    text, category = landing_fix.important_reason(
        document(secret(), ordinary(), secret(scope="plan", claim="CLAIM-MARK plan"))
    )

    assert text.splitlines()[1:] == [
        "Unit `only`:",
        f"- {AREA_TEXT}",
        "- plain.py:1: plain claim",
        "Plan:",
        f"- {AREA_TEXT}",
    ]
    assert category == "security"
    assert not leaked(text)


def test_a_security_row_at_a_text_location_prints_neither_place_nor_corrected_text():
    row = secret(location="copy:1.1:docs/LOCATION-MARK.md")

    text, _ = landing_fix.important_reason(document(row))

    assert f"- {AREA_TEXT}" in text
    assert "Corrected text" not in text
    assert not leaked(text)


def test_the_important_reason_of_a_document_with_no_id():
    raw = document(secret())
    del raw["id"]

    text, _ = landing_fix.important_reason(raw)

    assert "security (secrets): detail in the task document of " in text
    assert not leaked(text)


# --- landing: the follow-up issue -----------------------------------------------------------

READ_FIRST = "read the local task document of GH-7 first"


def test_the_follow_up_names_the_area_and_keeps_the_ordinary_line():
    rows = [secret(scope="outside"), ordinary(scope="outside")]

    body = landing_fix._followup_body(rows, "GH-7", 1)

    lines = body.splitlines()
    assert lines[0] == landing_rules.followup_marker("GH-7", 1)
    assert lines[1] == "Open `important` findings outside the scope of GH-7:"
    assert READ_FIRST in lines[3] and "must not be queued as it stands" in lines[3]
    assert lines[5:] == [f"- {AREA_TEXT}", "- `plain.py:1` (standard-other): plain claim"]
    assert not leaked(body)


def test_the_follow_up_without_a_security_row_is_todays_text():
    body = landing_fix._followup_body([ordinary(scope="outside")], "GH-7", 1)

    assert body == "\n".join(
        [
            landing_rules.followup_marker("GH-7", 1),
            "Open `important` findings outside the scope of GH-7:",
            "",
            "- `plain.py:1` (standard-other): plain claim",
        ]
    )


def filing(**more):
    ports = _ports(5, **more)
    ports.documents.record_closure("GH-5", {"findings": [secret(scope="outside")]})
    return ports


def test_the_follow_up_issue_is_opened_for_triage_and_never_queued(tmp_path):
    ports = filing()

    result, _ = _land(ports, tmp_path)

    assert result.step == "file_followups_and_land"
    [(_, body)] = ports.tracker.opened_issues
    assert ports.tracker.opened_labels == ["needs-triage"]
    assert "agentic" not in ports.tracker.created_labels
    assert "security (secrets): detail in the task document of GH-5" in body
    assert "read the local task document of GH-5 first" in body
    assert not leaked(body)


def test_the_fallback_comment_holds_the_same_public_text(tmp_path):
    ports = filing()
    ports.tracker.ensure_label_error = "gh label create failed"

    _land(ports, tmp_path)

    [(_, comment)] = ports.tracker.comments
    assert "security (secrets): detail in the task document of GH-5" in comment
    assert "read the local task document of GH-5 first" in comment
    assert not leaked(comment)


# --- landing: the ledger question -----------------------------------------------------------


def test_the_ledger_question_keeps_the_version_and_replaces_only_the_security_claim(tmp_path):
    ports = _ports(5)
    ledger = {"severity": "blocking", "scope": "plan"}
    ports.documents.record_closure(
        "GH-5", {"findings": [secret(**ledger), ordinary(version=2, **ledger)]}
    )
    lines: list[str] = []
    context = LandingContext(
        "GH-5",
        _cfg(tmp_path),
        ports,
        landing_rules.LandingStep("escalate_ledger", "open_findings_blocking"),
        HEAD,
        Upstream("origin/master", MASTER, None),
        _facts(pr_head=HEAD),
        lines.append,
    )

    landing_fix.escalate_ledger(context)

    document_after = ports.documents.load("GH-5") or {}
    [question] = document_after["questions_for_human"]
    assert "- 1: security (secrets): detail in the task document of GH-5\n" in question
    assert "- 2: plain claim\n" in question
    assert not leaked(question)
    [(_, comment)] = ports.tracker.comments
    assert not leaked(comment)


# --- merge: the rows accepted without a fix -------------------------------------------------


def test_the_accepted_rows_print_one_line_per_security_area_beside_the_ordinary_ones():
    rows = [
        secret(),
        ordinary(),
        secret(claim="CLAIM-MARK two", location="LOCATION-MARK2.py:1"),
        ordinary(location="other.py:2", claim="other claim"),
        secret(area="sign-in", claim="CLAIM-MARK three"),
    ]

    text = merge._accepted_without_a_fix(document(*rows), "GH-7")

    assert text.splitlines() == [
        f"- {AREA_TEXT}",
        "- `plain.py:1`: plain claim",
        "- `other.py:2`: other claim",
        "- security (sign-in): detail in the task document of GH-7",
    ]
    assert not leaked(text)


# --- review: the escalation of a return -----------------------------------------------------

REASON = "REASON-MARK quotes CLAIM-MARK at LOCATION-MARK"
SAFE = "security findings in: sign-in"


def at_limit_with_security(severity, **more):
    """`at_limit` with one more open row of the unit, a `security` one. The review's schema
    does not offer the category yet, so no scripted review can raise it."""
    state = at_limit(**more)
    earlier = {**row(1, "CLAIM-MARK", "LOCATION-MARK.py:1"), "category": "security"}
    state["findings"].append({**earlier, "severity": severity, "security_area": "sign-in"})
    return state


def unchanged():
    same = {**finding(claim="still wrong"), "location": "agentic/x.py:7"}
    return reviewed("returned", REASON, findings=[same])


@pytest.mark.anyio
@pytest.mark.parametrize("severity", ["blocking", "important", "observation"])
async def test_the_limit_escalation_replaces_the_reviewers_reason(severity):
    state = at_limit_with_security(severity, restarts={PAIR.key: 1})

    patch = await run(state, reviewed("returned", REASON))

    assert patch["escalated"] == rules.limit_reached(PAIR, 2, SAFE, rows=())


@pytest.mark.anyio
@pytest.mark.parametrize("severity", ["blocking", "observation"])
async def test_the_repeat_escalation_replaces_the_reviewers_reason(severity):
    state = at_limit_with_security(severity, changes_requested={PAIR.key: 1})

    patch = await run(state, unchanged())

    assert patch["escalated"] == rules.return_repeated(
        PAIR, [("agentic/x.py", "spec-behaviour")], SAFE
    )


@pytest.mark.anyio
@pytest.mark.parametrize("elsewhere", [{"status": "fixed"}, {"subtask": "other"}])
@pytest.mark.parametrize("repeat", [False, True], ids=["limit", "repeat"])
async def test_a_security_row_that_is_settled_or_of_another_subtask_also_counts(elsewhere, repeat):
    more = {"changes_requested": {PAIR.key: 1}} if repeat else {"restarts": {PAIR.key: 1}}
    state = at_limit(**more)
    state["findings"].append(secret(area="sign-in", **{"subtask": "api", **elsewhere}))

    patch = await run(state, unchanged() if repeat else reviewed("returned", REASON))

    assert patch["escalated"].startswith(f"{PAIR.key} ")
    assert patch["escalated"].endswith(SAFE)
    assert not leaked(patch["escalated"])
    # The unit's reason is public too (GH-1586): a security row anywhere in the task hides it.
    assert patch["subtasks"]["api"]["reason"] == SAFE


# --- the return limit: the text itself ------------------------------------------------------


def test_the_limit_text_names_only_the_areas_of_a_settled_row_of_another_subtask():
    rows = [ordinary(), secret(status="fixed", subtask="other", area="sign-in")]

    text = rules.limit_reached(PAIR, 2, REASON, rows=rows)

    assert text == f"{PAIR.key} hit 2 returns: {SAFE}"
    assert rules.pair_at_limit(text) == PAIR.key


def test_the_limit_text_without_a_security_row_is_todays():
    text = rules.limit_reached(PAIR, 2, REASON, rows=[ordinary()])

    assert text == f"{PAIR.key} hit 2 returns: {REASON}"


# --- the return limit: every node that passes a free-text reason ----------------------------


async def design_node(node, slug, reply, pair, rows, tmp_path):
    state = {**TASK, "findings": rows, "changes_requested": {pair.key: 2}}
    ports = memory_ports(ScriptedRunner(**{slug: [reply]}))
    return await node(state, Configuration(product_dir=tmp_path), ports)


async def final_node(rows, tmp_path):
    pair = PAIR_PM_TECH_LEAD
    state = {
        **single_subtask(approved_once=True),
        "findings": rows,
        "changes_requested": {pair.key: 2},
    }
    runner = ScriptedRunner(
        ux_lead_final=[design_findings("approved")],
        ui_lead_final=[design_findings("approved")],
        pm_final=[final_verdict("returned", REASON, blocking=["gap"])],
    )
    ports = memory_ports(runner)
    checkout = ports.workspace.task_checkout(state["id"])
    return await final_validation(
        state, Configuration(product_dir=tmp_path), ports, checkout=checkout
    )


NODES = [
    pytest.param(validate_prd, "pm", verdict("returned", REASON), PAIR_PM_PA, id="validate_prd"),
    pytest.param(
        ux_walk, "ux_lead", design_findings("returned", REASON), PAIR_UX_LEAD, id="ux_walk"
    ),
    pytest.param(
        design_review,
        "ui_lead",
        design_findings("returned", REASON),
        PAIR_UI_LEAD,
        id="design_review",
    ),
    pytest.param(
        consolidate,
        "pm_consolidator",
        consolidation("returned", REASON),
        PAIR_PM_PA,
        id="consolidate",
    ),
]
# A settled row of a unit no node is looking at still counts.
SETTLED_ELSEWHERE = {"status": "fixed", "subtask": "other", "area": "sign-in"}


@pytest.mark.anyio
@pytest.mark.parametrize(("node", "slug", "reply", "pair"), NODES)
@pytest.mark.parametrize(("secure", "said"), [(True, SAFE), (False, REASON)])
async def test_a_definition_or_design_node_at_its_limit_escalates_a_publishable_reason(
    node, slug, reply, pair, secure, said, tmp_path
):
    rows = [secret(**SETTLED_ELSEWHERE)] if secure else [ordinary()]

    patch = await design_node(node, slug, reply, pair, rows, tmp_path)

    assert patch["escalated"] == f"{pair.key} hit 2 returns: {said}"


@pytest.mark.anyio
@pytest.mark.parametrize(("secure", "said"), [(True, SAFE), (False, REASON)])
async def test_final_validation_at_its_limit_publishes_no_detail_and_keeps_the_units_reason(
    secure, said, tmp_path
):
    rows = [secret(**SETTLED_ELSEWHERE)] if secure else [ordinary()]

    patch = await final_node(rows, tmp_path)

    assert patch["escalated"] == f"{PAIR_PM_TECH_LEAD.key} hit 2 returns: {said}"
    assert patch["subtasks"]["s0"]["reason"] == REASON


@pytest.mark.anyio
@pytest.mark.parametrize("secure", [True, False])
async def test_qa_performance_at_its_limit_publishes_no_claim_of_its_role(secure):
    pair = PAIR_QA_PERFORMANCE_TECH_LEAD
    rows = [secret(**SETTLED_ELSEWHERE)] if secure else [ordinary()]
    state = state_of(findings=rows, changes_requested={pair.key: 2})
    role = ScriptedRunner(qa_performance=[reviewed("returned", findings=[finding(claim=REASON)])])

    after, *_ = await go(state, measured(150), role=role)

    reason = f"list/list_ms over 100ms; {REASON}"
    assert after["escalated"].startswith(
        f"{pair.key} hit 2 returns: {SAFE if secure else reason}\n\n"
    )
    assert bool(leaked(after["escalated"])) is not secure
    assert after["subtasks"][INTEGRATION]["reason"] == reason
