"""The rules about the tests of a red CI `full_checks`: which can be run here, decided from the
logs the caller read and the product's rerun forms, what the row of a command that ran them means,
what is finally recorded and what the Developer's section says of it. Pure: nothing runs and no
port is read."""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from . import ci, presubmit, rules
from .ci_rerun_record import CiRerunOutcome, CiRerunReason, CiRerunRecord, CiRerunSource
from .task import TaskState

# The reasons that count logs or the plan itself, never ids.
_NOT_IDS: frozenset[CiRerunReason] = frozenset({"no_log", "no_ids", "no_form"})
# How an argument starts when a test runner reads it as an option or as a file of more
# arguments, not as a test: `shlex.quote` keeps it one word and no more. Refused here, on the
# ids a CI log gave: `presubmit.expandable` also rules the gate's own rerun of a red check.
_NOT_A_TEST = ("-", "@")

PASSED_MEANS = "Passed means the command exited 0; a test skipped or deselected here counts too."
BETWEEN_HEADS = (
    "GitHub ran `{ran}` and this gate ran `{here}`: the changes between them may also be why a "
    "test passes here."
)
_PASSED_LINE = (
    "{count} test(s) failed on GitHub, passed here: flaky test or environment difference."
)
_FAILED_LINE = "{count} test(s) failed on GitHub and still fail here; the delivery is still pushed."
_NOT_RUN_LINE = "{count} test(s) failed on GitHub and could not run here: "
# `no_log` and `no_ids` count logs and `no_form` is always 1: none of those is a number of tests.
_REASON_LINES: Mapping[CiRerunReason, str] = {
    "no_log": "{count} CI log(s) were not read: the tests they name could not run here.",
    "no_ids": "No test id was found in {count} CI log(s): what failed there could not run here.",
    "no_form": (
        "No rerun form takes test ids, so the tests that failed on GitHub could not run here."
    ),
    "ambiguous": _NOT_RUN_LINE + "more than one rerun form claims the id.",
    "unusable_id": _NOT_RUN_LINE + "the id cannot be written into a rerun command.",
    "no_result": _NOT_RUN_LINE + "the command failed without naming the test.",
    "timed_out": _NOT_RUN_LINE + "the command timed out.",
    "not_ready": _NOT_RUN_LINE + "the command found the machine not ready.",
    "time_limit": _NOT_RUN_LINE + "the time limit for these reruns was reached.",
    "gate_not_run": _NOT_RUN_LINE + "the delivery gate did not run it.",
}

# What the gate concluded about one asked id.
CiRerunResult = Literal["passed", "failed", "no_result", "timed_out", "not_ready", "time_limit"]


@dataclass(frozen=True)
class CiRerunPlan:
    """What can be run here of the tests CI failed: the runnable ids of each check, the counts
    of what is already settled as not run, and whether the logs may have named more. It lives in
    memory only: the ids never reach the task document."""

    source: CiRerunSource
    runnable: Mapping[str, tuple[str, ...]]
    reasons: Mapping[CiRerunReason, int]
    incomplete: bool
    # The commit GitHub ran, in memory only.
    ran_head: str = ""


@dataclass(frozen=True)
class GateVerdict:
    """What the gate concluded on one `head`: the result of each asked id, by check. An id with
    none was not run."""

    head: str
    results: Mapping[str, Mapping[str, CiRerunResult]]


def due(state: TaskState, unit: str) -> CiRerunSource | None:
    """Where the ids CI failed are due from for `unit`: `ci`, whose logs are read, or
    `ci_dispatch`, whose logs are not; `None` when they are not due. The unit must be the
    reviewed one and `returned` by `full_checks`, among whoever else returned it. The record's
    head is not compared with the checkout's: a resume after an escalation starts on a later
    commit, and the ids still hold there."""
    record = state.get("full_checks")
    if record is None or record.get("passed") is not False:
        return None
    if unit != rules.reviewed_unit_name(state):
        return None
    subtask = state.get("subtasks", {}).get(unit, {})
    if subtask.get("status") != "returned" or "full_checks" not in rules.returned_by_all(subtask):
        return None
    match record.get("ran_on"):
        case "ci" | "ci_dispatch" as source:
            return source
        case _:
            return None


def reads_logs(source: CiRerunSource, forms: Mapping[str, presubmit.RerunForm]) -> bool:
    """Whether the logs are needed: not for a dispatched run, whose logs are never read, nor
    when no declared form takes ids."""
    return source == "ci" and bool(_taking_ids(forms))


def _taking_ids(
    forms: Mapping[str, presubmit.RerunForm],
) -> dict[str, presubmit.RerunForm]:
    return {
        name: form for name, form in forms.items() if presubmit.FAILED_IDS_TOKEN in form.command
    }


def build_plan(
    source: CiRerunSource,
    forms: Mapping[str, presubmit.RerunForm],
    logs: Sequence[ci.JobLog],
) -> CiRerunPlan:
    """The plan of `logs` under `forms` (check name -> form). Where `reads_logs` says no, `logs`
    is not looked at."""
    if not reads_logs(source, forms):
        reason: CiRerunReason = "no_log" if source == "ci_dispatch" else "no_form"
        return CiRerunPlan(source, {}, {reason: 1}, False)
    usable_forms = _taking_ids(forms)
    reasons: Counter[CiRerunReason] = Counter()
    claimed: dict[str, dict[str, None]] = {name: {} for name in usable_forms}
    incomplete = False
    for log in logs:
        if log.cause != "read":
            reasons["no_log"] += 1
            continue
        found, cut = _ids_of(log, usable_forms)
        incomplete = incomplete or cut
        for name, ids in found.items():
            claimed[name].update(dict.fromkeys(ids))
        if not any(found.values()):
            reasons["no_ids"] += 1
    if not logs:
        reasons["no_log"] += 1
    runnable = _runnable(claimed, reasons)
    return CiRerunPlan(source, runnable, dict(reasons), incomplete)


def _ids_of(
    log: ci.JobLog, forms: Mapping[str, presubmit.RerunForm]
) -> tuple[dict[str, tuple[str, ...]], bool]:
    """The ids each form finds in one read log, and whether the log may have named more.

    CI's own retry of the failed tests comes after its first run, so what is read from the first
    header of `ci.scan_headers` leaves out the tests the retry passed. It is not an
    intersection with the headers: `failed_ids` stops at its cap in log order, which would lose
    the tests still red. The whole log's list is used when an id could not be a header, when
    there is none, or when nothing is found from there."""
    text = ci.log_text(log.text)
    scan = ci.scan_headers(log.text)
    last_run = ""
    if scan.headers and not scan.dropped:
        last_run = "\n".join(text.split("\n")[scan.headers[0].line :])
    found: dict[str, tuple[str, ...]] = {}
    incomplete = log.truncated_bytes > 0
    for name, form in forms.items():
        whole = presubmit.failed_ids(text, form.test_id)
        incomplete = incomplete or not presubmit.ids_complete(text, whole)
        found[name] = presubmit.failed_ids(last_run, form.test_id) or whole
    return found, incomplete


def _runnable(
    claimed: Mapping[str, Mapping[str, None]], reasons: Counter[CiRerunReason]
) -> dict[str, tuple[str, ...]]:
    """The ids of each check that may be run, counting the rest into `reasons`: an id two forms
    claim, one `expandable` refuses, one that starts like `_NOT_A_TEST`, and all of a check whose
    quoted list is too long."""
    owners = Counter(item for ids in claimed.values() for item in ids)
    ambiguous = sum(1 for count in owners.values() if count > 1)
    if ambiguous:
        reasons["ambiguous"] += ambiguous
    runnable: dict[str, tuple[str, ...]] = {}
    for name, ids in claimed.items():
        alone = [item for item in ids if owners[item] == 1]
        fit = tuple(
            item
            for item in alone
            if presubmit.expandable([item]) and not item.startswith(_NOT_A_TEST)
        )
        unusable = len(alone) - len(fit)
        if fit and not presubmit.ids_fit(fit):
            unusable, fit = len(alone), ()
        if unusable:
            reasons["unusable_id"] += unusable
        if fit:
            runnable[name] = fit
    return runnable


def judge(
    asked: Sequence[str], row: presubmit.CheckResult, test_id: str
) -> dict[str, CiRerunResult]:
    """What `row`, the one command that carried the `asked` ids, says of each. `passed` means
    that command exited 0, and nothing more: a test it skipped or deselected counts too. A red
    command proves only the failures it names, read with the form's `test_id`."""
    if row.get("timed_out", False):
        return dict.fromkeys(asked, "timed_out")
    if row.get("not_ready", False):
        return dict.fromkeys(asked, "not_ready")
    if row["passed"]:
        return dict.fromkeys(asked, "passed")
    named = set(presubmit.failed_ids(row["output"], test_id))
    return {item: "failed" if item in named else "no_result" for item in asked}


def verdict(plan: CiRerunPlan, head: str, *, gate: GateVerdict | None = None) -> CiRerunRecord:
    """The record of `plan` about the delivered `head`. What the plan settled keeps its counts.
    A runnable id takes its result from `gate` when that is about `head`, and is `gate_not_run`
    otherwise."""
    results = gate.results if gate is not None and gate.head == head else {}
    reasons: Counter[CiRerunReason] = Counter(plan.reasons)
    outcomes: Counter[CiRerunOutcome] = Counter()
    for check, ids in plan.runnable.items():
        for item in ids:
            match results.get(check, {}).get(item):
                case "passed" | "failed" as outcome:
                    outcomes[outcome] += 1
                case None:
                    reasons["gate_not_run"] += 1
                case reason:
                    reasons[reason] += 1
    not_run = sum(count for reason, count in reasons.items() if reason not in _NOT_IDS)
    if not_run:
        outcomes["not_run"] = not_run
    return {
        "head": head,
        "source": plan.source,
        "outcomes": dict(outcomes),
        "reasons": dict(reasons),
        "incomplete": plan.incomplete,
    }


def section_lines(record: CiRerunRecord, ran_head: str) -> list[str]:
    """What the Developer's section says of the final `record`: one line per outcome and reason,
    with its count and no test id. `not_run` is told by its reasons. `ran_head` is the commit
    GitHub ran. When some id passed, the block closes with what that does and does not say."""
    outcomes = record["outcomes"]
    lines = [
        line.format(count=outcomes[outcome])
        for outcome, line in (("passed", _PASSED_LINE), ("failed", _FAILED_LINE))
        if outcome in outcomes
    ]
    lines += [
        line.format(count=record["reasons"][reason])
        for reason, line in _REASON_LINES.items()
        if reason in record["reasons"]
    ]
    if "passed" in outcomes:
        lines += [PASSED_MEANS, BETWEEN_HEADS.format(ran=ran_head, here=record["head"])]
    return lines
