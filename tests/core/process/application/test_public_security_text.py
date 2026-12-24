"""The landing, merge and return texts name only the area of a `security` finding (GH-1580):
never its claim, evidence, location or proposed text. Seams: the functions that build each
text, and the `review` node for the escalation it writes."""

import pytest

from agentic.core.process.application import landing_fix, merge
from agentic.core.process.application.landing_plan import LandingContext
from agentic.core.process.application.ports import Upstream
from agentic.core.process.domain import landing as landing_rules
from agentic.core.process.domain import rules
from agentic.core.process.domain.task import TaskState
from tests.core.process.application.test_landing_fix import _land
from tests.core.process.application.test_poll import _cfg
from tests.core.process.application.test_poll_merge import HEAD, MASTER, _ports
from tests.core.process.application.test_restart_review import PAIR, at_limit, row, run
from tests.core.process.domain.test_landing import _facts
from tests.fakes import finding, reviewed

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

    assert patch["escalated"] == rules.limit_reached(PAIR, 2, SAFE)


@pytest.mark.anyio
@pytest.mark.parametrize("severity", ["blocking", "observation"])
async def test_the_repeat_escalation_replaces_the_reviewers_reason(severity):
    state = at_limit_with_security(severity, changes_requested={PAIR.key: 1})

    patch = await run(state, unchanged())

    assert patch["escalated"] == rules.return_repeated(
        PAIR, [("agentic/x.py", "spec-behaviour")], SAFE
    )
