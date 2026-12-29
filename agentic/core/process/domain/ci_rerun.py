"""Which tests of a red CI `full_checks` can be run here, decided from the logs the caller read
and the product's rerun forms. Pure: nothing runs and no port is read."""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from . import ci, presubmit, rules
from .ci_rerun_record import CiRerunOutcome, CiRerunReason, CiRerunRecord, CiRerunSource
from .task import TaskState

# The reasons that count logs or the plan itself, never ids.
_NOT_IDS: frozenset[CiRerunReason] = frozenset({"no_log", "no_ids", "no_form"})


@dataclass(frozen=True)
class CiRerunPlan:
    """What can be run here of the tests CI failed: the runnable ids of each check, the counts
    of what is already settled as not run, and whether the logs may have named more. It lives in
    memory only: the ids never reach the task document."""

    source: CiRerunSource
    runnable: Mapping[str, tuple[str, ...]]
    reasons: Mapping[CiRerunReason, int]
    incomplete: bool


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
    claim, one `expandable` refuses, and all of a check whose quoted list is too long."""
    owners = Counter(item for ids in claimed.values() for item in ids)
    ambiguous = sum(1 for count in owners.values() if count > 1)
    if ambiguous:
        reasons["ambiguous"] += ambiguous
    runnable: dict[str, tuple[str, ...]] = {}
    for name, ids in claimed.items():
        alone = [item for item in ids if owners[item] == 1]
        fit = tuple(item for item in alone if presubmit.expandable([item]))
        unusable = len(alone) - len(fit)
        if fit and not presubmit.ids_fit(fit):
            unusable, fit = len(alone), ()
        if unusable:
            reasons["unusable_id"] += unusable
        if fit:
            runnable[name] = fit
    return runnable


def verdict(plan: CiRerunPlan, head: str) -> CiRerunRecord:
    """The record of `plan` about the delivered `head`. What the plan settled keeps its counts,
    and every runnable id is `gate_not_run`: nothing has run it."""
    reasons = dict(plan.reasons)
    waiting = sum(len(ids) for ids in plan.runnable.values())
    if waiting:
        reasons["gate_not_run"] = waiting
    ids = sum(count for reason, count in reasons.items() if reason not in _NOT_IDS)
    outcomes: dict[CiRerunOutcome, int] = {"not_run": ids} if ids else {}
    return {
        "head": head,
        "source": plan.source,
        "outcomes": outcomes,
        "reasons": reasons,
        "incomplete": plan.incomplete,
    }
