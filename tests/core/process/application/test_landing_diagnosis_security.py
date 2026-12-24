"""The Landing Diagnoser's reason is free text, so with a security row it never reaches the
tracker (GH-1581). Seam: `landing_fix.diagnose` through `land`: tracker comments, the stored
question, the log lines and the local section."""

import pytest

from agentic.core.process.application.ports import RawResult
from tests.core.process.application.test_landing_fix import _doc, _land, _merge_failed
from tests.core.process.application.test_poll_merge import _ports
from tests.core.process.application.test_public_security_text import MARKERS, leaked, secret
from tests.fakes import FakeLauncher, ScriptedRunner

REASON = f"the premise is stale: {' '.join(MARKERS)}"
FIXED = "security findings in: secrets"


def _delivery():
    return RawResult(
        {"markdown": f"### Why\n\n{REASON}", "reason": REASON, "verdict": "unlandable"},
        0.4,
        3,
        "s",
    )


def _diagnose(tmp_path, *rows, **more):
    ports = _merge_failed(
        _ports(5), ScriptedRunner(landing_diagnoser=[_delivery()]), findings=list(rows), **more
    )
    launcher = FakeLauncher()
    result, lines = _land(ports, tmp_path, launcher)
    assert result.step == "diagnose"
    return ports, lines


def _local_section(doc):
    [text] = [text for name, text in doc["sections"].items() if name.startswith("Landing")]
    return text


@pytest.mark.parametrize(
    "row",
    [
        secret("observation"),
        secret(status="fixed"),
        secret("observation", subtask="another"),
    ],
    ids=["open", "settled", "another subtask"],
)
def test_the_escalation_of_a_diagnosis_names_only_the_area(tmp_path, row):
    ports, lines = _diagnose(tmp_path, row, landing_restarts=1)

    [(_, comment)] = ports.tracker.comments
    doc = _doc(ports)
    assert doc["escalated"] == FIXED
    assert FIXED in comment
    assert any(line.endswith(f"escalated, {FIXED}") for line in lines)
    assert not leaked(comment) and not leaked("\n".join(lines))
    assert leaked(_local_section(doc)) == list(MARKERS)


def test_the_restart_notice_of_a_diagnosis_names_only_the_area(tmp_path):
    ports, lines = _diagnose(tmp_path, secret(status="fixed"), cost_usd=1.5)

    [(_, notice)] = ports.tracker.comments
    assert notice == f"Restarted by landing: single_unit: {FIXED} (cost so far: $1.90)"
    assert not leaked("\n".join(lines))
    assert leaked(_local_section(_doc(ports))) == list(MARKERS)


def test_with_no_security_row_the_reason_reaches_the_escalation_as_written(tmp_path):
    ports, lines = _diagnose(tmp_path, landing_restarts=1)

    [(_, comment)] = ports.tracker.comments
    assert _doc(ports)["escalated"] == REASON
    assert REASON in comment
    assert any(line.endswith(f"escalated, {REASON}") for line in lines)


def test_with_no_security_row_the_restart_notice_is_as_it_was(tmp_path):
    ports, _ = _diagnose(tmp_path, cost_usd=1.5)

    [(_, notice)] = ports.tracker.comments
    assert notice == f"Restarted by landing: single_unit: {REASON} (cost so far: $1.90)"
