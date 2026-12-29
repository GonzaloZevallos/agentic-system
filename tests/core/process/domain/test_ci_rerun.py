"""The pure rules that turn the logs of a red `full_checks` into a rerun plan and a counts-only
record (GH-1671). No I/O. The forms here are the tests' own."""

from __future__ import annotations

from typing import Any

import pytest

from agentic.core.process.domain import ci_rerun
from agentic.core.process.domain.ci import JobLog, JobLogCause
from agentic.core.process.domain.ci_rerun_record import (
    CiRerunOutcome,
    CiRerunReason,
    CiRerunRecord,
)
from agentic.core.process.domain.presubmit import FAILED_IDS_ARG_BYTES, CheckResult, RerunForm
from agentic.core.process.domain.task import INTEGRATION

HEAD = "a" * 40
FORM = RerunForm("run-failed {failed_ids}", r"(?m)^FAILED (\S+)")
OTHER_FORM = RerunForm("run-other {failed_ids}", r"(?m)^BROKEN (\S+)")
FORMS = {"tests": FORM}


def state(
    ran_on: str = "ci",
    *,
    passed: bool = False,
    status: str = "returned",
    returned_by: str | None = "full_checks",
    returned_with: tuple[str, ...] = (),
) -> Any:
    unit: dict[str, Any] = {"status": status}
    if returned_by is not None:
        unit["returned_by"] = returned_by
    if returned_with:
        unit["returned_with"] = list(returned_with)
    record = {"version": 1, "head": HEAD, "passed": passed, "ran_on": ran_on}
    return {"subtasks": {INTEGRATION: unit}, "full_checks": record}


@pytest.mark.parametrize(
    ("doc", "expected"),
    [
        pytest.param(state(), "ci", id="resume-after-escalation-on-a-later-commit"),
        pytest.param(state(returned_by="review"), None, id="review-return-after-a-delivery"),
        pytest.param(state(returned_by=None), None, id="fix_important-after-an-approval"),
        pytest.param(
            state(returned_by="review", returned_with=("full_checks",)), "ci", id="combined"
        ),
        pytest.param(state("ci_dispatch"), "ci_dispatch", id="dispatched"),
        pytest.param(state("local"), None, id="local"),
        pytest.param(state(passed=True), None, id="green"),
        pytest.param(state(status="approved"), None, id="not-returned"),
    ],
)
def test_ids_are_due_only_for_the_unit_a_red_ci_full_checks_returned(
    doc: Any, expected: str | None
) -> None:
    assert ci_rerun.due(doc, INTEGRATION) == expected


def test_ids_are_not_due_without_a_record_or_for_another_unit() -> None:
    assert ci_rerun.due({"subtasks": {INTEGRATION: {"status": "returned"}}}, INTEGRATION) is None
    assert ci_rerun.due(state(), "api") is None


def session(*lines: str) -> list[str]:
    return ["=== test session starts ===", "=== short test summary info ===", *lines, "=== end ==="]


def failures(*ids: str) -> str:
    return "\n".join(session(*(f"FAILED {item} - boom" for item in ids)))


def log(text: str, *, cause: JobLogCause = "read", truncated: int = 0) -> JobLog:
    return JobLog("check", "https://x/job/1", text, len(text.encode()), cause, truncated)


def plan(*logs: JobLog, forms: dict[str, RerunForm] = FORMS) -> ci_rerun.CiRerunPlan:
    return ci_rerun.build_plan("ci", forms, logs)


def test_the_ids_of_a_read_log_are_planned_under_their_check() -> None:
    built = plan(log(failures("t.py::a", "t.py::b")))
    assert built.runnable == {"tests": ("t.py::a", "t.py::b")}
    assert built.reasons == {}
    assert not built.incomplete


@pytest.mark.parametrize(
    "forms", [{}, {"tests": RerunForm("run-all", FORM.test_id)}], ids=["no-form", "no-token"]
)
def test_without_a_form_that_takes_ids_no_log_is_needed(forms: dict[str, RerunForm]) -> None:
    assert not ci_rerun.reads_logs("ci", forms)
    built = plan(forms=forms)
    assert built.reasons == {"no_form": 1}
    assert built.runnable == {}


def test_a_dispatched_run_is_no_log_whatever_the_forms() -> None:
    assert not ci_rerun.reads_logs("ci_dispatch", FORMS)
    assert not ci_rerun.reads_logs("ci_dispatch", {})
    assert ci_rerun.build_plan("ci_dispatch", {}, ()).reasons == {"no_log": 1}
    assert ci_rerun.reads_logs("ci", FORMS)


def test_an_empty_read_is_one_no_log() -> None:
    assert plan().reasons == {"no_log": 1}


@pytest.mark.parametrize("cause", ["unreadable", "empty", "other_head", "timed_out"])
def test_a_log_that_was_not_read_is_no_log(cause: JobLogCause) -> None:
    built = plan(log(failures("t.py::a"), cause=cause), log(failures("t.py::b")))
    assert built.reasons == {"no_log": 1}
    assert built.runnable == {"tests": ("t.py::b",)}


def test_each_read_log_with_no_id_is_one_no_ids() -> None:
    built = plan(log("nothing"), log("still nothing"))
    assert built.reasons == {"no_ids": 2}
    assert built.runnable == {}


def test_the_same_id_in_two_logs_counts_once() -> None:
    built = plan(log(failures("t.py::a")), log(failures("t.py::a", "t.py::b")))
    assert built.runnable == {"tests": ("t.py::a", "t.py::b")}


def test_an_id_two_forms_claim_in_different_logs_is_ambiguous_once() -> None:
    forms = {"tests": FORM, "other": OTHER_FORM}
    shared = log(failures("t.py::shared"))
    only_other = log("BROKEN t.py::o\nBROKEN t.py::shared")
    built = plan(shared, only_other, forms=forms)
    assert built.reasons == {"ambiguous": 1}
    assert built.runnable == {"other": ("t.py::o",)}


def test_a_truncated_log_marks_the_plan_incomplete_and_keeps_its_ids() -> None:
    built = plan(log(failures("t.py::a"), truncated=1))
    assert built.incomplete
    assert built.runnable == {"tests": ("t.py::a",)}


def test_a_list_that_reached_its_cap_is_incomplete() -> None:
    built = plan(log("\n".join(f"FAILED t.py::{n}" for n in range(50))))
    assert built.incomplete
    assert len(built.runnable["tests"]) == 50


def test_a_quoted_list_over_the_argument_cap_is_unusable_whole() -> None:
    ids = [f"t.py::{n}" + "x" * 800 for n in range(45)]
    assert len(" ".join(ids)) > FAILED_IDS_ARG_BYTES
    built = plan(log(failures(*ids)))
    assert built.reasons == {"unusable_id": 45}
    assert built.runnable == {}


def retried(first: tuple[str, ...], again: tuple[str, ...]) -> str:
    """CI's first run and its retry of the failed tests, each with its short summary."""
    return failures(*first) + "\n" + failures(*again)


def test_only_what_the_retry_left_red_is_planned_past_the_cap_of_the_first_run() -> None:
    first = tuple(f"t.py::{n}" for n in range(60))
    built = plan(log(retried(first, ("t.py::58", "t.py::59"))))
    assert built.runnable == {"tests": ("t.py::58", "t.py::59")}
    assert built.incomplete


def test_an_id_too_long_to_be_a_header_keeps_the_whole_list() -> None:
    long = "t.py::" + "x" * 195
    built = plan(log(retried(("t.py::flaky",), (long, "t.py::short"))))
    assert built.runnable == {"tests": ("t.py::flaky", long, "t.py::short")}
    assert not built.incomplete


def test_without_the_long_id_the_test_the_retry_passed_is_dropped() -> None:
    built = plan(log(retried(("t.py::flaky",), ("t.py::short",))))
    assert built.runnable == {"tests": ("t.py::short",)}


def test_headers_with_no_id_after_them_keep_the_whole_list() -> None:
    playwright = "  1) [chromium] \u203a e2e/a.spec.ts:10:5 \u203a case"
    built = plan(log(f"FAILED t.py::a\n{playwright}"))
    assert built.runnable == {"tests": ("t.py::a",)}


def test_an_id_with_a_forbidden_token_is_unusable_alone() -> None:
    built = plan(log(failures("t.py::a[{base}]", "t.py::short")))
    assert built.reasons == {"unusable_id": 1}
    assert built.runnable == {"tests": ("t.py::short",)}


@pytest.mark.parametrize("item", ["--collect-only", "-v", "-", "-k", "@/dev/null"])
def test_an_id_a_runner_would_read_as_an_option_or_an_argument_file_is_unusable(item: str) -> None:
    built = plan(log(failures(item, "t.py::a-b")))
    assert built.reasons == {"unusable_id": 1}
    assert built.runnable == {"tests": ("t.py::a-b",)}


def test_the_filter_reads_the_columns_gh_prints_like_the_ids_do() -> None:
    text = retried(("t.py::flaky",), ("t.py::red",))
    prefixed = "\n".join(
        f"check\tTests\t2026-12-01T10:00:00.0Z {line}" for line in text.split("\n")
    )
    assert plan(log(prefixed)).runnable == {"tests": ("t.py::red",)}


def test_the_verdict_keeps_the_settled_counts_and_the_runnable_ids_are_not_run() -> None:
    built = plan(
        log(failures("t.py::a[{base}]", "t.py::b", "t.py::c")),
        log(failures("t.py::d"), cause="unreadable"),
        log("nothing", truncated=3),
    )
    record = ci_rerun.verdict(built, HEAD)
    assert record == {
        "head": HEAD,
        "source": "ci",
        "outcomes": {"not_run": 3},
        "reasons": {"unusable_id": 1, "no_log": 1, "no_ids": 1, "gate_not_run": 2},
        "incomplete": True,
    }
    assert "t.py" not in str(record)


@pytest.mark.parametrize(
    ("built", "reasons", "outcomes"),
    [
        (ci_rerun.build_plan("ci_dispatch", FORMS, ()), {"no_log": 1}, {}),
        (ci_rerun.build_plan("ci", {}, ()), {"no_form": 1}, {}),
        (plan(log("nothing")), {"no_ids": 1}, {}),
        (plan(log(failures("t.py::{{x}}"))), {"unusable_id": 1}, {"not_run": 1}),
    ],
    ids=["dispatched", "no-form", "no-ids", "all-unusable"],
)
def test_a_plan_with_nothing_to_run_never_says_the_gate_did_not_run_it(
    built: ci_rerun.CiRerunPlan, reasons: dict[str, int], outcomes: dict[str, int]
) -> None:
    record = ci_rerun.verdict(built, HEAD)
    assert record["reasons"] == reasons
    assert record["outcomes"] == outcomes


ASKED = ("t.py::a", "t.py::b")


def row(output: str = "", *, passed: bool = False, **flags: bool) -> CheckResult:
    result = CheckResult(name="tests", command="run-failed", passed=passed, output=output)
    if flags.get("timed_out"):
        result["timed_out"] = True
    if flags.get("not_ready"):
        result["not_ready"] = True
    return result


@pytest.mark.parametrize(
    ("ran", "expected"),
    [
        (row(passed=True), ("passed", "passed")),
        (row(failures("t.py::a"), timed_out=True), ("timed_out", "timed_out")),
        (row(failures("t.py::a"), not_ready=True), ("not_ready", "not_ready")),
        (row(failures("t.py::b")), ("no_result", "failed")),
        (row(failures("t.py::a", "t.py::b", "t.py::x")), ("failed", "failed")),
        (row("collection error"), ("no_result", "no_result")),
        (row(failures("t.py::nobody-asked")), ("no_result", "no_result")),
    ],
    ids=["green", "timed-out", "not-ready", "one-named", "all-named", "none-named", "unasked"],
)
def test_a_command_row_is_judged_per_asked_id(ran: CheckResult, expected: tuple[str, ...]) -> None:
    assert ci_rerun.judge(ASKED, ran, FORM.test_id) == dict(zip(ASKED, expected, strict=True))


# Three runnable ids under two checks, beside one unusable id and one unread log.
MIXED = ci_rerun.CiRerunPlan(
    "ci",
    {"tests": ("t.py::a", "t.py::b"), "other": ("t.py::o",)},
    {"unusable_id": 1, "no_log": 1},
    False,
)
SETTLED = {"unusable_id": 1, "no_log": 1}


@pytest.mark.parametrize(
    ("gate", "outcomes", "reasons"),
    [
        pytest.param(None, {"not_run": 4}, {"gate_not_run": 3}, id="no-verdict"),
        pytest.param(
            ci_rerun.GateVerdict(
                HEAD,
                {
                    "tests": {"t.py::a": "passed", "t.py::b": "failed"},
                    "other": {"t.py::o": "time_limit"},
                },
            ),
            {"passed": 1, "failed": 1, "not_run": 2},
            {"time_limit": 1},
            id="same-head",
        ),
        pytest.param(
            ci_rerun.GateVerdict(HEAD, {"tests": {"t.py::a": "no_result"}}),
            {"not_run": 4},
            {"no_result": 1, "gate_not_run": 2},
            id="partial",
        ),
        pytest.param(
            ci_rerun.GateVerdict("b" * 40, {"tests": {"t.py::a": "passed"}}),
            {"not_run": 4},
            {"gate_not_run": 3},
            id="another-head",
        ),
    ],
)
def test_the_verdict_takes_the_gates_results_for_the_delivered_head_alone(
    gate: ci_rerun.GateVerdict | None, outcomes: dict[str, int], reasons: dict[str, int]
) -> None:
    record = ci_rerun.verdict(MIXED, HEAD, gate=gate)
    assert record["outcomes"] == outcomes
    assert record["reasons"] == {**SETTLED, **reasons}
    assert "t.py" not in str(record)
    assert "t.py" not in str(ci_rerun.section_lines(record, RAN))


def recorded(
    outcomes: dict[CiRerunOutcome, int], reasons: dict[CiRerunReason, int]
) -> CiRerunRecord:
    return CiRerunRecord(
        head=HEAD, source="ci", outcomes=outcomes, reasons=reasons, incomplete=False
    )


RAN = "c" * 40
CLOSING = [
    "Passed means the command exited 0; a test skipped or deselected here counts too.",
    f"GitHub ran `{RAN}` and this gate ran `{HEAD}`: the changes between them may also be why a "
    "test passes here.",
]


def test_the_lines_with_a_passed_id_close_with_what_passed_means_and_both_heads() -> None:
    record = recorded({"passed": 2, "failed": 1}, {})
    passed, failed, *closing = ci_rerun.section_lines(record, RAN)
    assert "2 " in passed
    assert "failed on GitHub, passed here: flaky test or environment difference" in passed
    assert "1 " in failed and "still fail here" in failed and "still pushed" in failed
    assert closing == CLOSING


def test_each_reason_of_an_id_not_run_is_one_line_with_its_count() -> None:
    reasons: dict[CiRerunReason, int] = {
        "ambiguous": 2,
        "unusable_id": 3,
        "no_result": 4,
        "timed_out": 5,
        "not_ready": 6,
        "time_limit": 7,
        "gate_not_run": 8,
    }
    lines = ci_rerun.section_lines(recorded({"not_run": 35}, reasons), RAN)
    assert len(lines) == len(set(lines)) == len(reasons)
    for line, count in zip(lines, reasons.values(), strict=True):
        assert f" {count} " in f" {line} "
        assert "could not run here: " in line
        assert "passed" not in line


@pytest.mark.parametrize(
    ("reason", "says"),
    [
        ("no_log", "CI log(s)"),
        ("no_ids", "CI log(s)"),
        ("no_form", "No rerun form takes test ids"),
    ],
)
def test_a_reason_that_counts_no_tests_never_presents_its_count_as_tests(
    reason: CiRerunReason, says: str
) -> None:
    (line,) = ci_rerun.section_lines(recorded({}, {reason: 1}), RAN)
    assert says in line
    assert "could not run here" in line
    assert "test(s)" not in line
    assert "passed" not in line
