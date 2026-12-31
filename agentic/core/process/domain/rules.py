"""Rules of the process that the use cases apply (README.md, 3 and 6).

Pure functions over the task state, so each one is a unit test and not a graph run.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Any, Final, Literal, NamedTuple, Protocol, TypedDict, assert_never, get_args

from agentic.shared.configuration import DEFAULT_PLAN_SHAPE, ReviewMode
from agentic.shared.owner_decisions import OWNER_DECISIONS

from . import (
    adr_dated,
    adr_numbers,
    ci,
    cost_history,
    design_answer,
    drawing,
    escalation_prompts,
    exempt_queue,
    footprint,
    format_retakes,
    git_objects,
    hold,
    instant,
    launch_order,
    merge_ci,
    presubmit,
    restart,
    retakes,
    security_surface,
    size_budget,
    stacking,
    task_path,
    tracker_items,
)
from .conflict_lane import is_conflict_lane
from .copy import copy_location_parts
from .denials import denial_for
from .docs import Docs, conflict_line
from .document import DRAWING_DEPARTURES, HUMAN, demote, drawing_section, relative_path
from .reaping import ReapedProcess, ReapOutcome
from .roles import (
    DEVELOPER,
    FINDINGS,
    INTERVIEWS,
    PAIR_PM_PA,
    PAIR_PM_TECH_LEAD,
    PAIR_UI_LEAD,
    PAIR_UX_LEAD,
    PJM,
    PLAN_SIZER,
    PM,
    PM_CONSOLIDATOR,
    PM_FINAL,
    PRODUCT_ANALYST,
    QA_PERFORMANCE,
    SOLUTION_INTERVIEW,
    TECH_LEAD,
    TECH_LEAD_CRITIC,
    TECH_WRITER,
    TECH_WRITER_REVIEW,
    UI_DESIGNER,
    UI_LEAD,
    UI_LEAD_FINAL,
    UX_DESIGNER,
    UX_LEAD,
    UX_LEAD_FINAL,
    Interview,
    Pair,
    Role,
    developer_section,
    pair_for,
)
from .schemas import LIGHT_SUBTASK_CAP, FitDecision, TaskType, plan_fits
from .scratch import INODE_FLOOR, SpaceReading
from .size_budget import LEGACY_FILES, UNPROVEN_RATIO, PlanSize
from .spec_delivery import SpecContract
from .task import (
    INTEGRATION,
    WAITING_ON_HUMAN,
    Carried,
    ChangeCategory,
    ChangesRequested,
    CiCause,
    CiTiming,
    CloseDocs,
    DependencyState,
    DesignCause,
    DesignItemRecord,
    EscalationClass,
    EscalationPatch,
    EscalationPauseEntry,
    EstimateRevision,
    Failure,
    FailurePauseEntry,
    FailureReason,
    FindingCategory,
    FindingRecord,
    FindingStatus,
    FinishedPatch,
    FullChecksRead,
    FullChecksRecord,
    LapsePauseEntry,
    MechanicalCause,
    MergeCiRecord,
    MergeOutcome,
    OwnerRuleElsewhere,
    PartRecord,
    PathRevision,
    PauseEntry,
    PullRequest,
    RefusalRule,
    Restoration,
    ResumedPauseEntry,
    ResumeKey,
    ReturnedBy,
    ReviewKind,
    RoleRun,
    SettledRow,
    SpecEscalationCause,
    Status,
    Subtask,
    TaskInput,
    TaskState,
    TimeoutFact,
    TrackerPosted,
    apply,
    returns,
    timeout_rows,
)

# Defined in `task`, which `restart` can import; re-exported, callers ask for it through `rules`.
from .task import UNSTAGEABLE as UNSTAGEABLE

# The return-limit decision and the count it reads live in `restart` (GH-593); every caller asks
# them through `rules`, like any other rule.
on_return_limit = restart.on_return_limit
remaining_changes = restart.remaining_changes
repeated_return = restart.repeated_return
ESCALATION_PROMPTS = escalation_prompts.ESCALATION_PROMPTS

# The category the system stamps on PM's returns of the PRD (ADR-0016).
PRD_RETURN: ChangeCategory = "definition"


def unstageable(relative: str) -> bool:
    """Whether `relative` (a path inside a checkout) is under `UNSTAGEABLE`. The path is read
    as POSIX with a leading `./` stripped; the directory itself, without its slash, matches."""
    path = relative.replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return any(path.startswith(prefix) or path == prefix.rstrip("/") for prefix in UNSTAGEABLE)


def forbidden_paths(paths: Sequence[str]) -> tuple[str, ...]:
    """The entries of `paths` the system never versions on a delivery branch (GH-538), in
    input order: those `unstageable` refuses, as written or with a trailing `/` stripped. The
    one question a plan's required paths are asked; there is no second list of prefixes."""
    return tuple(p for p in paths if unstageable(p) or unstageable(p.rstrip("/")))


def archivable_document(relative: str, task_id: str) -> bool:
    """Whether `relative` is exactly the task's own document, `.agentic/tasks/<id>.md`: the one
    path under `UNSTAGEABLE` that archiving may commit, onto an archived ref and nowhere else."""
    return relative == relative_path(task_id).as_posix()


def record_return(state: TaskState, pair: Pair, *, category: str | None = None) -> dict[str, int]:
    """The `returns` patch after one more return of `pair`. A caller added from GH-1075 on passes
    `category=`, the category of the finding behind the return: a category no finding can return
    a subtask with (`task.returns`, the `SYSTEM_CATEGORIES`) is a `ValueError`, a programming
    error. Without one it behaves as it always did."""
    if category is not None and not returns(category):
        raise ValueError(f"a {category!r} finding returns no subtask: it cannot count a return")
    return {pair.key: state.get("changes_requested", {}).get(pair.key, 0) + 1}


def change_entry(
    pair: Pair, category: ChangeCategory, reason: str, attempt: int = 1, version: int = 1
) -> ChangesRequested:
    """One entry of the return history: who returned, in which category, and the reason,
    so README §3's "same motive between the same roles" is computable. `attempt` (GH-593) is
    written only above 1, on a return of a restarted attempt (`restart.attempt`). `version`
    (GH-1489), the review pass that returned, is written only above 1 too. A `category` no
    finding can return a subtask with (`task.returns`) is a `ValueError`."""
    if not returns(category):
        raise ValueError(f"a {category!r} finding returns no subtask: it has no change entry")
    entry: ChangesRequested = {"pair": pair.key, "category": category, "reason": reason}
    if attempt > 1:
        entry["attempt"] = attempt
    if version > 1:
        entry["version"] = version
    return entry


def review_kind(subtask_id: str, reviewed_before: bool) -> ReviewKind:
    """Which review this is (ADR-0016), for `agentic.review.findings`'s `review.kind`
    label: the fan-in's own subtask is always `integration`, whatever pass it is on
    (its review always reads the whole branch); any other subtask is `first` until a
    return sends it back, and every pass after that is `incremental` (ADR-0015)."""
    if subtask_id == INTEGRATION:
        return "integration"
    return "incremental" if reviewed_before else "first"


def change_category(findings: list[dict[str, Any]]) -> FindingCategory | None:
    """The verdict of a review, derived (ADR-0016): the category of the return, the
    first blocking finding's since the reviewer lists them most severe first, or None
    when nothing blocks and the review approves."""
    return next((f["category"] for f in findings if f["severity"] == "blocking"), None)


def lower_unbacked_blocks(
    findings: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """The findings as the verdict counts them, and a line for each block the system
    lowered (ADR-0016). A block needs evidence, or it is an `observation`; and something
    this subtask's Developer can fix, or it is `important`. Lowering instead of failing
    the role: a field filled badly must not cost a retry, nor escalate the task. A finding
    it lowers carries `reported_severity`, what the reviewer said, for the record."""
    settled, lowered = [], []
    for item in findings:
        if item["severity"] == "blocking" and not item["evidence"].strip():
            item = {**item, "severity": "observation", "reported_severity": "blocking"}
            lowered.append(f"`{item['location']}` blocking lowered to observation: no evidence")
        elif item["severity"] == "blocking" and item["scope"] != "subtask":
            item = {**item, "severity": "important", "reported_severity": "blocking"}
            lowered.append(
                f"`{item['location']}` blocking lowered to important: scope {item['scope']}, "
                "not fixable in this subtask"
            )
        settled.append(item)
    return settled, lowered


def lower_landing_blocks(
    findings: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """The findings with every one that asks for landing evidence made an `observation`
    (GH-441), and a line for each. The evidence only the pull request's CI can give does
    not exist while a subtask is reviewed, so no Developer can supply it: the request is
    kept, in the record and in the pull request's body, and verified at landing. It reads
    the structured `landing_checks` and the `severity`, never the prose, so it runs first,
    whatever the severity or the scope, and `reported_severity` keeps what the reviewer
    said. Idempotent: a finding that already carries `reported_severity` is left alone."""
    settled, lowered = [], []
    for item in findings:
        if item.get("landing_checks") and "reported_severity" not in item:
            lowered.append(
                f"`{item['location']}` {item['severity']} lowered to observation: "
                "verified at landing"
            )
            item = {**item, "reported_severity": item["severity"], "severity": "observation"}
        settled.append(item)
    return settled, lowered


_ATTACK_PATH = ("attacker", "sends", "gets")


def lower_unattacked(
    items: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """The security findings with every one that lacks an attack path made an `observation`
    when it was `blocking` or `important`, and a line for each. A blank or all-spaces
    `attacker`, `sends` or `gets` is a missing path; `reported_severity` keeps what the
    reviewer said, and one already there is kept. The lines are built from the area, the
    severity and the field names alone, never from the finding's detail. It runs on the
    `security_findings` items, before their conversion to rows, which drops the path, and
    before `lower_unbacked_blocks`."""
    settled, lowered = [], []
    for item in items:
        blank = [name for name in _ATTACK_PATH if not item[name].strip()]
        if blank and item["severity"] != "observation":
            lowered.append(
                f"security ({item['area']}) {item['severity']} lowered to observation: "
                f"no attack path ({', '.join(blank)})"
            )
            item = {
                **item,
                "reported_severity": item.get("reported_severity", item["severity"]),
                "severity": "observation",
            }
        settled.append(item)
    return settled, lowered


NO_LANDING_GATE = "none: this product declares no CI"


def landing_gate_text(names: Sequence[str]) -> str:
    """What `{{landing_gate}}` says in a review prompt (GH-441): the names of the CI gate
    (`ci_gate_names`) as backticked names, or `NO_LANDING_GATE` when the gate is empty."""
    return ", ".join(f"`{name}`" for name in names) if names else NO_LANDING_GATE


def appended(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What a system writer added to the findings: the tail of `after` when `before` is its
    prefix, else `[]` (GH-511). The writers only append, a contract their own tests hold;
    when one ever breaks it the rows are not attributed to the system, and the review
    keeps the reviewer's reason. Never raises."""
    if after[: len(before)] != before:
        return []
    return after[len(before) :]


def verdict_reason(
    reviewer: list[dict[str, Any]], system: list[dict[str, Any]], reason: str
) -> str:
    """The reason a returned review carries (GH-511): the first blocking row's, as
    `change_category` reads it. When that row is the system's (red CI, `required_paths`) the
    reviewer's `reason` may be an approval, so the row's own `claim (location)` is the
    reason; otherwise the reviewer's `reason`, unchanged."""
    first = next((f for f in [*reviewer, *system] if f["severity"] == "blocking"), None)
    if first is None or not any(first is row for row in system):
        return reason
    return f"{first['claim']} ({first['location']})"


def system_blocking(system: list[dict[str, Any]]) -> list[str]:
    """One line per blocking row the system wrote, for the review's section (GH-511)."""
    return [f"`{f['location']}`: {f['claim']}" for f in system if f["severity"] == "blocking"]


def review_markdown(
    category: FindingCategory | None,
    reason: str,
    text: str,
    lowered: Sequence[str] = (),
    added: Sequence[str] = (),
) -> str:
    """A review's section as the document keeps it: the derived verdict first, written by
    the system, with the blocks it lowered and the blocking rows it added, then what the
    reviewer wrote. The reviewer never writes the verdict, so the section cannot
    contradict it (ADR-0016)."""
    verdict = "**approved**" if category is None else f"**returned** (`{category}`)"
    parts = [f"### Verdict\n\n{verdict}: {reason}"]
    if lowered:
        parts.append("Lowered by the system:\n\n" + "\n".join(f"- {line}" for line in lowered))
    if added:
        parts.append(
            "Blocking, added by the system:\n\n" + "\n".join(f"- {line}" for line in added)
        )
    return "\n\n".join([*parts, text])


# The findings table (issue #42): the channel between reviews. Every review appends its
# findings and nothing is ever rewritten, because branches run at the same time and
# cannot see each other; the fold happens here, when a prompt or the document is built.


def finding_records(
    subtask_id: str, version: int, findings: list[dict[str, Any]]
) -> list[FindingRecord]:
    """This review's findings as the table keeps them, already lowered by the system.

    A finding nobody can check is `dismissed` on the spot: an `observation` with no
    evidence is either the reviewer's own hunch or a `blocking` the system lowered for
    having none, and neither is something to hand the next role as a live objection.
    Everything else enters `open`; only a reviewer saying so closes it. `reported_severity`
    is written only when the system lowered the severity, never otherwise. `needs_owner` is
    written for a finding that carries a marker: the caller has already verified it."""
    return [_record(subtask_id, version, item) for item in findings]


def _record(subtask_id: str, version: int, item: dict[str, Any]) -> FindingRecord:
    record: FindingRecord = {
        "subtask": subtask_id,
        "version": version,
        "location": item["location"],
        "claim": item["claim"],
        "severity": item["severity"],
        "scope": item["scope"],
        "category": item["category"],
        "status": "dismissed"
        if item["severity"] == "observation" and not item["evidence"].strip()
        else "open",
    }
    if "reported_severity" in item:
        record["reported_severity"] = item["reported_severity"]
    if "security_area" in item:
        record["security_area"] = item["security_area"]
    if item.get("landing_checks"):
        record["landing_checks"] = list(item["landing_checks"])
    if item.get("needs_owner") is not None:
        record["needs_owner"] = True
    return record


LANDING_HEADING = "### Verified at landing"
_LANDING_NAMES_MAX = 10


def landing_notes(records: Sequence[FindingRecord], gate_names: Sequence[str]) -> str:
    """The `Verified at landing` block of the pull request body: the checks the reviews asked
    for that only the pull request's CI can show. Reads the raw records, whatever their
    `status` (a dismissed row's request stands too), never the folded rows, and merges the
    names in order of appearance without duplicates. A name in `gate_names` (the product's
    gate, `ci_gate_names`) is written verbatim, at most `_LANDING_NAMES_MAX`; every other name
    is only counted under a fixed template, so no text the reviewer wrote reaches GitHub.
    `""` when no record carries the key."""
    asked: dict[str, None] = {}
    for record in records:
        for name in record.get("landing_checks", []):
            if isinstance(name, str) and name.strip():
                asked[name.strip()] = None
    if not asked:
        return ""
    gate = set(gate_names)
    declared = [name for name in asked if name in gate]
    undeclared = len(asked) - len(declared)
    lines = [f"- verified at landing: `{name}`" for name in declared[:_LANDING_NAMES_MAX]]
    if undeclared:
        lines.append(
            f"- {undeclared} requested checks are not declared in the product's CI: "
            "not verified at landing"
        )
    return "\n\n".join([LANDING_HEADING, "\n".join(lines)])


# Where a `full_checks` finding row sits: `full_checks:<check>`, never a file of the diff.
FULL_CHECKS_PREFIX = "full_checks:"


def findings_rows(state: TaskState) -> list[FindingRecord]:
    """The table: one row per `location` + `claim`, in the order it was first raised, and
    `subtask` on a row names every subtask whose review raised it.

    Two reviewer runs do not write the same string for the same objection, so the key is
    normalised the way the interview normalises the human's questions. The first verdict
    is the one that stands: a later review re-raising what an earlier one dismissed does
    not reopen the argument.

    **A row closes only because a reviewer said it did**, with one exception: an approval
    (`settled_on_approval`, recorded in `approval_settled`) closes the blocking records of
    its own subtask that it does not raise again. Every pass after the first is
    incremental (ADR-0015) and is told not to look again at what it already approved, so
    a pass that stops mentioning a row usually means it did not look. Closing on silence
    would make the first return of any subtask wipe that subtask's carried-forward
    remarks, which is the exact class of thing issue #17 is about.

    The status, in order: a row whose first record is `dismissed` stays so; the
    reviewer's `settled_findings` closes an open row by location, first and for good;
    and an open row an approval covers closes only when *every* open record of its key is
    covered, record by record (`_covered`), so a later regression, a sister's re-raise or
    an `important` at the same key keeps it open, whatever order they were appended in.

    A row only a clean restart closed (`restart_settled`, GH-593) reads `dismissed`, never
    `fixed`: the attempt was thrown away, nobody fixed anything, and the findings report
    must not credit a fix.

    `needs_owner` is on a row that reads `open` when a record of its key that nothing closed
    or discarded carries it, and on no other row."""
    # A reviewer's word never closes a `full_checks:` row: only `full_checks_settles` does.
    settled = {
        norm
        for location in state.get("settled_findings", [])
        if not (norm := _norm(location)).startswith(FULL_CHECKS_PREFIX)
    }
    approved = _approved_versions(state)
    qa_approved = qa_approved_version(state)
    green = full_checks_green_version(state)
    plan_settled = _plan_settled_versions(state)
    restarted = _restart_settled_versions(state)
    restarted_only = _restart_settled_versions(state, ("restarted",))
    rows: dict[tuple[str, str], FindingRecord] = {}
    open_records: dict[tuple[str, str], list[FindingRecord]] = {}
    for record in state.get("findings", []):
        key = (_norm(record["location"]), _norm(record["claim"]))
        if record["status"] == "open":
            open_records.setdefault(key, []).append(record)
        if (row := rows.get(key)) is None:
            rows[key] = record
        elif record["subtask"] not in row["subtask"].split(", "):
            rows[key] = {**row, "subtask": f"{row['subtask']}, {record['subtask']}"}

    def discarded(record: FindingRecord) -> bool:
        """A clean restart threw this record away: it is not a fix, so it never reads as one. An
        owner decision (GH-873) discards no `full_checks:` row: only `full_checks_settles` closes
        those, as for a reviewer's word."""
        bars = (
            restarted_only
            if _norm(record["location"]).startswith(FULL_CHECKS_PREFIX)
            else restarted
        )
        return record["subtask"] in bars and record["version"] < bars[record["subtask"]]

    def closed_by_word(record: FindingRecord, key: tuple[str, str]) -> bool:
        """A reviewer, an approval or a check closed this record."""
        return (
            _covered(record, key, approved)
            or qa_settles(record, qa_approved)
            or full_checks_settles(record, green)
            or (key in plan_settled and record["version"] < plan_settled[key])
        )

    def closed(row: FindingRecord, key: tuple[str, str]) -> FindingStatus:
        """`fixed` when a reviewer, an approval or a check closed the row, `dismissed` when the
        only thing that closed it is a restart discarding its subtask's attempt, `open` else."""
        if _norm(row["location"]) in settled:
            return "fixed"
        records = open_records[key]
        by_word = [closed_by_word(record, key) for record in records]
        if not all(word or discarded(record) for word, record in zip(by_word, records)):
            return "open"
        return "fixed" if any(by_word) else "dismissed"

    def folded(key: tuple[str, str], row: FindingRecord) -> FindingRecord:
        if row["status"] == "open" and (status := closed(row, key)) != "open":
            row = {**row, "status": status}
        live = open_records[key] if row["status"] == "open" else []
        return _marked(row, (r for r in live if not (closed_by_word(r, key) or discarded(r))))

    return [folded(key, row) for key, row in rows.items()]


def _marked(row: FindingRecord, live: Iterable[FindingRecord]) -> FindingRecord:
    """`row` with `needs_owner` exactly when one of its `live` records has it: its base is
    the first record, which may be one that no longer counts."""
    out = row.copy()
    out.pop("needs_owner", None)
    if any("needs_owner" in record for record in live):
        out["needs_owner"] = True
    return out


def qa_approved_version(state: TaskState) -> int:
    """The version of the latest approving QA Performance run, `0` when there is none. The
    only reader of that fact for the fold: `qa_settles` is the writer's one decision."""
    return max(
        (
            run.get("version", 1)
            for run in state.get("runs", [])
            if run.get("section", run["role"]) == QA_PERFORMANCE.name
            and run.get("perf_verdict") == "approved"
        ),
        default=0,
    )


def qa_settles(record: FindingRecord, approved_version: int) -> bool:
    """The named fold writer of QA Performance (GH-318, ADR-0060, ADR-0015 addendum): an
    approving run settles every record at its own location, `QA Performance`, from a version
    below its own -- whatever the severity or scope, since its rows are plan-scoped and the
    system built them from numbers the same run has just measured again. A later return
    writes records at a higher version, so it reopens the row. `settled_on_approval` does
    not know these rows and is unchanged."""
    return (
        _norm(record["location"]) == _norm(QA_PERFORMANCE.name)
        and record["version"] < approved_version
    )


def full_checks_green_version(state: TaskState) -> int:
    """The version of the latest `full_checks` run when it passed, `0` otherwise (no run, or
    the latest one red, or one that deferred a check to CI, GH-453: a deferral proves nothing
    yet, so it settles no `full_checks:<check>` row). The only reader of that fact for the
    fold: `full_checks_settles` is the writer's one decision."""
    recorded = state.get("full_checks")
    if not recorded or not recorded["passed"] or recorded.get("deferred"):
        return 0
    return recorded["version"]


def full_checks_settles(record: FindingRecord, green_version: int) -> bool:
    """The named fold writer of the full-tier run (GH-358, ADR-0015 addendum): a passed run
    settles every record at a `full_checks:<check>` location from a version below its own.
    Only a green run does -- a review approval never closes one -- and a later red run
    writes records at a higher version and drops `green_version` back to `0`, so the rows
    reopen. `settled_on_approval` does not know these rows and is unchanged."""
    return _norm(record["location"]).startswith(FULL_CHECKS_PREFIX) and (
        record["version"] < green_version
    )


def _plan_settled_versions(state: TaskState) -> dict[tuple[str, str], int]:
    """The highest `plan_settled` version per normalised (location, claim): a record below it
    is settled by the `PM: final validation` run that wrote the row (GH-374). Written only by
    `plan_settlement`, which is that fold writer's one decision; `{}` on a document without it."""
    settled: dict[tuple[str, str], int] = {}
    for item in state.get("plan_settled", []):
        key = (_norm(item["location"]), _norm(item["claim"]))
        settled[key] = max(settled.get(key, 0), item["version"])
    return settled


def _restart_settled_versions(
    state: TaskState, reasons: Collection[str] | None = None
) -> dict[str, int]:
    """The highest version per subtask a clean restart or an owner decision discarded
    (`restart.settle_open`; only the rows of `reasons` when given): the open records of that
    subtask below it are closed, for the reason the row carries."""
    settled: dict[str, int] = {}
    for row in state.get("restart_settled", []):
        if reasons is not None and row.get("reason", "restarted") not in reasons:
            continue
        settled[row["subtask"]] = max(settled.get(row["subtask"], 0), row["version"])
    return settled


def _approved_versions(state: TaskState) -> dict[tuple[str, tuple[str, str]], int]:
    """The highest approving version per (subtask, normalised key): a record below it is
    covered, which is "some `SettledRow` covers it" without scanning them per record."""
    approved: dict[tuple[str, tuple[str, str]], int] = {}
    for settled in state.get("approval_settled", []):
        key = (settled["subtask"], (_norm(settled["location"]), _norm(settled["claim"])))
        approved[key] = max(approved.get(key, 0), settled["version"])
    return approved


def _covered(
    record: FindingRecord,
    key: tuple[str, str],
    approved: dict[tuple[str, tuple[str, str]], int],
) -> bool:
    """Whether an approval settled this very record: its own subtask's, `blocking`, scope
    `subtask`, and from a version below the approving one. Anything else, an `important`
    included, is never covered."""
    if (version := approved.get((record["subtask"], key))) is None:
        return False
    return (
        record["severity"] == "blocking"
        and record["scope"] == "subtask"
        and record["version"] < version
    )


def settled_on_approval(
    state: TaskState, subtask_id: str, version: int, findings: list[dict[str, Any]]
) -> list[SettledRow]:
    """What an approval of `subtask_id` at `version` settles: one `SettledRow` per key
    with an earlier `blocking` record of this subtask and scope `subtask`, unless
    `findings`, the approving review's own (after `lower_unbacked_blocks`), raise the key
    again at any severity.

    Approval derives from "no blocking exists" (ADR-0016), so it is a verdict on this
    subtask's own earlier blocking records and nothing else: never an `important`, a
    `plan` row or a sister's record. Reads the raw records, never `findings_rows`, so the
    fold and this decision cannot feed each other."""
    raised = {(_norm(item["location"]), _norm(item["claim"])) for item in findings}
    rows: dict[tuple[str, str], SettledRow] = {}
    for record in state.get("findings", []):
        key = (_norm(record["location"]), _norm(record["claim"]))
        if (
            record["subtask"] == subtask_id
            and record["scope"] == "subtask"
            and record["severity"] == "blocking"
            and record["version"] < version
            and key not in raised
            and key not in rows
        ):
            rows[key] = {
                "subtask": subtask_id,
                "location": record["location"],
                "claim": record["claim"],
                "version": version,
            }
    return list(rows.values())


def system_approves(state: TaskState, subtask_id: str, mode: ReviewMode) -> bool:
    """Whether the system approves `subtask_id`'s branch without a review (GH-473): the
    `single` arm, a subtask that is not the integration, and a task with more than one
    non-integration subtask (a lone subtask is the reviewed unit and is reviewed). The mode
    is a parameter: the rule never reads the configuration."""
    if mode != "single" or subtask_id == INTEGRATION:
        return False
    return sum(1 for name in state.get("subtasks", {}) if name != INTEGRATION) > 1


def approval_patch(
    state: TaskState,
    subtask_id: str,
    subtask: Subtask,
    version: int,
    findings: list[dict[str, Any]],
    head: str,
) -> dict[str, Any]:
    """The patch of an approval of `subtask_id` at `version`, the reviewer's and the system's
    alike (GH-473): the rows it settles, `status: approved` and the head it covers. A subtask
    that carried an open return from another verifier (`returned_by` set) also drops that
    return's fields, so no later reader takes it as still returned; every other subtask is
    written exactly as an approval always was. A plain patch, not a full `TaskState` (see
    `resumed`)."""
    approved: Subtask = {
        **subtask,
        "reviewed_head": head,
        "status": "approved",
        "approved_once": True,
    }
    if subtask.get("returned_by"):
        approved.pop("returned_by", None)
        approved.pop("returned_with", None)
        approved.pop("reason", None)
        approved.pop("change_category", None)
    return {
        "approval_settled": settled_on_approval(state, subtask_id, version, findings),
        "subtasks": {subtask_id: approved},
    }


def _norm(text: str) -> str:
    """Two reviews of the same objection do not write the same string; a trailing space
    or a capital must not split one row into two."""
    return " ".join(text.split()).casefold()


def finding_key(location: str, claim: str) -> tuple[str, str]:
    """The key the table folds a record by: its normalised location and claim."""
    return (_norm(location), _norm(claim))


def open_findings(state: TaskState) -> list[FindingRecord]:
    """What the roles read: the rows still open, worst first, the ones the plan has to
    settle before the subtask ones. An `important` that came with an approval lives
    here too: that is the finding of run 4 that came back as an integration return."""
    order = {"blocking": 0, "important": 1, "observation": 2}
    rows = [row for row in findings_rows(state) if row["status"] == "open"]
    return sorted(rows, key=lambda row: (row["scope"] != "plan", order[row["severity"]]))


def row_owners(state: TaskState, row: FindingRecord) -> tuple[str, ...]:
    """The subtasks of the document whose review raised `row`, in the order the table first
    raised them. A name that is not a subtask of the document is no owner."""
    known = state.get("subtasks", {})
    return tuple(name for name in row["subtask"].split(", ") if name in known)


def reviewed_unit_name(state: TaskState) -> str | None:
    """The name of the subtask `reviewed_unit` returns, `None` when it returns none."""
    subtasks = state.get("subtasks", {})
    if INTEGRATION in subtasks:
        return INTEGRATION
    return next(iter(subtasks)) if len(subtasks) == 1 else None


@dataclass(frozen=True)
class ImportantPartition:
    """The open `important` rows, by who settles them: `owned` maps a unit to the
    `scope == "subtask"` rows its review raised (a row whose names are no subtask goes to the
    reviewed unit), `plan` holds the `scope == "plan"` rows, which reopen the reviewed unit,
    and `outside` the `scope == "outside"` rows, which go to the task's follow-up issue."""

    owned: Mapping[str, tuple[FindingRecord, ...]]
    plan: tuple[FindingRecord, ...]
    outside: tuple[FindingRecord, ...]


def important_partition(state: TaskState) -> ImportantPartition:
    """The one place the open `important` rows are split by `scope`; no other module
    filters them. A `subtask` row with no owner and no reviewed unit to fall to is counted
    with `plan`, which also reopens the reviewed unit (an empty `units`)."""
    owned: dict[str, list[FindingRecord]] = {}
    plan: list[FindingRecord] = []
    outside: list[FindingRecord] = []
    fallback = reviewed_unit_name(state)
    for row in open_findings(state):
        if row["severity"] != "important":
            continue
        if row["scope"] == "outside":
            outside.append(row)
        elif row["scope"] == "plan":
            plan.append(row)
        elif owners := row_owners(state, row) or ((fallback,) if fallback else ()):
            for name in owners:
                owned.setdefault(name, []).append(row)
        else:
            plan.append(row)
    return ImportantPartition(
        {name: tuple(rows) for name, rows in owned.items()}, tuple(plan), tuple(outside)
    )


def findings_markdown(rows: list[FindingRecord]) -> str:
    """The table as a Markdown table. No evidence column: it is the review's own section,
    and a command's output does not fit in a cell. No status column either: every row
    here is open, and a cell that always says the same thing is context nobody reads."""
    head = (
        "| Severity | Scope | Category | Subtask | Location | Claim |\n"
        "| --- | --- | --- | --- | --- | --- |"
    )
    lines = [
        f"| {row['severity']} | {row['scope']} | {row['category']} "
        f"| {row['subtask']} | `{_shown_location(row['location'])}` | {_cell(row['claim'])} |"
        for row in rows
    ]
    return "\n".join([head, *lines]) if lines else "None open."


def _shown_location(location: str) -> str:
    """A copy row is shown by the place it points at; its identifier is for the Tech
    Writer's review alone."""
    parts = copy_location_parts(location)
    return location if parts is None else parts[2]


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def findings_section(state: TaskState) -> dict[str, str]:
    """The `sections` patch with the table as the roles read it: what is still open.

    Only the open rows, because this section is what lands whole in the next prompt; the
    raw record of every finding of every pass is the state, and the document's
    frontmatter from it. Written at the fan-in, the one place that sees every branch."""
    return {FINDINGS: findings_markdown(open_findings(state))}


def invariants_markdown(state: TaskState) -> str:
    """The plan's invariants as a prompt shows them, numbered in the order the state holds
    them: the Developer's coverage map (`domain/coverage.py`) names them `invariant N`,
    and both reviewers read the same numbers from here."""
    lines = state.get("invariants", [])
    return "\n".join(f"{n}. {line}" for n, line in enumerate(lines, 1)) or "- none"


def finished(
    status: Literal["discarded", "split", "tracker_only", "evaluated", "rerooted"], at: str
) -> FinishedPatch:
    """The patch that ends a task with no delivery: its `status` and `finished_at`, the
    clock the Reflector's decision gate reads (ADR-0056). The only place the key is set."""
    if status not in ("discarded", "split", "tracker_only", "evaluated", "rerooted"):
        raise ValueError(
            "finished_at is for discarded, split, tracker_only, evaluated and rerooted tasks, "
            f"not {status}"
        )
    return {"status": status, "finished_at": at}


def escalation(
    cls: EscalationClass,
    reason: str,
    *,
    cause: MechanicalCause | None = None,
    tracker_human: Sequence[str] = (),
    spec: SpecContract | None = None,
    spec_cause: SpecEscalationCause | None = None,
    design_cause: DesignCause | None = None,
) -> EscalationPatch:
    """The patch that escalates the task: `escalated`, the text for the human, and
    `escalation_class`, the closed reason `agentic.task.paused` groups pauses by. The
    only place either key is written, so a patch cannot carry one without the other.

    Returns a plain patch, not a full `TaskState`: every caller folds it into a bigger
    literal with `**`, the same shape `apply` folds any patch into the whole state.

    `cause` (GH-593) is the closed `MechanicalCause` the raise site knew from the error's class
    and recorded type, never from `reason`'s text. It is always written, `None` for a judgment
    escalation, so a mechanical cause of an earlier pause cannot outlive it.

    `tracker_human` (GH-620) is the hashes of the typed tracker items this `questions` pause
    raised. It is written only when it is not empty: any other escalation leaves the key out, so
    the pending hashes survive it through the `last` reducer and only `resumed` clears them. It
    is not a `MechanicalCause`: the pause stays a human's. It is refused with another class or
    with a `cause`, so a mechanical pause never carries a human's items.

    `spec` (GH-594) is the task's `state.get("spec")`; the graph's empty default (`{}`) is no
    spec, like `None`. Every call site that can raise a
    `questions` about the spec's behaviour passes it. With a spec, a `questions` escalation
    needs a `spec_cause` (`contradiction`, `conflict` or `data_loss`), still under class
    `questions`: it is no new class and no `MechanicalCause`. The key `spec_cause` is written
    only when a spec is given (`None` for any other pause, so a cause cannot outlive its
    pause); without a spec the patch is exactly the keys above. `spec_cause` is refused
    with another class, with a `cause`, or without a spec: a programming error, `ValueError`.

    `design_cause` is why a `questions` pause asks the owner for the design direction. Written
    only when given (cleared otherwise by `resumed`), refused with another class, with a `cause`
    or with a `spec_cause`. It never goes into `cause`: the poller would read it as mechanical."""
    has_spec = bool(spec)
    if design_cause is not None and cls != "questions":
        raise ValueError(f"design_cause belongs to a questions escalation, not {cls!r}")
    if design_cause is not None and cause is not None:
        raise ValueError("design_cause is a human's pause: it takes no mechanical cause")
    if design_cause is not None and spec_cause is not None:
        raise ValueError("design_cause and spec_cause are two different pauses")
    if has_spec and cls == "questions" and spec_cause is None:
        raise ValueError("a spec delivery's questions escalation needs a spec_cause")
    if spec_cause is not None and cls != "questions":
        raise ValueError(f"spec_cause belongs to a questions escalation, not {cls!r}")
    if spec_cause is not None and cause is not None:
        raise ValueError("spec_cause is a human's pause: it takes no mechanical cause")
    if spec_cause is not None and not has_spec:
        raise ValueError("spec_cause belongs to a spec delivery: there is no spec")
    if tracker_human and cls != "questions":
        raise ValueError(f"tracker_human belongs to a questions escalation, not {cls!r}")
    if tracker_human and cause is not None:
        raise ValueError("tracker_human is a human's pause: it takes no mechanical cause")
    patch: EscalationPatch = {
        "escalated": reason,
        "escalation_class": cls,
        "escalation_cause": cause,
    }
    if tracker_human:
        patch["tracker_human"] = list(tracker_human)
    if has_spec:
        patch["spec_cause"] = spec_cause
    if design_cause is not None:
        patch["design_cause"] = design_cause
    return patch


def spec_delivery(state: TaskState) -> bool:
    """Whether the task is a spec delivery (GH-594): `state["spec"]` is non-empty. The graph's
    empty default (`{}`) is no spec. `escalation` reads the same signal, `bool(spec)`, so the
    two cannot disagree. A `spec_delivery` record also exists in the state and the document, for
    measurement only: `document.render` writes it through `spec_delivery.recorded`, `parse` reads
    it back, and no rule or node consults it."""
    return bool(state.get("spec"))


def tracker_item_pause(state: TaskState) -> bool:
    """Whether the task is paused on typed tracker items (GH-620): `tracker_human` holds the
    hashes of the items a person has not answered. The one place that reads it, for its four
    callers: `resume.py`, the graph's `pause` node, `landing_plan.release` and
    `drawing_answer.prompt_cause`."""
    return bool(state.get("tracker_human"))


def unmergeable(subtask_id: str, dependency: str, conflict: str) -> dict[str, Any]:
    """The patch when a subtask's dependency cannot be brought into its branch: the
    Developer never starts, so nothing is paid, and the human untangles the two
    branches. Not a role failure and not a return: no role did anything wrong."""
    return {
        # No role ran, so nothing seeded `current_role` the way `run_role` does: the
        # human reading "paused: <role>" must see whose subtask stopped, not whoever
        # wrote last.
        "current_role": DEVELOPER.name,
        "status": WAITING_ON_HUMAN,
        **escalation(
            "unmergeable",
            (
                f"subtask {subtask_id!r} cannot start on {dependency!r}: "
                f"the merge does not apply. Merge the two branches by hand in the "
                f"subtask's worktree, then resume; an answer alone changes nothing here."
                f"\n\n{conflict}"
            ),
        ),
    }


# Leftover conflict markers at the start of a line, the only shape git itself ever
# writes: a marker mid-line is prose about the format (docs, a shell one-liner), never
# what a merge left behind. `re.M` so `^` matches the start of every line, not just the
# start of the string.
_CONFLICT_MARKER = re.compile(r"^(<<<<<<<|=======|>>>>>>>)", re.M)


def has_conflict_markers(text: str) -> bool:
    """Whether `text` still carries a leftover conflict marker (the request's own
    closing criterion: staging or committing a marker-laden file is not a resolution,
    whatever git's own conflict bookkeeping says once it is added or committed). Pure,
    over the file's own content: `Workspace.dependency_state` is the only caller that
    reads a path off disk to get that content in the first place."""
    return bool(_CONFLICT_MARKER.search(text))


def dependency_before(dep_state: DependencyState) -> Literal["skip", "hand_over", "attempt"]:
    """What `develop()` does about one dependency before it ever calls
    `Workspace.merge_keeping_conflicts`, decided from `DependencyState` alone, no git
    call of its own: a merge already in progress (`merge_in_progress`) wins over
    everything else, because running a merge on top of an unfinished one is not a
    thing git allows and is exactly the state a human may have been resolving by hand
    after `unmergeable`'s own instruction — so it is handed to the Developer as it
    stands, never re-attempted. Failing that, a dependency already `contained` needs no
    merge at all. Anything else is worth a genuine attempt."""
    if dep_state.merge_in_progress:
        return "hand_over"
    if dep_state.contained:
        return "skip"
    return "attempt"


def dependency_after_attempt(outcome: MergeOutcome) -> Literal["clean", "hand_over", "unmergeable"]:
    """What `develop()` does with a fresh `MergeOutcome`, right after
    `Workspace.merge_keeping_conflicts` returns: no reason at all is a clean merge,
    nothing more to do; a reason with conflicted paths is a Developer's to resolve; a
    reason with none — an unknown branch, a dirty tree, a git error — is nothing a
    Developer turn could act on, so it escalates the same way today's `merge` already
    does, immediately, the cost this task must not add for a dependency nobody could
    ever have resolved."""
    if outcome.reason is None:
        return "clean"
    if outcome.conflicted_paths:
        return "hand_over"
    return "unmergeable"


def dependency_delivered(dep_state: DependencyState) -> bool:
    """Whether a dependency verifiably landed, once the Developer's turn is over: the
    branch is an ancestor of the delivered head, no merge is left in progress, and none
    of the paths scanned for markers still holds one — ancestry alone is satisfiable by
    a `git add` on a marker-laden file followed by a commit, exactly the shape the
    request's own closing criterion names, so all three facts have to hold together."""
    return dep_state.contained and not dep_state.merge_in_progress and not dep_state.marked_paths


def dependency_unresolved_reason(dep_state: DependencyState) -> str:
    """The material `unmergeable`'s own `conflict` argument carries when a Developer's
    attempt did not settle a dependency: which of the three facts
    `dependency_delivered` checks is still unsettled, named plainly, so the escalation
    says more than a bare "no"."""
    if dep_state.merge_in_progress:
        return "a merge is still in progress in the worktree."
    if dep_state.marked_paths:
        listed = ", ".join(f"`{p}`" for p in dep_state.marked_paths)
        return f"conflict markers are still in: {listed}."
    return "the dependency is still not on the branch."


def merge_notice(
    dependency: str, branch: str, conflicted_paths: Sequence[str], docs: Docs | None = None
) -> str:
    """The per-case text a Developer reads when its dependency does not apply clean
    (gym #16's own two escalations, a hunk a human deleted in one turn): what carries
    markers, how to take one side of a file without the strategy the cage denies
    outright (`git checkout --theirs`, `hooks.SWITCH`), and what never to reach for
    instead — `-s ours`, `-X ours` and `-X theirs` decide a whole file or a whole
    merge by strategy, never the conflicting lines a hand resolution keeps both
    intents over. A product that declares `docs` gains `conflict_line`: its generated files
    are regenerated, never merged by hand."""
    listed = "\n".join(f"- `{p}`" for p in conflicted_paths) or "(none reported)"
    return (
        f"The dependency `{dependency}` (`{branch}`) does not apply clean on top of "
        f"your branch. These paths carry conflict markers:\n\n{listed}\n\n"
        "Resolve them, run the declared checks, and commit the merge before you start "
        "your own brief. `git restore --ours <path>` or `git restore --theirs <path>` "
        "is how you take one side of a file whole; `git checkout --theirs <path>` is "
        "denied by the cage, so do not ask to widen it, use `git restore` instead. "
        "Never `git merge -s ours`, `-X ours` or `-X theirs`: those decide a whole "
        "side of the merge by strategy, and this one is resolved file by file, keeping "
        "both intents, the way a human already did for this exact shape of conflict. "
        "The conflicted paths and the diff against the dependency branch will be "
        "written into your section for the review to check." + conflict_line(docs)
    )


def screens_notice(screens: Sequence[str], compare: str | None) -> str:
    """The turn-message text telling the Developer to look at its comparisons before
    delivering (ADR-0040), the way `merge_notice` tells it about a dependency. Empty
    `screens` means this subtask names none: the caller does not add this notice to
    the turn message at all, the same way `plan_view._brief` projects no `Screens:`
    line. `compare` is the product's declared command (`design.compare`), or `None`
    when the product declares no `design` block: the Developer still gets the names of
    its screens, told plainly that no comparison exists to run."""
    listed = "\n".join(f"- `{s}`" for s in screens)
    if compare is None:
        return (
            f"Your subtask's screens, from the plan:\n\n{listed}\n\n"
            "The product declares no `design` block, so there is no comparison to run: "
            "build to the brief and the screens named above."
        )
    return (
        f"Before you deliver, look at the comparisons for your screens:\n\n{listed}\n\n"
        f"Run `{compare}` in your checkout and read what it writes, one comparison per "
        "screen above, side by side with the prototype at the same width."
    )


# The definition-side design branch (ADR-0040): UX Designer writes the flow, UX Lead
# validates it with a walk, UI Designer writes the screens design over the validated
# flow, UI Lead validates it, and PM consolidates both into the PRD. All five run
# between PM's own validation and the plan, with `status` left at `definition_ready`
# throughout -- ADR-0026 freezes `Status`, so no new value marks a position inside this
# branch. `design_step` is the one place that answers "which node is next", from run
# recency alone; `after_validate`, each design node's own `after_*` and `resume_target`
# all call it, and only it, before falling through to `plan` (no other code computes
# this position, the plan's own invariant).


def design_applies(state: TaskState) -> bool:
    """Whether this task runs the design branch at all (ADR-0040): a feature, with
    `touches_ui` among the validated flags. Never a bug, never a platform enhancement,
    and never a feature PM did not flag -- `FIRST_NODE`'s own fork decides the path by
    `type`, and this is the narrower condition inside the feature path alone."""
    return state.get("type") == "feature" and bool(state.get("flags", {}).get("touches_ui"))


DESIGN_GATE = "design_gate"
DESIGN_QUESTION = "design_question"


def design_gate_due(state: TaskState) -> bool:
    """Whether the design direction gate is due: the design branch applies, the recorded reading
    (`state["design_direction"]`) is absent or not `ready`, and UX Designer has no run. A failed
    attempt never enters `runs`, so it does not count: the gate stays due until a draw lands.
    A spec delivery is never due, `design_applies` aside: the slice carries the screens.

    `_design_ladder` calls it as its first rung, so `design_step` is the one place that names the
    gate node."""
    if spec_delivery(state) or not design_applies(state):
        return False
    record = state.get("design_direction")
    # The graph's own channel for a `TypedDict` field starts as `{}`, not as no key: both read as
    # no reading yet.
    if record and record["state"] == "ready":
        return False
    return _latest_index(state, UX_DESIGNER.name) is None


def copy_applies(state: TaskState) -> bool:
    """Whether this task has its texts written and reviewed (README.md, 4): a feature, with
    `touches_copy` among the validated flags. The only reader of that flag that gates the copy
    branch; `touches_person` reads it with no type filter, for the notifier."""
    return state.get("type") == "feature" and bool(state.get("flags", {}).get("touches_copy"))


def touches_person(state: TaskState) -> bool:
    """Whether the validated flags say the task touches UI or copy, whatever its type: what a
    person notices when it lands. The one reader the notifier uses (GH-1056)."""
    # Today only features carry these flags, so no type filter is needed.
    flags = state.get("flags", {})
    return bool(flags.get("touches_ui") or flags.get("touches_copy"))


def _latest_index(state: TaskState, section: str) -> int | None:
    """The position, in `state["runs"]`, of the latest run that wrote `section`
    (`run.get("section", run["role"])`, the same key every version-counting reader of
    `runs` already uses), or `None` when none ever did. Positions, not timestamps:
    every node of this branch runs one at a time, never two at once, so the order
    runs land in this one list already is the order they happened in, and comparing
    indices is comparing recency."""
    idx = None
    for i, run in enumerate(state.get("runs", [])):
        if run.get("section", run["role"]) == section:
            idx = i
    return idx


def _pair_returns(state: TaskState, pair_key: str) -> int:
    """How many returns `change_history` records for `pair_key`, read by its own key
    (never by `category` alone: PM's PRD returns and a lead's own returns share the
    `definition` category, and only the pair tells them apart)."""
    return sum(1 for h in state.get("change_history", []) if h["pair"] == pair_key)


def _run_count(state: TaskState, section: str) -> int:
    return sum(1 for r in state.get("runs", []) if r.get("section", r["role"]) == section)


def pm_final_approved_version(state: TaskState) -> int:
    """The `version` of the latest `PM: final validation` run while it stands as the live
    approval, `0` otherwise (GH-374). A run is the live approval exactly when the PM->Tech
    Lead returns of `change_history` have not caught up with how many times PM ran, the
    return-matches-run counting `_lead_satisfied` uses. The only reader of that fact: nothing
    else counts PM runs against PM->Tech Lead returns."""
    if _pair_returns(state, PAIR_PM_TECH_LEAD.key) >= _run_count(state, PM_FINAL.name):
        return 0
    latest = 0
    for run in state.get("runs", []):
        if run.get("section", run["role"]) == PM_FINAL.name:
            latest = run.get("version", 1)
    return latest


def _lead_satisfied(
    state: TaskState,
    thinker_section: str,
    lead_section: str,
    pair_key: str,
    newer_than: int | None,
) -> bool:
    """Whether `lead_section`'s latest run stands as a current, approving verdict over
    `thinker_section`'s latest write: a run exists, it is at least as new as that write
    and than `newer_than` (the staleness baseline: the latest Product Analyst PRD run
    for a UX Lead check, the latest UX Designer run for a UI Lead one; `None` reads
    as nothing to be newer than), and it was not itself a return.

    No `RoleRun` carries a verdict, so a return is told apart from an approval by
    counting instead: `_pair_returns(pair_key) < _run_count(lead_section)` holds
    exactly when the lead's latest run has not yet been matched by a return of its
    own pair, true for every path this branch's own routing can reach -- a return
    always sends the thinker back before the lead can run again, in the same pass or,
    past the pair's limit, after the human's resume -- except one no acceptance
    scenario exercises: a return immediately following an unrelated stale re-run of
    the same lead, which this reads as an approval instead of a pending return."""
    thinker_idx = _latest_index(state, thinker_section)
    lead_idx = _latest_index(state, lead_section)
    if thinker_idx is None or lead_idx is None or lead_idx < thinker_idx:
        return False
    if newer_than is not None and newer_than > lead_idx:
        return False
    return _pair_returns(state, pair_key) < _run_count(state, lead_section)


def design_step(state: TaskState) -> str | None:
    """Which design node runs next (ADR-0040), ordered by run recency alone -- no new
    persisted status, ADR-0026's own freeze on `Status`. `None` when this task does
    not run the branch at all (`design_applies`), or when every step is already
    satisfied: either way, the caller falls through to `plan`.

    The ladder, in order: UX Designer writes when it has no run; UX Lead walks when it
    has not yet validated UX Designer's latest write; UX Designer writes again when
    UX Lead's latest run returned it, or when a newer PRD run (a consolidation return
    to Product Analyst, followed by a new PRD) makes its old approval stale. The same
    three-way ladder repeats for UI Designer/UI Lead, staled by a newer UX Designer
    run instead of a newer PRD one (`ui_screens is stale when UX Designer is newer than
    UI Lead's approval`, the plan's own wording) -- never by the PRD directly,
    since a PRD new enough to matter already reopened `ux_flow` first, and from there a
    fresh UX Designer run is what makes UI's own step stale in turn. Consolidation is
    last, due once both leads are satisfied and no `PM: consolidation` run is newer
    than both of their approvals.

    The last rung is the texts (`write_copy`, README.md 4): due on a feature that touches
    copy once the design branch, when it applies, is done, and no `Tech Writer` run is
    newer than the latest Product Analyst run and the latest consolidation. The name stays
    though the ladder is no longer only the design's.

    `None` for a spec delivery (GH-594): the slice carries the screens, so no design node or
    texts run. It reads `spec_delivery`, not `skips_definition`: the light or internal path
    must not silence the ladder for a task promoted to full."""
    if spec_delivery(state) or not (design_applies(state) or copy_applies(state)):
        return None
    prd_idx = _latest_index(state, PRODUCT_ANALYST.name)
    if design_applies(state) and (step := _design_ladder(state, prd_idx)):
        return step
    if not copy_applies(state):
        return None
    writer_idx = _latest_index(state, TECH_WRITER.name)
    newest = max(
        (i for i in (prd_idx, _latest_index(state, PM_CONSOLIDATOR.name)) if i is not None),
        default=None,
    )
    return (
        "write_copy" if writer_idx is None or (newest is not None and writer_idx < newest) else None
    )


def _design_ladder(state: TaskState, prd_idx: int | None) -> str | None:
    """The design rungs of `design_step`, in order, `None` once all are satisfied. The gate is
    the first: no UX Designer run yet and no `ready` reading of the product's design direction."""
    if design_gate_due(state):
        return DESIGN_GATE
    ux_idx = _latest_index(state, UX_DESIGNER.name)
    if ux_idx is None:
        return "ux_flow"
    ux_lead_idx = _latest_index(state, UX_LEAD.name)
    if ux_lead_idx is None or ux_lead_idx < ux_idx:
        return "ux_walk"
    if not _lead_satisfied(state, UX_DESIGNER.name, UX_LEAD.name, PAIR_UX_LEAD.key, prd_idx):
        return "ux_flow"
    ui_idx = _latest_index(state, UI_DESIGNER.name)
    if ui_idx is None:
        return "ui_screens"
    # The owner's design question (GH-1357), read only through `design_answer`: ask, then reread
    # the direction, then rerun UI Designer. Unreachable while `design_questions` is empty.
    if design_answer.open_question(state):
        return DESIGN_QUESTION
    if design_answer.reread_due(state) or design_answer.reread_unsettled(state):
        return DESIGN_GATE
    if design_answer.rerun_due(state):
        return "ui_screens"
    ui_lead_idx = _latest_index(state, UI_LEAD.name)
    if ui_lead_idx is None or ui_lead_idx < ui_idx:
        return "design_review"
    if not _lead_satisfied(state, UI_DESIGNER.name, UI_LEAD.name, PAIR_UI_LEAD.key, ux_idx):
        return "ui_screens"
    consolidation_idx = _latest_index(state, PM_CONSOLIDATOR.name)
    if consolidation_idx is None or consolidation_idx < max(ux_lead_idx, ui_lead_idx):
        return "consolidate"
    return None


def design_effect_by_role(state: TaskState) -> dict[str, int]:
    """Per role slug, how many of this task's returns and blocking design items trace
    to it (§11): a lead's own returns (`change_history`, by its pair), plus every
    `blocking` item any design role raised (`design_items`, by `role_slug`). Ships with
    its own test; nothing in this task reads it back."""
    counts: dict[str, int] = {}
    for h in state.get("change_history", []):
        if h["pair"] == PAIR_UX_LEAD.key:
            counts[UX_LEAD.slug] = counts.get(UX_LEAD.slug, 0) + 1
        elif h["pair"] == PAIR_UI_LEAD.key:
            counts[UI_LEAD.slug] = counts.get(UI_LEAD.slug, 0) + 1
    for item in state.get("design_items", []):
        if item["kind"] == "blocking":
            counts[item["role_slug"]] = counts.get(item["role_slug"], 0) + 1
    return counts


def design_observations_markdown(items: Sequence[DesignItemRecord]) -> str:
    """The `## Observations on the design` table `deliver` appends (ADR-0040): role,
    step, text, the same cell-escaping `findings_markdown` uses so a stray `|` in a
    design item's own text cannot break the table. Called only when `items` is
    non-empty; an empty table is not a shape this ever has to render."""
    head = "| Role | Step | Text |\n| --- | --- | --- |"
    lines = [f"| {i['role_slug']} | {_cell(i['step'])} | {_cell(i['text'])} |" for i in items]
    return "\n".join([head, *lines])


def resumed_after_unmergeable(state: TaskState, subtask_id: str, branch: str, head: str) -> str:
    """What a Developer with a session on record but no review section reads on this
    run: the document shape only this task's path creates, because the previous run
    escalated `unmergeable` before any review could happen, so
    `returned_developer_delta` — gated on the subtask actually carrying `returned` —
    is not what resumes it. Names why it is running, since a resumed session otherwise
    has no idea; the branch and its current head, since the checkout may have moved;
    which paths were conflicted when this session last ran; and that a human may
    already have resolved the merge by hand in this worktree, reading `unmergeable`'s
    own instruction — so if the dependency is in and the tree is clean, it proceeds
    with its brief instead of hunting for work to redo."""
    subtask = state.get("subtasks", {}).get(subtask_id, {})
    paths = subtask.get("conflicted_paths", [])
    listed = "\n".join(f"- `{p}`" for p in paths) if paths else "(none recorded)"
    return (
        f"This run resumes your session on branch `{branch}`, now at `{head}`. Your "
        "previous attempt escalated because a dependency did not merge clean; the task "
        "paused, and a human may already have resolved it by hand in this worktree "
        "before resuming — that is exactly what the escalation asked for. These paths "
        f"carried conflict markers when this session last ran:\n\n{listed}\n\n"
        "If the dependency is already in and the tree is clean, proceed with your "
        "brief; do not go looking for work to redo."
    )


# The step a checkout whose git object store could not be healed fails at (GH-1296): not a
# product's `setup` step but the system's own, so `setup_unprepared` words it differently.
OBJECTS_STEP = "git objects"


def objects_reason(common_dir: str, command: str, tail: str, retry_at: datetime) -> str:
    """The one text of the objects escalation (GH-1296), for the human: the checkout's git
    object store has objects the remote could not restore after a power cut, repair it by hand
    and resume, and from `retry_at` on the heal looks again by itself. Ends with the fenced
    `command` (the caller's: the checkout module alone spells it) and the fsck tail."""
    return (
        f"the checkout's git object store at {common_dir} has objects the remote could not "
        f"restore after a power cut, so no role starts. Repair it by hand and resume; an "
        f"answer alone changes nothing here. From {retry_at.isoformat(timespec='seconds')} on "
        f"the heal checks again by itself."
        f"\n\n```text\n$ {command}\n{presubmit.tail(tail)}\n```"
    )


def objects_retry_at(at: datetime) -> datetime:
    """When the heal verifies again an escalation stamped at `at`."""
    return at + timedelta(seconds=git_objects.HEAL_CORRUPT_RETRY_S)


def rerooted(state: TaskState) -> bool:
    """Whether the task's work moved to another issue: its loaded document holds
    `rerooted_as`. Reads the key, never the status. No production caller yet."""
    return "rerooted_as" in state


def objects_paused(state: TaskState) -> tuple[str, datetime] | None:
    """The `(common_dir, at)` of the document's `objects_pause` (GH-1296), read with `get` and
    nothing else: `None` when the key is missing, malformed or its instant unreadable."""
    pause = state.get("objects_pause")
    if not isinstance(pause, dict):
        return None
    common_dir = pause.get("common_dir")
    at = instant.parse_instant(pause.get("at"))
    if not isinstance(common_dir, str) or at is None:
        return None
    return common_dir, at


def objects_escalated(state: TaskState, now: datetime) -> bool:
    """Whether the objects escalation still holds at `now`: true only while `now` is before the
    pause's `at` plus `HEAL_CORRUPT_RETRY_S`. False for a document with no readable pause: one
    older than the key never holds a heal back."""
    paused = objects_paused(state)
    return paused is not None and now < objects_retry_at(paused[1])


def setup_escalation(
    branch: str,
    step: str,
    command: str,
    output: str,
    *,
    common_dir: str | None = None,
    at: datetime | None = None,
) -> dict[str, Any]:
    """The escalation half of `setup_unprepared`: the `setup` class and its text, with no status
    and no role, for the caller whose task is not at the start of its road (`land`, GH-1296).

    `OBJECTS_STEP` is worded by `objects_reason` and also writes `objects_pause`, the typed
    record `objects_escalated` reads; no other step writes the key."""
    if step == OBJECTS_STEP and common_dir is not None and at is not None:
        text = objects_reason(common_dir, command, output.partition("\n")[2], objects_retry_at(at))
        return {
            **escalation("setup", text),
            "objects_pause": {"common_dir": common_dir, "at": at.isoformat(timespec="seconds")},
        }
    return dict(
        escalation(
            "setup",
            (
                f"the product's setup step {step!r} failed on {branch!r}: the checkout "
                f"has no environment to work in, so no role starts. Fix the step, or "
                f"the product's `setup` in `.agentic/stack.yaml`, and resume; an answer "
                f"alone changes nothing here."
                f"\n\n```text\n$ {command}\n{presubmit.tail(output)}\n```"
            ),
        )
    )


def setup_unprepared(
    role: Role,
    branch: str,
    step: str,
    command: str,
    output: str,
    *,
    common_dir: str | None = None,
    at: datetime | None = None,
) -> dict[str, Any]:
    """The patch when the product's setup does not prepare a checkout the system just
    made. Not a role failure and not a return: no role has run, and an environment that
    will not build is not something a model fixes (issue #37). The step, the command and
    its last lines travel, because the human fixes this outside the system."""
    return {
        # No role ran, so nothing seeded `current_role`: the human must see who was
        # about to start, not whoever wrote last.
        "current_role": role.name,
        "status": WAITING_ON_HUMAN,
        **setup_escalation(branch, step, command, output, common_dir=common_dir, at=at),
    }


def limit_reached(
    pair: Pair, limit: int, reason: str, *, rows: Iterable[Mapping[str, object]]
) -> str:
    """The escalation text when `pair` used up its returns: the pair, the limit and the
    verifier's reason, written for the human.

    The text is public. `rows` is the task's raw `findings`: with a `security` row among
    them, at any status, severity or subtask, the areas stand in for `reason`, which may
    quote it."""
    return f"{pair.key} hit {limit} returns: {security_surface.security_reason(rows) or reason}"


def return_repeated(
    pair: Pair,
    keys: Sequence[tuple[str, str]],
    reason: str,
    *,
    rows: Sequence[Mapping[str, object]] = (),
    task_id: str = "",
) -> str:
    """The escalation text when `pair` returned the same findings again (GH-1489): the pair,
    each repeated `(file, category)` once, in order, and the verifier's reason.

    A `security` key never prints its file: after the others comes the public text of each
    `security` row in `rows`, once. `reason` is not sanitised here: the caller passes one
    that is safe to publish."""
    security = security_surface.SECURITY_CATEGORY
    named = [f"{file} ({kind})" for file, kind in dict.fromkeys(keys) if kind != security]
    shown = [security_surface.public_text(row, task_id) for row in rows]
    if not any(shown) and any(kind == security for _, kind in keys):
        shown = [security_surface.public_text({"category": security}, task_id)]
    named += dict.fromkeys(text for text in shown if text is not None)
    return f"{pair.key} returned the same findings again: {', '.join(named)}. {reason}"


# The motive of a failed attempt (issue #66; `docs/product/role-failures.md`): "the
# motive of an attempt that failed, and of the escalation that follows two of them,
# never has an empty or tautological diagnostic part". Two SDK shapes report a broken
# attempt (`ResultError`, which structurally carries an exit code, and the error
# `ResultMessage`, which structurally cannot), so `failure_motive` is fed a value
# object instead of either one directly: the tiered rule becomes one function with
# pure inputs and outputs, testable with no SDK and no CLI. `exception_motive` is the
# sibling for the raise sites whose material is a caught exception, not an SDK report.
# `motive`, last, is the choke point every `AttemptFailed` passes through
# (`application/ports.py`): it is what makes the guarantee hold at every raise site by
# construction, the ten today and any not yet written, instead of by each site's care.


# The exact tier-3 "nothing at all" text `failure_motive` falls back to when `report`
# carries neither a cause nor any metadata nor an exit code: `max_turns_motive`
# compares against it, once, instead of re-deriving that emptiness itself.
_NO_DETAIL_REPORTED = "the SDK reported no cause and no exit code"


@dataclass(frozen=True)
class ReportedFailure:
    """What the harness reported about a broken attempt, in the shape `failure_motive`
    composes from, whichever SDK object carried it. A value object (equality by value,
    no identity): it exists only to let the tiered rule be tested without the SDK."""

    subtype: str | None = None
    errors: tuple[str, ...] = ()
    result: str | None = None
    api_error_status: int | None = None
    terminal_reason: str | None = None
    exit_code: int | None = None


def failure_motive(report: ReportedFailure) -> str:
    """The motive for a broken attempt, composed from everything the SDK reported, in
    the order that names the cause first: the incident this task fixes (issue #66) is
    exactly the order gone missing — `subtype="success"` and empty `errors`, with the
    "API Error: ..." prose sitting unread in `result`.

    Tier 1: `result`'s prose when it strips non-empty, else the stripped, non-empty
    `errors` joined by `; ` (an entry equal to the prose is dropped, so nothing
    repeats). Tier 2, when tier 1 has nothing: "the SDK reported no message", plus
    whatever of `subtype` (never `success`, which names the loop finishing, not a
    cause), `terminal_reason` and `api_error_status` is present. Tier 3, when tier 2
    has nothing either: `exit_code` named in words when a `ResultError` carried one,
    or a report that carries none said as such — the `ResultMessage` site structurally
    has none, so a formatted `None` is a tautology this never reaches. `exit_code`
    itself rides alongside tier 1 and tier 2's parenthesised metadata too, last, never
    formatted when absent."""
    cause = _cause(report)
    core = _metadata_core(report)
    exit_part = f"exit code {report.exit_code}" if report.exit_code is not None else None
    metadata = ", ".join([*core, *([exit_part] if exit_part else [])])
    parens = f" ({metadata})" if metadata else ""
    if cause:
        return f"{cause}{parens}"
    if core:
        return f"the SDK reported no message{parens}"
    if exit_part:
        return f"the SDK ended with exit code {report.exit_code} and reported no cause"
    return _NO_DETAIL_REPORTED


def failure_reason(report: ReportedFailure) -> FailureReason:
    """`agentic.role.failures`'s reason for a broken attempt (ADR-0029), fed the same
    `ReportedFailure` `failure_motive` composes from — one value, one reading, so the
    two can never disagree. Reads no prose (ADR-0004, sixth addendum) and no
    `exit_code` (`_reported_result` structurally carries none). Precedence, since more
    than one clause can hold at once:

    1. A budget subtype (`"budget" in (report.subtype or "")`) -> `limit`: our own
       per-attempt cap is a fact about our configuration, and it is definitive over
       whatever else the report carries.
    2. `api_error_status == 429` -> `account_limit`: an account's own quota (session,
       spend or rate), never the sub-cause, which is prose and stays unread here.
    3. `500 <= api_error_status < 600` -> `upstream`: the provider's own server, by
       range rather than by an enumeration a new status code could silently miss.
    4. `subtype == "error_max_structured_output_retries"` or
       `terminal_reason == "structured_output_retry_exhausted"` -> `schema`: the CLI
       exhausting its own structured-output retries, a relabelling of what the
       glossary's Fallo de rol already names, not a new value.
    5. `terminal_reason == "api_error"` with no `api_error_status` at all -> `network`
       (issue #137): the harness reported an API error with no HTTP status to read,
       the shape a downed network or DNS (`EAI_AGAIN`) leaves, never read from the
       prose that happens to name it.
    6. Anything else -> `sdk`: the harness broke in a way none of the named facts
       covers.
    """
    subtype = report.subtype or ""
    if "budget" in subtype:
        return "limit"
    if report.api_error_status == 429:
        return "account_limit"
    if report.api_error_status is not None and 500 <= report.api_error_status < 600:
        return "upstream"
    if subtype == "error_max_structured_output_retries":
        return "schema"
    if report.terminal_reason == "structured_output_retry_exhausted":
        return "schema"
    if report.terminal_reason == "api_error" and report.api_error_status is None:
        return "network"
    return "sdk"


def space_narrowed(
    reason: FailureReason, space: SpaceReading | None, floor_bytes: int, enospc: bool
) -> FailureReason:
    """`reason` narrowed to `disk_full` when the disk, not the role, broke the attempt
    (GH-391, ADR-0069): an `ENOSPC` caught as structured data in the system's own process
    (`enospc`), or a reading taken after the attempt broke that shows free bytes under
    `floor_bytes` or free inodes under `INODE_FLOOR`. Derived only from those measured
    facts, never from the error's text. `limit` is our own per-attempt cap, a fact about
    our configuration that no disk reading outranks: it is returned unchanged, as is any
    reason when there is no reading and no `ENOSPC`."""
    if reason == "limit":
        return reason
    if enospc:
        return "disk_full"
    if space is not None and (space.free_bytes < floor_bytes or space.free_inodes < INODE_FLOOR):
        return "disk_full"
    return reason


def max_turns_motive(max_turns: int, report: ReportedFailure) -> str:
    """The motive for an attempt the harness cut for `error_max_turns`
    (`docs/product/role-failures.md` §1; issues #69, #81): the cutoff, named first, so
    a spent budget never reads as a ruling about the product (the invariant every
    raise site of this kind honours). `report.subtype` is always `error_max_turns`
    here — that is how a raise site knows to call this — so folding it into the detail
    the way `failure_motive` folds every other `subtype` would repeat what the leading
    sentence already says, the same tautology issue #66 fixed for a different field;
    dropped, so only genuine SDK prose, a terminal reason, an HTTP status or an exit
    code tells the human what the role was doing when its turns ran out. When there is
    none of that either, the bare sentence stands alone (tier 3 of the definition):
    `failure_motive`'s own "no cause" tier would only echo it back as new information
    it is not."""
    exhausted = f"max_turns ({max_turns}) exhausted without a result"
    detail = failure_motive(replace(report, subtype=None))
    return exhausted if detail == _NO_DETAIL_REPORTED else f"{exhausted}: {detail}"


def _cause(report: ReportedFailure) -> str:
    """Tier 1: the prose, then whatever of `errors` does not just repeat it."""
    result = (report.result or "").strip()
    errors = [text for e in report.errors if (text := e.strip())]
    if result:
        return "; ".join([result, *(e for e in errors if e != result)])
    return "; ".join(errors)


def _metadata_core(report: ReportedFailure) -> list[str]:
    """`subtype`, `terminal_reason` and `api_error_status`, present and stripped
    non-empty, in the order the motive shows them. `exit_code` is not here: it decides
    tier 3's wording on its own (`failure_motive`), and is appended to this same list,
    last, whenever either tier renders a parenthetical at all."""
    parts = []
    subtype = (report.subtype or "").strip()
    if subtype and subtype != "success":
        parts.append(f"subtype={subtype}")
    terminal = (report.terminal_reason or "").strip()
    if terminal:
        parts.append(f"terminal reason: {terminal}")
    if report.api_error_status is not None:
        parts.append(f"HTTP {report.api_error_status}")
    return parts


def exception_motive(exc: BaseException) -> str:
    """The motive's material when the raise site caught an exception instead of an SDK
    report: `str(exc)` when it strips non-empty, else the type name, so an exception
    raised with no arguments (`str(exc) == ""`) still names something."""
    text = str(exc)
    return text if text.strip() else f"{type(exc).__name__}, with no message"


MOTIVE_MAX_CHARS = 2000
_MOTIVE_HEAD_CHARS = 1600
_MOTIVE_TAIL_CHARS = 300
# C0 controls other than `\n` (0x0a) and `\t` (0x09): a stray one in a CLI's stderr or
# an API error's prose must not reach a Markdown comment or the document's frontmatter.
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f]")
# Three or more backticks: long enough to open a Markdown fence. Breaking every run
# with a zero-width space keeps the text readable while none of them can close or open
# one in the issue comment this motive lands in.
_CODE_FENCE = re.compile(r"`{3,}")


def _break_fences(text: str) -> str:
    return _CODE_FENCE.sub(lambda m: "\u200b".join(m.group()), text)


def _elide(text: str) -> str:
    """The choke point's cap: unchanged under `MOTIVE_MAX_CHARS`, otherwise the first
    `_MOTIVE_HEAD_CHARS` (where the prose leads, `API Error: ...` included) and the
    last `_MOTIVE_TAIL_CHARS` (where a CLI error often puts the actionable part,
    `resets 11:20pm` included), joined by a marker that says what it removed instead
    of silently splicing two halves together."""
    if len(text) <= MOTIVE_MAX_CHARS:
        return text
    head, tail = text[:_MOTIVE_HEAD_CHARS], text[-_MOTIVE_TAIL_CHARS:]
    elided = len(text) - _MOTIVE_HEAD_CHARS - _MOTIVE_TAIL_CHARS
    return f"{head}\n…[{elided} characters elided]…\n{tail}"


def motive(text: str, reason: FailureReason) -> str:
    """The choke point every `AttemptFailed` passes through (`application/ports.py`):
    the guarantee that a motive never has an empty or tautological diagnostic part
    holds here, once, instead of at every raise site's own care.

    In order: collapse `\\r\\n` to `\\n`; drop the C0 controls a stray one in stderr or
    an API error's prose could carry, keeping `\\n` and `\\t`; neutralise a run of
    backticks long enough to open a Markdown fence in the issue comment; then, if what
    is left strips to empty or ends at a colon (optionally trailing whitespace) — the
    shape of the 2026-09-17 incident's `run failed (success): ` — append a named
    placeholder after whatever prefix the site wrote, so the text still says which
    raise site had nothing; and last, cap the length, since none of the above bounds
    it and a CLI's stderr or a model's prose can run well past what a comment should
    carry."""
    normalized = _break_fences(_CONTROL_CHARS.sub("", text.replace("\r\n", "\n")))
    stripped = normalized.strip()
    if not stripped or stripped.endswith(":"):
        prefix = normalized.rstrip()
        joiner = " " if prefix else ""
        normalized = f"{prefix}{joiner}no cause reported (reason: {reason})"
    return _elide(normalized)


_LIMIT_REACHED = re.compile(r"^(.+?) (?:hit \d+ returns|returned the same findings again): ")


def pair_at_limit(reason: str | None) -> str | None:
    """The key of the pair whose limit an escalation reason reports (`limit_reached`), or that
    returned the same findings again (`return_repeated`, GH-1489): the one whose counter the
    human's answer resets (README.md, 3); None for any other escalation.

    Parses the text; kept as the fallback `returns_pair` uses for a document written
    before `escalation_class` existed (ADR-0003, addendum)."""
    match = _LIMIT_REACHED.match(reason or "")
    return match.group(1) if match else None


def returns_pair(state: TaskState) -> str | None:
    """Which pair's return counter a resume must reset: the pair a `returns`-class
    escalation named. `escalation_class` only says *that* it is a pair at its limit, not
    *which* pair (`returns` covers PM<->Product Analyst and Tech Lead<->Developer alike),
    so the pair itself still comes from the text `rules.escalation` wrote it into
    (`pair_at_limit`) — gated by the class when the state carries one, or by the text
    alone for a document written before `escalation_class` existed."""
    reason = state.get("escalated")
    if (cls := state.get("escalation_class")) is not None and cls != "returns":
        return None
    return pair_at_limit(reason)


def next_version(state: TaskState, section: str) -> int:
    """The number this delivery of the section gets: one more than its runs so far.
    Older runs without `section` wrote the section named after their role."""
    runs = state.get("runs", [])
    return 1 + sum(1 for r in runs if r.get("section", r["role"]) == section)


def superseded(section: str, version: int) -> str:
    """Section name a delivery keeps once a return replaces it."""
    return f"{section} (v{version})"


def next_section_version(state: TaskState, section: str) -> int:
    """The `N` a previous run of `section` is kept under as `section (vN)`: one more than the
    highest such key of `state["sections"]`, or 1 when there is none. Read from the keys only,
    never from a section's text, which may say anything (it holds a third party's words). A key
    that is not exactly `<section> (v<digits>)` is not a version."""
    pattern = re.compile(rf"{re.escape(section)} \(v(\d+)\)")
    found = (int(m[1]) for key in state.get("sections", {}) if (m := pattern.fullmatch(key)))
    return max(found, default=0) + 1


def last_session(state: TaskState, role_name: str, section: str) -> str | None:
    """The session id of the latest run of `role_name` that wrote `section`, to resume
    it; None when that role never wrote there, or only before a clean restart forgot the
    section's sessions (`task.TaskState.session_floor`)."""
    floor = state.get("session_floor", {}).get(section, 0)
    for run in reversed(state.get("runs", [])):
        if run["role"] == role_name and run.get("section", run["role"]) == section:
            if floor and run.get("version", 0) <= floor:
                return None
            return run.get("session_id") or None
    return None


def sections_for(state: TaskState, section: str, text: str) -> dict[str, str]:
    """The new section, plus its previous delivery as history on a return."""
    sections = {section: text}
    previous = state.get("sections", {}).get(section)
    if previous is not None:
        sections[superseded(section, next_version(state, section) - 1)] = previous
    return sections


# A retake (ADR-0014 addendum): an escalated interview resumes instead of repeating,
# whether it closed at the cap with questions the human just answered, or was cut short
# by a role failure or the task cap and carries no decision at all (README.md, 3).

INTERVIEW_RETAKE_ROUNDS = 2

# A request that carries a `## Decided` heading already settled its decisions in a grill
# with the human: its interviews run one round instead of the configured cap (ADR-0014,
# addendum of 2026-10-06). Removing a stage from this set disables the cap for it.
DECIDED_CAP_STAGES = frozenset({"definition", "solution"})


def decided(text: str, level: int = 2) -> bool:
    """Whether `text` has a heading of `level` that reads `Decided`: the one and only
    matcher of that heading. A mechanical check, never prose: a line outside fenced
    blocks (``` and ~~~ each toggle one) that is exactly `level` `#` characters, a
    space and the word, ignoring case, trailing whitespace and one trailing `:`. Level 2
    is the heading as the human writes it; level 3 reads the request back from a task
    document, where `document.demote` pushed it one level down."""
    heading = f"{'#' * level} decided"
    fenced = False
    for line in text.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        elif not fenced:
            candidate = line.rstrip()
            candidate = candidate.removesuffix(":")
            if candidate.lower() == heading:
                return True
    return False


def entering(task: TaskInput, *, cap: bool, carried: Carried | None = None) -> TaskInput:
    """`task` as it enters the graph: with `decided: True` when `cap` is on and its
    request carries the heading, and otherwise unchanged, with no key added. Called
    once, from `cli._run`; nothing else sets `decided`.

    `carried` is what the archived run hands this one (`landing.carry_over`; GH-239,
    ADR-0048, GH-297), read from its task document and never counted from issue comments.
    Its restart depth and cost become `landing_restarts` and `landing_cost_carried`, only
    when either is positive. Its `Human` section seeds `sections[HUMAN]` verbatim, when
    non-empty: the decisions keep their `### Decision N` headings, so `human_section`
    numbers the next one N+1, and the roles read them as settled. `None` adds no key."""
    entered = task
    if cap and decided(task["description"]):
        entered = {**entered, "decided": True}
    if carried is None:
        return entered
    if carried.restarts > 0 or carried.cost > 0:
        entered = {
            **entered,
            "landing_restarts": carried.restarts,
            "landing_cost_carried": carried.cost,
        }
    if carried.human:
        entered = {**entered, "sections": {HUMAN: carried.human}}
    return entered


def interview_cap(state: TaskState, spec: Interview, configured: int) -> int:
    """The rounds `spec` may run at this state: one for a decided request at a stage in
    `DECIDED_CAP_STAGES`, never above `configured`, and `configured` otherwise. A state
    with no `decided` key is not decided, whatever its request holds."""
    if state.get("decided") and spec.stage in DECIDED_CAP_STAGES:
        return min(1, configured)
    return configured


@dataclass(frozen=True)
class InterviewProgress:
    """Where a retaken interview picks up, computed once from `state["runs"]` so every
    reader of "how many rounds" — `interview()`'s own seeding, a test, a future panel —
    agrees, never a local counter, `len(transcript.rounds)`, or the section's Markdown.

    `rounds_done` is the interviewer's own runs of this interview's section, closing
    turn included: every round has exactly one interviewer run, whether it asked or
    closed, so counting those alone counts the rounds. `rounds_left` is the budget a
    retake gets on top of it: the whole cap for an interview that never ran a round,
    `INTERVIEW_RETAKE_ROUNDS` for one a retake resumes, whether that one closed having
    spent the ordinary cap or was cut short earlier. `sessions` is each seat — the
    interviewer, the interviewee — that has a session to resume, keyed by its slug; a
    seat that never delivered is simply absent, which is the cold path `interview.turn`
    already knows how to take. `invariants` is what `state["proposed_invariants"]`
    already holds (issue #42): an interview whose interviewer proposes invariants seeds
    its ephemeral transcript from it instead of starting empty; a fresh interview, or
    one with no such field in its schema, simply gets none."""

    rounds_done: int
    rounds_left: int
    sessions: dict[str, str]
    invariants: list[str] = field(default_factory=list)


def interview_rounds(state: TaskState, spec: Interview) -> list[RoleRun]:
    """The interviewer's own runs of `spec`'s section, closing turn included: every
    round has exactly one, so this is what counts the rounds. The only filter over
    `state["runs"]` that decides what an interview round is -- `interview_progress` and
    the poller's productive-retake count both read it, never a copy of the predicate."""
    return [
        r
        for r in state.get("runs", [])
        if r.get("section", r["role"]) == spec.section and r["role"] == spec.interviewer.name
    ]


def interview_progress(state: TaskState, spec: Interview, max_rounds: int) -> InterviewProgress:
    """`InterviewProgress` for `spec` at this state, against `max_rounds` (the ordinary
    cap, `cfg.interview_max_rounds`): zero rounds done and the whole budget for an
    interview that never ran, whatever a retake already spent otherwise."""
    rounds_done = len(interview_rounds(state, spec))
    cap = interview_cap(state, spec, max_rounds)
    rounds_left = max(cap - rounds_done, min(INTERVIEW_RETAKE_ROUNDS, cap))
    sessions = {
        role.slug: session
        for role in (spec.interviewer, spec.interviewee)
        if (session := last_session(state, role.name, spec.section))
    }
    invariants = list(state.get("proposed_invariants", []))
    return InterviewProgress(rounds_done, rounds_left, sessions, invariants)


def interview_retake_delta(state: TaskState, spec: Interview, branch: str, head: str) -> str:
    """What a resumed seat of a retaken interview reads instead of the context its
    session already holds (ADR-0004, sixth addendum; ADR-0014 addendum). Copies the
    shape of `returned_developer_delta`, which already solved this for the Developer:
    the branch and its head first, since the checkout may have moved since the
    escalation paused the task; that the glossary entries and the ADRs this interview
    already committed there are to be edited, never re-created under a new number; then
    `## Human` unconditionally, so a decider whose resumed session never reads
    `context_for` again still sees what the human settled and which questions it
    answers (`human_section`'s own numbering).

    Never the original request, the product knowledge, the standards, or the
    interview's own transcript: the resumed session already holds them, which is the
    point of resuming it. `None` of those three exist for a retake with no decision (a
    role failure, the task cap): only the first paragraph then, unconditionally too."""
    parts = [
        f"Branch `{branch}` is at `{head}`. The checkout may have changed since your "
        "previous round: a review may have run its checks there, or the worktree may "
        "have been recreated. Your session and any commits it made are the same; the "
        "surroundings may not be. The glossary entries and the ADRs this interview "
        "already wrote there are committed on this branch: edit them, never re-create "
        "them under a new number."
    ]
    if human := state.get("sections", {}).get(HUMAN):
        parts.append(f"## {HUMAN}\n\n{human}")
    if departures := drawing_section(state.get("drawing_departures")):
        parts.append(f"## {DRAWING_DEPARTURES}\n\n{departures}")
    return "\n\n".join(parts)


# Subtasks (ADR-0011): each in its own branch, sections named after it.


REVIEW_PREFIX = f"{TECH_LEAD.name}: review "
# The system node that runs the whole suite once on the integrated head (GH-358): the section
# it writes, and the one a Developer returned by it reads its delta from.
FULL_CHECKS = "Full checks"


def review_section(subtask_id: str) -> str:
    return f"{REVIEW_PREFIX}{subtask_id}"


def returned_by_all(subtask: Subtask) -> tuple[ReturnedBy, ...]:
    """Everyone who returned `subtask` (GH-469): `returned_by` -- the first, absent reading as
    `'review'` for every document written before ADR-0040 -- followed by `returned_with`, the
    other verifiers of the same set, absent on every document written before it. The one
    reader of the two fields: no code outside `task.py` and `combined_return` reads or
    compares either directly."""
    return (subtask.get("returned_by", "review"), *subtask.get("returned_with", []))


def _section_of(subtask_id: str, returned_by: ReturnedBy) -> str:
    match returned_by:
        case "review":
            return review_section(subtask_id)
        case "final_validation":
            return PM_FINAL.name
        case "qa_performance":
            return QA_PERFORMANCE.name
        case "full_checks":
            return FULL_CHECKS
        case _:
            assert_never(returned_by)


def return_sections(state: TaskState, subtask_id: str) -> tuple[str, ...]:
    """Whose sections a returned subtask's delta and the incremental reviewer's own spec
    come from (ADR-0040, GH-469): one per entry of `returned_by_all`, in order --
    `review_section(subtask_id)`, as today, unless a verifier returned it (PM's early,
    UI-only final validation, QA Performance, the whole suite). The plan's own invariant: a
    returned item's delta and the incremental reviewer's spec both come from this one
    function, never from `review_section` directly."""
    subtask = state.get("subtasks", {}).get(subtask_id, {})
    if restart.restarted_fresh(subtask):
        return (restart.restart_section(subtask_id),)
    return tuple(_section_of(subtask_id, returned_by) for returned_by in returned_by_all(subtask))


def return_section(state: TaskState, subtask_id: str) -> str:
    """The first of `return_sections`: the section of whoever returned `subtask_id` first,
    for a caller that still wants one."""
    return return_sections(state, subtask_id)[0]


def returned_developer_delta(state: TaskState, subtask_id: str, branch: str, head: str) -> str:
    """What a returned Developer reads instead of the full context (ADR-0004, sixth
    addendum): what changed since its previous delivery. In order: the branch's current
    head, so the model is told the checkout may not be exactly as it left it; `## Human`;
    the open findings table as the fan-in last wrote it; and the review that returned
    this subtask, led by its one-line reason. Unconditional, because reasoning about
    what a resumed session already holds is not reliable, and because these are the only
    sections that move between waves.

    Never the original request, PM's section, the plan or the Developer's own previous
    section: its session already holds them, which is the point of resuming it."""
    sections = state.get("sections", {})
    parts = [
        f"Branch `{branch}` is at `{head}`. The checkout may have changed since your "
        "previous delivery: a review ran its checks there, a dependency may have been "
        "re-merged, or the worktree may have been recreated. Your commits and this "
        "conversation are the same; the surroundings may not be."
    ]
    if human := sections.get(HUMAN):
        parts.append(f"## {HUMAN}\n\n{human}")
    if findings := sections.get(FINDINGS):
        parts.append(f"## {FINDINGS}\n\n{findings}")
    reason = state.get("subtasks", {}).get(subtask_id, {}).get("reason", "").strip()
    lead = f"**Returned:** {reason}\n\n" if reason else ""
    for review in return_sections(state, subtask_id):
        # The one-line reason already carries every returner's (`combined_return`), so it
        # leads the first section only.
        parts.append(f"## {review}\n\n{lead}{sections.get(review, '')}")
        lead = ""
    if state.get("invariants"):
        parts.append(
            "The coverage map belongs to the whole delivery, not to what you change now: "
            "emit it again in full against the current head, because line numbers move."
        )
    return "\n\n".join(parts)


# The retry message after a `max_turns` cut (ADR-0004, seventh addendum; issue #85).
# `_retry_input` (`application/run_role.py`) hands the attempt after a `max_turns` cut
# this message instead of its ordinary "Retry. Fix exactly what failed.": the cut
# attempt did not fail at the work, so an order to fix it sends a model whose work was
# fine back to re-read what it already read — the defect the request measured at
# $16.38 lost over three runs, all of it spent re-discovering "the previous work is
# intact, uncommitted".

# Slugs of the roles an `Interview` (`domain/roles.py`) seats as its interviewer,
# interviewee or consultant: `INTERVIEW_DEFINITION`, `INTERVIEW_SOLUTION` and
# `INTERVIEW_SOLUTION_PLATFORM`'s own three or two seats, each one run as its own
# resumed session, so a cut mid-turn is cut mid-answer, never mid-interview (that cap
# is `cfg.interview_max_rounds`, a different counter `interview.py`'s own loop already
# closes on, with the `CLOSE` text this arm echoes for the SDK's cut instead). Named
# here, not derived by walking the three specs at import time, so the set reads on its
# own; `test_rules.py` pins it against those same specs so the two cannot drift apart
# unnoticed.
INTERVIEW_PARTICIPANT_SLUGS = frozenset(
    {
        "product_analyst_interviewer",
        "pm_interviewee",
        "tech_lead_ephemeral",
        "tech_lead_interviewee",
        "pm_consultant",
        "tech_lead_ephemeral_platform",
        "tech_lead_interviewee_platform",
        "tech_lead_ephemeral_stack",
        "tech_lead_interviewee_stack",
    }
)

# What every arm of `turn_cut_retry_message` may honestly say, and nothing past it: the
# turn cap ended the run, not the work; the session and its commits are intact; the
# checkout around it may have moved. Never a branch or a head — `returned_developer_delta`
# is the one function that names those, from state the runner does not have here.
_TURN_CAP_FACT = (
    "The turn cap ended your previous attempt; nothing about it failed. The "
    "conversation and any commits you already made are intact. The checkout around it "
    "may have moved since — a review may have run its checks there, or the worktree "
    "may have been recreated."
)


# The absolute turn cap handed to the CLI on the attempt after a `max_turns` cut, by role
# slug (GH-449, ADR-0004 addendum). A closed table: a role not in it retries with the cap
# it started with. Absolute and not a delta because the CLI's counting of a resumed
# session (cumulative or per invocation) was never measured; 64 leaves at least 40 new
# turns over the diagnoser's base of 24 either way. The two reviewers get 48 for the same
# reasoning over their base of 20 (GH-571): they were cut at 20 in apostrophe GH-589 and
# GH-590, and a cold retry was cut again. Provisional like the diagnoser's 64: nobody has
# yet measured whether the reviewers' turns go to reading or to checks and background
# processes, and 20 and 48 are to be recalibrated from that measurement.
RETRY_TURNS: Mapping[str, int] = MappingProxyType(
    {"landing_diagnoser": 64, "tech_lead_review": 48, "tech_lead_review_light": 48}
)


# The attempts a role run gets after a refusal of its structured output (GH-1017): a delivery
# refused for its format is retried twice, because the refusal names its rule, field and value
# and the session that wrote it is still there to fix it.
FORMAT_ATTEMPTS = 3


def attempts_for(last_reason: FailureReason, retries: int) -> int:
    """How many attempts a role run may make when its last failure is `last_reason`: the
    one place that decides the bound (`run_with_retry` asks it after every failure, with
    the failures so far as the count). `retries <= 0` is one attempt, whatever the reason:
    a shadow review runs with none (`role_retries=0`). A `schema` or `check` failure never
    gets fewer than `FORMAT_ATTEMPTS`, and more when `retries + 1` is larger; every other
    reason gets `retries + 1`."""
    if retries <= 0:
        return retries + 1
    if last_reason in ("schema", "check"):
        return max(FORMAT_ATTEMPTS, retries + 1)
    return retries + 1


def retry_turns(role: Role, failures: Sequence[Failure]) -> int:
    """The turn cap of the next attempt of `role`: its table value when the last failure
    was the harness cutting on `max_turns` and the slug is in `RETRY_TURNS`, `role.max_turns`
    otherwise. It reads the role, the slug and the last failure's reason, and no observed
    counter (`main_thread_turns`, `num_turns`): a measurement of the last attempt never
    sets the cap of the next one."""
    if failures and failures[-1].get("reason") == "max_turns":
        return RETRY_TURNS.get(role.slug, role.max_turns)
    return role.max_turns


def turn_cut_retry_message(role: Role) -> str:
    """What the attempt after a `max_turns` cut reads in place of the ordinary retry
    error (ADR-0004, seventh addendum). Three arms over `role`, the conservative one
    the default:

    - `role.executes` (a Developer, on its own subtask or the integration): commit
      before delivering — a delivery with nothing committed still spends turns, and so
      does one the presubmit refuses — so with the checks red, commit and deliver
      anyway, the gap named in `summary`. Safe to say plainly: `develop.committed`
      raises on a dirty tree, so the commit is not optional, and the presubmit's own
      refusals are bounded at two, so "deliver anyway" cannot loop.
    - An enumerated interview participant (`INTERVIEW_PARTICIPANT_SLUGS`): close this
      turn with what it has — the same instruction the interview's own `CLOSE` gives
      the interviewer when the rounds run out, now for the turn the SDK itself cut.
    - Everyone else, by default — `product_analyst_bug` is the role this arm exists
      for: do not deliver a verdict not yet reached; spend what is left on the reading
      that decides the delivery; if that still is not enough, say in the output what
      was left unread (`docs/product/role-failures.md`: "Un presupuesto agotado no se
      disfraza de entrega")."""
    if role.executes:
        action = (
            "Commit what you have before you deliver. A delivery with nothing "
            "committed still spends turns, and so does a delivery the presubmit "
            "refuses: if the checks are red, commit and deliver anyway, and name the "
            "gap in `summary`."
        )
    elif role.slug in INTERVIEW_PARTICIPANT_SLUGS:
        action = "Close this turn with what you have."
    else:
        action = (
            "Do not deliver a verdict you have not reached. Spend what is left on the "
            "reading that decides your delivery, and if it still is not enough, say in "
            "your own output what you could not read."
        )
    return f"{_TURN_CAP_FACT} {action}"


def system_note(text: str) -> str:
    """One line the system writes into a role's section, never the model's own words
    (glossary: Sección): every system-written line goes through this one function —
    `denial_note`'s, `cold_fallback_note`'s, and `turn_notice.notice_note`'s — so the
    invariant that the system's own remarks are composed by one helper is a fact about
    this module, not three independent copies of the same wrapping."""
    return f"_{text}_"


def denial_note(role: Role, count: int) -> str:
    """The trace a denied write leaves on the run's section (glossary: Negación): one
    line, system-written, only when the run had at least one denial — the same seam
    `cold_fallback_note` uses for a dropped session, so a run spent fighting the
    permission layer is legible without opening logs. `count` is the run's total, the
    delivering attempt's plus every recorded failure's, never a per-attempt figure
    (`run_role.run_role`'s own rule)."""
    plural = "" if count == 1 else "s"
    return system_note(f"The system denied {count} write attempt{plural}: {denial_for(role)}")


def reaped_note(reaped: Sequence[ReapedProcess]) -> str:
    """The trace a role's leftover background processes leave on its section (GH-282,
    ADR-0052): one line, system-written, only when the reaper stopped something, with how
    each of them ended. `reaped` is the run's total, the delivering attempt's plus every
    recorded failure's (`run_role._run_reaped`), so a leak is visible without opening the
    task's records."""
    counts = [
        f"{sum(1 for p in reaped if p['outcome'] == outcome)} {outcome}"
        for outcome in get_args(ReapOutcome)
        if any(p["outcome"] == outcome for p in reaped)
    ]
    return system_note(f"Reaped {len(reaped)} background process(es): {', '.join(counts)}")


def deliveries_note(count: int) -> str:
    """The trace repeated calls to the delivery tool leave on the run's section
    (glossary: Emisión de entrega): one line, system-written, only when the run had
    more than one -- the same seam `denial_note`/`cold_fallback_note`/
    `turn_notice.notice_note` use, so a run that spent turns re-emitting an invalid
    shape (issue #32) is legible without opening logs. `count` is the run's total, the
    delivering attempt's plus every recorded failure's (`run_role._run_deliveries`'s
    own fold, the same shape `denial_note`'s `count` has): attempt 1 can spend several
    emissions on a shape the schema keeps rejecting and attempt 2 still deliver on its
    first try."""
    return system_note(
        f"the delivery tool was called {count} times over this run before it delivered"
    )


def cold_fallback_note() -> str:
    """The trace a dropped caller session leaves on the delivered path (ADR-0004, sixth
    addendum): system-written, at the same seam as the presubmit record, never asked of
    the model, so an expensive rework run can be explained without opening logs. The
    escalated path needs none: `Failure.cold_fallback` already shows in the frontmatter
    as the record is rendered."""
    return system_note(
        "The system asked to resume the previous session; the harness could not, and "
        "this attempt started cold with the full context instead."
    )


def task_branch(task_id: str) -> str:
    return f"agentic/{task_id}"


CI_REF_PREFIX = "agentic-ci/"


def ci_ref(task_id: str) -> str:
    """The ref `full_checks` publishes the integrated head to so GitHub CI runs on it
    (GH-376). Apart from `task_branch`: `deliver` is the only writer of `agentic/<id>`."""
    return f"{CI_REF_PREFIX}{task_id}"


CI_DISPATCH_REF_PREFIX = "refs/agentic-ci-dispatch/"


def ci_dispatch_ref(task_id: str) -> str:
    """The full ref the merge gate publishes a commit built from an untrusted head to
    (GH-463): outside `refs/heads/`, so no `push` event fires for it and no branch of the
    repository holds that code. `Workspace.publish_dispatch_ref` takes the task id and
    writes this ref."""
    return f"{CI_DISPATCH_REF_PREFIX}{task_id}"


_BATCH_DISPATCH_PREFIX = "batch-"
_BATCH_DISPATCH_ID = re.compile(rf"{_BATCH_DISPATCH_PREFIX}(GH-[0-9]+)")


def batch_dispatch_id(owner_task_id: str) -> str:
    """The name, under the dispatch namespace, of the ref a landing batch's head is published
    to: one per owner task (the batch's first member), so its next batch overwrites it. The
    full ref is `ci_dispatch_ref` of it."""
    return f"{_BATCH_DISPATCH_PREFIX}{owner_task_id}"


def batch_dispatch_owner(name: str) -> str | None:
    """The inverse of `batch_dispatch_id`: the owner task id of `name`, or `None` when `name`
    is not exactly a batch name."""
    found = _BATCH_DISPATCH_ID.fullmatch(name)
    return found.group(1) if found else None


def dispatch_ref_owner(name: str) -> str:
    """The id of the task that judges a listed dispatch name: the owner of a batch name, else
    the name itself, which is a task id."""
    return batch_dispatch_owner(name) or name


def stale_ci_dispatch_refs(
    names: Sequence[str], live_ids: Collection[str], ended_ids: Collection[str]
) -> tuple[str, ...]:
    """The names among `names` (task ids or batch names) whose dispatch ref the poller may
    delete, in input order: the same rule as `stale_ci_refs` (no live run AND the task ended;
    an escalated task and an orphan are kept). A batch name is judged by the task that owns
    it, and a live run of either the name or the owner keeps it."""
    return tuple(
        name
        for name in names
        if name not in live_ids
        and (owner := dispatch_ref_owner(name)) not in live_ids
        and owner in ended_ids
    )


def stale_ci_refs(
    refs: Sequence[str], live_ids: Collection[str], ended_ids: Collection[str]
) -> tuple[str, ...]:
    """The CI refs among `refs` the poller may delete, in input order: under the CI prefix,
    whose task id has no live run AND whose task ended. An escalated task is neither live
    nor ended and an orphan is unknown to both: both are kept, as is any ref outside the
    prefix."""
    return tuple(
        ref
        for ref in refs
        if ref.startswith(CI_REF_PREFIX)
        and (task_id := ref.removeprefix(CI_REF_PREFIX)) not in live_ids
        and task_id in ended_ids
    )


def subtask_branch(task_id: str, subtask_id: str) -> str:
    # A dot, not a slash: git cannot hold `agentic/GH-12` and `agentic/GH-12/api` at once.
    return f"{task_branch(task_id)}.{subtask_id}"


# Archivado (ADR-0011, sixth addendum): what `--fresh` does with a previous run's
# branches instead of building the next one on top of them. Naming and numbering are
# pure, so they are unit-tested with no git call; the adapter only lists, renames,
# commits and asks about the product's own ignore rules.


def archive_prefix(n: int, system_commit: str) -> str:
    """The prefix every branch of one archived run is renamed under: `run<N>`, the
    archive's own ordinal for this task, and the system's commit at archive time (or
    the literal `unknown`, when the document could not be read or parsed -- that
    literal decides nothing here, it is only ever a name)."""
    return f"archive/run{n}-{system_commit}"


def archive_ref(branch: str, n: int, system_commit: str) -> str:
    """The archived name for `branch`: the prefix, then the whole branch name kept
    intact (`agentic/<task>` or `agentic/<task>.<subtask>`), never shortened -- that is
    what lets `next_archive_run` tell a task branch from a subtask branch apart once
    both live under the same prefix."""
    return f"{archive_prefix(n, system_commit)}/{branch}"


def branches_of_task(names: Sequence[str], task_id: str) -> list[str]:
    """`names` (whatever a `Workspace` prefix verb answered) narrowed to this task's
    own: the task branch itself, or a subtask branch of it, and nothing a shared prefix
    only looks like. Compares whole segments -- after the id comes end of string or the
    dot `subtask_branch` defines -- never `startswith`: `branches("agentic/GH-1")` also
    answers `agentic/GH-12` in a repo that is at GH-88, and this is the one predicate
    every such caller goes through instead of filtering the prefix verb's answer by
    hand."""
    base = task_branch(task_id)
    dotted = f"{base}."
    return [name for name in names if name == base or name.startswith(dotted)]


# Both spellings `next_archive_run` reads off an archived ref: the one this task writes
# (`archive_ref`, `agentic/<task>` kept whole) and the one gym-saas GH-12's runs 2 and 3
# were archived under by hand, with a script run with `!` -- `archive/run2-04abd2c/GH-12`,
# `archive/run3-75de807/GH-12`, gym-saas refs, not this repo's (agentic-system has nothing
# under `archive/` yet). Both are `archive/run<N>-<sha>/`, then optionally `agentic/`,
# then the task id and, for a subtask branch, `.<subtask>`.
_ARCHIVED_REF = re.compile(r"^archive/run(\d+)-[^/]*/(?:agentic/)?(.+)$")


def _parse_archived(ref: str) -> tuple[int, str] | None:
    """`(N, rest)` of an archived ref of either spelling -- `rest` is the task id and,
    for a subtask branch, `.<subtask>` -- or `None` for a ref that is not an archive."""
    match = _ARCHIVED_REF.match(ref)
    if not match:
        return None
    n, rest = match.groups()
    return int(n), rest


def _archived_runs(refs: Sequence[str], task_id: str) -> list[int]:
    """The `N` of every archived ref, of either spelling, that belongs to `task_id`:
    the same whole-segment comparison `branches_of_task` makes, so `GH-1` never reads
    `GH-12`'s archive as its own."""
    runs = []
    for ref in refs:
        parsed = _parse_archived(ref)
        if parsed is None:
            continue
        n, rest = parsed
        if rest == task_id or rest.startswith(f"{task_id}."):
            runs.append(n)
    return runs


def archived_task_branches(refs: Sequence[str], task_id: str) -> list[str]:
    """The refs in `refs` that are archives of `task_id`'s own task branch, either
    spelling and any `run<N>-<sha>` prefix (`unknown` included): never a subtask
    archive (`.<subtask>`) and never another task's (`GH-1` against `GH-12`). What a
    `--fresh` run left of a previous task branch, and so the one thing a remote that
    diverged may be told apart from somebody else's push by (`push_plan`)."""
    return [ref for ref in refs if (parsed := _parse_archived(ref)) and parsed[1] == task_id]


def next_archive_run(refs: Sequence[str], live: Sequence[str], task_id: str) -> int | None:
    """The `N` this archive uses, from three cases of observable state alone -- no git
    call of its own, `refs` and `live` are whatever the adapter already listed:

    - the task branch is live: a fresh archive, one past the highest `N` this task has
      archived before (0 when it has none);
    - the task branch is absent but some subtask branch of this task is still live: an
      archive that renamed the task branch and was cut before it reached every subtask
      branch, so the retry reuses the highest `N` this task already has instead of
      opening a new one;
    - neither: nothing of this task is live, so there is nothing to archive.

    Renaming the task branch first is what makes the second case legible at all: it is
    the one state only an unfinished archive leaves behind."""
    live_of_task = branches_of_task(live, task_id)
    archived = _archived_runs(refs, task_id)
    if task_branch(task_id) in live_of_task:
        return max(archived, default=0) + 1
    if live_of_task:
        return max(archived) if archived else 1
    return None


# Restoring an archived, approved task (GH-406, ADR-0048 addendum). Like `next_archive_run`,
# the rule reads the state the adapter observed and says what is still owed, so a restore
# that was cut off finishes from what it finds instead of from a log of what it did.

RestoreRefusal = Literal[
    "no_archive",
    "no_document",
    "not_delivered",
    "pr_merged",
    "pr_base_gone",
    "head_disagrees",
    "head_not_reachable",
    "remote_diverged",
    "pr_head_moved",
    "already_restored",
]
"""Why `restore_steps` refuses, in the order it checks them. The use case adds two of its
own, `task_live` (a run holds the lock's task) and `push_refused` (the remote said no).

- `no_archive`: no ref under the prefix is the archived task branch.
- `no_document`: the archive holds no readable task document.
- `not_delivered`: the document is not a delivered task -- not `ready_for_review`, no pull
  request, a unit not approved, no head the review approved, or no pull request found.
- `pr_merged`: the pull request already merged; there is nothing to bring back.
- `pr_base_gone`: the branch the pull request targets no longer exists.
- `head_disagrees`: the pull request does not carry the approved head.
- `head_not_reachable`: a head to restore is not an ancestor of its archived branch (or the
  archived branch is missing): the archive does not hold what the review approved.
- `remote_diverged`: the remote task branch exists at another commit.
- `pr_head_moved`: a retry of this very restore finds the pull request moved off the head
  the restoration recorded.
- `already_restored`: the live document holds a restoration from another archive."""

RestoreStep = Literal["archive_live", "create_refs", "write_document", "push", "reopen", "settle"]
"""What a restore still owes, in the order it does it: archive the live branches of the task
that are at another head, create the branches at the recorded shas, write the document, push
the recorded sha when the remote lacks the branch, reopen a closed pull request, settle the
plan rows."""

RestorePrState = Literal["open", "closed", "merged"]


@dataclass(frozen=True)
class RestoreObserved:
    """The facts `restore_steps` reads, all observed by the adapter and none computed there.

    `archive` is the prefix restored from and `archived` the refs under it. `state` is the
    archived task document (`None` when unreadable). `held` the live document's restorations
    (empty when it has none or no live document exists). `live_heads` the heads of the live
    branches of the task, by branch name. `reachable` says, by branch name, whether
    `restore_heads` of it is an ancestor of its archived branch; a branch not in it is not.
    `remote_head` is the remote task branch's head (`None` when absent). `pr_state`,
    `pr_head` and `pr_base_exists` describe the task's pull request. `settled` is whether
    the live document has no plan row left for `plan_settlement.pending`."""

    task_id: str
    archive: str
    archived: Sequence[str]
    state: TaskState | None
    held: Sequence[Restoration]
    live_heads: Mapping[str, str]
    reachable: Mapping[str, bool]
    remote_head: str | None
    pr_state: RestorePrState | None
    pr_head: str | None
    pr_base_exists: bool
    settled: bool


@dataclass(frozen=True)
class RestoreSteps:
    """The answer of `restore_steps`: a `refusal` and no steps, or the `steps` still owed
    (possibly none, when the restore is already done)."""

    refusal: RestoreRefusal | None = None
    steps: tuple[RestoreStep, ...] = ()


def restore_heads(state: TaskState, task_id: str) -> dict[str, str]:
    """The branches a restore creates and the sha each is created at (GH-406): the task
    branch at `approved_head(state)` -- nothing else; a head the task moved after its review
    is not restored -- and each unit at its document `reviewed_head`. Every name comes from
    the unit's own `branch` field, never from its key: the integration unit lives on the task
    branch. A unit on the task branch is skipped (it never overwrites `approved_head`, which may
    be past it, and is never refused for a different head). A unit with no `reviewed_head` or no
    `branch` gets no branch, with no fallback. Commits the archive itself made stay under its
    prefix."""
    heads: dict[str, str] = {}
    task = task_branch(task_id)
    if head := approved_head(state):
        heads[task] = head
    for _sid, unit in sorted(state.get("subtasks", {}).items()):
        branch = unit.get("branch")
        reviewed = unit.get("reviewed_head")
        if branch and reviewed and branch != task:
            heads[branch] = reviewed
    return heads


def archived_branch(prefix: str, branch: str, refs: Sequence[str]) -> str | None:
    """The ref among `refs` that is `branch` archived under `prefix`, in either spelling
    (`archive_ref`'s, and the hand-archived one without `agentic/`), or `None`."""
    spellings = (f"{prefix}/{branch}", f"{prefix}/{branch.removeprefix('agentic/')}")
    return next((ref for ref in refs if ref in spellings), None)


def _delivered(state: TaskState) -> bool:
    """A task that reached the end of a delivery with every unit approved and a pull request."""
    return bool(
        state.get("status") == "ready_for_review"
        and state.get("pull_request")
        and all_approved(state)
        and approved_head(state)
    )


def _restore_refusal(o: RestoreObserved, heads: Mapping[str, str]) -> RestoreRefusal | None:
    """The first reason `o` cannot be restored, `None` when it can."""
    if archived_branch(o.archive, task_branch(o.task_id), o.archived) is None:
        return "no_archive"
    if o.state is None:
        return "no_document"
    if any(row.get("archive") != o.archive for row in o.held):
        return "already_restored"
    if not _delivered(o.state) or o.pr_state is None:
        return "not_delivered"
    if o.pr_state == "merged":
        return "pr_merged"
    if not o.pr_base_exists:
        return "pr_base_gone"
    head = heads[task_branch(o.task_id)]
    if o.held and not same_commit(o.held[-1].get("head"), o.pr_head):
        return "pr_head_moved"
    if not same_commit(head, o.pr_head):
        return "head_disagrees"
    if o.remote_head is not None and not same_commit(head, o.remote_head):
        return "remote_diverged"
    if not all(
        o.reachable.get(branch) is True and archived_branch(o.archive, branch, o.archived)
        for branch in heads
    ):
        return "head_not_reachable"
    return None


def restore_steps(o: RestoreObserved) -> RestoreSteps:
    """What restoring `o.archive` still owes (GH-406), from the observed state alone: a
    closed refusal, or the steps in the order they run. A step is owed until its effect is
    observable, so a retry after any cut resumes where the last run stopped:

    - `archive_live`: a live branch of the task is at another head than the one to restore
      (a live branch already at it is the restored one, and stays);
    - `create_refs`: some branch to restore is not live (after the archive, none is);
    - `write_document`: the live document holds no restoration from this archive;
    - `push`: the remote has no task branch;
    - `reopen`: the pull request is closed;
    - `settle`: the live document still has plan rows to settle."""
    heads = restore_heads(o.state, o.task_id) if o.state is not None else {}
    if refusal := _restore_refusal(o, heads):
        return RestoreSteps(refusal=refusal)
    stale = any(not same_commit(heads.get(branch), live) for branch, live in o.live_heads.items())
    steps: list[RestoreStep] = []
    if stale:
        steps.append("archive_live")
    if stale or any(branch not in o.live_heads for branch in heads):
        steps.append("create_refs")
    if not o.held:
        steps.append("write_document")
    if o.remote_head is None:
        steps.append("push")
    if o.pr_state == "closed":
        steps.append("reopen")
    if not o.settled:
        steps.append("settle")
    return RestoreSteps(steps=tuple(steps))


# The graph node that runs the subtasks. The graph's own `PIPELINE` constant has this value
# and keeps it; the domain cannot import the adapter, so the rule that reads a pending node
# name holds its own spelling, the way `after_integrate` returns the strings.
PIPELINE_NODE = "pipeline"


def ready_subtasks(state: TaskState) -> list[str]:
    """Subtasks to build now: pending or returned, with every dependency approved."""
    subtasks = state.get("subtasks", {})
    return [
        sid
        for sid, sub in subtasks.items()
        if sub.get("status") in ("pending", "returned")
        and all(
            subtasks.get(dep, {}).get("status") == "approved" for dep in sub.get("depends_on", [])
        )
    ]


def delivered_subtasks(state: TaskState) -> list[str]:
    return [
        sid for sid, sub in state.get("subtasks", {}).items() if sub.get("status") == "delivered"
    ]


def dispatched_subtasks(state: TaskState) -> list[str]:
    """Subtasks the next wave runs: the ones to build, and the ones already delivered
    whose review never happened, which is where a run stopped by the cap resumes. Nothing is
    dispatched while a promotion waits for the full path's first role (`promotion_pending`):
    a Developer already running finishes its attempt and gets its one review, no more start."""
    if promotion_pending(state):
        return []
    return [*ready_subtasks(state), *delivered_subtasks(state)]


def _remaining_path(subtasks: Mapping[str, Subtask]) -> dict[str, int]:
    """Per subtask, the length of the longest chain of subtasks that transitively depend on
    it (0 for one nothing depends on). A cycle in a malformed plan is cut where it closes
    instead of recursing forever."""
    dependents: dict[str, list[str]] = {sid: [] for sid in subtasks}
    for sid, sub in subtasks.items():
        for dep in sub.get("depends_on", []):
            if dep in dependents:
                dependents[dep].append(sid)
    lengths: dict[str, int] = {}

    def length(sid: str, visiting: frozenset[str]) -> int:
        if sid in lengths:
            return lengths[sid]
        below = [length(d, visiting | {sid}) + 1 for d in dependents[sid] if d not in visiting]
        lengths[sid] = max(below, default=0)
        return lengths[sid]

    return {sid: length(sid, frozenset()) for sid in subtasks}


def next_to_start(state: TaskState, in_flight: Collection[str], limit: int) -> list[str]:
    """The subtasks the loop starts now (GH-364, ADR-0004's successor): the ones
    `dispatched_subtasks` names that are not already `in_flight`, the longest remaining
    dependency chain first and ties in plan order, at most what is left under `limit`. The
    only place readiness, ordering and the parallel bound are computed together. Nothing
    starts while the task is escalated; a role already running is never this rule's to stop."""
    if state.get("escalated"):
        return []
    room = max(0, limit - len(in_flight))
    path = _remaining_path(state.get("subtasks", {}))
    plan_order = {sid: n for n, sid in enumerate(state.get("subtasks", {}))}
    waiting = [sid for sid in dispatched_subtasks(state) if sid not in in_flight]
    waiting.sort(key=lambda sid: (-path[sid], plan_order[sid]))
    return waiting[:room]


def resume_source(
    next_node: Sequence[str] | str | None, crashed: bool
) -> Literal["checkpoint", "document"]:
    """Where a resume rebuilds the task from (GH-364): the document, only for a crash with
    the pipeline the pending node, because the loop's branches leave no checkpoint of their
    own; anything else resumes from the checkpoint. Decided from the pending node, never by
    comparing counts."""
    pending = (next_node,) if isinstance(next_node, str) else tuple(next_node or ())
    return "document" if crashed and pending == (PIPELINE_NODE,) else "checkpoint"


def pipeline_entry(state: TaskState) -> str:
    """Where a branch of the fan-out starts for its subtask: a delivery already made is
    reviewed, never built again."""
    subtask = state.get("subtasks", {}).get(state["subtask_id"], {})
    return "review" if subtask.get("status") == "delivered" else "develop"


def all_approved(state: TaskState) -> bool:
    subtasks = state.get("subtasks", {})
    return bool(subtasks) and all(sub.get("status") == "approved" for sub in subtasks.values())


def needs_integration(state: TaskState) -> bool:
    """Several subtasks approved and no integration yet. The integration exists whenever
    there is more than one subtask, because the whole branch is reviewed either way
    (README.md, 4); whether a Developer runs on it is `integration_subtask`."""
    subtasks = state.get("subtasks", {})
    return INTEGRATION not in subtasks and len(subtasks) > 1 and all_approved(state)


def integration_subtask(
    brief: str = "", conflicts: Sequence[str] = (), docs: Docs | None = None
) -> Subtask:
    """The integration as the fan-in adds it.

    `pending` when there is something for the integrator to do: a merge the system could
    not settle, or work the plan declared when it wrote `integration`. `delivered` when
    the incremental merge was the whole job (README.md, 13), so the branch goes straight
    to its review with no Developer paid for a merge already done. Either way the
    integration review reads the whole branch, which is the only review that does."""
    work = integration_work(brief, conflicts, docs)
    return {
        "id": INTEGRATION,
        "title": "Integration",
        **work,
        "seams": [],
        "depends_on": [],
        "status": "pending" if work["conflicts"] or brief.strip() else "delivered",
    }


def integration_work(brief: str, conflicts: Sequence[str], docs: Docs | None = None) -> Subtask:
    """The part of the integration subtask a wave can change: what is left to do and
    which branches are still out. Recomputed on every wave, so an integration the review
    sent back is not still telling its Developer there was nothing to do."""
    listed = ", ".join(f"`{branch}`" for branch in conflicts)
    work = [
        line
        for line in (
            brief.strip(),
            f"Merge into the task branch what the system could not: {listed}." + conflict_line(docs)
            if listed
            else "",
        )
        if line
    ]
    return {
        "brief": "\n\n".join(work)
        or "Every subtask branch is already on the task branch; make the whole thing work.",
        "conflicts": list(conflicts),
    }


# The task cap (README.md, 3; ADR-0004, 2026-10-05 addendum): one flat ceiling, the same
# for any plan size, which the human may raise and never lower.


def task_cap(ceiling: float, override: float | None) -> float:
    """What the run may spend: the flat ceiling, or the human's override when it is
    higher. It takes no state, so the size of the plan cannot reach it."""
    return max(ceiling, override or 0.0)


def task_spent(state: Mapping[str, object]) -> float:
    """What the task has spent against its cap: its own `cost_usd` plus the cost a landing
    restart carried over (`landing_cost_carried`). The figure `run_role` measures against
    `task_cap`, so every cap check over a document agrees with it (GH-328)."""
    own, carried = state.get("cost_usd", 0.0), state.get("landing_cost_carried", 0.0)
    return float(own if isinstance(own, int | float) else 0.0) + float(
        carried if isinstance(carried, int | float) else 0.0
    )


def shadow_cost(state: Mapping[str, Any]) -> float:
    """What the shadow reviews of the task spent (GH-473): the sum of the `cost_usd` of its
    `shadow_reviews`, `0.0` for a task with none -- every task not under `review_mode`
    `single`."""
    return float(sum(r["cost_usd"] for r in state.get("shadow_reviews") or []))


def cost_without_shadow(spent_usd: float, state: Mapping[str, Any]) -> float:
    """`spent_usd` less what the task's shadow reviews cost, never below zero: the figure
    every cap decision reads (the task cap and the estimate cap), so a shadow, which blocks
    nothing, can never stop the task. `task_spent`, the board and the scorecard keep the
    gross cost."""
    return max(spent_usd - shadow_cost(state), 0.0)


def cap_reached(role_name: str, spent_usd: float, cap_usd: float) -> str:
    return f"{role_name} stopped by the task cap: {spent_usd:.2f} of {cap_usd:.2f} USD spent"


_CAP_PHRASE = " stopped by the task cap: "


def stopped_by_cap(state: TaskState) -> bool:
    """Whether `state`'s escalation is the task cap, the one `escalate.comment` breaks
    spending down by phase and proposes a new budget for (`returns_pair`'s own
    pattern): `escalation_class` decides it when the state carries one, the text
    match only as the fallback for a document written before that field existed.

    Gating on the class first, not the text alone, matters once a motive can carry up
    to 2000 characters of CLI and model prose (`motive`): a quoted `cap_reached` phrase
    inside a `failure`-class escalation's motive must not make the comment tell the
    human to raise the cap on a run that died of something else entirely."""
    if (cls := state.get("escalation_class")) is not None:
        return cls == "cap"
    return _CAP_PHRASE in (state.get("escalated") or "")


def suggested_budget(state: TaskState, step: float) -> int:
    """The `--task-budget` an escalation by the cap proposes: what was spent plus one more
    attempt's cap, in whole dollars. A starting point for the human, not an estimate."""
    return math.ceil(state.get("cost_usd", 0.0) + step)


PHASES = ("definition", "plan", "development", "review")


_FINAL_VALIDATION_SECTIONS = frozenset((PM_FINAL.name, UX_LEAD_FINAL.name, UI_LEAD_FINAL.name))


def phase_of(section: str) -> str:
    """The phase a run's section belongs to. PM's consultations during the plan write
    PM's section, so they count as definition. PM's early, UI-only final validation and
    the two leads' own final sections (ADR-0040) map to `review`, same as any other
    review: it runs after the integration review approves, never before it. The plan critic's
    section and the sizer's run (no section: the key is the role's name) are `plan`
    (GH-472)."""
    if section in _FINAL_VALIDATION_SECTIONS:
        return "review"
    if section.startswith(REVIEW_PREFIX):
        return "review"
    if section.startswith(f"{DEVELOPER.name}: "):
        return "development"
    if section in (TECH_LEAD.name, SOLUTION_INTERVIEW, TECH_LEAD_CRITIC.name, PLAN_SIZER.name):
        return "plan"
    return "definition"


CLOSENESS: tuple[str, ...] = ("launch", *PHASES, "delivered", "evaluated", "land")
"""How close to merge a counted start is, nearest last (ADR-0045 addendum, GH-362; glossary:
Cercanía): a fresh launch, then each phase in `PHASES` order, then a task with a pull request,
then a land. The phases are never listed again, so one appended to `PHASES` is ranked by it."""


def closeness(state: TaskState) -> int:
    """The task's rank in `CLOSENESS`. A pull request makes it `delivered`; otherwise it is the
    furthest phase any run reached (not the last: a return to plan after development stays
    development); a task with no runs is in the first phase."""
    if state.get("status") == "evaluated":
        return CLOSENESS.index("evaluated")  # an evaluation's end: it has no pull request
    if state.get("pull_request"):
        return CLOSENESS.index("delivered")
    reached = (
        CLOSENESS.index(phase_of(run.get("section", run["role"]))) for run in state.get("runs", [])
    )
    return max(reached, default=CLOSENESS.index(PHASES[0]))


def spent_by_phase(state: TaskState) -> dict[str, float]:
    """The task's cost by phase, summing its runs by section; `other` is what the runs do
    not hold, the failed attempts that escalated, when there is any."""
    phases = dict.fromkeys(PHASES, 0.0)
    for run in state.get("runs", []):
        phases[phase_of(run.get("section", run["role"]))] += run["cost_usd"]
    other = state.get("cost_usd", 0.0) - sum(phases.values())
    if other >= 0.005:
        phases["other"] = other
    return phases


class SpentSplit(TypedDict):
    """The task's cost in two halves and what no run records (GH-999)."""

    definition: float
    build: float
    unattributed: float


_SPLIT_OF: dict[str, Literal["definition", "build"]] = {
    "definition": "definition",
    "plan": "definition",
    "development": "build",
    "review": "build",
}


def spent_split(state: TaskState) -> SpentSplit:
    """The task's cost as definition (`definition` and `plan` phases), build (`development` and
    `review`) and `unattributed` (the `other` residual of `spent_by_phase`, and any phase
    `_SPLIT_OF` does not name). Derived only from `spent_by_phase`; never raises; the residual is
    never apportioned to a phase, so the first two are lower bounds.

    The three sum to `cost_usd` only when the residual reaches `spent_by_phase`'s 0.005 floor;
    below it the residual is not shown, and a run total above `cost_usd` shows no negative
    `unattributed`. `phase_of` sends the roles it does not recognise (Tech Writer, QA
    Performance) to `definition`, so that figure may overstate; `phase_of` is left as it is
    because `closeness` reads it."""
    split: SpentSplit = {"definition": 0.0, "build": 0.0, "unattributed": 0.0}
    for phase, usd in spent_by_phase(state).items():
        half = _SPLIT_OF.get(phase)
        if half is None:
            split["unattributed"] += usd
        else:
            split[half] += usd
    return split


def spent_split_line(split: SpentSplit, *, build_in_parts: bool = False) -> str:
    """The one line that shows `spent_split`. `build_in_parts` says where the build will be
    spent, in the parts of a split task, instead of a figure of zero."""
    build = "build: in the parts" if build_in_parts else f"build >= {split['build']:.2f} USD"
    return (
        f"definition >= {split['definition']:.2f} USD · {build} · "
        f"unattributed {split['unattributed']:.2f} USD"
    )


# Routing of the paths of README §2: PjM -> Product Analyst -> PM -> Tech Lead ->
# Developers -> Tech Lead -> delivery on a feature; the same without the definition
# stage on a platform enhancement; a diagnosis in place of the definition on a bug,
# which PM may discard instead of sending to the plan. `None` is the end of the run;
# the graph adapter maps names to its nodes and fans `pipeline` out per dispatched
# subtask.
#
# Every wave of Developers goes through `integrate`, the system's node between waves
# (ADR-0004, fifth addendum): the plan hands it the first wave, each wave hands it
# back what it built, and a return is a wave like any other.

# The first node of each path after PjM. It is also where PM's return goes: back to
# the Product Analyst of the path, whichever it was.
FIRST_NODE = {"feature": "define", "bug": "diagnose", "platform_enhancement": "plan"}

# The role whose run is the full path's first stage (the Product Analyst's name is the same on
# the feature and the bug path) and the most subtasks a light plan holds (GH-591).
_FIRST_ROLE = {"feature": "Product Analyst", "bug": "Product Analyst"}
LIGHT_PLAN_CAP = LIGHT_SUBTASK_CAP


def promotion_pending(state: TaskState) -> bool:
    """Whether a promotion still owes the task the full path's first role (GH-591): `promotion`
    is set, the task is a feature or a bug and no run of the Product Analyst started after
    `promotion.at`. Always false for a platform task (nothing reruns, the cap is just lifted),
    and for a promotion whose instant cannot be read (it could never be settled). Also false
    for a spec delivery (GH-594): it has no definition stage to go back to, so the promotion
    records `path: full` and nothing more."""
    if spec_delivery(state):
        return False
    promotion = state.get("promotion")
    role = _FIRST_ROLE.get(state.get("type", ""))
    if not promotion or role is None:
        return False
    at = instant.parse_instant(promotion.get("at"))
    if at is None:
        return False
    for run in state.get("runs", []):
        started = instant.parse_instant(run.get("started_at"))
        if run.get("role") == role and started is not None and started > at:
            return False
    return True


def promotion_route(state: TaskState) -> str | None:
    """The node a promoted task goes back to: the full path's first role while it is owed
    (`promotion_pending`), else `None`. The one place that answers it; `after_plan`,
    `after_integrate` and the resume router call it first. `None` as well when the entry is
    `plan` (`definition_entry`): going back there would loop the plan."""
    if not promotion_pending(state):
        return None
    entry = definition_entry(state, "define", light=False)
    return None if entry == "plan" else entry


def plan_over_cap_request(state: TaskState) -> task_path.PromoteRequest | None:
    """The promotion a light plan of more than `LIGHT_PLAN_CAP` subtasks asks for, from the
    system (GH-591). `None` under the owner label `path:light` (the plan check refuses such a
    plan instead) and on any path but light."""
    if not task_path.is_light(state) or task_path.path_label_of(state) == "light":
        return None
    if len(state.get("subtasks", {})) <= LIGHT_PLAN_CAP:
        return None
    return {"kind": "plan_over_cap", "from_role": "system", "text": None}


def spec_fallback_due(state: TaskState) -> bool:
    """Whether the definition chain ends by producing a draft Spec (GH-594 part 5a): a `feature`
    on the `full` path (a missing path reads as `full`) with no `state["spec"]`, outside an
    evaluation run. The only place that decides it: no node, prompt or schema branches on the
    type, the path or the evaluation on its own."""
    return (
        state.get("type") == "feature"
        and task_path.is_full(state)
        and not state.get("spec")
        and not state.get("evaluation")
    )


def after_classify(state: TaskState) -> str | None:
    """The fork between the paths of README §2. A feature goes through the definition
    stage; a bug through the diagnosis, the same pair without the interview (issue
    #65); a platform enhancement has no product behaviour to define and starts at the
    plan, the shortest of the three (issue #46). A light or internal feature or bug (GH-591)
    skips the definition stage and goes straight to the plan."""
    if state.get("escalated"):
        return None
    return definition_entry(state, "plan")


def skips_definition(state: TaskState, *, light: bool = True) -> bool:
    """Whether this task skips the definition stage and its design ladder (GH-591, GH-594).
    The order of the reading: the type set (a feature or a bug; a task with no type never
    skips, and a platform enhancement has no definition stage to skip), then a spec delivery,
    then the light or internal path. The one place the routers read both for it. `light=False`
    leaves both of those paths out: a PM return and a promotion's way back never read them
    (GH-591), only a spec delivery skips them."""
    if state.get("type") not in ("feature", "bug"):
        return False
    return spec_delivery(state) or (light and task_path.skips_definition_path(state))


def definition_entry(state: TaskState, default: str, *, light: bool = True) -> str:
    """The first definition node of a task, or `plan` when it skips the definition
    (`skips_definition`, which `light` passes on). The order: type set, spec, light or internal
    path, then the `FIRST_NODE` map with `default` for a type it does not hold. The only reader of
    `FIRST_NODE`."""
    if skips_definition(state, light=light):
        return "plan"
    return FIRST_NODE.get(state.get("type", ""), default)


def after_define(state: TaskState) -> str | None:
    return None if state.get("escalated") else "validate"


def after_diagnose(state: TaskState) -> str | None:
    return None if state.get("escalated") else "validate"


def after_validate(state: TaskState) -> str | None:
    """PM's verdict routes the task: a return goes back to whoever wrote what PM
    validated, an approval to the plan -- through the design branch first, on a
    feature PM flagged `touches_ui` (ADR-0040, `design_step`) -- unless PM ruled the
    behaviour expected, which ends a bug discarded (README.md, 3; issue #65)."""
    if state.get("escalated"):
        return None
    status = state.get("status", "")
    if status == "returned":
        return definition_entry(state, "define", light=False)
    if status == "definition_ready":
        return after_definition(state)
    return {"discarded": "discard"}.get(status)


def _design_or_plan(state: TaskState) -> str:
    """Where a task goes once PRD approval is settled: the plan on the light or internal path,
    else the next design node, else the plan. The one fall-through `after_definition` and
    `after_early_size` share, so the early check never changes where the task goes when it does
    not split."""
    return "plan" if skips_definition(state) else (design_step(state) or "plan")


def after_definition(state: TaskState) -> str | None:
    """Where a task whose PRD PM approved (`definition_ready`) goes: nowhere when escalated; the
    plan on the light or internal path; the early size check while it is due (`early_size_due`,
    ADR-0110); else the design branch or the plan. The one function `after_validate` and
    `resume_target` both read, so a resume lands where the live routing would have."""
    if state.get("escalated"):
        return None
    if skips_definition(state):
        return "plan"
    if early_size_due(state):
        return "early_size"
    return _design_or_plan(state)


def after_early_size(state: TaskState) -> str | None:
    """Where the task goes after the early size check: nowhere when escalated (a task cap); the
    split when it wrote parts and has no subtasks yet; else the design branch or the plan. It
    never reads `after_definition`: one `sizer_failed` row leaves the check due, and that would
    loop. The one retry is a later invocation's."""
    if state.get("escalated"):
        return None
    if state.get("parts") and not state.get("subtasks"):
        return "split"
    return _design_or_plan(state)


def after_design_gate(state: TaskState) -> str | None:
    """Where the task goes after the design direction gate: nowhere when it escalated, else the
    next design node (`ux_flow` once the direction is `ready`), else the plan."""
    return None if state.get("escalated") else (design_step(state) or "plan")


def after_design_question(state: TaskState) -> str | None:
    """Where the task goes after the design question node: nowhere when it escalated, else the
    next design node (the gate once the question is answered), else the plan."""
    return None if state.get("escalated") else (design_step(state) or "plan")


def after_ux_flow(state: TaskState) -> str | None:
    return None if state.get("escalated") else (design_step(state) or "plan")


def after_ux_walk(state: TaskState) -> str | None:
    return None if state.get("escalated") else (design_step(state) or "plan")


def after_ui_screens(state: TaskState) -> str | None:
    return None if state.get("escalated") else (design_step(state) or "plan")


def after_design_review(state: TaskState) -> str | None:
    return None if state.get("escalated") else (design_step(state) or "plan")


def after_consolidate(state: TaskState) -> str | None:
    """PM's consolidation routes like PM's own validation does (`after_validate`): a
    return goes back to Product Analyst, under `PAIR_PM_PA`, like any other PRD
    return; an approval falls through `design_step` and on to `plan` once every design
    step is satisfied (ADR-0040)."""
    if state.get("escalated"):
        return None
    if state.get("status") == "returned":
        return definition_entry(state, "define", light=False)
    return "plan" if skips_definition(state) else (design_step(state) or "plan")


def after_write_copy(state: TaskState) -> str | None:
    """The texts are the last rung of `design_step`: a rerun of a design step the texts made
    stale is not possible from here, so the ladder answers `None` and the plan follows."""
    return None if state.get("escalated") else (design_step(state) or "plan")


def after_plan(state: TaskState) -> str | None:
    """A plan that did not fit carries `parts` and goes to `split` (ADR-0054); a plan whose
    only work is on the tracker (GH-336) goes to `tracker_only`; any other goes to the
    fan-in. The only routing decision between the three. A plan that promoted the task
    (GH-591) goes first to the full path's first role (`promotion_route`)."""
    if state.get("escalated"):
        return None
    if (back := promotion_route(state)) is not None:
        return back
    if state.get("parts"):
        return "split"
    return "tracker_only" if tracker_only_plan(state) else "integrate"


def tracker_only_plan(state: TaskState) -> bool:
    """The third plan shape (GH-336): no subtasks, no parts and tracker work for the human,
    typed (`tracker_items`, GH-620) or the legacy `tracker_checklist`. The one place the shape
    is decided; tracker work next to subtasks rides the delivery, and next to parts the split
    posts it (GH-350), so neither is this shape. Never while a re-plan is due (`plan_due`,
    GH-798): the items then belong to a plan the owner's decision is about to replace."""
    return bool(
        not state.get("plan_due")
        and not state.get("subtasks")
        and not state.get("parts")
        and (state.get("tracker_items") or state.get("tracker_checklist"))
    )


def after_develop(state: TaskState) -> str | None:
    """Inside a branch of the fan-out. An escalation ends the branch and nothing else:
    who tells the human is `integrate`, once, after every branch came back."""
    return None if state.get("escalated") else "review"


def final_validation_due(state: TaskState) -> bool:
    """Whether PM's early, UI-only final validation (ADR-0040) still has to run before
    `deliver`: the design branch applies to this task, every subtask is approved, and no
    approving `PM: final validation` run is newer than the latest approving review of
    `integration` -- or of the single subtask, when there is no integration. `False` for
    every task outside the design branch, byte for byte as today (`design_applies`).

    "Approving", for both sides, is read the way `_lead_satisfied` already reads a
    lead's own verdict: `all_approved` already guarantees the target's *latest* review
    was an approval, so that review's own run index is enough; a PM final-validation run
    counts as the live approval over it only while `_pair_returns(PAIR_PM_TECH_LEAD)`
    has not yet caught up with how many times it ran -- the same return-matches-run
    counting `_lead_satisfied` uses, not a verdict stored per run."""
    if task_path.skips_definition_path(state) or not design_applies(state):
        return False
    if not all_approved(state):
        return False
    subtasks = state.get("subtasks", {})
    target = INTEGRATION if INTEGRATION in subtasks else next(iter(subtasks), None)
    if target is None:
        return False
    review_idx = _latest_index(state, review_section(target))
    if review_idx is None:
        return True
    final_idx = _latest_index(state, PM_FINAL.name)
    if final_idx is None or final_idx < review_idx:
        return True
    return pm_final_approved_version(state) == 0


@dataclass(frozen=True)
class CarryRemit:
    """The directories a head carried on a `carried` review scope must not touch for the
    verifiers to be skipped (GH-1229): prefixes ending in `/`; empty means every carry stands."""

    prefixes: tuple[str, ...] = ()


def carry_remit(state: TaskState) -> CarryRemit:
    """The remit of the verifiers that can carry over a carried head, composed from the same
    predicates as `final_validation_due` and `copy_review_due`: empty on the light and internal
    paths; `CAPABILITY_DIR` when `design_applies` (PM final validation). Tech Writer adds no
    prefix: what is generated under `docs.paths` is never Tech Writer's (glossary Documentación
    técnica) and a carried head holds only clean merges and regenerations under `docs.paths`.
    `full_checks` and `qa_performance` never carry, so they have no remit."""
    if task_path.skips_definition_path(state):
        return CarryRemit()
    return CarryRemit((CAPABILITY_DIR,) if design_applies(state) else ())


def copy_review_due(state: TaskState) -> bool:
    """Whether Tech Writer's review of the texts still has to run before `deliver`: the task
    has texts (`copy_applies`), every subtask is approved, and no `Tech Writer: review` run is
    newer than the latest review of `integration` -- or of the single subtask. A fix after an
    important finding is reviewed again, so the review is due again. `False` outside
    `copy_applies`, byte for byte as today."""
    if task_path.skips_definition_path(state) or not copy_applies(state) or not all_approved(state):
        return False
    subtasks = state.get("subtasks", {})
    target = INTEGRATION if INTEGRATION in subtasks else next(iter(subtasks), None)
    if target is None:
        return False
    review_idx = _latest_index(state, review_section(target))
    if review_idx is None:
        return True
    copy_idx = _latest_index(state, TECH_WRITER_REVIEW.name)
    return copy_idx is None or copy_idx < review_idx


def qa_performance_due(state: TaskState) -> bool:
    """Whether QA Performance (GH-318, ADR-0060) still has to run before `deliver`: the
    plan convened performance (`TechPlan.performance`, the only source -- never the
    branch's stack), every subtask is approved, and no run of the node whose verdict
    approves or leaves the head unverified is newer than the latest approving review of
    `integration` -- or of the single subtask, when there is no integration. A `returned`
    run settles nothing: it reopens the subtask, and the review that approves it again is
    newer than any run that came before. `False` for a plan that convened nothing, byte
    for byte as today."""
    if task_path.is_light(state):
        return False
    if not state.get("performance") or not all_approved(state):
        return False
    subtasks = state.get("subtasks", {})
    target = INTEGRATION if INTEGRATION in subtasks else next(iter(subtasks), None)
    if target is None:
        return False
    review_idx = _latest_index(state, review_section(target))
    if review_idx is None:
        return True
    settled_idx = None
    for i, run in enumerate(state.get("runs", [])):
        if (
            run.get("section", run["role"]) == QA_PERFORMANCE.name
            and run.get("perf_verdict") in _QA_PERFORMANCE_SETTLES
        ):
            settled_idx = i
    return settled_idx is None or settled_idx < review_idx


_QA_PERFORMANCE_SETTLES = frozenset(("approved", "unverified"))


def full_checks_due(state: TaskState) -> bool:
    """Whether the whole suite still has to run once on the integrated head (GH-358): the
    product declares tiers (the fan-in stamped `task_head`, which a product without
    `delivery_checks` never has) and there is no passed record of that head. A head the
    task moved since -- a return, a landing pass -- is a head nobody ran the suite on."""
    head = state.get("task_head")
    if not head:
        return False
    recorded = state.get("full_checks")
    return not (recorded and recorded["passed"] and same_commit(recorded["head"], head))


def pre_pr_important_due(state: TaskState) -> bool:
    """Whether the important pass runs before the pull request opens (GH-354, ADR-0053
    amendment): every unit is approved, the final unit (the integration's, or the single
    subtask's when there is none) has been reviewed, no pull request exists yet, the
    task's `owned` or `plan` `important` rows (`important_partition`) hold one that was not
    lowered (`reported_severity`: the system's reading of an unbacked block, never a reason
    to run a pass), and the pass is not spent. `outside` rows are the follow-up issue's."""
    target = reviewed_unit_name(state)
    if target is None or state.get("pull_request") or not all_approved(state):
        return False
    if _latest_index(state, review_section(target)) is None or important_pass_spent(state):
        return False
    partition = important_partition(state)
    rows = [*(row for owned in partition.owned.values() for row in owned), *partition.plan]
    return any("reported_severity" not in row for row in rows)


def owner_rules_due(state: TaskState) -> bool:
    """Whether the `owner_rules` step has to observe the task (GH-431): every unit is
    approved, the pre-PR important pass (which can move the head) has nothing left to run,
    and the head the step last saw (`owner_rules_seen`) is not the current one -- the
    integrated `task_head` when the fan-in stamped it, else the reviewed unit's
    `reviewed_head` (a single subtask has no integration). It is decided by observing the
    head, never by a record of which rules were written (invariant 7): a rule given after
    the last observation is found by the next head, not remembered."""
    if not all_approved(state) or pre_pr_important_due(state):
        return False
    head = state.get("task_head")
    if not head:
        unit = reviewed_unit_name(state)
        head = state.get("subtasks", {}).get(unit, {}).get("reviewed_head") if unit else None
    return bool(head) and not same_commit(state.get("owner_rules_seen"), head)


def extend_close_docs(
    previous: CloseDocs | None,
    reviewed: str | None,
    head: str | None,
    paths: Sequence[str],
) -> CloseDocs | None:
    """The `close_docs` record after a close-time commit `head` made on the reviewed head
    `reviewed` holding `paths` (GH-431): `previous` is extended only when its `parent` is
    `reviewed` (the new commit sits on the earlier one, so both covers' paths are
    reviewed); a record on another parent is discarded and the new one starts fresh. `None`
    when there is no commit or no reviewed head to anchor it."""
    if head is None or reviewed is None:
        return None
    kept = list(previous["paths"]) if previous and same_commit(previous["parent"], reviewed) else []
    added = [path for path in dict.fromkeys(paths) if path not in kept]
    return CloseDocs(parent=reviewed, head=head, paths=[*kept, *added])


def after_integrate(state: TaskState) -> str | None:
    if state.get("escalated"):
        return None
    if dispatched_subtasks(state):
        return "pipeline"
    if (back := promotion_route(state)) is not None:
        return back
    if not all_approved(state):
        return None
    if pre_pr_important_due(state):
        return FIX_IMPORTANT
    if owner_rules_due(state):
        return "owner_rules"
    # The verifiers of the integrated head run together in one node (GH-469); files owed to
    # the docs still wait there to be committed or dropped, so no route leaves them set and
    # goes to `deliver` (invariant 4).
    if verifiers_due(state) or state.get("pending_close_docs"):
        return VERIFY
    # An evaluation run ends here, not at `deliver`: nothing is pushed or opened for it.
    return "evaluated" if state.get("evaluation") else "deliver"


def after_owner_rules(state: TaskState) -> str | None:
    """Always back to the fan-in (GH-431): the step observed the head, so `owner_rules_due`
    now reads `False` (a commit it made is the `task_head` the fan-in stamps next)."""
    return None if state.get("escalated") else "integrate"


def after_verify(state: TaskState) -> str | None:
    """Always back to the fan-in (GH-469): the verifier set wrote one combined patch. On an
    approval `verifiers_due` now reads empty and `after_integrate` goes on to `deliver`; on a
    return, the reopened subtask is what `dispatched_subtasks` picks up, and the fan-in sends
    it back to its Developer like any other wave."""
    return None if state.get("escalated") else "integrate"


def after_fix_important(state: TaskState) -> str | None:
    """Always back to the fan-in: the pass reopened the owning units, which
    `dispatched_subtasks` picks up; once they and the integration are approved again
    `important_pass_spent` reads `True` and `after_integrate` goes on to the checks."""
    return None if state.get("escalated") else "integrate"


def _failed_names(record: FullChecksRecord) -> list[str]:
    """The checks a run failed, in the order recorded; the step it stopped at when it failed
    before any check ran (a worktree, a setup), and `checks` when it says nothing else."""
    names = [
        entry["name"]
        for entry in record["results"]
        if not entry["passed"] and not entry.get("deferred", False)
    ]
    return names or [record.get("failed_step") or "checks"]


def full_checks_pair(target: str, mode: ReviewMode) -> Pair:
    """The pair a red `full_checks` run of `target` counts its return on (GH-473). Under
    `single` it is its own, `Tech Lead→Developer:<target>-full_checks`, so the integration's
    two review rounds (`pair_for(INTEGRATION)`) are not spent by the suite; under `full` and
    `light` it is `pair_for(target)`, as it always was. The one place that builds the key:
    the return, the limit text and the resume's reset all read it from here."""
    if mode == "single":
        return Pair(by=TECH_LEAD, to=DEVELOPER, subtask=f"{target}-full_checks")
    return pair_for(target)


def shadow_slots(shadow_parallel: int, max_concurrent_roles: int) -> int:
    """How many shadow reviews may run at once (GH-473): `shadow_parallel`, but always one
    role slot short of the run's, so a shadow never starves the roles that decide. Zero when
    the run has one slot or fewer; no combination of the two settings is invalid."""
    return max(0, min(shadow_parallel, max_concurrent_roles - 1))


def full_checks_return(
    state: TaskState,
    record: FullChecksRecord,
    limit: int,
    *,
    at: str,
    mode: ReviewMode = "full",
    repeat: str = "",
) -> dict[str, Any]:
    """The patch of a red `full_checks` run (GH-358), modelled on QA Performance's return:
    the integration (the single subtask when there is none) reopens with `returned_by:
    "full_checks"`, one blocking `plan` row per failed check at `full_checks:<check>` with a
    fixed claim, and the return counts on `full_checks_pair(target, mode)`; at its limit the
    same patch escalates as a pair at its limit. The record travels with it, so the state and the
    document hold the run the rows came from. A deferred row (GH-453) is not a failure: a
    record whose only non-passing rows are deferred is a passed one, and its patch holds the
    record alone, with no return, no finding and no change of status. `repeat` (GH-790) is the
    one sentence that says the failure repeats; only the limit's text takes it, after the
    reason, so the count branch (reason, history, findings) is the same whatever it holds."""
    if record["passed"]:
        return {"full_checks": record}
    subtasks = state.get("subtasks", {})
    target = INTEGRATION if INTEGRATION in subtasks else next(iter(subtasks))
    names = _failed_names(record)
    short = record["head"][:7]
    reason = f"full_checks failed on the integrated head {short}: {', '.join(names)}"
    patch: dict[str, Any] = {
        "full_checks": record,
        "subtasks": {
            target: {
                **subtasks[target],
                "status": "returned",
                "reason": reason,
                "returned_by": "full_checks",
            }
        },
        "findings": [
            {
                "subtask": target,
                "version": record["version"],
                "location": f"{FULL_CHECKS_PREFIX}{name}",
                "claim": f"{name} failed on the integrated head {short}",
                "severity": "blocking",
                "scope": "plan",
                "category": "process-suite-red",
                "status": "open",
            }
            for name in names
        ],
    }
    pair = full_checks_pair(target, mode)
    if on_return_limit(state, pair, limit) == "count":
        patch["changes_requested"] = record_return(state, pair)
        patch["change_history"] = [change_entry(pair, "process-suite-red", reason)]
    else:
        # `rows=()`: code built this reason from check names, a short sha and `repeat`, never
        # from a reviewer's text.
        said = limit_reached(pair, limit, f"{reason} {repeat}" if repeat else reason, rows=())
        stopped = logged({**escalation("returns", said)}, at=at)
        patch = {**patch, **stopped, "status": WAITING_ON_HUMAN}
    return patch


FULL_CHECKS_TESTS_MAX = 16


def test_hashes(ids: Iterable[str]) -> list[str]:
    """The first 16 of the sorted `ids`, each as the first 8 hex characters of its sha256: what
    `FullChecksRead.tests` holds in place of a test id."""
    return [
        hashlib.sha256(item.encode("utf-8")).hexdigest()[:8]
        for item in sorted(ids)[:FULL_CHECKS_TESTS_MAX]
    ]


def _log_says_nothing(log: ci.JobLog) -> bool:
    """Whether a declared job's log that gave no set shows nothing it could have said: empty,
    or read (cut short or not) with no header and no dropped id."""
    if log.cause == "empty":
        return True
    scan = ci.scan_headers(log.text)
    return log.cause == "read" and not scan.headers and scan.dropped == 0


def recorded_tests(
    logs: Sequence[ci.JobLog], candidates: Sequence[ci.CiCheck], declared: Sequence[str]
) -> list[str] | None:
    """The hashes of the failing tests of a red full tier, or `None` when the logs cannot say.
    The only producer of `FullChecksRead.tests`. `candidates` is the whole `ci.log_candidates`
    result, before any slice; a log belongs to the check of the same name (the first log of a
    job when `logs` holds two).

    A candidate that is not a declared name counts only through a log `ci.failing_set` could
    read whole: any other answer makes the whole result `None`. A declared candidate (the
    aggregate, which says less than the shards it waits on) is ignored when it has no log, an
    empty log, or a read log with no header and no dropped id; when its log yields a set it
    counts; any other log of it (unreadable, timed out, another head, or a cut or read log that
    shows a header or a dropped id) makes the result `None`. No counted candidate, or more than
    16 ids in the union, is `None`.

    The accepted residual risk: a declared job that runs its own suite, truncated before any
    header, next to red shards, is ignored and the shards' set stands for the failure."""
    by_job: dict[str, ci.JobLog] = {}
    for read in logs:
        by_job.setdefault(read.job, read)
    union: set[str] = set()
    counted = False
    for check in candidates:
        log = by_job.get(check.name)
        is_declared = check.name in declared
        if log is None:
            if is_declared:
                continue
            return None
        ids = ci.failing_set(log)
        if ids is not None:
            union |= ids
            counted = True
        elif not is_declared:
            return None
        elif not _log_says_nothing(log):
            return None
    if not counted or len(union) > FULL_CHECKS_TESTS_MAX:
        return None
    return test_hashes(union)


def _read_tests(row: FullChecksRead) -> frozenset[str] | None:
    tests = row.get("tests")
    if not isinstance(tests, list) or not tests or not all(isinstance(t, str) for t in tests):
        return None
    return frozenset(tests)


def _valid_by_version(reads: Sequence[FullChecksRead]) -> list[FullChecksRead]:
    return sorted(
        (r for r in reads if type(r) is dict and type(r.get("version")) is int),
        key=lambda r: r["version"],
    )


def previous_read(reads: Sequence[FullChecksRead]) -> FullChecksRead | None:
    """The read `repeated_ci_failure` compares the newest one with: the highest-version row
    whose version differs from the newest, or `None`. Only rows that are a dict with an int
    `version` count; never raises on a malformed row. The one place an earlier read is chosen."""
    valid = _valid_by_version(reads)
    if not valid:
        return None
    newest = valid[-1]
    return next((r for r in reversed(valid) if r["version"] != newest["version"]), None)


def repeated_ci_failure(
    reads: Sequence[FullChecksRead],
) -> Literal["repeat", "no_repeat", "unknown"]:
    """Whether the newest read of `full_checks` failed on the same tests as the latest earlier
    read of another version: `repeat` when the overlap of their recorded ids is at least half
    of the smaller set, else `no_repeat`. `unknown` with fewer than two versions, or when
    either has no recorded tests (absent, empty, or not a list of str). Never raises on a
    malformed row. Note a single id shared with a set of 16 reads `repeat`."""
    valid = _valid_by_version(reads)
    earlier = previous_read(reads)
    if not valid or earlier is None:
        return "unknown"
    a, b = _read_tests(valid[-1]), _read_tests(earlier)
    if a is None or b is None:
        return "unknown"
    return "repeat" if len(a & b) * 2 >= min(len(a), len(b)) else "no_repeat"


def repetition_sentence(prev_version: int) -> str:
    """The one sentence that says a failure repeats: only a version number."""
    return (
        f"Same failing tests as full_checks v{prev_version} (overlap of recorded failing-test ids)."
    )


def repetition_for(state: TaskState, unit: str) -> str:
    """The repetition sentence the returned Developer's `extra_input` carries, or `""`: the one
    place that decides it (invariant 8, once per attempt). It holds only when the highest-version
    valid read of `full_checks_reads` is that of the current `full_checks` record (same version
    and commit; a failed read that was never stored leaves an older one, which says nothing about
    this record), the failure `repeat`s, and the unit's `full_checks` section does not reach the
    Developer: `_ci_red` already ends that section with this sentence, so it rides here only
    when `return_sections` does not carry it (a clean restart). Never raises on malformed rows."""
    record = state.get("full_checks")
    reads = state.get("full_checks_reads", [])
    valid = _valid_by_version(reads)
    earlier = previous_read(reads)
    if record is None or not valid or earlier is None:
        return ""
    newest = valid[-1]
    if newest["version"] != record.get("version"):
        return ""
    read_head, record_head = newest.get("head"), record.get("head")
    if not isinstance(read_head, str) or not same_commit(read_head, record_head):
        return ""
    if repeated_ci_failure(reads) != "repeat":
        return ""
    if _section_of(unit, "full_checks") in return_sections(state, unit):
        return ""
    return repetition_sentence(earlier["version"])


def full_checks_excerpt_due(
    state: TaskState, unit: str, head: str
) -> Literal["read", "dispatch", "none"]:
    """Whether the CI logs of a red `full_checks` run are to be read for `unit` on `head`, and
    through which record: `read` for a run `ci` judged, `dispatch` for one `ci_dispatch` did.
    `none` without a failed record, when `unit` is not the reviewed unit or is not `returned`,
    or when the record is of another commit. Independent of `returned_by`.

    For part 1c: with 2+ subtasks and no integration, `full_checks_return` reopens the first
    subtask while `reviewed_unit_name` is `None`, and this says `none` on purpose."""
    record = state.get("full_checks")
    if record is None or record.get("passed") is not False:
        return "none"
    name = reviewed_unit_name(state)
    if name is None or unit != name:
        return "none"
    if state.get("subtasks", {}).get(unit, {}).get("status") != "returned":
        return "none"
    if not same_commit(record.get("head"), head):
        return "none"
    match record.get("ran_on"):
        case "ci":
            return "read"
        case "ci_dispatch":
            return "dispatch"
        case _:
            return "none"


# The verifiers that read the integrated head (GH-469), in the one order their deltas and
# their combined return are composed in -- never the order they finish in, so the positions of
# `runs` that `_latest_index` reads do not depend on timing.
Verifier = Literal["full_checks", "copy_review", "final_validation", "qa_performance"]
VERIFIER_ORDER: tuple[Verifier, ...] = (
    "full_checks",
    "copy_review",
    "final_validation",
    "qa_performance",
)
_VERIFIER_DUE: Mapping[Verifier, Callable[[TaskState], bool]] = MappingProxyType(
    {
        "full_checks": full_checks_due,
        "copy_review": copy_review_due,
        "final_validation": final_validation_due,
        "qa_performance": qa_performance_due,
    }
)


def verifiers_due(state: TaskState) -> tuple[Verifier, ...]:
    """The verifiers whose own predicate says they still have to run on the integrated head,
    in `VERIFIER_ORDER`; empty when none is. Reads the state alone, never a port: whether
    `full_checks` runs first and alone is the application's to decide, not this."""
    return tuple(name for name in VERIFIER_ORDER if _VERIFIER_DUE[name](state))


def _returned_entry(state: TaskState, patch: TaskState) -> tuple[str, Subtask] | None:
    """The target subtask (`INTEGRATION`, the single subtask when there is none) as `patch`
    leaves it when the patch returns it, with its name."""
    subtasks = state.get("subtasks", {})
    if not subtasks:
        return None
    target = INTEGRATION if INTEGRATION in subtasks else next(iter(subtasks))
    entry = patch.get("subtasks", {}).get(target)
    return (target, entry) if entry is not None and entry.get("status") == "returned" else None


def combined_return(state: TaskState, patches: Mapping[Verifier, TaskState]) -> TaskState:
    """The one patch a verifier set returns (GH-469, invariants 1 and 2): what each verifier
    produced on the same snapshot `state`, folded in `VERIFIER_ORDER` whatever the order of
    `patches`, reducer by reducer (`apply`): lists concatenate, `cost_usd` adds,
    `changes_requested` unites. A lone patch comes out as it went in. The only code that
    merges verifier patches, and the only writer of the target's `returned_with`.

    With several returners the target is returned by the first (`returned_by`) with the others
    in `returned_with`, its `reason` each returner's own prefixed by the verifier's name. Any
    escalating patch escalates the whole, with the class of the first one and a text that
    carries every returner's reason, or the security areas in place of each when the task has a
    `security` row; the others' deltas are kept, a pair that returned without
    reaching its limit keeps its increment. `pending_close_docs` is whatever `final_validation`
    left, and any return clears it."""
    ordered = [(name, patches[name]) for name in VERIFIER_ORDER if name in patches]
    if not ordered:
        raise ValueError("a verifier set returns at least one patch")
    merged = apply(ordered[0][1], {})
    for _, patch in ordered[1:]:
        merged = apply(merged, patch)
    returns = [
        (name, found[0], found[1], patch)
        for name, patch in ordered
        if (found := _returned_entry(state, patch)) is not None
    ]
    if len(returns) > 1:
        target = returns[0][1]
        reasons = [(name, entry.get("reason", "")) for name, _, entry, _ in returns]
        combined: Subtask = {
            **merged["subtasks"][target],
            "status": "returned",
            "reason": "\n\n".join(f"{name}: {reason}" for name, reason in reasons),
            "returned_by": returns[0][2].get("returned_by", "review"),
            "returned_with": [entry.get("returned_by", "review") for _, _, entry, _ in returns[1:]],
        }
        merged["subtasks"] = {**merged["subtasks"], target: combined}
    elif returns and "returned_with" in returns[0][2]:
        # A lone returner spread the target as the state held it: the others an earlier set
        # returned it with are not this return's.
        target = returns[0][1]
        alone = merged["subtasks"][target].copy()
        del alone["returned_with"]
        merged["subtasks"] = {**merged["subtasks"], target: alone}
    # Public, unlike the units' reasons. The rows of `state` and the ones this set just raised.
    areas = security_surface.security_reason(
        [*state.get("findings", []), *merged.get("findings", [])]
    )
    for name, patch in ordered:
        if not (text := patch.get("escalated")):
            continue
        for other, _, entry, _ in returns:
            reason = areas or entry.get("reason", "")
            if other != name and (areas or reason not in text):
                text = f"{text}\n\n{other}: {reason}"
        merged |= escalation(
            patch.get("escalation_class") or "failure", text, spec=state.get("spec")
        )
        merged["status"] = WAITING_ON_HUMAN
        break
    final = patches.get("final_validation")
    wrote = final is not None and "pending_close_docs" in final
    merged.pop("pending_close_docs", None)
    if returns:
        if wrote or state.get("pending_close_docs"):
            merged["pending_close_docs"] = None
    elif final is not None and wrote:
        merged["pending_close_docs"] = final["pending_close_docs"]
    return merged


def close_docs_committable(state: TaskState) -> bool:
    """Whether the capability files `final_validation` approved with may be committed now
    (GH-469, invariant 4): they are owed (`pending_close_docs`) and the `parent` they were
    approved on is the reviewed head of the reviewed unit -- the integration, or the single
    subtask -- as `same_commit` reads it."""
    pending = state.get("pending_close_docs")
    if not pending:
        return False
    name = reviewed_unit_name(state)
    reviewed = state.get("subtasks", {}).get(name, {}).get("reviewed_head") if name else None
    return same_commit(pending["parent"], reviewed)


def close_docs_stale(state: TaskState) -> bool:
    """Whether the files owed no longer sit on the head that was reviewed: owed, and not
    committable. The set drops them without committing, and the head is verified again."""
    return bool(state.get("pending_close_docs")) and not close_docs_committable(state)


def full_checks_cover(
    record: FullChecksRecord | None, differs: bool
) -> Literal["ok", "missing", "stale"]:
    """What `deliver` may do for a tiered product (GH-358): `missing` when no passed record
    exists, `stale` when one does but its head differs from HEAD in more than the task's own
    document (`differs`), `ok` otherwise. Only `ok` pushes."""
    if record is None or not record["passed"]:
        return "missing"
    return "stale" if differs else "ok"


def full_checks_heal(
    state: TaskState, head: str, verdict: Literal["missing", "stale"], *, at: str
) -> dict[str, Any]:
    """The patch of a `deliver` refused for want of a covering record (GH-358): the first
    refusal on `head` stamps it as the task's head and as healed, and the fan-in runs the
    suite on it (`after_deliver`); a second refusal on the same head escalates with the
    `system_delivery` class, so the task can never loop silently. The stale record stays:
    `full_checks_due` compares heads, and a patch cannot drop a key."""
    if same_commit(state.get("full_checks_healed"), head):
        reason = (
            f"deliver refused twice to push {head[:7]}: its full_checks record is {verdict}, "
            "and running the suite again on that head did not cover it. Nothing was pushed."
        )
        stopped = logged({**escalation("system_delivery", reason)}, at=at)
        return {**stopped, "status": WAITING_ON_HUMAN}
    return {"task_head": head, "full_checks_healed": head}


# The CI causes that are a failure to reach or read GitHub, not a verdict about the head or a
# defect of the plan (GH-593): the poller retakes them by themselves, `run_unfinished` and the two
# `gh_*` ones. Every other `CiCause` (`dispatch_refused`, `unknown_names`, `no_run`...) names
# something a retry on the same head does not change, so the human stays the one who decides.
_CI_MECHANICAL: dict[CiCause, MechanicalCause] = {
    "gh_unavailable": "ci_gh_unavailable",
    "gh_unreadable": "ci_gh_unreadable",
    "run_unfinished": "ci_run_unfinished",
}


def ci_unavailable(
    cause: CiCause, head: str, detail: str, *, at: str, ci: CiTiming | None = None
) -> dict[str, Any]:
    """The patch of a `full_checks` of a `ci:` product that GitHub could not judge (GH-462):
    the task stops for the human with class `ci`, and the suite is never run on this machine.
    No `full_checks` record and no return: the head has no verdict, and `full_checks_due`
    compares heads, so a resume enters the node again. `cause` is the closed value of the step
    that failed; `detail` is what was tried, prose for the human only. `ci` is the timing of the
    wait (GH-467), kept on the `ci` escalation entry. The escalation carries a `MechanicalCause`
    (GH-593) only for the causes in `_CI_MECHANICAL`, chosen by the closed `cause`, never by
    `detail`; any other is a judgment pause and carries none."""
    reason = (
        f"GitHub CI gave no verdict for {head[:7]} ({cause}): {detail}. The suite was not run "
        "on this machine. Fix the CI or the connection and resume; the node runs again on the "
        "same head."
    )
    return logged(
        {
            "current_role": DEVELOPER.name,
            "status": WAITING_ON_HUMAN,
            **escalation("ci", reason, cause=_CI_MECHANICAL.get(cause)),
        },
        at=at,
        ci=ci,
    )


def ci_planning_defect(head: str, text: str, *, at: str) -> dict[str, Any]:
    """The patch of a `full_checks` whose required CI names no check run of `head` carries
    (GH-485): a planning defect, never a failed check. The task stops for the human under class
    `ci`; no `full_checks` record, no return and no counter, so the Developer is not charged and
    a resume enters the node again on the same head. `text` names the names, the reported ones
    and where to fix them."""
    reason = f"Planning defect, not a CI failure ({head[:7]}): {text}"
    return logged(
        {
            "current_role": DEVELOPER.name,
            "status": WAITING_ON_HUMAN,
            **escalation("ci", reason),
        },
        at=at,
    )


def after_deliver(state: TaskState) -> str | None:
    """Back to the fan-in only when `deliver` refused to push for lack of a passed full run
    and healed (`full_checks_heal` wrote `full_checks_healed` for the head the suite is
    still due on); every other end of `deliver` is the end of the run, as it always was."""
    if state.get("escalated") or not full_checks_due(state):
        return None
    return (
        "integrate"
        if same_commit(state.get("full_checks_healed"), state.get("task_head"))
        else None
    )


def after_discard(state: TaskState) -> str | None:
    return None


def after_split(state: TaskState) -> str | None:
    return None


def after_tracker_only(state: TaskState) -> str | None:
    """The end of the tracker-only road: nothing follows, and an escalation (the comment
    failed) ends the run paused, like `split`'s."""
    return None


def run_ended(status: Status) -> bool:
    """Whether the Corrida (the whole task, ADR-0003) ended: delivered
    (`ready_for_review`) or ended with no delivery (`discarded`, issue #65; `split`,
    `tracker_only`, `evaluated`, `rerooted`). Every other status, including a
    pause on escalation, leaves the Corrida resumable — the checkpoint allows it and
    the system cannot know whether anyone will — so `TaskRun.finish` (ADR-0008,
    2026-09-18 second addendum) does not emit its task gauges for it: a task paused
    twice would otherwise leave two samples of its accumulated total. `"crashed"` is
    not a `Status`: the CLI fabricates it only for its own telemetry when a process
    dies mid-run, so it cannot appear in this predicate's own type."""
    return status in (
        "ready_for_review",
        "discarded",
        "split",
        "tracker_only",
        "evaluated",
        "rerooted",
    )


# Pause and resume (ADR-0003): an escalation pauses the task; the human's answer resumes
# it where it stopped. The state says where that is, so the same rules serve a paused
# checkpoint and a state seeded from the document.


def resumed_status(state: TaskState) -> Status:
    """The status the task had before the escalation overwrote it, derived from what the
    state holds, since the document keeps only `waiting_on_human` too."""
    if state.get("pull_request"):
        # An owed publication is not delivered yet (`deliver` sets the end status), and a
        # landing pass a run must continue is not an end either (GH-450).
        owed = _publication_owed(state) or landing_pass_live(state)
        return "developing" if owed else "ready_for_review"
    if state.get("status") == "discarded":
        # Nothing overwrote it: a discard is an end, not a pause, and the runs it holds
        # (a diagnosis, PM's ruling) would otherwise read as a definition ready to plan.
        return "discarded"
    if state.get("status") == "split":
        return "split"  # the same: an end, not a pause
    if state.get("status") == "rerooted":
        return "rerooted"  # the same: the work is another issue's now
    if state.get("status") == "tracker_only":
        return "tracker_only"  # the same: the checklist is posted, the human has it
    subtasks = state.get("subtasks", {})
    if subtasks:
        started = any(sub.get("status") != "pending" for sub in subtasks.values())
        return "developing" if started else "planned"
    if returns_pair(state) == PAIR_PM_PA.key:
        return "returned"
    runs = state.get("runs", [])
    written = sum(1 for r in runs if _wrote_own_section(r, PRODUCT_ANALYST.name))
    validated = sum(1 for r in runs if _wrote_own_section(r, PM.name))
    # By pair key, never by `category` alone: a lead's own return (`PAIR_UX_LEAD`,
    # `PAIR_UI_LEAD`) shares the `definition` category with PM's PRD returns, and
    # only the pair tells them apart (ADR-0040). An entry written before `pair` existed
    # falls back to `PAIR_PM_PA`'s own key, the only pair there was then.
    history = sum(
        1
        for h in state.get("change_history", [])
        if h["category"] == PRD_RETURN and h.get("pair", PAIR_PM_PA.key) == PAIR_PM_PA.key
    )
    # A document from before the history has only the counter, which a resume resets.
    returned = max(history, state.get("changes_requested", {}).get(PAIR_PM_PA.key, 0))
    if validated > returned:
        return "definition_ready"
    if written > validated:
        return "defined"
    return "returned" if written else "open"


def _wrote_own_section(run: RoleRun, role_name: str) -> bool:
    """A run of the role writing its own section: a Product Analyst's definition, a PM
    verdict or consultation, never their turns in an interview."""
    return run["role"] == role_name and run.get("section", run["role"]) == role_name


_DECISION_HEADING = re.compile(r"^### Decision ", re.M)


def human_section(state: TaskState, reason: str | None, decision: str) -> str:
    """The `Human` section with one more decision: every answer stays, numbered, after
    the escalation it answers, paired with the questions it answers when the escalation
    carried any (`state["questions_for_human"]`, read before a resume clears it)."""
    previous = state.get("sections", {}).get(HUMAN, "")
    number = len(_DECISION_HEADING.findall(previous)) + 1
    escalation = f"Escalated: {reason}\n\n" if reason else ""
    questions = state.get("questions_for_human") or []
    answered = ""
    if questions:
        listed = "\n".join(f"{n}. {q}" for n, q in enumerate(questions, 1))
        answered = demote(f"**Questions this answers:**\n\n{listed}") + "\n\n"
    entry = f"### Decision {number}\n\n{escalation}{answered}{demote(decision.strip())}"
    return f"{previous}\n\n{entry}".strip()


# What each field of the size budget says when the judged figures cross its cap.
_CROSSED_TEXT = {
    size_budget.HAND_FILES_FIELD: (
        f"the declared hand-written files are over the {size_budget.HAND_FILES} file cap"
    ),
    size_budget.HAND_LINES_FIELD: (
        f"the declared hand-written lines are over the {size_budget.HAND_LINES} line cap"
    ),
    size_budget.TEST_LINES_FIELD: (
        f"the declared test lines are over the {size_budget.TEST_LINES} line cap"
    ),
}


def fit_figures_text(fit: FitDecision | None) -> str:
    """The figures a `FitDecision` used, the limits and which one it crossed, as one sentence
    pair ending in a space; `None` says they are not known."""
    if fit is None:
        figures = "The plan's figures are not known, so which limit it crossed is not either. "
    else:
        reference = (
            f"the history's reference for this many subtasks is {fit.reference_usd:.2f} USD"
            if fit.reference_usd is not None
            else "the history has no reference for this many subtasks"
        )
        limits = f"{SPLIT_COST_USD} USD and {LEGACY_FILES} files"
        declared = f"{fit.cost_usd:.2f} USD and {fit.files} files"
        crossed: list[str] = []
        if fit.reference_usd is not None and fit.reference_usd > max(fit.cost_usd, SPLIT_COST_USD):
            crossed.append(f"the history's reference is over the {SPLIT_COST_USD} USD limit")
        elif fit.cost_usd > SPLIT_COST_USD:
            crossed.append(f"the declared cost is over the {SPLIT_COST_USD} USD limit")
        if fit.size is None:
            if not size_budget.legacy_fits(fit.files):
                crossed.append(f"the declared files are over the {LEGACY_FILES} file limit")
        else:
            limits = (
                f"{SPLIT_COST_USD} USD, {size_budget.HAND_FILES} hand-written files, "
                f"{size_budget.HAND_LINES} hand-written lines and {size_budget.TEST_LINES} "
                "test lines"
            )
            declared = (
                f"{fit.cost_usd:.2f} USD, {fit.size.hand_files} hand-written files, "
                f"{fit.size.hand_lines} hand-written lines and {fit.size.test_lines} test lines"
            )
            if fit.judged_size is not None:
                declared += (
                    f" (judged {fit.judged_size.hand_files} files and "
                    f"{fit.judged_size.hand_lines} lines after the floor)"
                )
            crossed.extend(_CROSSED_TEXT[name] for name in fit.crossed)
        verdict = (
            "; ".join(crossed)
            if crossed
            else "it is over the line by the larger of the declared cost and the reference"
        )
        figures = (
            f"Its plan declares {declared}, and {reference}. "
            f"One task holds at most {limits}: {verdict}. "
        )
    return figures


def fit_question_text(
    task_id: str,
    part_of: tuple[str, int, int],
    fit: FitDecision | None,
    *,
    remainder: FitDecision | None = None,
) -> str:
    """What the human reads when a part at the depth cap has a plan over the line: the
    figures the decision used (`FitDecision`), the limits, which one was crossed, and the
    ways out. Building it whole is not one. No way out stops the task by resuming it:
    stopping is the absence of a resume. After a carve-out, `remainder` is the fit of what
    was left, and one paragraph quotes its figures and the limit it crossed."""
    origin, number, depth = part_of
    head = (
        f"{task_id} is part {number} of {origin}, at split depth {depth}; a split goes at "
        f"most {MAX_SPLIT_DEPTH} levels deep, so it cannot split again. "
    )
    figures = fit_figures_text(fit)
    if remainder is not None:
        figures = (
            f"{figures.rstrip()}\n\n"
            "A carve-out moved steps into a follow-up issue, and the remainder still does "
            f"not fit. For the remainder: {fit_figures_text(remainder)}".rstrip()
            + "\n\n"
        )
    return (
        f"{head}{figures}Choose one:\n"
        "- Narrow the task: comment on the issue what to cut and resume; the task is planned "
        "again with your comment and judged by the same budget.\n"
        "- Stop and release the parts that depend on it: close the issue as not planned.\n"
        "- Stop and hold them: leave it open and do not resume.\n"
        "Closing the issue as completed without a merge leaves the parts behind it "
        "blocked. No resume builds the plan as it stands."
    )


def part_over_line(
    task_id: str,
    part_of: tuple[str, int, int],
    fit: FitDecision | None,
    *,
    at: str,
    remainder: FitDecision | None = None,
) -> dict[str, Any]:
    """The patch that pauses a part at the depth cap whose plan is over the line: one
    `estimate` escalation asking "narrow it or stop", marked by `fit_question` so its resume
    plans again instead of building. It carries no `proposed_estimate`; the plan stays in
    the Tech Lead's section. After a carve-out, `remainder` is the fit of what was left."""
    return logged(
        {
            "current_role": PJM.name,
            "status": WAITING_ON_HUMAN,
            **escalation("estimate", fit_question_text(task_id, part_of, fit, remainder=remainder)),
            "fit_question": True,
        },
        at=at,
    )


def resumed(
    state: TaskState,
    decision: str | None,
    estimate: float | None = None,
    *,
    at: str,
    drawing_plan: bool = False,
    by_poller: bool = False,
) -> dict[str, Any]:
    """The patch that resumes a paused task: no escalation, the status it had, the pair
    that hit its limit back at zero, and the human's decision as a section the roles read.
    `drawing_plan` (GH-766) owes the plan again: only `drawing_answer.resume_patch` passes it.
    `by_poller` (GH-989) is the poller's own retake: it keeps the GitHub rate limit's two
    instants, so the wait counts across retakes; any other resume clears them.

    Nothing about the integration: a resumed task goes through the fan-in, which adds it
    from the merges it just did, and only that one knows what conflicted. Returns a
    plain patch, not a full `TaskState` (see `escalation`). `at` is the instant the
    application layer stamped on the `resumed` entry."""
    reason = state.get("escalated")
    patch: dict[str, Any] = {
        "escalated": None,
        "escalation_class": None,
        "escalation_cause": None,
        "status": resumed_status(state),
        "questions_for_human": [],
        # A fresh epoch (issue #137): `rules.auto_resumable` reads only the entries
        # after the last one of this kind, so a pause the human just resolved never
        # counts toward what the poller may retry on its own next time.
        "pause_log": [resumed_entry(at=at)],
    }
    if not by_poller:
        # Cleared as `None`, which `apply` writes over the plain field and `document.render`
        # leaves out: the saved document has no such key, never a null. Written only when set.
        for key in ("rate_limit_paused_at", "rate_limit_noticed_at"):
            if state.get(key):
                patch[key] = None
        # The format retakes (GH-1019) clear the same way: a human's decision starts them over.
        patch |= format_retakes.release_patch(state)
    if state.get("spec"):
        patch["spec_cause"] = None
    if state.get("design_cause"):
        # Cleared like `spec_cause`; `design_direction` is the gate node's alone and stays.
        patch["design_cause"] = None
    if state.get("spec_refusal"):
        # An intake refusal comes before any `spec` exists, so it has its own condition.
        patch["spec_refusal"] = None
    if pair := returns_pair(state):
        patch["changes_requested"] = {pair: 0}
    decided = bool(decision and decision.strip())
    if decided:
        patch["sections"] = {HUMAN: human_section(state, reason, decision or "")}
        # The decision buys one more pass (GH-1489): no return so far is the previous one of a
        # repeat. Counted in review runs, not finding versions, which other verifiers number.
        if floor := {
            unit: passes
            for unit in state.get("subtasks", {})
            if (passes := next_version(state, review_section(unit)) - 1)
        }:
            patch["repeat_floor"] = floor
    pending = list(state.get("tracker_human", []))
    if not pending:
        patch["tracker_human"] = []
    elif decided:
        # One decision answers every item the owner was shown; only here is `answered` written.
        patch["tracker_human"] = []
        patch["tracker_actions_done"] = {h: {"at": at, "answered": at} for h in pending}
    if state.get("fit_question"):
        # A part at the depth cap asked "narrow it or stop"; a resume is the first answer
        # and waives nothing: the task is planned again with the decision in `Human` and
        # judged by the same budget. Written explicitly: a `last` reducer ignores a
        # missing key.
        patch["fit_question"] = False
        patch["plan_due"] = True  # the only writer of True (GH-798, ADR-0054 addendum)
    if state.get("escalation_class") == "estimate" and state.get("parts"):
        # A split that stopped on the estimate and the human decided on it (ADR-0054): the
        # plan is made again, with the same budget.
        patch["parts"] = []
        patch["plan_due"] = True
    if drawing_plan:
        patch["plan_due"] = True  # the owner answered the plan's own departures
    if (
        state.get("escalation_class") == "estimate"
        and (decided or estimate is not None)
        and (revision := _estimate_revision(state, estimate))
    ):
        # Only here does `estimate_revisions` grow (ADR-0054): a resumption that carries
        # the human's decision (their comment, or the `--estimate` they typed). The plan's
        # own `estimate` is never rewritten.
        patch["estimate_revisions"] = [*state.get("estimate_revisions", []), revision]
        patch["proposed_estimate"] = None
    return patch


def _estimate_revision(state: TaskState, estimate: float | None) -> EstimateRevision | None:
    """The estimate a decided resume puts in force: the human's own value, else the one
    the stopped task proposed; `None` when there is neither."""
    if estimate is not None:
        return {"cost_usd": estimate, "source": "human"}
    if (proposed := state.get("proposed_estimate")) is not None:
        return {"cost_usd": proposed, "source": "proposed"}
    return None


def entry_closed(entry: Mapping[str, object]) -> bool:
    """Whether a `landing` entry is finished (GH-267): `resolved_at` (it succeeded) or
    `closed_at` (a sync that did not bring its upstream in) is a non-empty string. The only
    place that reads either key to decide it."""
    return any(
        isinstance(value := entry.get(key), str) and bool(value)
        for key in ("resolved_at", "closed_at")
    )


def closed_for_body_fix(state: Mapping[str, object], head: str | None) -> bool:
    """Whether a pull request seen closed is the system's own close of a body fix (GH-610): the
    live `landing` list holds a `fix_pr_body` entry of `head` that is not finished, written before
    the close and finished after the reopen. Such a closed PR is not a `closed` result, and every
    reader of the PR's state and the order's head asks this one predicate."""
    return head is not None and any(
        entry.get("step") == "fix_pr_body" and entry.get("head") == head and not entry_closed(entry)
        for entry in live_landing(state)
    )


def before_pr(entry: Mapping[str, object]) -> bool:
    """Whether a `landing` entry was written before the pull request existed (the pre-PR
    important pass, GH-354): it says nothing about a pull request. The only place the key
    `before_pr` is read; `returns.before_pr` re-exports it."""
    return bool(entry.get("before_pr"))


LANDING_IMPORTANT_PASSES_MAX = 1
"""`fix_important` passes per task (GH-294, GH-354), before or after the pull request;
declared, not measured. `domain.landing` re-exports it."""

FIX_IMPORTANT = "fix_important"
VERIFY = "verify"


def important_pass_spent(state: Mapping[str, object], *, resolved_only: bool = False) -> bool:
    """Whether the task's important pass (`LANDING_IMPORTANT_PASSES_MAX`) is spent: the
    `landing` list holds that many `fix_important` entries, written before the pull request
    (`before_pr`) or after it. With `resolved_only` an entry still in flight does not count --
    the merge reads the pass as done only once the re-delivery closed it. The one place the
    entries are counted: the pre-PR route, `landing_plan` and `MergeFacts.important_pass_done`
    ask this and none counts `fix_important` itself."""
    entries = state.get("landing")
    passes = sum(
        1
        for entry in (entries if isinstance(entries, list) else [])
        if isinstance(entry, Mapping)
        and entry.get("step") == FIX_IMPORTANT
        and (not resolved_only or entry.get("resolved_at"))
    )
    return passes >= LANDING_IMPORTANT_PASSES_MAX


def _last_restoration(state: Mapping[str, object]) -> Mapping[str, object] | None:
    """The last well-formed restoration row of `state` (a mapping with an int `landing_cut`),
    `None` when there is none. A value that is not a list, a row that is not a mapping or a cut
    that is not an int is skipped: a malformed marker cuts nothing, the document reads as it did
    before it."""
    rows = state.get("restorations")
    for row in reversed(rows if isinstance(rows, list) else []):
        cut = row.get("landing_cut") if isinstance(row, Mapping) else None
        if isinstance(row, Mapping) and isinstance(cut, int) and not isinstance(cut, bool):
            return row
    return None


def _restoration_cut(state: Mapping[str, object]) -> int | None:
    """The `landing_cut` of the last well-formed restoration of `state`, `None` when there is
    none (`_last_restoration`)."""
    row = _last_restoration(state)
    cut = row.get("landing_cut") if row is not None else None
    return cut if isinstance(cut, int) else None


def restored_at(state: Mapping[str, object]) -> str | None:
    """When the last restoration of `state` happened (its `at`, as written), `None` when the
    task was never restored or the row holds no text there. What a record kept beside `landing`
    is dated against to tell the archived run's from the live one's (GH-406)."""
    row = _last_restoration(state)
    at = row.get("at") if row is not None else None
    return at if isinstance(at, str) else None


def restored(state: Mapping[str, object]) -> bool:
    """Whether the task was brought back from an archive (GH-406): its document holds a
    restoration. The one place that asks."""
    return _restoration_cut(state) is not None


def _landing_after_cut(state: Mapping[str, object], *, whole: bool = False) -> list[object]:
    """The raw `landing` entries after the last restoration's `landing_cut`, the whole list when
    the task was never restored or when `whole` asks for it (`lane_last` counts lane entries over
    it, GH-1347); a missing or malformed `landing` is empty. The one place that
    applies the cut, to the raw list: the cut is a position in it, so it is applied before a
    stray non-mapping row or a lane entry is dropped. Only `lane_last` and `lane_open` read it
    directly: they compare across both kinds of entry."""
    raw = state.get("landing")
    entries: list[object] = raw if isinstance(raw, list) else []
    cut = None if whole else _restoration_cut(state)
    return entries[max(cut, 0) :] if cut is not None else entries


def live_landing(state: Mapping[str, object]) -> list[Mapping[str, object]]:
    """The `landing` entries of the run now living (GH-406): those after the last
    restoration's `landing_cut`, the whole list when the task was never restored, without the
    conflict lane's entries (GH-1304: `live_lane_landing` is the only view that returns them).
    The one function that applies the cut (`_landing_after_cut`) -- every reader that decides a
    terminal, idempotency or in-flight fact from `landing` takes its entries here; only the
    budget counters (`important_pass_spent`, `passes`, `renumbers`) and the writers, which
    rewrite by index, read the whole list. The cut is a position in the raw list, so it is
    applied before a stray non-mapping row or a lane entry is dropped, and no reader derives a
    live list from a list already stripped of lane entries; a cut past the end leaves nothing
    and a negative one nothing hidden. A missing or malformed `landing` reads as empty. Only
    `lane_last` and `lane_open` compare across both kinds of entry (ADR-0118)."""
    return [
        entry
        for entry in _landing_after_cut(state)
        if isinstance(entry, Mapping) and not is_conflict_lane(entry)
    ]


def live_lane_landing(state: Mapping[str, object]) -> list[Mapping[str, object]]:
    """The conflict lane's `landing` entries of the run now living (GH-1304): the same cut as
    `live_landing`, then only the lane entries. The only view that returns them."""
    return [
        entry
        for entry in _landing_after_cut(state)
        if isinstance(entry, Mapping) and is_conflict_lane(entry)
    ]


def conflict_lane_live(state: Mapping[str, object]) -> bool:
    """A conflict lane session is in flight (GH-1304): the last live lane entry exists and is
    not closed (`entry_closed`)."""
    lane = live_lane_landing(state)
    return bool(lane) and not entry_closed(lane[-1])


def lane_last(state: TaskState) -> bool:
    """Whether a lane entry is the last live `landing` entry, lane entries included, and moved
    after the last head stamp (GH-1303; ADR-0118, adenda GH-1347), whatever its `resolved_at` or
    `closed_at`. Both must hold: (a) the last entry after the cut is a lane entry; (b) the raw
    count of lane entries in the whole `landing` list is greater than the highest `lanes_seen` on
    a live head entry (`landing.stamp_head_turn` wrote it). A missing, bool or non-int
    `lanes_seen` counts as 0, and with no live head entry the threshold is 0. The count is raw on
    both sides and no clock string is compared. Reads the cut through `_landing_after_cut` only,
    so a restoration cut hides what it hides for every reader; a stray non-mapping row is skipped
    as in `live_landing` and counts nothing. Never derived from `live_lane_landing`: that stays
    true for ever once a lane entry exists."""
    entries = [e for e in _landing_after_cut(state) if isinstance(e, Mapping)]
    if not entries or not is_conflict_lane(entries[-1]):
        return False
    total = sum(
        1
        for e in _landing_after_cut(state, whole=True)
        if isinstance(e, Mapping) and is_conflict_lane(e)
    )
    stamps = [
        seen if isinstance(seen := e.get("lanes_seen"), int) and not isinstance(seen, bool) else 0
        for e in entries
        if not is_conflict_lane(e)
    ]
    return total > max(stamps, default=0)


def _unit_reopened(state: TaskState) -> bool:
    """Whether some subtask is `returned`, `pending` or `delivered` awaiting its review: the unit
    half of `landing_open` and `lane_open`."""
    return any(
        unit.get("status") in ("returned", "pending", "delivered")
        for unit in state.get("subtasks", {}).values()
    )


def lane_open(state: TaskState) -> bool:
    """The lane twin of `landing_open` (GH-1303): the last live entry is a lane entry
    (`lane_last`) and either its session is in flight (`conflict_lane_live`) or some unit is
    reopened (`_unit_reopened`), a resolved entry included. Part 2's poller will feed
    `landing_order.Member.lane_open` from it; nothing feeds it yet."""
    return lane_last(state) and (conflict_lane_live(state) or _unit_reopened(state))


def landing_open(state: TaskState) -> bool:
    """A landing pass is in flight (GH-239): the last `landing` entry is not resolved and
    some subtask is reopened for it -- `returned`, `pending` or `delivered` awaiting its
    review. `domain.landing.landing_open` is this, under the landing's own name. An entry
    written before the pull request existed (`before_pr`) is never one. Entries from before
    a restoration are not read (`live_landing`)."""
    entries = live_landing(state)
    if not entries or entry_closed(entries[-1]):
        return False
    if before_pr(entries[-1]):
        return False
    return _unit_reopened(state)


STAGE_REOPENING_STEPS: frozenset[str] = frozenset(
    {"fix", "fix_important", "sync_master", "re_review", "renumber"}
)
"""The `landing` steps that reopen the stage under the pull request (GH-450): a Developer pass
on the units, an upstream merge, a re-review, a renumbering. A kill after the units finished
leaves every unit `approved` and the entry open; `landing_pass` reads that from this set. Lives
here because `domain.landing` imports this module; the domain table test classifies every
`LandingStepKind` as in it or not."""

LandingPass = Literal["reopened", "unfinished", "unstarted"]


def landing_pass(state: TaskState) -> LandingPass | None:
    """What a landing pass on a pull-request task is (GH-450), from the last live entry when
    it is open and not `before_pr`; `None` otherwise. `unfinished` and `unstarted` need the
    task's `pull_request` (every road that reads `reopened` already checks it).
    `reopened`: some unit is `returned`, `pending` or `delivered` (`landing_open`).
    `unfinished`: a stage-reopening step with `cost_base` (the executor ran) and every unit
    approved: the units finished, the stage above them (fan-in, full checks, deliver) was cut.
    `unstarted`: the same without `cost_base`: the entry was written and nothing reopened.
    The one place that decides it; no caller rebuilds it from `landing_open` and another test."""
    if landing_open(state):
        return "reopened"
    if not state.get("pull_request"):
        return None
    entries = live_landing(state)
    if not entries or entry_closed(entries[-1]) or before_pr(entries[-1]):
        return None
    last = entries[-1]
    if last.get("step") not in STAGE_REOPENING_STEPS or not all_approved(state):
        return None
    return "unfinished" if last.get("cost_base") is not None else "unstarted"


def landing_pass_live(state: TaskState) -> bool:
    """A landing pass whose work a run must continue (GH-450): `reopened` or `unfinished`."""
    return landing_pass(state) in ("reopened", "unfinished")


def reopened_under_pr(state: TaskState) -> bool:
    """Whether a pull-request task has its stage reopened under it (GH-1430): the head's landing
    pass is live (`landing_pass_live`) or the conflict lane's entry is open (`lane_open`). The
    one place the two are joined: the lane's entries are not in the head's pass (ADR-0117), so a
    reader that asked only `landing_pass_live` took a lane's reopened unit for a finished task."""
    return landing_pass_live(state) or lane_open(state)


def approved_head(state: TaskState) -> str | None:
    """The head the task may publish (GH-373): the one its last review approved, or the
    close-time capability commit made right on top of it (`head_reviewed`). On a tiered
    product (the fan-in stamped `task_head`) that is `task_head`, only if `head_reviewed`
    covers it and `full_checks` passed on it; without tiers it is `close_docs.head` when the
    record is covered, else the reviewed unit's `reviewed_head`. `None` when there is none,
    and for a head the task moved after its review (a heal, a landing pass): nobody approved
    that one."""
    name = reviewed_unit_name(state)
    reviewed = state.get("subtasks", {}).get(name, {}).get("reviewed_head") if name else None
    if not reviewed:
        return None
    close_docs = state.get("close_docs")
    task_head = state.get("task_head")
    if not task_head:
        docs_head = close_docs.get("head") if close_docs else None
        if docs_head and head_reviewed(reviewed, close_docs, docs_head):
            return docs_head
        return reviewed
    recorded = state.get("full_checks")
    if not head_reviewed(reviewed, close_docs, task_head):
        return None
    if not (recorded and recorded["passed"] and same_commit(recorded["head"], task_head)):
        return None
    return task_head


def publication_candidate(state: TaskState) -> str | None:
    """The head a stopped run may still owe (GH-373): `approved_head` of a task that has a
    pull request, no landing pass in flight, no escalation, every unit approved and nothing
    left for the full tier. `None` otherwise, and while a clean restart (GH-593) is still owed
    to the dispatch: the head a restart archived is not one to publish."""
    if not state.get("pull_request") or landing_open(state) or state.get("escalated"):
        return None
    if state.get("restart_pending"):
        return None
    if not all_approved(state) or full_checks_due(state):
        return None
    return approved_head(state)


def owed_publication(state: TaskState, published: bool, branch_at_head: bool) -> str | None:
    """The `publish_owed` value of a resume (GH-373), from the facts `prepare` read:
    `published` is whether the remote already holds the candidate, `branch_at_head` whether
    the task branch is at it or differs only in the task document. The candidate when the
    branch is there and either the remote lacks it or the status never reached the end of a
    delivery (`ready_for_review`) or a human's pause; `None` otherwise."""
    candidate = publication_candidate(state)
    if candidate is None or not branch_at_head:
        return None
    if not published or state.get("status") not in ("ready_for_review", "waiting_on_human"):
        return candidate
    return None


def _publication_owed(state: TaskState) -> bool:
    """`publish_owed` names the head the task may publish, and nothing has moved it."""
    if state.get("escalated") or not all_approved(state) or full_checks_due(state):
        return False
    return same_commit(state.get("publish_owed"), approved_head(state))


def all_approved_or_none(state: TaskState) -> bool:
    """No subtask is left to build: the state has none, or every one is approved. A
    `tracker_only` end is only that when this holds (GH-798): a plan with a code subtask
    still undelivered is never ended by the tracker."""
    return not state.get("subtasks") or all_approved(state)


def stranded_tracker_only(document: Mapping[str, Any]) -> bool:
    """A task that ended `tracker_only` after an estimate pause was resumed and the Tech Lead
    never planned again (GH-798, ADR-0054 addendum; the owed re-plan is the glossary's
    Re-plan debido). True when the `status` is `tracker_only`, the `pause_log` holds an
    `escalation` of value `estimate` followed later by a `resumed` entry (the last such
    pair: the resume that owed the re-plan), and no run of the Tech Lead started after that
    `resumed`. A run with no readable `started_at` counts as a re-plan (false: it cannot be
    said to have been skipped), and so does a `resumed` without an instant. Reads only the log
    and the runs, never a section's text; it writes nothing."""
    if document.get("status") != "tracker_only":
        return False
    resumed_at: object = None
    seen_estimate = False
    for entry in document.get("pause_log", []):
        if entry.get("kind") == "escalation" and entry.get("value") == "estimate":
            seen_estimate = True
        elif entry.get("kind") == "resumed" and seen_estimate:
            resumed_at = entry.get("at")
            seen_estimate = False  # a later estimate opens a new pair: the last one counts
    resumed = instant.parse_instant(resumed_at)
    if resumed is None:
        return False
    for run in document.get("runs", []):
        if run.get("role") != TECH_LEAD.name:
            continue
        started = instant.parse_instant(run.get("started_at"))
        if started is None or started > resumed:
            return False
    return True


def resume_target(state: TaskState) -> str | None:
    """Where a resumed task goes next, from the same facts the routing reads. A pull
    request ends the road unless the head or the conflict lane reopened the stage under it
    (`reopened_under_pr`), or a stopped run
    still owes it the approved head (`publish_owed`, GH-373): that goes to `deliver`. A
    `rerooted` task has nowhere to go, whatever it owes: its work is another issue's. A
    re-plan owed (`plan_due`, GH-798) goes to `plan`, whatever the status says. An owner decision
    routed (`owner_decision_route`, GH-873) goes back to PM (`define`, never `definition_entry`,
    which would skip PM on `definition_ready`) or to the integration Developer (`integrate`), after
    the pull request block on purpose: a stale route on a task with a pull request is never read."""
    if state.get("escalated"):
        return None
    if state.get("pull_request"):
        if _publication_owed(state):
            return "deliver"
        if not reopened_under_pr(state):
            return None
    if state.get("status") == "rerooted":
        return None  # an end, read before any owed re-plan or routed decision
    if state.get("owner_decision_route") == "pm":
        return "define"
    if state.get("owner_decision_route") == "developer":
        return "integrate"
    if state.get("plan_due"):
        return "plan"
    if state.get("status") == "split":
        return None  # an end like a pull request: the parts are other tasks now
    if state.get("status") == "tracker_only" and all_approved_or_none(state):
        return None  # an end: the checklist is with the human
    if state.get("parts") and not state.get("subtasks"):
        return "split"  # paused while opening the parts: finish them, do not plan again
    if tracker_only_plan(state):
        return "tracker_only"  # paused before the checklist was posted: post it, do not plan
    if (back := promotion_route(state)) is not None:
        return back  # a promotion waits for the full path's first role (GH-591)
    if state.get("subtasks"):
        # Once there is a plan every road goes through the fan-in, which decides the
        # wave from the same facts: nothing here has to know about waves. Nothing to
        # dispatch and not everything approved is a plan that cannot move (a
        # `depends_on` on a subtask that does not exist, a cycle): there is no wave to
        # resume into, and the caller says so instead of taking the task out of the
        # queue to run nothing.
        if dispatched_subtasks(state) or all_approved(state):
            return "integrate"
        return None
    status = state.get("status", "open")
    if status == "open":
        # The same fork as `after_classify`, plus the road back to PjM for a task that
        # paused before it had a type: only PjM turns the human's answer into one. A light
        # feature or bug goes to the plan, as `after_classify` does (GH-591), and so does a
        # typed spec delivery (GH-594).
        return definition_entry(state, "classify")
    if status == "returned":
        return definition_entry(state, "define", light=False)
    if status == "definition_ready":
        # The early size check while it is due, then the design branch on a feature PM flagged
        # `touches_ui` (ADR-0040): the same `after_definition` that `after_validate` calls, so a
        # resume lands exactly where the live routing would have, however many lead returns or
        # PRD versions came before the pause.
        return after_definition(state)
    # `discarded` is an end like `pull_request`: nothing left to run.
    return {"defined": "validate"}.get(status)


@dataclass(frozen=True)
class Commit:
    """A commit of the task branch as a rule sees it (GH-408): its id and its parents' ids,
    the first parent first. What `Workspace.first_parent_commits` returns."""

    sha: str
    parents: tuple[str, ...]


def refused_commit(state: TaskState, commits: Sequence[Commit]) -> str | None:
    """Why the first of `commits` -- the first-parent line from the integration's approved head
    to the task branch, oldest first -- is not a merge of an approved subtask at its reviewed
    head, `None` when every one is (GH-408). A line, naming the commit, for the refusal. The
    approved head is the reviewed unit's own `reviewed_head`: the oldest commit's first parent
    must be it, and each later one's the commit before."""
    unit = reviewed_unit_name(state)
    subtasks = state.get("subtasks", {})
    sub = subtasks.get(unit) if unit else None
    base = sub.get("reviewed_head") if sub else None
    if not commits:
        return "no commit lies between the approved head and the branch"
    reviewed = [
        s.get("reviewed_head")
        for name, s in subtasks.items()
        if name != unit and s.get("status") == "approved"
    ]
    for commit in commits:
        if len(commit.parents) < 2:
            return f"{commit.sha} is not a merge"
        if len(commit.parents) > 2:
            return f"{commit.sha} is an octopus merge of {len(commit.parents)} parents"
        first, second = commit.parents
        if not any(same_commit(second, head) for head in reviewed):
            return (
                f"{commit.sha} merges {second}, which is not the reviewed head of an approved "
                "subtask"
            )
        if not same_commit(first, base):
            return f"{commit.sha} is not on the first-parent line from the approved head {base}"
        base = commit.sha
    return None


def integration_increment(
    state: TaskState,
    task_id: str,
    branch_head: str,
    descends: bool,
    commits: Sequence[Commit],
) -> Literal["agree", "increment", "reintegrate", "refuse"]:
    """Whether the task branch at `branch_head` is the head the integration review approved
    (`agree`), a strict descendant of it that nobody reviewed (`increment`: a later subtask
    merge, a commit a stopped run left), a descendant that only merged approved subtasks while
    others are still returned (`reintegrate`, GH-408), or something a resume must not go on over
    (`refuse`). `descends` is the ancestry fact -- whether the approved head is an ancestor of
    `branch_head` -- and `commits` the first-parent line from the approved head to it, oldest
    first, both read by the caller, so this stays pure and is the one place the rule lives.

    An increment needs all of: the reviewed unit approved at a head, on the task branch; every
    other unit approved; no pull request (its branch moving is the landing's, not a resume's);
    and a pause no human has anything to decide in -- a role failure or a run that stopped
    without escalating, since `resumed` clears exactly that and nothing else stands in the way
    (pending questions, a pair at its limit, an estimate or a cap are decisions). A
    reintegration needs the same, but with every other unit `approved` or `returned` and one at
    least `returned`, and every commit of `commits` a merge of an approved subtask at its
    reviewed head (`refused_commit`); the commits are not read for the other verdicts."""
    unit = reviewed_unit_name(state)
    sub = state.get("subtasks", {}).get(unit) if unit else None
    approved = sub.get("reviewed_head") if sub and sub.get("status") == "approved" else None
    if approved is None:
        return "refuse"
    if head_reviewed(approved, state.get("close_docs"), branch_head):
        return "agree"  # the reviewed head, or the close-time docs commit made right on it
    if not _open_to_a_resume(state, task_id, descends):
        return "refuse"
    others = _other_statuses(state)
    if all(status == "approved" for status in others):
        return "increment"
    if all(status in ("approved", "returned") for status in others):
        return "refuse" if refused_commit(state, commits) else "reintegrate"
    return "refuse"


def refused_reintegration(
    state: TaskState, task_id: str, descends: bool, commits: Sequence[Commit]
) -> str | None:
    """For a task branch past the approved head that `integration_increment` refuses only for
    its commits, which one and why (`refused_commit`, GH-408); `None` when the state fails a
    condition of a reintegration other than the commits, so the refusal keeps its own line."""
    unit = reviewed_unit_name(state)
    sub = state.get("subtasks", {}).get(unit) if unit else None
    if not sub or sub.get("status") != "approved" or not sub.get("reviewed_head"):
        return None
    if not _open_to_a_resume(state, task_id, descends):
        return None
    others = _other_statuses(state)
    if "returned" not in others or any(s not in ("approved", "returned") for s in others):
        return None
    return refused_commit(state, commits)


def _other_statuses(state: TaskState) -> list[str | None]:
    unit = reviewed_unit_name(state)
    return [s.get("status") for name, s in state.get("subtasks", {}).items() if name != unit]


def _open_to_a_resume(state: TaskState, task_id: str, descends: bool) -> bool:
    """What an increment and a reintegration both need besides the status of the other units:
    the head descends from the approved one, the reviewed unit is on the task branch, there is
    no pull request, and the pause is one no human has anything to decide in."""
    unit = reviewed_unit_name(state)
    sub = state.get("subtasks", {}).get(unit) if unit else None
    if not descends or sub is None or sub.get("branch") != task_branch(task_id):
        return False
    return no_human_decision_pending(state)


def no_human_decision_pending(state: TaskState) -> bool:
    """Whether the task has nothing a human has to decide: no pull request, the pause (if any) a
    failure's, no question for the human, no fit question. The one place the rule is written."""
    if state.get("pull_request"):
        return False
    if state.get("escalation_class") not in (None, "failure"):
        return False
    if state.get("questions_for_human") or state.get("fit_question"):
        return False
    # A document older than the class: what it asked is not known.
    return not (state.get("escalated") and state.get("escalation_class") is None)


def reintegrate_patch(state: TaskState) -> dict[str, Any]:
    """The patch that sends the reviewed unit back to `pending` on a reintegration (GH-408):
    its `reviewed_head` stays the approved head its next incremental review starts from, and
    its `depends_on` names every other subtask that is not approved, in plan order, so the
    integrator waits for the returned ones. The reducer replaces a subtask whole, so the unit
    goes back with all its keys. Nothing else is written: not `task_head`, not `full_checks`,
    not the findings table, not the task's status."""
    unit = reviewed_unit_name(state)
    if unit is None:
        raise ValueError("a task with no reviewed unit has nothing to reintegrate")
    subtasks = state["subtasks"]
    waiting = [
        name for name, s in subtasks.items() if name != unit and s.get("status") != "approved"
    ]
    patch: dict[str, Any] = {
        "subtasks": {unit: {**subtasks[unit], "status": "pending", "depends_on": waiting}}
    }
    return patch


def increment_patch(state: TaskState) -> dict[str, Any]:
    """The patch that sends the reviewed unit back to review on an increment: its status is
    `delivered`, and its `reviewed_head` stays the approved head the next review is incremental
    from. The reducer replaces a subtask whole, so the unit goes back with all its keys. Nothing
    else is written: not `task_head`, not `full_checks`, not the findings table."""
    unit = reviewed_unit_name(state)
    if unit is None:
        raise ValueError("a task with no reviewed unit has no increment to review")
    sub = state["subtasks"][unit]
    patch: dict[str, Any] = {"subtasks": {unit: {**sub, "status": "delivered"}}}
    return patch


# The poller (issue #137, README.md, 14; ADR-0003's own forward reference: "the poller
# of stage 5 will do the search"). First slice: retake a pause an external API cut
# caused, close a task whose pull request merged, and launch the next unblocked issue,
# never past the machine's own concurrency cap. Every predicate here is pure: the clock
# and every fact it decides over arrive as arguments (README.md, 14), never a port, a
# `subprocess` or a `Path`.

# The `FailureReason`s a pause never needed a human for (ADR-0029, extended by
# issue #137's own `network`, GH-391's `disk_full` and GH-989's `github_rate_limit`): the
# account's own quota, the provider's own server, the network down, the disk full, or GitHub's
# rate limit. `rules.auto_resumable` reads this
# tuple, and so does the measurement (`core.measurement.domain.scorecard`, for its own failures),
# which imports it rather than keeping a copy; `rules.pause_kind` is the one classifier of a pause.
EXTERNAL_REASONS: tuple[FailureReason, ...] = (
    "account_limit",
    "upstream",
    "network",
    "disk_full",
    "github_rate_limit",
)

# Minutes before each of the poller's own automatic attempts, first to last (ADR-0029's
# addendum, issue #137): never read off an API's own "resets 7:30pm" prose. Indexed by
# how many automatic attempts already happened (`prior`), capped by `rules.
# auto_resume_limit`'s own 1 or 6. Two calendars with the same values today, split so
# a launch that never registered a run (not a 429) never follows a retake's calendar.
LAUNCH_SCHEDULE: tuple[int, ...] = (15, 30, 60, 120, 120, 120)
RETAKE_SCHEDULE: tuple[int, ...] = retakes.RETAKE_SCHEDULE

# The reasons a format failure carries (GH-1019): `format_retakes` owns them, this is the name the
# poller asks "is this key a format key" by.
FORMAT_REASONS = format_retakes.FORMAT_REASONS

# Retakes a mechanical cause (GH-593) gets per cause, on `RETAKE_SCHEDULE`: network, CI without a
# verdict or a transient delivery failure either clears in a few attempts or needs a human with
# the evidence. Per cause, not per task, so alternating causes can add up; the poller's own
# budget (`retakes.RETAKE_MAX`) is a separate count.
MECHANICAL_RETAKE_MAX = 3
MECHANICAL_CAUSES: tuple[str, ...] = get_args(MechanicalCause)

# After a 429 the only thing that matters is how soon after the account's own reset the
# next attempt lands, and an attempt the limit cuts again costs ~$0 (the 429 arrives on
# the role's first turn): a flat 15 minutes, 24 slots to cover a whole 5-hour window
# (ADR-0039, 2026-10-05 addendum). Never read off the API's "resets at" prose.
ACCOUNT_LIMIT_SCHEDULE: tuple[int, ...] = (15,) * 24

# The provider's session window: a stated reset further away than this is not a session
# reset (ADR-0039, addendum GH-381; `account_reset.reset_at`).
SESSION_WINDOW = timedelta(hours=5)

# The provider's weekly window: a dated reset (`resets Dec 21, 12pm (Zone)`) is the weekly
# limit's and may lie up to this far away (ADR-0039, addendum GH-1455; `account_reset.reset_at`).
WEEK_WINDOW = timedelta(days=7)

# Clock skew between this machine and the provider, added to the window so a reset the
# provider states at the window's edge is not refused (ADR-0039, addendum GH-381).
SESSION_WINDOW_MARGIN = timedelta(minutes=10)

# Backstop for a loop the per-window count cannot see: a cheap role keeps delivering
# runs (each one opens a fresh window) while another role keeps hitting a per-model
# 429. Compared against the whole-chase count a delivered run never resets, only a
# human comment does: four windows of 24.
ACCOUNT_LIMIT_CHASE_MAX = 96

# Past the chase max the account is not coming back within a window: the task follows an
# hourly calendar for a week instead of waiting for a human (ADR-0048, amending ADR-0039).
# Indexed by the retakes made since the chase max; spent, the task escalates as a failure.
# Never read off the API's "resets at" prose (ADR-0029).
ACCOUNT_LIMIT_HOURLY: tuple[int, ...] = (60,) * 168
ACCOUNT_LIMIT_PERSISTED = "account limit persisted 7 days"

# A GitHub rate limit that outlasted its wait (GH-989): the poller retakes it by the minute,
# 12 slots, and `rate_limit.RATE_LIMIT_WAIT_MAX` bounds the wait itself. Defined here so
# `rate_limit` imports `rules` and `rules` never imports `rate_limit`. Never the account's
# limit: no `ACCOUNT_LIMIT_*` decision reads it.
GITHUB_RATE_LIMIT_SCHEDULE: tuple[int, ...] = (60,) * 12
RATE_LIMIT_PERSISTED = "GitHub rate limit outlasted 12 h and needs a human"


def resumed_entry(*, at: str) -> ResumedPauseEntry:
    """The one constructor of the `resumed` entry that closes an epoch (the poller's retake,
    a human's decision, a landing release). `at` is the instant, ISO-8601 UTC, handed in by the
    application layer. No other module builds a `ResumedPauseEntry`."""
    return ResumedPauseEntry(kind="resumed", at=at)


def escalation_entry(
    value: EscalationClass,
    at: str | None = None,
    ci: CiTiming | None = None,
    cause: MechanicalCause | None = None,
    spec_cause: SpecEscalationCause | None = None,
    design_cause: DesignCause | None = None,
) -> EscalationPauseEntry:
    """The one constructor of the `escalation` entry. `at`, `ci` (the CI timing of a `ci`
    escalation), `cause` (GH-593) and `spec_cause` (GH-594, the cause of a spec delivery's
    `questions` pause) and `design_cause` (the cause of a design direction pause, never a `cause`)
    are omitted when unknown, never written as `None`; `ci` is kept only on
    the `ci` class."""
    entry = EscalationPauseEntry(kind="escalation", value=value)
    if cause is not None:
        entry["cause"] = cause
    if spec_cause is not None:
        entry["spec_cause"] = spec_cause
    if design_cause is not None:
        entry["design_cause"] = design_cause
    if at is not None:
        entry["at"] = at
    if ci is not None and value == "ci":
        entry["ci"] = ci
    return entry


def _failure_entry(failure: Failure, at: str | None = None) -> FailurePauseEntry:
    """The `pause_log` entry of one failed attempt; `resets_at` and `rule` (GH-1019) are copied
    only when the failure has one, so an entry without them has no such key, and `at` likewise."""
    entry = FailurePauseEntry(
        kind="failure", value=failure.get("reason", "other"), section=failure.get("section", "")
    )
    if "resets_at" in failure:
        entry["resets_at"] = failure["resets_at"]
    if "rule" in failure:
        entry["rule"] = failure["rule"]
    if at is not None:
        entry["at"] = at
    return entry


def logged(
    patch: dict[str, Any],
    failures: Sequence[Failure] = (),
    lapses: Sequence[str] = (),
    *,
    at: str,
    ci: CiTiming | None = None,
) -> dict[str, Any]:
    """Every escalation composes with this (issue #137): the one place a `pause_log`
    entry is appended, so `rules.escalation` and `rules.unmergeable` stay exactly as
    they are and no call site ever merges a `pause_log` key by hand with `|`. Reads
    `patch["escalation_class"]` -- already written by `rules.escalation`/`rules.
    unmergeable`, never recomputed here -- for the `"escalation"` entry, and turns
    `failures` (`run_role.escalation`'s own `exc.failures`, `()` for `rules.
    unmergeable`'s own callers, which never ran a role) into one `"failure"` entry
    each, in the order they failed, before the `"escalation"` entry that followed them.
    A legacy `Failure` with no `reason` logs as `"other"`: a motive this ambiguous
    about its own cause must never read as `account_limit` and ease into an automatic
    retry. `lapses` (GH-342) are bookkeeping steps that failed after the work was done, one
    `"lapse"` entry each, after the failures: no reader of the epoch counts them. `at` is
    the instant the application layer stamped, copied onto the failure and escalation
    entries (never the lapses); `ci` is the CI timing, kept on a `ci` escalation only."""
    entries: list[PauseEntry] = [_failure_entry(f, at) for f in failures]
    if (cls := patch.get("escalation_class")) is not None:
        entries.append(
            escalation_entry(
                cls,
                at,
                ci,
                patch.get("escalation_cause"),
                patch.get("spec_cause"),
                patch.get("design_cause"),
            )
        )
    entries.extend(LapsePauseEntry(kind="lapse", value=line) for line in lapses)
    return {**patch, "pause_log": entries}


def current_epoch(state: TaskState) -> list[PauseEntry]:
    """The entries `rules.auto_resumable`/`rules.auto_resume_limit` read: everything
    after the last `"resumed"` entry (a human's decision, or the poller's own retake),
    or the whole log when the task has never been resumed."""
    log = state.get("pause_log", [])
    last_resumed = -1
    for i, entry in enumerate(log):
        if entry["kind"] == "resumed":
            last_resumed = i
    return log[last_resumed + 1 :]


def previous_epoch(state: TaskState) -> list[PauseEntry]:
    """The entries strictly between the second-to-last and the last `resumed` entry: the epoch
    the last resume closed. Empty with no `resumed`; with exactly one, everything before it."""
    log = state.get("pause_log", [])
    resumed = [i for i, entry in enumerate(log) if entry["kind"] == "resumed"]
    if not resumed:
        return []
    start = resumed[-2] + 1 if len(resumed) > 1 else 0
    return list(log[start : resumed[-1]])


def escalation_at(entries: Sequence[PauseEntry]) -> datetime | None:
    """The `at` of the last `escalation` entry of `entries`, in UTC: the instant that pause was
    written. `None` when there is no escalation entry or its `at` is missing, unparsable or
    carries no offset."""
    escalations = [entry for entry in entries if entry["kind"] == "escalation"]
    if not escalations:
        return None
    at = instant.parse_instant(escalations[-1].get("at"))
    return None if at is None else at.astimezone(UTC)


def terminal_failures(entries: Sequence[PauseEntry]) -> list[PauseEntry]:
    """`entries` without the failures the run already retried (GH-659), in the same order. A batch
    is the contiguous `failure` entries before the `escalation` entry that closes them (one
    `rules.logged` call per `run_role`); inside a batch a failure is superseded only by a later
    failure of the same non-empty `section`. A failure with an empty or missing `section`, or the
    last of its batch and section, stays; every other kind passes through. List order decides,
    never `at`."""
    kept: list[PauseEntry] = []
    seen: set[str] = set()
    for entry in reversed(entries):
        if entry["kind"] == "escalation":
            seen = set()
        elif entry["kind"] == "failure":
            section = entry.get("section", "")
            if section and section in seen:
                continue
            seen.add(section)
        kept.append(entry)
    kept.reverse()
    return kept


def _resume_key(entries: Sequence[PauseEntry]) -> ResumeKey | None:
    """The key `entries` are retaken by, `None` when a human is needed (GH-593): the one reading
    both `auto_resumable` (the poller's) and `pause_kind` (the measurement's) share, so a cause is
    mechanical in one place. A format epoch (`format_retakes.is_format_epoch` over the terminal
    failures, GH-1019: the one test of it) is keyed by the reason of its last failure, `schema` or
    `check`. Otherwise every failure that ended the run (`terminal_failures`: not one the
    run already retried) is in `EXTERNAL_REASONS`, and every escalation is either a `failure` one
    (a role broke, the failures say why) or carries a `MechanicalCause`; there is at least one
    failure or one cause. The key is the most recent entry's own: a failure's reason, or an
    escalation's cause. A mix of external and format failures, in either order, is a human's."""
    terminal = terminal_failures(entries)
    if format_retakes.is_format_epoch(terminal):
        for entry in reversed(terminal):
            if entry["kind"] == "failure":
                return entry["value"]
    keyed: list[ResumeKey] = []
    for entry in terminal:
        if entry["kind"] == "failure":
            if entry["value"] not in EXTERNAL_REASONS:
                return None
            keyed.append(entry["value"])
        elif entry["kind"] == "escalation":
            if (cause := entry.get("cause")) is not None:
                keyed.append(cause)
            elif entry["value"] != "failure":
                return None
    return keyed[-1] if keyed else None


def format_epoch_entries(state: TaskState) -> list[PauseEntry]:
    """The current epoch's terminal failures: what `format_retakes` reads (GH-1019). The one
    composition every caller passes it."""
    return terminal_failures(current_epoch(state))


def format_epoch(state: TaskState) -> bool:
    """Whether the current epoch is a format failure and nothing else (GH-1019)."""
    return format_retakes.is_format_epoch(format_epoch_entries(state))


def format_epoch_rules(state: TaskState) -> tuple[RefusalRule, ...]:
    """The distinct rules of the current epoch when it is a format epoch, `()` otherwise."""
    return format_retakes.format_rules(format_epoch_entries(state))


def format_held(state: TaskState) -> bool:
    """Whether the task is held on its format retakes (GH-1019): the one question every gatherer
    that needs to know whether a task is held asks."""
    return bool(state.get("format_hold"))


def format_hold_due(state: TaskState) -> bool:
    """Whether a format epoch has no retake left: its counts and rules say the hold is due."""
    return format_retakes.hold_due(state.get("format_retakes", {}), format_epoch_rules(state))


def format_hold_released(
    closed: bool | None,
    closing_commit: str | None,
    contained: bool | None,
    *,
    released_before: bool,
) -> bool:
    """Whether a format hold's refusal issue releases it (GH-1020), from three facts the caller
    read: whether the issue is `closed`, the `closing_commit` that closed it (`None` when a
    person closed it by hand) and whether that commit is `contained` in the base branch.

    True only for a closed issue not released before, and either a closing commit that is
    contained, or no closing commit at all. An unread fact (`None`) keeps the hold, and so does a
    commit that is not contained."""
    if closed is not True or released_before:
        return False
    if closing_commit is None:
        return True
    return contained is True


def format_fix_facts(
    issue_state: Literal["OPEN", "CLOSED"], closing_merge_commit: str | None
) -> tuple[bool, str | None]:
    """The two facts of a refusal issue that `format_hold_released` reads (GH-1020), from what
    the tracker said of it: whether it is `closed`, and the commit that closed it. An open issue
    names no commit, whatever `gh` carried. The one place the tracker's words become those facts,
    so the poller compares no state itself."""
    closed = issue_state == "CLOSED"
    return closed, closing_merge_commit if closed else None


def auto_resumable(state: TaskState) -> ResumeKey | None:
    """Whether the poller may retake this pause on its own, and with which key (issue #137,
    GH-593): the only source of this decision, reading nothing else -- not `escalation_class`,
    not `escalated`'s own text, not any `failures[].error`. It reads the current epoch
    (`current_epoch`) through `_resume_key`: an epoch of external failures, one whose every
    escalation carries a `MechanicalCause` (with no failure at all), or a mix of both. A pair at
    its return limit, or any escalation with no cause that is not a `failure` one, is a human's.

    A `check_timeout` key (GH-1075) is returned only when `check_timeout_retake` holds over the
    last such escalation's `timeouts` and `previous_timeouts`; `spent` counts the `check_timeout`
    escalations of the whole `pause_log` strictly before it, `CHECK_TIMEOUT_RETAKES` of them or
    more. `pause_kind` is unaffected: it reads `_resume_key`, so the pause stays external."""
    key = _resume_key(current_epoch(state))
    if key != "check_timeout":
        return key
    earlier = _check_timeout_escalations(state)
    current = earlier.pop()
    spent = len(earlier) >= CHECK_TIMEOUT_RETAKES
    held = check_timeout_retake(
        current.get("timeouts", []), current.get("previous_timeouts", []), spent
    )
    return key if held else None


# How many design direction escalations a task raises before the next one is the cap, which
# offers the owner only to commit the file or to drop the label.
DESIGN_DIRECTION_ESCALATIONS_MAX = 3
# The causes the cap counts: a design question (`design_option`) never spends it.
DIRECTION_CAUSES: Final[frozenset[DesignCause]] = frozenset(
    {"design_direction", "design_direction_cap"}
)


def design_cause_for(state: TaskState) -> DesignCause:
    """The `design_cause` of the design direction escalation about to be raised: `design_direction`
    until the whole `pause_log` holds `DESIGN_DIRECTION_ESCALATIONS_MAX` entries carrying a
    `DIRECTION_CAUSES` one, then `design_direction_cap`; a `design_option` entry does not count and
    this never returns it. Every direction entry counts, whatever the reading behind it: they are
    consecutive, since a `ready` reading ends the gate."""
    asked = sum(1 for e in state.get("pause_log", []) if e.get("design_cause") in DIRECTION_CAUSES)
    return (
        "design_direction_cap" if asked >= DESIGN_DIRECTION_ESCALATIONS_MAX else "design_direction"
    )


# How many design-question rounds a task spends before the next one is worded as the cap. The cap
# only changes the prompt row (`design_cap`): no round is ever refused, and nothing else compares
# the `pause_log` with it.
DESIGN_QUESTION_ROUNDS_MAX: Final = escalation_prompts.DESIGN_QUESTION_ROUNDS_MAX
# The causes a round counts: the cap cause is a round too, and the task behaves the same under both.
OPTION_CAUSES: Final[frozenset[DesignCause]] = frozenset({"design_option", "design_cap"})


def design_question_rounds(state: TaskState) -> int:
    """How many design-question rounds the whole `pause_log` holds: the entries carrying an
    `OPTION_CAUSES` cause. Every re-escalation spends one, a malformed reply and a bare resume
    included; a `design_direction` entry never does."""
    return sum(1 for e in state.get("pause_log", []) if e.get("design_cause") in OPTION_CAUSES)


def design_option_cause(state: TaskState) -> DesignCause:
    """The `design_cause` of the design question escalation about to be raised: `design_option`
    until `DESIGN_QUESTION_ROUNDS_MAX` rounds are counted, then `design_cap`. Presentation only:
    the route, the answer grammar and the clearing on resume are the same under both."""
    spent = design_question_rounds(state) >= DESIGN_QUESTION_ROUNDS_MAX
    return "design_cap" if spent else "design_option"


def design_option_pause(cause: object) -> bool:
    """Whether `cause` is a design question's: the one place that treats `design_option` and
    `design_cap` alike."""
    return cause in OPTION_CAUSES


def poller_retakes(state: TaskState) -> bool:
    """Whether the poller retakes this pause on its own, the one source of the board's
    "se retoma sola" (GH-877): not held on its format retakes, `auto_resumable`, and not a
    format key whose hold is already due.

    Known limit: the `Auto-resumed:` count (`MECHANICAL_RETAKE_MAX`), a human comment after the
    system's and `landing_plan.stranded` live in the issue's comments, which are not read here,
    so a mechanical pause with its retakes spent still answers True."""
    key = auto_resumable(state)
    if format_held(state) or key is None:
        return False
    return not (key in FORMAT_REASONS and format_hold_due(state))


# The retakes a task's `check_timeout` pauses get in all: the first is free, the second runs only
# on changed evidence (`check_timeout_retake`), a third timeout always goes to a human.
# `auto_resume_limit` returns the same number, so the poller's count of `Auto-resumed:` comments
# and the escalations `auto_resumable` counts stop together.
CHECK_TIMEOUT_RETAKES = 2


def _check_timeout_escalations(state: TaskState) -> list[EscalationPauseEntry]:
    """The `escalation` entries of the whole `pause_log` whose cause is `check_timeout`, oldest
    first. The whole log: a `ResumedPauseEntry` cannot tell a human's resume from a retake."""
    return [
        entry
        for entry in state.get("pause_log", [])
        if entry["kind"] == "escalation" and entry.get("cause") == "check_timeout"
    ]


def check_timeout_retake(
    current: Sequence[TimeoutFact], previous: Sequence[TimeoutFact], spent: bool
) -> bool:
    """Whether a pause caused by checks that timed out (GH-1075) is retaken. Facts are matched
    by `(head, check)`: a previous fact of another head or another check is no match. It retakes
    only when it is not `spent`, there is a current fact, and every one has no match, has unknown
    workers on its side or its match's, or has workers different from its match's: the same head
    with the same workers ran out the same way, which a retake would only repeat.

    The cap is on the evidence: a second retake needs changed evidence, and `spent` only stops a
    run of timeouts whose evidence keeps changing."""
    if spent or not current:
        return False
    matches = {(fact["head"], fact["check"]): fact for fact in previous}
    for fact in current:
        match = matches.get((fact["head"], fact["check"]))
        if match is None:
            continue
        workers = presubmit.workers_of(fact)
        if workers is not None and workers == presubmit.workers_of(match):
            return False
    return True


def _timeout_text(fact: TimeoutFact) -> str:
    workers = presubmit.workers_of(fact)
    shown = "unknown" if workers is None else workers
    return f"{fact['check']} {fact['seconds']:g}s with {shown} workers"


def check_timeout_escalation(
    state: TaskState, timeouts: Sequence[TimeoutFact], target: str, *, at: str
) -> dict[str, Any]:
    """The patch that pauses `target` on checks that timed out (GH-1075), and nothing else: class
    `ci`, cause `check_timeout`, composed through `logged`, and the `timeout_rows` of `target` in
    `findings`. It writes no `full_checks` record, no return and no `change_history`: a timeout
    says nothing about the branch. The `escalation` entry carries `timeouts` and
    `previous_timeouts`, both ordered by check; `previous_timeouts` is the `timeouts` of the
    latest earlier `check_timeout` escalation of the whole `pause_log`, `[]` when there is none,
    never read from `state["full_checks"]`.

    The whole log is read, not the log since a human's reset, because a `ResumedPauseEntry` cannot
    tell a human's resume from the poller's retake. An empty `timeouts` is a `ValueError`."""
    if not timeouts:
        raise ValueError("a check_timeout escalation needs the checks that timed out")
    ordered = sorted(timeouts, key=lambda fact: fact["check"])
    earlier = _check_timeout_escalations(state)
    previous = earlier[-1].get("timeouts", []) if earlier else []
    reason = (
        f"checks timed out: {', '.join(_timeout_text(fact) for fact in ordered)}; "
        f"previous: {', '.join(_timeout_text(fact) for fact in previous) or 'none'}"
    )
    patch = logged({**escalation("ci", reason, cause="check_timeout")}, at=at)
    entry = patch["pause_log"][-1]
    entry["timeouts"] = ordered
    entry["previous_timeouts"] = list(previous)
    patch["findings"] = timeout_rows(target, ordered, state.get("findings", []))
    return patch


def pause_kind(entries: Sequence[PauseEntry]) -> Literal["external", "human"]:
    """Whether a pause is mechanical, so the time it waited is external, or a judgment call, so
    it is a human's (GH-593). The only place that decides it: measurement asks this and keeps no
    list of mechanical causes of its own."""
    return "human" if _resume_key(entries) is None else "external"


# The failure reasons whose entry may carry a stated `resets_at`.
_RESET_STATING_REASONS: tuple[FailureReason, ...] = ("account_limit", "github_rate_limit")


def stated_reset(state: TaskState) -> datetime | None:
    """The latest `resets_at` among the current epoch's `account_limit` and `github_rate_limit`
    failure entries (ADR-0039, addendum GH-381; GH-989), the latest by time whatever order they
    were logged in;
    entries without one, or with one that is not ISO-8601 with an offset, are ignored.
    `None` when none states a reset: the pause then follows its calendar as ever."""
    stated = [
        instant.parse_instant(entry.get("resets_at"))
        for entry in current_epoch(state)
        if entry["kind"] == "failure" and entry["value"] in _RESET_STATING_REASONS
    ]
    return max((t for t in stated if t is not None), default=None)


def silent_limit_reset(state: TaskState) -> datetime | None:
    """The reset an account-limit pause states, only when the pause is silent (GH-1455): the
    poller retakes it on its own (`auto_resumable` is `account_limit`) and it carries no
    `needs-human` label (`needs_a_human` is False). `None` for every other pause -- a retaken
    epoch, a persisted one, one mixed with a failure of its own, GitHub's rate limit -- and for
    one that states no reset. The one definition of "silent with a stated reset": the board and
    the `account_limit` resume candidate both read it, nothing else re-evaluates it. Pure: no
    clock, so a reset already past is still returned."""
    if (reset := stated_reset(state)) is None:
        return None  # nothing stated: no label decision is asked for it
    if auto_resumable(state) != "account_limit" or needs_a_human(state):
        return None
    return reset


def limit_paused_until(state: TaskState, now: datetime) -> datetime | None:
    """The reset the board shows a silent account-limit pause as paused until (GH-1455): the
    `silent_limit_reset` while it is still ahead of `now` (aware), else `None`."""
    reset = silent_limit_reset(state)
    return reset if reset is not None and reset > now else None


def task_account_paused(state: TaskState, now: datetime) -> bool:
    """Whether this task itself is paused by the account limit (GH-621): its current epoch has an
    `account_limit` failure and the reset it states, if any, is still ahead of `now` (`now` is
    aware, as in `account_paused`). The epoch is open by construction: every resume appends
    `resumed_entry` and a failure reaches `pause_log` only through `logged`, at escalation time.
    "Any" `account_limit` in the epoch is deliberate, unlike `_resume_key` and `auto_resumable`,
    which key on the last entry.

    It reads the task's own log and stated reset. `account_paused(resumes, now)` is the poller's
    product-level check over resume candidates and their calendar; the two can disagree, for a
    retaken pause follows its calendar there while the stated reset here has passed."""
    if not any(
        entry["kind"] == "failure" and entry["value"] == "account_limit"
        for entry in current_epoch(state)
    ):
        return False
    return (reset := stated_reset(state)) is None or reset > now


def schedule_for(reason: ResumeKey, chase_prior: int = 0) -> tuple[int, ...]:
    """The calendar a retake of `reason` follows (a mechanical cause: the growing
    `RETAKE_SCHEDULE`, bounded by `MECHANICAL_RETAKE_MAX`): the flat `ACCOUNT_LIMIT_SCHEDULE` for
    a 429, the hourly `ACCOUNT_LIMIT_HOURLY` for a 429 whose whole chase (`chase_prior`)
    reached `ACCOUNT_LIMIT_CHASE_MAX`, the growing `RETAKE_SCHEDULE` for everything
    else, and the minutely `GITHUB_RATE_LIMIT_SCHEDULE` for GitHub's rate limit (GH-989). The
    only place a reason maps to a calendar; no other reason is ever hourly."""
    if reason == "github_rate_limit":
        return GITHUB_RATE_LIMIT_SCHEDULE
    if reason != "account_limit":
        return RETAKE_SCHEDULE
    return (
        ACCOUNT_LIMIT_HOURLY if chase_prior >= ACCOUNT_LIMIT_CHASE_MAX else ACCOUNT_LIMIT_SCHEDULE
    )


def low_confidence_type(guess: TaskType) -> TaskType:
    """The type a low-confidence classification continues with instead of escalating:
    the PjM's guess, except `platform_enhancement`, which the feature path takes (a
    wrong `bug` or `feature` guess costs a review pass; a wrong platform one would skip
    the PM's definition). The only place that resolution is written."""
    return "feature" if guess == "platform_enhancement" else guess


def interview_for_section(section: str) -> Interview | None:
    """The interview whose own section is `section`, `None` for any other."""
    for spec in INTERVIEWS:
        if spec.section == section:
            return spec
    return None


def failed_interviews(state: TaskState) -> list[Interview]:
    """The interviews any `"failure"` entry of the current epoch broke inside, each
    once, in order of failure: empty when none did."""
    specs: list[Interview] = []
    for entry in current_epoch(state):
        if entry["kind"] != "failure":
            continue
        spec = interview_for_section(entry["section"])
        if spec is not None and spec not in specs:
            specs.append(spec)
    return specs


def auto_resume_limit(state: TaskState, reason: ResumeKey) -> int:
    """How many window slots this pause's current epoch gets, never `0` and never a
    flag. An `account_limit` gets the whole flat calendar, interview or not: its
    interview ceiling is `interview_ceiling_spent`'s, which counts only the retakes
    that ran a round. Otherwise one when any `"failure"` entry broke inside an
    interview's own section (`failed_interviews`) -- a retake already gives an
    interview two rounds of margin (`INTERVIEW_RETAKE_ROUNDS`), so a long automatic
    chase on top of that is not this task's own risk to take -- six otherwise, the
    whole calendar. A `MechanicalCause` gets `MECHANICAL_RETAKE_MAX` (GH-593); GitHub's rate
    limit its whole minutely calendar (GH-989), whose own 12 h bound is `rate_limit`'s. A format
    key (GH-1019) gets what `format_retakes.limit` leaves, which can be `0`: the hold is due.

    `check_timeout` (GH-1075) gets `CHECK_TIMEOUT_RETAKES`, 2, ahead of the mechanical branch: the
    poller's `resume_exhausted` stops at `prior >= limit`, `prior` counting the `Auto-resumed:`
    comments, so a limit of 1 would block the second, evidence-based retake
    `check_timeout_retake` allows, and the limit and `auto_resumable`'s `spent` agree on 2."""
    if reason == "check_timeout":
        return CHECK_TIMEOUT_RETAKES
    if reason in FORMAT_REASONS:
        return format_retakes.limit(state.get("format_retakes", {}), format_epoch_rules(state))
    if reason in MECHANICAL_CAUSES:
        return MECHANICAL_RETAKE_MAX
    if reason == "github_rate_limit":
        return len(GITHUB_RATE_LIMIT_SCHEDULE)
    if reason == "account_limit":
        return len(ACCOUNT_LIMIT_SCHEDULE)
    return 1 if failed_interviews(state) else len(RETAKE_SCHEDULE)


# Slack on every comparison between a child's own clock (`started_at`/`ended_at`, the
# machine's) and GitHub's `createdAt` of a comment the poller posted: it absorbs the
# `gh issue comment` round trip after the spawn, GitHub's whole-second timestamps and
# NTP skew, and is far below the 15 minutes between two slots. Every error it allows
# resolves toward spending (a retake counted, a ceiling spent), which sends the task to
# a human sooner and never pays for an attempt that should not happen.
CLOCK_TOLERANCE = timedelta(seconds=120)


def run_ends(state: TaskState) -> list[datetime] | None:
    """Every run's own `ended_at`, `None` when any is missing or unreadable: the caller
    then falls back to the whole-chase count, which fails toward the human."""
    ends: list[datetime] = []
    for run in state.get("runs", []):
        end = instant.parse_instant(run.get("ended_at"))
        if end is None:
            return None
        ends.append(end)
    return ends


def round_starts(rounds: Sequence[RoleRun]) -> list[datetime] | None:
    """Every round's own `started_at`, `None` when any is missing or unreadable."""
    starts: list[datetime] = []
    for run in rounds:
        start = instant.parse_instant(run.get("started_at"))
        if start is None:
            return None
        starts.append(start)
    return starts


def window_probes(retake_times: Sequence[datetime], last_run_end: datetime | None) -> int:
    """How many retakes of the current account window (ADR-0039, 2026-10-05 addendum):
    the `Auto-resumed:` comments' own times that fall after the last delivered run
    ended -- a delivered run proves the account's quota was back, so the window starts
    over. `last_run_end=None` means no run at all: they all count."""
    if last_run_end is None:
        return len(retake_times)
    return sum(1 for t in retake_times if t > last_run_end - CLOCK_TOLERANCE)


def productive_retakes(retake_times: Sequence[datetime], starts: Sequence[datetime] | None) -> int:
    """How many retakes ran at least one interview round: retake i is productive when
    some round started in `[t_i - CLOCK_TOLERANCE, t_{i+1} - CLOCK_TOLERANCE)`, the
    last window open-ended. A retake the 429 cut on turn 1 ran nothing, so it does not
    spend the interview's ceiling. `starts=None` (a round's start unreadable) returns
    1: the ceiling counts as spent, failing closed."""
    if starts is None:
        return 1
    times = sorted(retake_times)
    productive = 0
    for i, t in enumerate(times):
        lower = t - CLOCK_TOLERANCE
        upper = times[i + 1] - CLOCK_TOLERANCE if i + 1 < len(times) else None
        if any(s >= lower and (upper is None or s < upper) for s in starts):
            productive += 1
    return productive


def interview_ceiling_spent(state: TaskState, reason: ResumeKey, productive: int) -> bool:
    """Whether an `account_limit` pause cut inside an interview already had a retake
    that ran a round: the ceiling ADR-0039 gives interviews (a retake gives it
    `INTERVIEW_RETAKE_ROUNDS` more rounds), spent only by retakes that ran something."""
    return reason == "account_limit" and bool(failed_interviews(state)) and productive >= 1


def _schedule_exhausted(prior: int, limit: int, *, schedule: tuple[int, ...]) -> bool:
    """Whether `prior` automatic attempts have already used up every slot
    `schedule[:limit]` has: `next_attempt_at`'s own exhaustion check,
    factored out so `poll_plan` can tell it apart from "not due yet" -- both of those
    read as `None` from `next_attempt_at` alone, and only the first (a calendar that
    ran out, not one still ticking) must stop blocking a launch."""
    return prior >= len(schedule[:limit])


def next_attempt_at(
    since: datetime, prior: int, limit: int, now: datetime, *, schedule: tuple[int, ...]
) -> datetime | None:
    """The next automatic attempt's own time, but only once it is due (issue #137):
    `None` both when the calendar is spent (`_schedule_exhausted`, no slot left to
    schedule) and when the next slot has not arrived yet (`now` before it) -- the two
    reasons a caller does not act on this pause read alike, one check instead of two.
    `since` is the moment the wait is measured from: the last `Escalated:` comment's
    own time for a retake, the last launch attempt's own time for a launch (Tech Lead
    plan); `prior` is how many automatic attempts already happened since then. Never
    reads a clock of its own (README.md, 14): `now` arrives as an argument, like
    `since`. `schedule` is the calendar the caller's own attempts follow, never
    defaulted: a launch passes `LAUNCH_SCHEDULE`, a retake the one its reason names."""
    if _schedule_exhausted(prior, limit, schedule=schedule):
        return None
    target = since + timedelta(minutes=schedule[prior])
    return target if target <= now else None


# The two `stateReason`s GitHub closes an issue with (Tech Lead plan): `NOT_PLANNED`
# resolves a blocker on its own -- the blocking issue was dropped, not built -- and
# `COMPLETED` resolves one only together with a merge the checkout can already see.
_BLOCKER_NOT_PLANNED = "NOT_PLANNED"
_BLOCKER_COMPLETED = "COMPLETED"


def blocker_resolved(state_reason: str | None, merged_into_checkout: bool) -> bool:
    """Whether one blocking issue no longer blocks a launch (Tech Lead plan): `True`
    for `NOT_PLANNED` outright, `True` for `COMPLETED` only when `merged_into_checkout`
    already says its pull request's merge commit is an ancestor of `HEAD` --
    `Workspace.is_ancestor`'s own call, made by the caller, never by this function.
    Anything else -- `OPEN`, an unknown or missing `stateReason`, a `COMPLETED` issue
    with no pull request found or whose merge commit the checkout cannot see yet -- is
    unresolved: on doubt, the launch predicate does not launch (Tech Lead plan)."""
    if state_reason == _BLOCKER_NOT_PLANNED:
        return True
    if state_reason == _BLOCKER_COMPLETED:
        return merged_into_checkout
    return False


# GH-142 (apostrophe #8): the poller launched an issue whose only blocker lived in
# the body's own `Blocked by:` line, because an empty native list read as "no
# blockers" instead of falling back to the body. GitHub answers `blockedBy.nodes: []`
# for an issue with no native dependency at all -- the same shape as one that
# genuinely has none, so the two are not told apart; both fall back to the body,
# exactly like a native field GitHub never exposed (`None`). `blocker_numbers` is the
# one place this product branches on `blocked_by` being `None` or `()` (through
# `blocker_numbers_from`): no other site does, `poll._blocker_numbers` included.

_BLOCKED_BY_LINE = re.compile(r"^Blocked by:\s*(#\d+(?:\s*,\s*#\d+)*)\s*$", re.IGNORECASE)
_FENCE_OPENER = re.compile(r"^(`{3,}|~{3,})")


def blockers_from_body(body: str) -> tuple[int, ...]:
    """The issue's own `Blocked by: #N[, #M]` lines (the issue-tracker doc's fallback,
    ADR-0034, GH-415): every line of the body, wherever it sits, that is a whole
    `Blocked by:` line once stripped -- never a loose search inside a sentence, which
    could catch an unrelated mention in the description. A `> quote` or `**bold**` form
    does not match, an indented line does.

    Lines inside a fenced code block are skipped. A fence opens on a stripped line that
    starts with 3 or more backticks or 3 or more tildes, and closes on a stripped line
    made only of the same character, at least as long as the opener; the other character
    never closes it, and an unclosed fence hides the rest of the body.

    The result is the union of all matching lines, in order of first appearance and
    without duplicates. Empty when the body has no such line, or no body at all."""
    found: list[int] = []
    for content, _ending, fenced in _body_lines(body):
        if fenced:
            continue
        match = _BLOCKED_BY_LINE.match(content.strip())
        if match:
            found.extend(_issue_numbers(match.group(1)))
    return tuple(dict.fromkeys(found))


def _issue_numbers(listing: str) -> list[int]:
    return [int(n) for n in re.findall(r"\d+", listing)]


def _body_lines(body: str) -> Iterator[tuple[str, str, bool]]:
    """The one fence-aware walk over an issue body, shared by `blockers_from_body` (the
    reader) and `repoint_blockers` (the writer) so both agree about code fences. Yields
    `(content, ending, fenced)` for every line of `body.splitlines(keepends=True)`:
    the line without its ending, the ending token as written (`\\n`, `\\r\\n`, U+2028,
    `\\x0c`, ... or `""` on the last line), and whether the line is fenced -- inside a
    fence or one of its two delimiter lines. The fence rules are those documented on
    `blockers_from_body`."""
    fence = ""
    for line in body.splitlines(keepends=True):
        content = line.splitlines()[0]
        ending = line[len(content) :]
        stripped = content.strip()
        if fence:
            if stripped and set(stripped) == {fence[0]} and len(stripped) >= len(fence):
                fence = ""
            yield content, ending, True
            continue
        opener = _FENCE_OPENER.match(stripped)
        if opener:
            fence = opener.group(1)
            yield content, ending, True
            continue
        yield content, ending, False


def repoint_blockers(body: str, parent: int, targets: Sequence[int]) -> str | None:
    """`body` with `#parent` replaced by `targets` on every whole `Blocked by:` line
    outside a code fence that names it (GH-619), or `None` when nothing changed.

    A line is read exactly as `blockers_from_body` reads it (same walker). On a match
    `parent` is replaced in place by `targets`, the numbers are de-duplicated in
    first-appearance order (compared as integers, so `#5` never touches `#50`), and the
    line is rebuilt from what it had: its leading whitespace and prefix up to the first
    `#`, the list joined with `", "`, its trailing whitespace and its original ending.
    Every other line keeps its bytes. No `targets` means nothing to point to: `None`."""
    if not targets:
        return None
    rebuilt: list[str] = []
    changed = False
    for content, ending, fenced in _body_lines(body):
        match = None if fenced else _BLOCKED_BY_LINE.match(content.strip())
        numbers = _issue_numbers(match.group(1)) if match else []
        if parent in numbers:
            swapped: list[int] = []
            for number in numbers:
                swapped.extend(targets if number == parent else (number,))
            unique = list(dict.fromkeys(swapped))
            if unique != numbers:
                prefix = content[: content.index("#")]
                trailing = content[len(content.rstrip()) :]
                content = prefix + ", ".join(f"#{n}" for n in unique) + trailing
                changed = True
        rebuilt.append(content + ending)
    return "".join(rebuilt) if changed else None


def repoint_confined(old: str, new: str, parent: int) -> bool:
    """Whether `new` differs from `old` only on whole `Blocked by:` lines, outside a code
    fence, that name `parent` (GH-619): the post-condition of a re-point, read with the
    same walker as the reader and the writer. The two bodies must have the same number
    of lines, and a line that changed must keep its ending and have been such a line."""
    before, after = list(_body_lines(old)), list(_body_lines(new))
    if len(before) != len(after):
        return False
    for (content, ending, fenced), (content_after, ending_after, fenced_after) in zip(
        before, after, strict=True
    ):
        if (content, ending, fenced) == (content_after, ending_after, fenced_after):
            continue
        match = None if fenced else _BLOCKED_BY_LINE.match(content.strip())
        if (
            match is None
            or parent not in _issue_numbers(match.group(1))
            or ending != ending_after
            or fenced_after
        ):
            return False
    return True


def blocker_numbers(native: tuple[int, ...] | None, body: Callable[[], str]) -> tuple[int, ...]:
    """Which issue numbers block a launch (GH-142; ADR-0039): `native` wins whenever
    it is non-empty, read straight off with no call to `body` at all. `None` (no
    native field at all) and `()` (`blockedBy.nodes: []`) read the same way: both fall
    back to `blockers_from_body(body())`.

    `body` arrives as a thunk, not the string itself, for two reasons: a caller with
    non-empty native blockers never pays for reading the issue body at all -- an
    extra `gh` call `poll._blocker_numbers` would otherwise always make -- and the
    read itself stays the caller's own I/O, never this function's (this module has
    none, by design)."""
    return blocker_numbers_from(native, lambda: blockers_from_body(body()))


def blocker_numbers_from(
    native: tuple[int, ...] | None, body: Callable[[], tuple[int, ...]]
) -> tuple[int, ...]:
    """`blocker_numbers` over blockers the caller already parsed (GH-1320): `native` wins
    whenever it is non-empty and `body` is never called; otherwise `body()` is the answer.
    The one place that tests `native` for emptiness to choose between the two."""
    if native:
        return native
    return body()


@dataclass(frozen=True)
class LockFacts:
    """What `rules.interrupted_run` needs of a run's lock record: `other_boot` is
    whether the record was written in a previous boot (`None`: the boot is unknown, an
    old record or a machine with no `/proc`), `alive` is whether the process it names
    is running now. The caller derives both (`boot.boot_verdict` and `liveness.
    is_alive`); this module imports neither, it only decides."""

    other_boot: bool | None
    alive: bool
    # The version the run recorded when it raised under the graph (`RunLock.keep_crashed`);
    # `None` for a record with no crash mark.
    crashed_version: str | None = None
    # The record says a person stopped the run (`agentic stop`, the only writer): never
    # retaken, whatever else the record says. A signal outside a shutdown leaves no mark.
    stopped_deliberately: bool = False


RetakeVerdict = Literal[
    "none", "running", "retake", "retake_crash", "calendar", "spent", "stale", "human"
]

# The statuses of a task that has not been delivered, escalated or ended: the only ones a run
# can still be missing from. The one hand-written list of the statuses that decide a retake or
# a skipped-line (`owed_a_run`, `interrupted_run`, `orphaned_run`).
ORPHANED_STATUSES = ("open", "defined", "returned", "definition_ready", "planned", "developing")

# The statuses where a run has nothing left to retake: the work is delivered, ruled
# out, or waiting on a human's answer. Derived: every status that is not an orphaned one.
_NOT_INTERRUPTED_STATUSES = tuple(s for s in get_args(Status) if s not in ORPHANED_STATUSES)


def owed_a_run(raw: TaskState) -> bool:
    """Whether the document says a run is still owed (GH-616): no truthy `closed_at`,
    `escalated` or `pull_request`, and a `status` in `ORPHANED_STATUSES`."""
    if raw.get("closed_at") or raw.get("escalated") or raw.get("pull_request"):
        return False
    return raw.get("status") in ORPHANED_STATUSES


def owed_a_line(
    raw: TaskState,
    *,
    in_tray: bool,
    blocked: bool,
    alive: bool,
    taken: bool,
    already_reported: bool,
) -> bool:
    """Whether a task in the poll round is owed one line saying why it was skipped
    (GH-616, owner's rule): a run is owed (`owed_a_run`), the issue is in the tray and not
    blocked, no run is alive on it, the round did not launch, resume or retake it, and no
    other line of the round already names it."""
    return (
        owed_a_run(raw)
        and in_tray
        and not blocked
        and not alive
        and not taken
        and not already_reported
    )


def crash_version_key(version: str | None) -> str | None:
    """The key a crash retake is counted under: the version without a trailing `+dirty`
    (an edited working tree is still the same sha), and `None` for a version that says
    nothing -- `None` or `unknown`."""
    if version is None:
        return None
    key = version.removesuffix("+dirty")
    if not key or key == "unknown":
        return None
    return key


def crash_retake_comment(crashed_version: str, key: str, n: int, cap: int) -> str:
    """The text after the `RETAKEN_AFTER_CRASH` prefix of the comment a crash retake
    posts: the version the run raised under, the key it resumes under, and which retake
    of `cap` this is."""
    return f"run raised under {crashed_version}; resuming under {key} (retake {n} of {cap})"


def interrupted_run(
    raw: TaskState,
    lock: LockFacts | None,
    used: retakes.Budget,
    now: datetime,
    *,
    in_tray: bool,
    document_written_at: datetime | None,
) -> RetakeVerdict:
    """Whether the poller retakes an open task whose run is gone (GH-176, GH-308, GH-466):

    - `none`: there is no lock record (`lock is None`), the record carries the deliberate
      mark, the document has a truthy `closed_at`, `escalated` or `pull_request`, or its
      `status` is `ready_for_review`, `discarded`, `split`, `tracker_only` or
      `waiting_on_human`, or the task is not in the tray (`in_tray` is False: the issue is
      closed or lost its `agentic` label, which is how a human holds it);
    - `human`: the document has no `status` key at all (not one this rule can read);
    - `running`: `lock.alive` and no crash mark, the process still runs. A crash mark is
      checked first: it proves the process ended even when its pid reads alive again;
    - `stale`: a dead record of this boot or an unknown boot whose document went
      `retakes.STALE_AFTER` unwritten: whatever killed it is not going to be cured by a retake;
    - `spent`: the shared budget (`retakes.spent`) is used up;
    - `calendar`: a retake is not due yet (`retakes.due`; the first of a dead lock is due at
      once);
    - `retake_crash`: the record carries a crash mark; `retake`: any other dead record --
      another boot's, or this boot's killed by SIGKILL, the OOM killer or a killed scope."""
    if lock is None or lock.stopped_deliberately:
        return "none"
    if raw.get("closed_at") or raw.get("escalated") or raw.get("pull_request"):
        return "none"
    if not in_tray:
        return "none"
    if "status" not in raw:
        return "human"
    if raw["status"] in _NOT_INTERRUPTED_STATUSES:
        return "none"
    crashed = lock.crashed_version is not None
    if lock.alive and not crashed:
        return "running"
    if not crashed and lock.other_boot is not True and retakes.stale(document_written_at, now):
        return "stale"
    if retakes.spent(used):
        return "spent"
    if now < retakes.due(used, document_written_at or now, timedelta(0)):
        return "calendar"
    return "retake_crash" if crashed else "retake"


# --- GH-403: Corrida huérfana --------------------------------------------------------
# A task in the tray with a pre-delivery document and no lock record at all (a run whose lock
# was released, e.g. by a `CannotStart`, so `interrupted_run` never sees it and the launch path
# skips it for having a document). A run stopped by a signal outside a shutdown keeps its
# lock unmarked (cli.py, GH-616) and is `interrupted_run`'s. Everything this rule decides
# is here; the poller only collects the facts.

# How long the document must have gone unwritten before an orphan is retaken: a run that is
# between two writes is not orphaned, and a retake the poller just made is given the time
# to write its first line.
ORPHANED_QUIET = timedelta(hours=1)

OrphanVerdict = Literal["retake", "none", "quiet", "calendar", "cap_spent"]
OrphanWhy = Literal[
    "quiet",
    "calendar",
    "no_slot",
    "cap_spent",
    "lock_unreadable",
    "stopped",
    "unaccounted",
    "retake_calendar",
]


def orphaned_run(
    raw: TaskState,
    *,
    live: bool,
    has_lock: bool,
    quiet: bool,
    used: retakes.Budget,
    now: datetime,
) -> OrphanVerdict:
    """Whether the poller retakes a task in the tray whose run is gone and left no lock
    record (GH-403). In order:

    - `none`: a truthy `closed_at`, `escalated` or `pull_request`; a `status` that is
      missing or not in `ORPHANED_STATUSES`; a live run or a lock record (the lock is
      `interrupted_run`'s);
    - `quiet`: the document was written inside `ORPHANED_QUIET` (`quiet` is False);
    - `cap_spent`: the shared budget (`retakes.spent`) is used up;
    - `calendar`: a retake was made and the next one is not due yet (`retakes.due`);
    - `retake` otherwise. The first one waits only for the quiet hour."""
    if raw.get("closed_at") or raw.get("escalated") or raw.get("pull_request"):
        return "none"
    if raw.get("status") not in ORPHANED_STATUSES:
        return "none"
    if live or has_lock:
        return "none"
    if not quiet:
        return "quiet"
    if retakes.spent(used):
        return "cap_spent"
    if now < retakes.due(used, now, timedelta(0)):  # the quiet hour is `quiet`'s, above
        return "calendar"
    return "retake"


def orphaned_line(number: int, why: OrphanWhy, detail: str = "") -> str:
    """The poll line for an orphan the round did not retake. `detail` is the variable part
    of the text: the quiet window in minutes (`quiet`), the time the next retake is due
    (`calendar`), the retakes spent (`cap_spent`) or the error (`lock_unreadable`); `no_slot`
    takes none. A held orphan says how to stop the retake, a spent or unreadable one says
    what the human runs. `stopped` (GH-616): `agentic stop` stopped the run, so the poller does
    not retake it; `unaccounted`: the round reached the task and did nothing with it, `detail`
    is the verdict name; `retake_calendar`: a run whose dead lock is kept and whose next retake
    is not due yet, `detail` is the time."""
    hold = "remove the agentic label to hold it"
    human = f"left to the human: agentic resume --issue {number} --from-document"
    resume = f"agentic resume --issue {number}"
    if why == "stopped":
        return f"agentic: poll: #{number} stopped on purpose (agentic stop): not retaken; {resume}"
    if why == "retake_calendar":
        return f"agentic: poll: #{number} interrupted (lock kept): retake due at {detail}; {hold}"
    if why == "unaccounted":
        return f"agentic: poll: #{number} owed a run, not taken this round ({detail}); {resume}"
    text, advice = {
        "quiet": (f"not quiet yet (document written within {detail})", hold),
        "calendar": (f"due at {detail}", hold),
        "no_slot": ("no slot free", hold),
        "cap_spent": (f"retake cap spent ({detail})", human),
        "lock_unreadable": (f"lock unreadable ({detail})", human),
    }[why]
    return f"agentic: poll: #{number} orphaned (no lock): {text}; {advice}"


# Spend-paced concurrency (GH-177, ADR-0039 addendum): another run launches only while
# the account's trailing spend is under a sustainable pace. Everything below is pure:
# the caller reads the documents and the clock and hands over plain values.
TRAILING_SPEND_WINDOW = timedelta(hours=5)
# The shortest span a trailing figure is divided by: a ten-minute burst of ten dollars is
# 20 USD/h over the floor, not the 60 USD/h its own ten minutes would suggest.
SPEND_PACE_FLOOR_S = 1800.0


class SpendRun(NamedTuple):
    """One run's cost over the span it ran, both ends timezone-aware UTC."""

    started_at: datetime
    ended_at: datetime
    cost_usd: float


def spend_runs(runs: Sequence[Mapping[str, object]]) -> tuple[list[SpendRun], int]:
    """The `SpendRun`s of a task document's `runs`, and how many it skipped.

    Reads `RoleRun.cost_usd` only: `subagent_cost_usd` is not additive (it is a share of
    what `cost_usd` already holds) and `failed_cost_usd` is already inside `cost_usd`,
    so summing either would count the same dollars twice. A run is skipped (and counted)
    when its `ended_at` is missing, unparseable or naive, or its `cost_usd` is not a
    finite non-negative number. A missing, unparseable or naive `started_at`, or one
    later than `ended_at`, makes the run zero-length at `ended_at`. Aware values are
    converted to UTC."""
    out: list[SpendRun] = []
    skipped = 0
    for run in runs:
        end = instant.parse_instant(run.get("ended_at"))
        cost = run.get("cost_usd")
        if (
            end is None
            or isinstance(cost, bool)
            or not isinstance(cost, int | float)
            or not math.isfinite(cost)
            or cost < 0
        ):
            skipped += 1
            continue
        end = end.astimezone(UTC)
        start = instant.parse_instant(run.get("started_at"))
        start = end if start is None else min(start.astimezone(UTC), end)
        out.append(SpendRun(start, end, float(cost)))
    return out, skipped


def merged_spend(
    published: Sequence[SpendRun], fresh: Sequence[SpendRun], now: datetime
) -> list[SpendRun]:
    """What a poller publishes: `published` and `fresh` keyed on `(started_at,
    ended_at)`, the fresh entry winning over a published one with the same key (a cost
    that changed counts once, at its new value), a published entry absent from `fresh`
    kept (archiving or closing a document never lowers the trailing spend), and every
    entry that ended before `now - TRAILING_SPEND_WINDOW` dropped -- the only pruning.
    Sorted, so the same facts always serialise the same way."""
    by_key: dict[tuple[datetime, datetime], SpendRun] = {}
    for entry in (*published, *fresh):
        by_key[(entry.started_at, entry.ended_at)] = entry
    horizon = now - TRAILING_SPEND_WINDOW
    return sorted(e for e in by_key.values() if e.ended_at >= horizon)


def trailing_spend(
    runs: Sequence[SpendRun], now: datetime, window: timedelta = TRAILING_SPEND_WINDOW
) -> tuple[float, float]:
    """`(prorated USD, covered seconds)` of `runs` over `[now - window, now]`.

    A run counts by the share of its own duration that overlaps the window, its end
    clamped to `now`; a zero-length run counts whole when it ended inside the window.
    Covered seconds is the span from the earliest overlapping start to `now`, capped at
    the window and floored at `SPEND_PACE_FLOOR_S`; with nothing in the window it is the
    floor."""
    horizon = now - window
    spent = 0.0
    earliest: datetime | None = None
    for r in runs:
        if r.ended_at < horizon:
            continue
        end = min(r.ended_at, now)
        start = min(max(r.started_at, horizon), end)
        duration = (r.ended_at - r.started_at).total_seconds()
        if duration <= 0:
            spent += r.cost_usd
        else:
            overlap = (end - start).total_seconds()
            if overlap <= 0:
                continue
            spent += r.cost_usd * overlap / duration
        earliest = start if earliest is None else min(earliest, start)
    if earliest is None:
        return 0.0, SPEND_PACE_FLOOR_S
    covered = min(window.total_seconds(), (now - earliest).total_seconds())
    return spent, max(covered, SPEND_PACE_FLOOR_S)


def paced_launch_fits(
    *,
    spent_usd: float,
    covered_s: float,
    live_runs: int,
    ceiling: int,
    pace_usd_per_h: float | None,
) -> bool:
    """Whether one more run may launch: with no pace, only while `live_runs < ceiling`
    (today's rule); with no run live, whenever the ceiling allows any (the first run is
    never held back by the pace); otherwise also only while the trailing spend per hour
    is strictly under `pace_usd_per_h`."""
    if live_runs == 0:
        return ceiling > 0
    if live_runs >= ceiling:
        return False
    if pace_usd_per_h is None:
        return True
    return spent_usd / (max(covered_s, SPEND_PACE_FLOOR_S) / 3600) < pace_usd_per_h


@dataclass(frozen=True)
class SpendPace:
    """What `poll_plan` needs to gate a launch by spend: the machine's trailing figure
    (`spent_usd` over `covered_s`), `live_runs` alive before this round, and the pace."""

    spent_usd: float
    covered_s: float
    live_runs: int
    pace_usd_per_h: float


PollActionKind = Literal["close", "retake", "resume", "launch", "merge", "land", "retakes_spent"]


@dataclass(frozen=True)
class PollAction:
    """One action `rules.poll_plan` orders into this round: which issue, and whether
    the poller's child process is `agentic close|resume|run|merge` (the kind names the verb,
    the caller knows the mapping -- domain never names a CLI command)."""

    kind: PollActionKind
    issue: int
    # Why a `retake` was ordered: the run a reboot cut, one that raised under the graph, or
    # one that left no lock at all (the caller writes a different comment for each). Other
    # kinds leave the default.
    reason: Literal["reboot", "crash", "orphaned"] = "reboot"
    # The experiment arm a `launch` was assigned (GH-470); `None` for every other kind and for a
    # launch with no experiment.
    arm: str | None = None
    # A `land` that is a conflict lane's turn (GH-1303), not the head's: the caller passes it to
    # the land verb as `--turn conflict_lane`. `False` for every other action.
    lane: bool = False


@dataclass(frozen=True)
class ResumeCandidate:
    """One paused task `rules.auto_resumable` already found eligible, as `rules.
    poll_plan` needs it: `reason` is what `auto_resumable` returned; `since`/`prior`/
    `limit` are `rules.next_attempt_at`'s own arguments (the last `Escalated:`
    comment's time, and how many `Auto-resumed:` comments followed it since the last
    non-system one -- Tech Lead plan)."""

    issue: int
    reason: ResumeKey
    since: datetime
    prior: int
    limit: int
    # The whole-chase count (a delivered run never resets it, only a human comment
    # does) `ACCOUNT_LIMIT_CHASE_MAX` bounds, and whether an interview's ceiling is
    # spent: appended with defaults so a candidate built without them stays valid.
    chase_prior: int = 0
    ceiling_spent: bool = False
    # An `account_limit` pause's stated reset (ADR-0039, addendum GH-381): the latest
    # `resets_at` of the current epoch's failures, and whether a retake was already made
    # after the `Escalated:` comment that followed it. Read only by `account_limit_due`.
    resets_at: datetime | None = None
    retaken: bool = False


def account_limit_due(
    since: datetime,
    prior: int,
    limit: int,
    now: datetime,
    *,
    schedule: tuple[int, ...],
    resets_at: datetime | None,
    retaken: bool,
) -> datetime | None:
    """The one place an `account_limit` pause's due time is decided (ADR-0039, addendum
    GH-381), only once due like `next_attempt_at`: the stated reset `resets_at` for the
    first retake after the `Escalated:` comment that followed it (never before it, with no
    margin, and whatever `prior` and `limit` say: the slots before the reset are neither
    run nor counted); `next_attempt_at(since, prior, limit, now, schedule)` otherwise --
    no stated reset, or a retake already made (`retaken`) -- so a later retake keeps its
    spacing and its exhaustion. Reads no clock: `now` arrives as an argument."""
    if resets_at is not None and not retaken:
        return resets_at if resets_at <= now else None
    return next_attempt_at(since, prior, limit, now, schedule=schedule)


def _governing_reset(r: ResumeCandidate) -> datetime | None:
    """The stated reset that decides `r`'s due time, `None` when none does: only an
    `account_limit` or `github_rate_limit` pause that is not yet retaken and, for the account's,
    has not spent the persisted week (`account_limit_persisted` escalates it, whatever the hint
    says)."""
    if r.reason not in _RESET_STATING_REASONS or r.retaken or account_limit_persisted(r):
        return None
    return r.resets_at


def retake_calendar(
    reason: ResumeKey, prior: int, chase_prior: int, limit: int
) -> tuple[tuple[int, ...], int, int]:
    """`(schedule, prior, limit)` a retake of `reason` is measured on: its reason's own
    calendar, and for an `account_limit` past the chase max the hourly one, indexed by
    the retakes made since that max with all of it as the limit. The one place that
    mapping is applied: the poller's candidates (`_calendar`) and the landing's diagnoser
    retry (`domain.landing.diagnose_retry`) both ask it."""
    schedule = schedule_for(reason, chase_prior)
    if schedule is ACCOUNT_LIMIT_HOURLY:
        return schedule, chase_prior - ACCOUNT_LIMIT_CHASE_MAX, len(schedule)
    return schedule, prior, limit


def _calendar(r: ResumeCandidate) -> tuple[tuple[int, ...], int, int]:
    """`retake_calendar` of a resume candidate's own fields."""
    return retake_calendar(r.reason, r.prior, r.chase_prior, r.limit)


def retake_due(r: ResumeCandidate, now: datetime) -> datetime | None:
    """The candidate's next automatic attempt, only once due (`next_attempt_at` on the
    calendar `_calendar` names)."""
    schedule, prior, limit = _calendar(r)
    return account_limit_due(
        r.since,
        prior,
        limit,
        now,
        schedule=schedule,
        resets_at=_governing_reset(r),
        retaken=r.retaken,
    )


def resume_exhausted(r: ResumeCandidate) -> bool:
    """Whether a resume candidate needs a human now: its own calendar is spent
    (`limit` counts window slots only, `0` is just an empty calendar; an `account_limit`
    past `ACCOUNT_LIMIT_CHASE_MAX` has the hourly week) or an interview's ceiling is
    spent. The one exhaustion decision `poll_plan` takes over a resume. A pause a stated
    reset governs (`_governing_reset`) is not exhausted by the calendar it skips."""
    schedule, prior, limit = _calendar(r)
    if _governing_reset(r) is not None:
        return r.ceiling_spent
    return _schedule_exhausted(prior, limit, schedule=schedule) or r.ceiling_spent


def account_limit_persisted(r: ResumeCandidate) -> bool:
    """Whether `r` is an `account_limit` pause that spent the whole hourly week: the
    one exhaustion the system escalates itself (`account_limit_persisted_patch`)."""
    return r.reason == "account_limit" and r.chase_prior >= ACCOUNT_LIMIT_CHASE_MAX + len(
        ACCOUNT_LIMIT_HOURLY
    )


def account_limit_persisted_patch(*, at: str) -> dict[str, Any]:
    """The escalation of an account limit that outlasted the hourly week: class
    `failure`, with a failure entry of reason `other` in the log so `auto_resumable`
    (every failure external) no longer finds the pause eligible -- the escalation is
    written once, not each tick."""
    failure = Failure(
        role="Poller",
        attempt=0,
        error=ACCOUNT_LIMIT_PERSISTED,
        cost_usd=0.0,
        session_id="",
        reason="other",
    )
    return logged({**escalation("failure", ACCOUNT_LIMIT_PERSISTED)}, [failure], at=at)


def needs_a_human(state: TaskState) -> bool:
    """Whether a pause or escalation adds the `needs-human` label (GH-381): the one
    decision every site that labels calls. False only for a pause the poller retakes on
    its own because the account limit alone caused it (`auto_resumable` reads
    `account_limit`) and that has not spent the hourly week (`ACCOUNT_LIMIT_PERSISTED`,
    the escalation that is left to the human). Everything else keeps the label: an
    `upstream` or `network` pause, a mixed set of external and own failures, an
    escalation that is not a failure. GitHub's rate limit (`github_rate_limit`, GH-989) is the
    same, until it outlasts its wait and escalates as `RATE_LIMIT_PERSISTED`.

    A format epoch (GH-1019) is False while a retake remains (the poller retakes it) and once its
    hold is announced (`noted_at`); in between, from the escalation that spent the last retake
    until the hold's Nota has landed, it is True: a paused format task always carries the label or
    has its hold announced, and the poller's noted step drops the label only after the Nota."""
    if state.get("escalated") in (ACCOUNT_LIMIT_PERSISTED, RATE_LIMIT_PERSISTED):
        return True
    if format_epoch(state):
        hold = state.get("format_hold")
        return bool(hold and not hold.get("noted_at")) or (not hold and format_hold_due(state))
    return auto_resumable(state) not in ("account_limit", "github_rate_limit")


@dataclass(frozen=True)
class LaunchCandidate:
    """One open, unlaunched `agentic` issue, as `rules.poll_plan` needs it: `blocked`
    is whether any of its dependencies is still unresolved (`blocker_resolved`, folded
    by the caller over every blocker); `since`/`prior`/`limit` are `rules.
    next_attempt_at`'s own arguments for this issue's own launch attempts, `since`
    `None` for one never attempted, which is always due."""

    issue: int
    blocked: bool
    since: datetime | None
    prior: int
    limit: int
    # The arm assigned to this launch (GH-470), `None` when the product declares no experiment.
    arm: str | None = None


RunKind = Literal["role", "merge", "land_checks", "land_model"]
"""What a registered child of the poller is: `role` (`run`, `resume`), `merge` (the
merge child), and the two kinds a `land` child registers under: `land_checks` (a step
that only syncs cleanly, reruns checks or files follow-ups, never a model pass) and
`land_model` (any step that can spend one, and the default)."""


def counts_against_cap(kind: RunKind) -> bool:
    """Whether a live child of this kind occupies a slot of `AGENTIC_MAX_CONCURRENT_RUNS`:
    the one place that decides it. Only the children that can spend a model session do."""
    match kind:
        case "role" | "land_model":
            return True
        case "merge" | "land_checks":
            return False
        case _:
            assert_never(kind)


LAND_HEADROOM = 1
"""The reserved slot (ADR-0045 addendum, GH-270; glossary: Cupo reservado para aterrizaje): a
`land_model` land may start while the counted live children are fewer than the cap plus this.
Only a land reads it -- launches, resumes and retakes keep the plain cap -- and the land and
the resume it spawns still count, which keeps the reserve from growing past one."""


@dataclass(frozen=True)
class LandCandidate:
    """One issue whose refusal has a landing step to take, and the `RunKind` its child
    registers under (`landing.run_kind_of`): the kind decides whether it takes a slot."""

    issue: int
    kind: RunKind


DeferredKind = Literal["merge", "land", "orphan", "launch", "resume", "retake"]
DeferredReason = Literal[
    "no_slot",
    "land_queued",
    "exempt_busy",
    "pause_waiting",
    "backoff",
    "pacing",
    "resume_waiting",
    "space_held",
    "schedule",
    "held",
    "footprint_overlap",
]

# The only pairs a `Deferred` may hold (GH-839): `land` and `merge` never carry `held`, a
# held pull request still lands as it does until the landing part is built.
DEFERRED_REASONS: Mapping[DeferredKind, frozenset[DeferredReason]] = MappingProxyType(
    {
        "merge": frozenset({"backoff", "exempt_busy"}),
        "land": frozenset({"no_slot", "land_queued", "exempt_busy", "pause_waiting"}),
        "orphan": frozenset({"no_slot", "held"}),
        "launch": frozenset(
            {
                "held",
                "space_held",
                "schedule",
                "resume_waiting",
                "pacing",
                "no_slot",
                "footprint_overlap",
            }
        ),
        "resume": frozenset({"held"}),
        "retake": frozenset({"held"}),
    }
)


@dataclass(frozen=True)
class Deferred:
    """A merge, land, orphan retake or launch `poll_plan` held back this round, and why: `no_slot`
    (a `land_model` child, an `orphan` retake or a `launch` needs a slot and none is left,
    headroom included),
    `exempt_busy` (the one exempt
    child the machine allows is already live, or this round already starts one),
    `pause_waiting` (a `land_model` land while this product has an `account_limit` pause
    still waiting out its calendar: the land would spend the session the pause protects),
    `land_queued` (a `land_model` land with a slot to start in, yielding to another product's
    land whose wait began earlier: first come, first landed, GH-362) or `backoff` (a merge whose
    refusal wrote nothing and still holds on the same head and master, GH-500: it is not tried
    again until one moves or `exempt_queue.EXEMPT_REFUSAL_BACKOFF` runs out).

    A `launch` (GH-836) is an unblocked candidate the plan did not start, with exactly one of
    `space_held` (the round is held by the free-space floor), `schedule` (its own attempt
    calendar has not come), `resume_waiting` (a resume of the product still waits out its
    calendar), `no_slot`, `footprint_overlap` (its footprint overlaps a task in flight, see
    `footprint`) or `pacing` (the spend pace does not admit it). The precedence is held >
    space_held > schedule > resume_waiting > no_slot > footprint_overlap > pacing. A `resume`
    or a `retake` is deferred only as `held`; an `orphan` as `no_slot` or `held`.
    `DEFERRED_REASONS` lists the legal pairs and a pair outside it raises.

    `blocker` is the issue in flight that holds a `footprint_overlap` launch back, and only
    then: a positive `int` (never a `bool`) other than `issue`. Every other reason carries
    `None`."""

    kind: DeferredKind
    issue: int
    reason: DeferredReason
    blocker: int | None = None

    def __post_init__(self) -> None:
        if self.reason not in DEFERRED_REASONS[self.kind]:
            raise ValueError(f"no deferral of kind {self.kind!r} has the reason {self.reason!r}")
        if self.reason == "footprint_overlap":
            if type(self.blocker) is not int or self.blocker <= 0 or self.blocker == self.issue:
                raise ValueError(
                    f"a footprint_overlap deferral needs a positive blocker other than "
                    f"#{self.issue}, got {self.blocker!r}"
                )
        elif self.blocker is not None:
            raise ValueError(f"the reason {self.reason!r} carries no blocker")


def holds_launches(deferred: Deferred) -> bool:
    """Whether this deferral opens an Espera de aterrizaje (ADR-0045 addendum, GH-362): the
    product's poller publishes it, and the other products hold every resume and retake below a
    land while it lasts (a launch is no longer held, GH-836). Only a `land` that waits does, for
    a slot (`no_slot`) or for an earlier wait of another product (`land_queued`): `exempt_busy`
    is the serialisation of the children that take no slot, and `pause_waiting` waits on the
    account's calendar, which another product's start does not lengthen. `backoff` is a merge
    that waits on its own refusal, never on a slot. A deferred `launch` never opens one: a
    launch waiting is not a land waiting."""
    if deferred.kind == "launch":
        return False
    match deferred.reason:
        case "no_slot" | "land_queued":
            return deferred.kind == "land"
        case "exempt_busy" | "pause_waiting":
            return False
        case "backoff":
            return False
        case "pacing" | "resume_waiting" | "space_held" | "schedule" | "held":
            return False
        case "footprint_overlap":
            return False
        case _:
            assert_never(deferred.reason)


LAND_WAIT_TTL = timedelta(minutes=15)
"""How long a published Espera de aterrizaje holds the other products after its writer last
rewrote it: a poller that died never holds anyone for longer (GH-362). A poller rewrites it
every round while its land waits, so a live one never lets it expire."""


@dataclass(frozen=True)
class LandWait:
    """The fact one product's poller publishes while a land of its own waits for a slot:
    `root_key` names the tasks root of the writer (`root_key`), `since` when the wait began
    and `issues` the lands that wait."""

    product: str
    root_key: str
    written_at: datetime
    since: datetime
    issues: tuple[int, ...]


def root_key(root: str) -> str:
    """The twelve hex digits that name one poller's tasks root (the resolved path) in the
    registry's per-product files. The one place the key is computed, so a poller recognises
    its own record."""
    return hashlib.sha256(root.encode("utf-8")).hexdigest()[:12]


def land_queued_behind(
    own_since: datetime | None, own_key: str, others: Sequence[LandWait]
) -> bool:
    """Whether this product's land yields to another product's published wait (GH-362, first
    come, first landed): some record of `others` (the fresh records of the other roots) began
    earlier than this product's own wait (`own_since`), a tie going to the lower `root_key`.
    A product with no wait of its own yet (`None`) is behind any fresh record. The oldest
    wait is behind none, so it always starts first once a slot is free."""
    if own_since is None:
        return bool(others)
    return any((w.since, w.root_key) < (own_since, own_key) for w in others)


def land_wait_since(previous: datetime | None, waiting: bool, now: datetime) -> datetime | None:
    """When the wait this round publishes began: `None` when no land waits (the record is
    removed), the `since` of the poller's own previous, still fresh record when it had one,
    otherwise `now`."""
    if not waiting:
        return None
    return now if previous is None else previous


@dataclass(frozen=True)
class PollPlan:
    """What `poll_plan` decides: the `actions` in the order to carry them out, and what it
    `deferred`, which is the only source of a poll line about a waiting merge or land."""

    actions: list[PollAction]
    deferred: list[Deferred]
    # A report of the conflict lanes among `actions` (GH-1303), already subtracted from the slots
    # inside `poll_plan`: no caller may subtract it again.
    conflict_lane_slots: int = 0


def account_paused(resumes: Sequence[ResumeCandidate], now: datetime) -> bool:
    """Whether this product has an `account_limit` pause still waiting out its calendar:
    pending (`retake_due` is `None`), not exhausted and not persisted. It reads this
    product's own pause, never the account's: another product's 429 on the same account is
    invisible here. `upstream` and `network` pauses never count."""
    return any(
        r.reason == "account_limit"
        and not resume_exhausted(r)
        and not account_limit_persisted(r)
        and retake_due(r, now) is None
        for r in resumes
    )


SCRATCH_VOLUME = "scratch"
PRODUCT_VOLUME = "product"
TMP_VOLUME = "/tmp"
_VOLUME_ORDER = (SCRATCH_VOLUME, PRODUCT_VOLUME, TMP_VOLUME)


def space_holds(readings: Mapping[str, SpaceReading], floor_bytes: int) -> tuple[str, ...]:
    """The names (`SCRATCH_VOLUME`, `PRODUCT_VOLUME`, `TMP_VOLUME`) among `readings` of the volumes
    under the floor (GH-391, GH-397): fewer free bytes than `floor_bytes`, or fewer free inodes than
    `INODE_FLOOR`, in a stable order whatever the order of the mapping. Empty means the round may
    start children; anything else is what `poll_plan` takes as `held`."""
    return tuple(
        name
        for name in _VOLUME_ORDER
        if name in readings
        and (readings[name].free_bytes < floor_bytes or readings[name].free_inodes < INODE_FLOOR)
    )


def sweeps_when_held(held: tuple[str, ...]) -> bool:
    """Whether a round held by the floor still runs the closed-task worktree sweep (GH-865): when
    the product volume is among the holds. The sweep starts no child and writes nothing to scratch
    or `/tmp`, and it is what frees the product volume; scratch usually shares its filesystem, so
    'held only by the product volume' would never be true. The only place this is decided."""
    return PRODUCT_VOLUME in held


def _pace_admits(pace: SpendPace | None, *, started: int, launched: int, received: int) -> bool:
    """Whether the spend pace lets one more launch go out, `launched` already decided this round."""
    return pace is None or paced_launch_fits(
        spent_usd=pace.spent_usd,
        covered_s=pace.covered_s,
        live_runs=pace.live_runs + started + launched,
        ceiling=pace.live_runs + received,
        pace_usd_per_h=pace.pace_usd_per_h,
    )


def conflict_lane_actions(
    lanes: Sequence[int],
    slots_left: int,
    started: int,
    received_slots: int,
    others_landing: bool,
    paused: bool,
    pace: SpendPace | None,
) -> list[PollAction]:
    """The `land` actions of the conflict lanes (GH-1303), `lanes` in the order given. None while
    `others_landing` or `paused` holds or no slot is left. Otherwise one `PollAction("land", n,
    lane=True)` per lane while a slot remains and the spend pace admits it, `started` (retakes and
    resumes) and the lanes already emitted counting as live runs; the first refusal ends them. A
    lane that finds no room is dropped, never a `Deferred`."""
    if others_landing or paused or slots_left <= 0:
        return []
    out: list[PollAction] = []
    for issue in lanes:
        if len(out) >= slots_left:
            break
        if not _pace_admits(pace, started=started, launched=len(out), received=received_slots):
            break
        out.append(PollAction("land", issue, lane=True))
    return out


def _launches_with_footprints(
    due: Sequence[LaunchCandidate],
    actions: list[PollAction],
    live: footprint.Admission,
    *,
    slots_left: int,
    started: int,
    received_slots: int,
    pace: SpendPace | None,
) -> list[Deferred]:
    """The launch loop of `poll_plan` when it was given an Admission: appends the launches to
    `actions` and returns the deferrals of `due`, in order. See `poll_plan` for the rules."""
    out: list[Deferred] = []
    launched = 0
    pace_closed = False
    for position, c in enumerate(due):
        if slots_left == 0:
            out.extend(Deferred("launch", rest.issue, "no_slot") for rest in due[position:])
            break
        blocking = footprint.blocker(live, c.issue)
        if blocking is not None:
            out.append(Deferred("launch", c.issue, "footprint_overlap", blocker=blocking))
            continue
        if pace_closed or not _pace_admits(
            pace, started=started, launched=launched, received=received_slots
        ):
            pace_closed = True
            out.append(Deferred("launch", c.issue, "pacing"))
            continue
        actions.append(PollAction("launch", c.issue, arm=c.arm))
        live = footprint.admitted(live, c.issue)
        slots_left -= 1
        launched += 1
    if launched or slots_left == 0 or not out:
        return out
    if any(d.reason != "footprint_overlap" for d in out):
        return out
    # Fallback: nothing launched, a slot is free and every candidate waits on an overlap. Only
    # the lowest-numbered one is tried (not `launch_key` order), and only if what holds it is
    # a human; no other candidate is searched.
    lowest = min(range(len(out)), key=lambda i: out[i].issue)
    chosen = next(c for c in due if c.issue == out[lowest].issue)
    holders = footprint.blockers(live, chosen.issue)
    if not all(b.holder == "human" for b in holders):
        return out
    if not _pace_admits(pace, started=started, launched=0, received=received_slots):
        out[lowest] = Deferred("launch", chosen.issue, "pacing")
        return out
    del out[lowest]
    actions.append(PollAction("launch", chosen.issue, arm=chosen.arm))
    return out


def poll_plan(
    *,
    closes: Sequence[int],
    resumes: Sequence[ResumeCandidate],
    launches: Sequence[LaunchCandidate],
    available_slots: int,
    now: datetime,
    retakes: Sequence[int] = (),
    merges: Sequence[int] = (),
    pace: SpendPace | None = None,
    lands: Sequence[LandCandidate] = (),
    live_exempt: int = 0,
    land_slots: int | None = None,
    crash_retakes: Sequence[int] = (),
    closeness: Mapping[int, int] = {},
    others_landing: bool = False,
    earlier_land_wait: bool = False,
    held: Sequence[str] = (),
    orphan_retakes: Sequence[int] = (),
    spent_retakes: Sequence[int] = (),
    exempt_attempts: Mapping[tuple[int, exempt_queue.ExemptKind], exempt_queue.ExemptAttempt] = {},
    backed_off_merges: Sequence[int] = (),
    exempt_yield: bool = False,
    dependents: Mapping[int, int] = {},
    held_issues: frozenset[int] = frozenset(),
    holds_unread: bool = False,
    footprints: footprint.Admission | None = None,
    conflict_lanes: Sequence[int] = (),
) -> PollPlan:
    """This round's actions, in the order the Tech Lead plan fixes: every close first
    (merging freed the slot it used, if any, so closing never spends one); then what
    counts against the cap, nearest to merge first (`closeness`, below): every `retakes`
    and `crash_retakes` issue (a run a reboot interrupted, `interrupted_run`, or one that
    raised) and the due resumes, together, while `available_slots` lasts; then one launch per
    slot left (GH-836), taken from the issues with every blocker resolved and its own wait (if
    any) elapsed, in the Orden de lanzamiento (`dependents`, below) -- and only when no
    eligible pause anywhere in the
    product is still waiting out its own calendar (its own next slot has not arrived
    yet, but one is still scheduled), whether or not a slot is free for it. A pause
    whose calendar is spent (`resume_exhausted`) does not count as "still waiting": it
    needs a human now, same as any other escalation, and must not freeze every launch
    in the product until one acts. A retake spends a slot exactly as a resume does, and
    never changes the rule above: a waiting resume still blocks every launch.
    `available_slots` already reflects the machine-wide effective run limit (Límite en
    vigor: a manual value, else a fresh automatic one, else the setting) minus every run
    alive right now, counted by the caller; this function never reads the registry or the
    limit store itself.

    `merges` (GH-178) are the issues `rules.auto_merge_decision` found ready to merge or
    to check. A merge child runs no model, so `counts_against_cap` is false for it: it takes
    no slot, and a round with every slot taken still starts it (GH-263, ADR-0045 addendum).

    `closeness` (GH-362, Cercanía) maps an issue to its `rules.closeness` rank; a missing
    key is rank 0 and an empty mapping makes every rank tie. Retakes and due resumes are
    started in `(-rank, kind, issue)` order, a retake before a resume at a tie, and the
    land competes at the rank of `CLOSENESS` "land", so it goes first in `actions`.

    `others_landing` (GH-362, Espera de aterrizaje) is true while another product has a fresh
    published wait for a land: every resume and retake is held, whatever its phase, and nothing
    held leaves a deferral. Launches are not held by it (GH-836): one product's land wait never
    stops the other's launches. Lands, closes and the children that take no slot are untouched.

    `dependents` (GH-836, `launch_order.dependents`) maps an issue to how many open issues wait
    on it, transitively; a missing key is zero. The ready launches go in
    `launch_order.launch_key` order: most dependents first, then the lowest issue.

    `earlier_land_wait` (GH-362, `land_queued_behind`) is true while another product's wait
    for a land began earlier than this product's own: the `land_model` land that would start
    is `Deferred(land_queued)` instead and takes no slot, and the next one waits for a slot as
    ever. The `account_paused` row wins (`pause_waiting`), and the exempt children are untouched.

    `lands` (GH-239) are the issues whose refusal has a built landing step not yet taken on
    their head (`landing_step`; `wait` and `none` are never among them), each with the kind
    its child registers under. A `land_model` land can spend a model, so it counts: at most
    one, the lowest, goes before the launch (GH-270), and it may use the reserved slot
    (`LAND_HEADROOM`). `land_slots` is how many counted children fit with the headroom
    (`None`: `available_slots`, no headroom). With `A = available_slots`, `H = land_slots`
    and `n` the retakes and due resumes that could start:

    | case | land | retakes and resumes, in rank order | the launch sees |
    |---|---|---|---|
    | `account_paused` | `Deferred(pause_waiting)` | `min(n, A)`, regular | `A - started` |
    | `H <= 0` | `Deferred(no_slot)` | none | 0 |
    | `H > 0`, `A > n` | regular slot | all `n`, regular | `A - n - 1` |
    | `H > 0`, `A <= n`, `H > A` | headroom | `A`, regular | 0 |
    | `H > 0`, `A <= n`, `H == A` | regular slot | `A - 1`, regular | 0 |

    (`H <= 0` takes no slot at all, so only an `H` of 0 with an `A` of 0 reaches it in
    production: `run_once` passes `H = A + 1`, or `H = A = 0`.) Retakes and resumes never
    use the headroom, and at most one land starts per round. While `account_paused` holds,
    every `land_model` land is `Deferred(pause_waiting)` instead; pacing never gates a land.
    A `land_checks` land counts as the merge does not.

    The children that do not count (`merge`, `land_checks`) are bounded per product instead
    (GH-1226): `live_exempt` is how many of this product's are live right now, and at most
    one is live and at most one starts per round -- the one that has waited longest since its
    last attempt (GH-500, `exempt_queue.ordered`; `exempt_attempts` holds the instants per
    `(issue, kind)`), and with no record at all the lowest merge if there is one, otherwise
    the lowest `land_checks` land. A merge that just refused has the latest attempt, so it goes
    to the back. `backed_off_merges` are merges whose refusal still holds on their head and master:
    each is `Deferred(backoff)` and never starts. `exempt_yield` is true while the machine
    cap (`exempt_queue.EXEMPT_SLOTS_MAX`) leaves no slot for this product, because it is full or
    because other products' published waits that outrank this product's fill what is free
    (`exempt_queue.behind`): no exempt child starts and every candidate is `exempt_busy`. They
    come last in `actions`, after every action that takes a slot, so the wait for a child to
    register never delays a role action.

    Everything held back is in `PollPlan.deferred`: a `land_model` land with no slot is
    `no_slot`, one held by an account-limit pause is `pause_waiting`; every merge or
    `land_checks` land that did not start is `exempt_busy`, except a backed-off merge, which is
    `backoff`.

    `pace` (GH-177, `None` is today's behaviour) gates only the launches: each one goes out
    only if `paced_launch_fits` says so, counting this round's retakes and resumes, and the
    launches already decided in the same round, as live runs (a launch after one on an empty
    machine is the second run) against a ceiling of `pace.live_runs` plus the `available_slots`
    received. The first that does not fit ends the launches of the round. Closes, retakes and
    resumes are never gated, and a waiting pause still blocks every launch.

    Every unblocked launch candidate that does not start is `Deferred("launch", issue, reason)`
    with one reason, by precedence: `space_held`, `schedule`, `resume_waiting`, `no_slot`,
    `footprint_overlap`, then `pacing`. A blocked candidate is neither launched nor deferred here.

    `footprints` (`footprint.Admission`; `None` is the behaviour above, no footprint function
    is called and the first candidate the pace rejects ends the launches) adds the
    `footprint_overlap` deferral. The Admission holds the tasks in flight; the retakes and
    resumes this plan starts join it as live (`footprint.admitted`, taken from the actions
    already appended, so a due resume that found no slot, or an unslotted orphan, blocks
    nobody). A model land is not added: the Admission already holds it as landing. While a
    resume still waits, every due candidate is `resume_waiting` and no footprint function is
    called. Per due candidate, in the Orden de lanzamiento: (1) no slot left is `no_slot` for it
    and every later one; (2) else `footprint.blocker` not `None` is `footprint_overlap` with that
    blocker, spending no slot, pace or calendar attempt; (3) else the pace check. Once the pace
    rejects, every later non-overlapping candidate is `pacing` (a closed state, the pace is not
    asked again) and a later overlapping one is still `footprint_overlap`. A launched candidate
    joins the live set. With five due candidates and a slot for each:

    | # | situation | result |
    |---|---|---|
    | 10 | no overlap | launch |
    | 11 | overlap | `footprint_overlap` |
    | 12 | the pace rejects | `pacing` |
    | 13 | overlap | `footprint_overlap` |
    | 14 | no overlap | `pacing` |

    Fallback: when nothing launched, a slot remains and every unlaunched due candidate is
    `footprint_overlap`, only the lowest-numbered one (deliberately not `launch_key` order) is
    tried again: it launches iff every one of its `footprint.blockers` is a `human` holder and
    it passes the pace check, a pace rejection makes it `pacing` in place of its deferral, and
    no other candidate is ever searched. Known risk: a candidate with an unknown (`None`)
    footprint is admitted and blocks nobody, so two launches of one round can overlap.

    `orphan_retakes` (GH-403, `orphaned_run`) are the issues whose run left no lock: they are
    retakes in every respect (the same cap, the same closeness order, the same holds), with
    `reason="orphaned"`. One that finds no slot is `Deferred("orphan", issue, "no_slot")`, the
    only source of its line; a round held by `others_landing` or `held` defers no orphan (a
    `held` round does defer its unblocked launches, as `space_held`).

    `spent_retakes` (GH-466) are the issues whose retake budget is spent and not yet announced:
    each is a `retakes_spent` action, which spawns nothing and so takes no slot, comes right
    after the closes and is kept even in a `held` round (it writes the tracker alone).

    `held` (GH-391, `space_holds`) names the volumes under the free-space floor. When it is
    not empty the plan is the closes and the notices alone: no launch, resume, retake, land or
    merge starts, because a start would write scratch to a disk that is almost full. It defers
    only the unblocked launch candidates, each `space_held` (GH-836), so it opens no Espera de
    aterrizaje.

    `held_issues` (GH-839, `hold.held`) are the issues the round's one hold read found
    labelled: each unblocked launch, retake (reboot, crash or orphan) and resume among them is
    dropped before any slot, pace or calendar is computed and is `Deferred(kind, issue, "held")`,
    `kind` being `launch`, `retake` or `resume` (`orphan` for an orphan retake), and appears
    nowhere else. A held resume still counts for `account_paused`, and a held `account_limit`
    resume still waiting its calendar still stops the launches and lands, as the pause it is;
    any other held resume's wait stops nobody. Closes and notices are never held; lands and
    merges are not this part's. `holds_unread` is true when the read failed: the plan is the
    closes and the notices alone, with nothing deferred. A round held by volumes (`held`)
    wins over both.

    `conflict_lanes` (GH-1303) are the issues that resolve their own conflict beside the head,
    oldest first (`landing_order.Order.conflict_lanes`); `()` is today's behaviour. After the head
    land, the retakes and the resumes have taken their slots, `conflict_lane_actions` emits a
    `PollAction("land", n, lane=True)` per lane that fits, before the launches. A lane takes a slot
    from `slots_left` and counts as a started run for the launch pace check, so a launch it
    displaces is `Deferred(no_slot)` as ever. A lane never enters `model_lands`, `land_plain`,
    `land_on_headroom` or `land_total`, never uses `LAND_HEADROOM` and is never a `Deferred` of
    kind `land`. `PollPlan.conflict_lane_slots` reports how many were emitted; it is subtracted
    here, once."""
    actions = [PollAction("close", issue) for issue in sorted(closes)]
    actions += [PollAction("retakes_spent", issue) for issue in sorted(spent_retakes)]
    unblocked = sorted(
        (c for c in launches if not c.blocked),
        key=lambda c: launch_order.launch_key(c.issue, dependents),
    )
    if held:
        return PollPlan(actions, [Deferred("launch", c.issue, "space_held") for c in unblocked])
    if holds_unread:
        return PollPlan(actions, [])
    received_slots = available_slots

    deferred: list[Deferred] = []
    held_launches = [c for c in unblocked if hold.held(c.issue, held_issues)]
    unblocked = [c for c in unblocked if not hold.held(c.issue, held_issues)]
    deferred.extend(Deferred("launch", c.issue, "held") for c in held_launches)
    deferred.extend(
        Deferred("retake", i, "held")
        for i in sorted({*retakes, *crash_retakes})
        if hold.held(i, held_issues)
    )
    deferred.extend(
        Deferred("orphan", i, "held") for i in sorted(orphan_retakes) if hold.held(i, held_issues)
    )
    retakes = [i for i in retakes if not hold.held(i, held_issues)]
    crash_retakes = [i for i in crash_retakes if not hold.held(i, held_issues)]
    orphan_retakes = [i for i in orphan_retakes if not hold.held(i, held_issues)]
    all_resumes = resumes
    deferred.extend(
        Deferred("resume", r.issue, "held") for r in resumes if hold.held(r.issue, held_issues)
    )
    resumes = [r for r in resumes if not hold.held(r.issue, held_issues)]

    due_resumes = [r for r in resumes if not resume_exhausted(r) and retake_due(r, now) is not None]
    model_lands = sorted(c.issue for c in lands if counts_against_cap(c.kind))
    paused = account_paused(all_resumes, now)
    land_total = received_slots if land_slots is None else land_slots
    land_ready = bool(model_lands) and not paused and land_total > 0
    land_queued = land_ready and earlier_land_wait
    land_starts = land_ready and not land_queued

    # Rank order: the nearest to merge first; at a tie a retake goes before a resume, then
    # the lowest issue (crash before reboot only when the same issue is both).
    retake_whys: list[tuple[int, Literal["reboot", "crash", "orphaned"]]] = [
        *((i, "reboot") for i in retakes),
        *((i, "crash") for i in crash_retakes),
        *((i, "orphaned") for i in orphan_retakes),
    ]
    starts: list[tuple[tuple[int, int, int, str], PollAction]] = [
        (
            (-closeness.get(issue, 0), 0, issue, why),
            PollAction("retake", issue, reason=why),
        )
        for issue, why in retake_whys
    ]
    starts += [
        ((-closeness.get(r.issue, 0), 1, r.issue, ""), PollAction("resume", r.issue))
        for r in due_resumes
    ]
    if others_landing:
        starts = []
    # The land takes a plain slot unless the starts below it would use them all; then it
    # takes the headroom if there is one. Retakes and resumes never use the headroom.
    land_on_headroom = land_starts and len(starts) >= received_slots and land_total > received_slots
    land_plain = land_starts and not land_on_headroom
    if land_starts:
        starts.append(
            ((-CLOSENESS.index("land"), 2, model_lands[0], ""), PollAction("land", model_lands[0]))
        )
    plain_for_starts = max(received_slots - (1 if land_plain else 0), 0)
    started = 0
    unslotted_orphans: list[int] = []
    for _, action in sorted(starts, key=lambda start: start[0]):
        if action.kind == "land":
            actions.append(action)
        elif started < plain_for_starts:
            actions.append(action)
            started += 1
        elif action.reason == "orphaned":
            unslotted_orphans.append(action.issue)
    slots_left = max(received_slots - started - (1 if land_plain else 0), 0)
    lane_actions = conflict_lane_actions(
        conflict_lanes, slots_left, started, received_slots, others_landing, paused, pace
    )
    actions += lane_actions
    slots_left -= len(lane_actions)
    started += len(lane_actions)

    if paused:
        deferred.extend(Deferred("land", issue, "pause_waiting") for issue in model_lands)
        model_lands = []
    elif land_starts:
        model_lands = model_lands[1:]
    elif land_queued:
        deferred.append(Deferred("land", model_lands[0], "land_queued"))
        model_lands = model_lands[1:]
    deferred.extend(Deferred("land", issue, "no_slot") for issue in model_lands)
    deferred.extend(Deferred("orphan", issue, "no_slot") for issue in sorted(unslotted_orphans))

    some_resume_still_waiting = any(
        not resume_exhausted(r)
        and retake_due(r, now) is None
        and (r.reason == "account_limit" or not hold.held(r.issue, held_issues))
        for r in all_resumes
    )
    due = [
        c
        for c in unblocked
        if c.since is None
        or next_attempt_at(c.since, c.prior, c.limit, now, schedule=LAUNCH_SCHEDULE) is not None
    ]
    deferred.extend(Deferred("launch", c.issue, "schedule") for c in unblocked if c not in due)
    if some_resume_still_waiting:
        deferred.extend(Deferred("launch", c.issue, "resume_waiting") for c in due)
    elif footprints is not None:
        live = footprints
        for action in actions:
            if action.kind in ("retake", "resume"):
                live = footprint.admitted(live, action.issue)
        deferred.extend(
            _launches_with_footprints(
                due,
                actions,
                live,
                slots_left=slots_left,
                started=started,
                received_slots=received_slots,
                pace=pace,
            )
        )
    else:
        launched = 0
        for position, c in enumerate(due):
            if slots_left == 0:
                reason: Literal["no_slot", "pacing"] = "no_slot"
            elif pace is not None and not paced_launch_fits(
                spent_usd=pace.spent_usd,
                covered_s=pace.covered_s,
                live_runs=pace.live_runs + started + launched,
                ceiling=pace.live_runs + received_slots,
                pace_usd_per_h=pace.pace_usd_per_h,
            ):
                reason = "pacing"
            else:
                actions.append(PollAction("launch", c.issue, arm=c.arm))
                slots_left -= 1
                launched += 1
                continue
            deferred.extend(Deferred("launch", rest.issue, reason) for rest in due[position:])
            break

    deferred.extend(Deferred("merge", issue, "backoff") for issue in sorted(set(backed_off_merges)))
    exempt_merges = sorted(set(merges) - set(backed_off_merges))
    exempt_lands = sorted(c.issue for c in lands if not counts_against_cap(c.kind))
    if live_exempt == 0 and not exempt_yield:
        # One product's candidates: the root and the product are the same for all of them, so
        # the order is the instant of the last attempt, then merge before land, then the issue.
        queue = [
            exempt_queue.ExemptCandidate(
                "merge", "", "", issue, *_attempt_instants(exempt_attempts.get((issue, "merge")))
            )
            for issue in exempt_merges
        ] + [
            exempt_queue.ExemptCandidate(
                "land", "", "", issue, *_attempt_instants(exempt_attempts.get((issue, "land")))
            )
            for issue in exempt_lands
        ]
        first = exempt_queue.ordered(queue)[0] if queue else None
        if first is not None:
            actions.append(PollAction(first.kind, first.issue))
            if first.kind == "merge":
                exempt_merges.remove(first.issue)
            else:
                exempt_lands.remove(first.issue)
    deferred.extend(Deferred("merge", issue, "exempt_busy") for issue in exempt_merges)
    deferred.extend(Deferred("land", issue, "exempt_busy") for issue in exempt_lands)
    return PollPlan(actions, deferred, len(lane_actions))


def _attempt_instants(
    attempt: exempt_queue.ExemptAttempt | None,
) -> tuple[datetime | None, datetime | None]:
    """The `(first_seen, last_attempt)` of a candidate's record, both `None` without one."""
    if attempt is None:
        return None, None
    return attempt.first_seen, attempt.last_attempt


# How many times the checks run on one pull request head before the poller leaves it to
# the human (GH-178, ADR-0045): a busy master moves under an approved PR, and each move
# asks for another full run.
MERGE_ATTEMPTS_MAX = 3

# How many failed `Tracker.merge` calls one head may cost (GH-196): it bounds merge calls,
# while `MERGE_ATTEMPTS_MAX` bounds check runs. A merge that fails with the pull request
# still open changes nothing else the decision reads, so without this bound every poll
# round would call `gh pr merge` again.
MERGE_CALLS_MAX = 3

MergeFailure = Literal[
    "no_merge_method", "gh_unavailable", "gh_unreadable", "gh_rejected", "gh_transient"
]
"""Why a `Tracker.merge` call failed, a closed set decided where the error is raised (the
adapter, which reads nothing of `gh`'s text but the HTTP status): `no_merge_method` the
repository allows none, `gh_unavailable` the CLI is not installed, `gh_unreadable` its
answer about the repository's settings could not be read, or the call gave no answer (a
timeout, the rate limit, no connection), `gh_rejected` `gh pr merge` itself failed,
`gh_transient` GitHub answered either call with a server error (500 or more)."""

# A class that repeating cannot change costs one call, not `MERGE_CALLS_MAX`.
TERMINAL_MERGE_FAILURES: frozenset[MergeFailure] = frozenset({"no_merge_method"})

# A class that says nothing about the pull request (GH-1518) spends none of `MERGE_CALLS_MAX`:
# it has its own counter, spaced by `transient_merge_delay` and bounded by `MERGE_TRANSIENT_MAX`.
UNCOUNTED_MERGE_FAILURES: frozenset[MergeFailure] = frozenset({"gh_transient"})
MERGE_TRANSIENT_MAX = 6


def transient_merge_delay(transients: int) -> int:
    """Seconds between the last recorded transient and the next merge call: 60 doubled once
    per transient, capped at 1800. The exponent is capped too, past which the cap decides."""
    return min(60 * (1 << min(transients, 5)), 1800)


def _stored_count(value: object) -> int:
    return value if isinstance(value, int) and value >= 0 else 0


def merge_failure_record(
    old: object, head: str, failure: MergeFailure, at: datetime
) -> dict[str, object]:
    """The only writer of the document's `merge_failures` record: `old` with the failed merge
    call of `head` at `at` added. The tables alone choose the counter: an uncounted class adds
    one to `transient` and stamps `transient_at`, keeping `count`; a terminal one spends
    `count`, any other adds one to it, both keeping `transient` and `transient_at`. A new head
    resets both counters and keeps `transient_at`. A key with no value is left out."""
    record = dict(old) if isinstance(old, Mapping) else {}
    same_head = record.get("head") == head
    count = _stored_count(record.get("count")) if same_head else 0
    stored_transient = record.pop("transient", None)
    transient = _stored_count(stored_transient) if same_head else 0
    if failure in UNCOUNTED_MERGE_FAILURES:
        transient += 1
        record["transient_at"] = at.isoformat()
    elif failure in TERMINAL_MERGE_FAILURES:
        count = MERGE_CALLS_MAX
    else:
        count += 1
    record.update(head=head, count=count, failure=failure)
    if transient:
        record["transient"] = transient
    return record


class MergeFailureFacts(TypedDict):
    """The `MergeFacts` fields read off a `merge_failures` record."""

    merge_failures: int
    merge_failure: MergeFailure | None
    merge_transient: int
    merge_transient_since_s: float | None


def merge_failure_facts(
    record: object, pr_head: str | None, now: datetime | None
) -> MergeFailureFacts:
    """The only reader of the `merge_failures` record. The counters and the class count only
    for `pr_head`; the seconds since `transient_at` are read whatever the head, so a new one
    does not end the delay. No `now`, or an absent or unparseable `transient_at`, is no age
    (no delay); an instant without a timezone reads as UTC."""
    stored: Mapping[str, object] = record if isinstance(record, Mapping) else {}
    mine = stored.get("head") == pr_head
    failure = next((f for f in get_args(MergeFailure) if f == stored.get("failure")), None)
    anchor = stored.get("transient_at")
    since: float | None = None
    if now is not None and isinstance(anchor, str):
        try:
            then = datetime.fromisoformat(anchor)
        except ValueError:
            pass
        else:
            since = (now - (then if then.tzinfo else then.replace(tzinfo=UTC))).total_seconds()
    return {
        "merge_failures": _stored_count(stored.get("count")) if mine else 0,
        "merge_failure": failure if mine else None,
        "merge_transient": _stored_count(stored.get("transient")) if mine else 0,
        "merge_transient_since_s": since,
    }


MERGE_FAILURE_ADVICE: dict[MergeFailure, str] = {
    "gh_rejected": (
        "GitHub refused the merge; check branch protection, required reviews and the "
        "token's permissions, then merge by hand."
    ),
    "no_merge_method": (
        "The repository allows no merge method; enable one in its settings or merge by hand."
    ),
    "gh_unavailable": "`gh` is not installed where the poller runs.",
    "gh_unreadable": "`gh` could not read the repository's merge settings.",
    "gh_transient": (
        "GitHub answered with a server error, so the code is not at fault; the approved "
        "pull request can be merged by hand."
    ),
}

# For a document whose stored class is missing or invalid.
MERGE_FAILURE_UNKNOWN_ADVICE = "The recorded failure class is missing; read the merge verb's log."

# Commit ids (GH-199, ADR-0045 addendum): a full id is 40 hex (SHA-1) or 64 (SHA-256); an
# abbreviation older than the change that records full ids counts as a prefix from here.
MIN_SHA_PREFIX = 7
FULL_SHA_LENGTHS = (40, 64)

_HEX = re.compile(r"[0-9a-fA-F]+")


def full_commit_id(commit: str | None) -> bool:
    """`commit`, stripped, is a whole object id: hex of a length in `FULL_SHA_LENGTHS`."""
    if commit is None:
        return False
    text = commit.strip()
    return len(text) in FULL_SHA_LENGTHS and _HEX.fullmatch(text) is not None


def same_commit(a: str | None, b: str | None) -> bool:
    """Whether two ids name the same commit, whatever length each was recorded at. The one
    comparison of a `reviewed_head` or a recorded `base`; no other prefix test of ids
    exists. An empty or missing id matches nothing; a prefix counts only between hex ids
    with the shorter at least `MIN_SHA_PREFIX` long."""
    if a is None or b is None:
        return False
    left, right = a.strip().lower(), b.strip().lower()
    if not left or not right:
        return False
    # Equal ids match whatever they are: the opaque ids of `tests/fakes.py` ("base",
    # "headN") keep matching themselves.
    if left == right:
        return True
    short, long = sorted((left, right), key=len)
    return (
        len(short) >= MIN_SHA_PREFIX
        and _HEX.fullmatch(short) is not None
        and _HEX.fullmatch(long) is not None
        and long.startswith(short)
    )


CAPABILITY_DIR = "docs/product/"


def _capability_path(path: str) -> bool:
    """A capability file's path as `close_docs.paths` records it: under `docs/product/`, a
    Markdown file, and no `..` step that walks out of it."""
    return path.startswith(CAPABILITY_DIR) and path.endswith(".md") and ".." not in path.split("/")


def head_reviewed(
    reviewed_head: str | None, close_docs: CloseDocs | None, head: str | None
) -> bool:
    """Whether `head` is a head Tech Lead's review covers: the unit's `reviewed_head`, or the
    close-time capability commit (`close_docs`) made directly on it -- its `parent` is the
    reviewed head, `head` is its commit and every path it holds is a capability file
    (`docs/product/*.md`) or one of the owner-decision files (`OWNER_DECISIONS`: the system's
    `docs/decisiones-del-dueño.md` is outside `docs/product/`; `docs/orquestacion.md` is
    never one). The one comparison of a pull request head, or `task_head`, with a reviewed
    one; no reader adds its own id test. A foreign parent, a stale record or any other path
    covers nothing."""
    if same_commit(reviewed_head, head):
        return True
    return bool(
        close_docs
        and close_docs.get("paths")
        and same_commit(close_docs.get("parent"), reviewed_head)
        and same_commit(head, close_docs.get("head"))
        and all(_capability_path(path) or path in OWNER_DECISIONS for path in close_docs["paths"])
    )


MergeRefusal = Literal[
    "not_ready",
    "thread_unread",
    "open_escalation",
    "pr_not_open",
    "adr_number_taken",
    "not_approved",
    "head_not_reviewed",
    "perf_unverified",
    "drawing_unsettled",
    "criteria_over_cap",
    "criteria_unreadable",
    "open_findings_blocking",
    "open_findings",
    "eval_set",
    "eval_set_unreadable",
    "attempts_exhausted",
    "checks_failed",
    "merge_conflict",
    "master_moved",
    "merge_failed",
    "ci_failed",
    "ci_missing",
    "ci_unreadable",
    "ci_blocked_by_conflict",
    "ci_unknown_names",
    "ci_no_verdict",
    "ci_stale_exhausted",
    "ci_untrusted_no_dispatch",
    "stack_parent_unmerged",
    "stack_restack_due",
    "stack_base_orphaned",
]
"""Why `auto_merge_decision` refuses, one reason per condition:

- `not_ready`: the task is not `ready_for_review`.
- `thread_unread`: the issue thread was needed to tell whether an escalation is open and could
  not be read (`MergeFacts.thread_unread`). Right after `not_ready` and before
  `open_escalation`, so an unreadable thread is never reported as an owner escalation. Not a
  person's: the landing waits for the next read and writes nothing.
- `open_escalation` (GH-784): an owner escalation is still open, or could not be shown closed
  (`MergeFacts.open_escalation` is not `False`). Right after `thread_unread`, so a paused status
  is still `not_ready`. Left to the human: nothing in the landing resolves it.
- `pr_not_open`: the pull request is merged, closed or unreadable. Second, so that a pull
  request that is not open is never reported as a review or findings problem.
- `adr_number_taken` (GH-229): an ADR the branch's own commits added has a number master
  already holds under another file name, or the rewrite that would fix it is ambiguous
  (`MergeFacts.adr_collision`). Third, so that no review, fix pass or check run is spent on
  a head that is about to change.
- `not_approved`: the reviewed unit (`reviewed_unit`) is not approved.
- `head_not_reviewed`: the pull request head is not the one Tech Lead reviewed, or either
  is unknown.
- `perf_unverified` (GH-318, ADR-0060): the plan convened QA Performance and the latest
  QA Performance run is not `approved`, or it was not measured on the pull request's own head
  (a missing or short sha fails closed). Right after `head_not_reviewed`, so a head nobody
  reviewed is never reported as a performance problem. The landing leaves it to the human.
- `drawing_unsettled` (GH-766 part 5): the state carries a `drawing_checks` record
  (`MergeFacts.drawing_checked`) and it does not cover this head, or a row of it is still open.
  Covering is `full_commit_id(drawing_head)` and `head_reviewed(drawing_head, close_docs,
  pr_head)`, not `same_commit`: PM's final validation leaves the `close_docs` commit on top of
  the head the drawing was verified on, and a strict comparison would hold every task with a
  design. Open is `drawing_open > 0`. Right after `perf_unverified`. Left to the human.
  An empty record (no row, a stored 0: `drawing_empty`) has nothing a new head can depart from
  (GH-1400): on a head it does not cover it is let through only when the head's own change
  owes no screen (`drawing_screens_due == 0`, read by `application.drawing_probe`); a count
  above 0 or an unread one (`None`) refuses, and a record with any row never reads the fact.
- `criteria_over_cap` (GH-334): the head puts a criteria document past `CRITERIA_MAX_LINES`
  while making it longer than the merge base had it (`MergeFacts.criteria_regressed`, the
  messages naming file and count). The state master already holds is not refused, only what
  the pull request adds. Right after `drawing_unsettled`, before any finding. Left to the human.
- `criteria_unreadable` (GH-334): the criteria documents could not be read at the merge base
  or the head (`criteria_regressed is None`), so nothing proves the head adds no excess. Fails
  closed, same place and same landing step.
- `open_findings_blocking`: a `blocking` finding is still open. Checked before
  `open_findings`: a blocking one is never filed as a follow-up (GH-239).
- `open_findings`: an `important` finding of the task is still open with neither the final
  important pass done (`important_pass_done`) nor the follow-up filed (`followups_filed`), or
  an `outside` one is open with no follow-up filed; the landing fixes or files it and lands
  the pull request (GH-239, GH-294).
- `eval_set`: the issue is in the evaluation set; its merge is the human's verdict.
- `eval_set_unreadable`: the evaluation set could not be read, so nothing proves the
  issue is outside it.
- `merge_conflict`: the head definitely conflicts with the current master (GH-255). Refused
  first among the merge-side reasons, after `eval_set` and before `merge_failed`, so landing
  syncs master: a head that cannot merge makes the merge-call budget and the CI result mean
  nothing.
- `attempts_exhausted`: the checks already ran `MERGE_ATTEMPTS_MAX` times on this head
  and the master moved again.
- `checks_failed`: the checks ran on this head merged with the current master and failed.
- `master_moved`: master moved between the checks and the merge. Only the merge verb
  gives it, after its last fetch; the decision cannot see a fact that did not exist yet.
- `merge_failed`: `Tracker.merge` already failed `MERGE_CALLS_MAX` times on this head.
- `ci_failed`: the product declares its CI and a declared check is red on this head.
- `ci_missing`: a declared check was still pending, or never reported, `ci.CI_WAIT_MAX_S`
  after the push.
- `ci_unreadable`: the CI report could not be read for `ci.CI_WAIT_MAX_S` after the push
  (`gh` missing or its answer unreadable), which says nothing about any product check.
- `ci_blocked_by_conflict` (GH-395): GitHub reads the head as conflicting with its base and
  no required check has a result on it; GitHub runs no CI on such a head, so none will come.
  Decided in the same round with no wait; the landing syncs master instead.
- `ci_unknown_names` (GH-485): a required name no check run of this head carries while every
  workflow run of it is completed (`MergeFacts.ci_unreported`, from `ci.unreported`), seen at
  least `2 * ci.CI_POLL_S` into the wait. A planning defect, not a slow CI: red still wins
  (`ci_failed`), and a conflicting head with no suites is `ci_blocked_by_conflict`. The
  landing escalates it once per head and names, spending no budget.
- `ci_no_verdict` (GH-463): a product that declares `ci:` asked GitHub for a fresh run of the
  head on the current master and got no verdict, after the one republish (or second dispatch)
  of the pair: `ci.CI_NO_VERDICT_PAIRS_MAX` pairs since the last release. A `no_verdict` pair of
  the current master is reread first (`merge_ci.rereadable`, GH-552, GH-564): the decision is
  `ci_run` until a reread ends without a verdict and stamps its `reread_state`. The landing
  escalates it with the cause, and releases it once per (head, upstream) pair.
- `ci_stale_exhausted` (GH-463): master overtook `ci.CI_STALE_PAIRS_MAX` fresh runs of the
  head, each with a gain that is not inert; the landing syncs master, a new head.
- `ci_untrusted_no_dispatch` (GH-463): the head touches the CI's own definition and the stack
  declares no `ci_dispatch`: no workflow of the base can judge it and the local suite no
  longer runs for a `ci:` product, so it is left to the human at once.
- `stack_parent_unmerged` (GH-855): a stacked child whose parent has not reached upstream, or
  whose ancestry could not be read (`MergeFacts.stack`, `stacking.refusal`). Right after
  `eval_set`, before any conflict, merge or check outcome, so nothing is run for a child that
  cannot merge yet.
- `stack_restack_due` (GH-855): the parent landed and the child does not hold its head; one
  merge of master, never a rebase, is due. A conflicting head is `merge_conflict` instead.
- `stack_base_orphaned` (GH-855): the record is unreadable, or the parent closed without its
  recorded head reaching upstream (rebuilt, not planned, squashed). Left to the human.
"""


# At most this many left-out local commits are named in the sentence.
_LEFT_OUT_SHOWN = 10

EvalSetUnread = Literal["no_sha", "upstream_note", "local_commits", "unparsable"]


def local_commits_note(shas: Sequence[str]) -> str:
    """The one sentence that says the product checkout has commits the upstream lacks (GH-1142):
    the workspace's note, the poll's upstream line and the refusal comment all take it from
    here, so the owner reads the same words wherever the cause shows."""
    shown = ", ".join(shas[:_LEFT_OUT_SHOWN])
    more = len(shas) - _LEFT_OUT_SHOWN
    extra = f" and {more} more" if more > 0 else ""
    noun = "commit" if len(shas) == 1 else "commits"
    return (
        f"the product checkout has {len(shas)} local {noun} not on the upstream: "
        f"{shown}{extra}, left out of the base"
    )


def eval_set_unread_cause(
    sha_known: bool, left_out: Sequence[str], failure: bool, parsed: bool
) -> EvalSetUnread | None:
    """Why the evaluation set could not be read, `None` when it could (GH-1142). `failure` is
    any note of the upstream besides the left-out commits (no upstream, a failed fetch): it
    wins over local commits, because then the base is not the plain fetched tip. Local commits
    with a clean fetch are the cause the owner can act on; a declaration that does not parse
    is the last."""
    if not sha_known:
        return "no_sha"
    if failure:
        return "upstream_note"
    if left_out:
        return "local_commits"
    return None if parsed else "unparsable"


@dataclass(frozen=True)
class MergeFacts:
    """Every fact `auto_merge_decision` reads, gathered by the caller from the product
    checkout's documents, the tracker and the upstream sha -- never from the pull
    request's own copy of the task document (GH-178). `in_eval_set` is `None` when the
    set was unreadable; `touched_paths` is `None` when not yet known (the poller decides
    before any worktree exists, the verb after); `current_master` is `None` when the
    upstream sha could not be read. `merge_failures` counts the failed merge calls on this
    head and `merge_failure` is the last one's class, which only the refusal comment reads
    (GH-196). `merge_transient` (GH-1518) counts the uncounted ones on this head and
    `merge_transient_since_s` is the seconds since the last of them on any head (None: none);
    all four come from `merge_failure_facts`. The `ci_*` facts
    (GH-216) are read only when `ci_required`, the check names
    the product declares as its merge gate, is not empty: `ci_head` is the commit the CI
    report was read for, `ci_verdict` its classification (`ci.ci_state`), `ci_unreadable`
    the closed cause when it could not be read, `ci_fresh` whether it ran on a tree holding
    the current master (None: not known) and `ci_waited_s` the seconds since the wait's
    anchor (None: no anchor). `open_blocking`, `open_important` and `open_outside` split the
    open findings (GH-239, GH-294): `open_important` counts the task's own `important` rows
    (`important_partition`'s `owned` and `plan`), `open_outside` the `outside` ones;
    `important_pass_done` says the final important pass was resolved and `followups_filed`
    that the landing filed or commented the follow-up for the `outside` ones. `conflicts`
    (GH-255) is whether the head conflicts with the current master: `None` unread, `False`
    clean, `True` a definite conflict. The `perf_*` facts (GH-318, ADR-0060) come only from
    `perf_merge_facts`: whether the plan convened QA Performance, the latest QA Performance
    run's verdict and the full sha it measured; a `MergeFacts` built without them is not
    convened, and decides as it always did. `criteria_regressed` (GH-334) is the messages of the
    criteria documents the head pushes past their cap (`application.preflight.criteria_regressed`
    against the merge base): `()` none, which is also what a `MergeFacts` built without it
    reads, and `None` unreadable. `ci_required` holds the stack's names joined with the plan's
    (`ci_gate_names`, GH-371) and `ci_plan_only` the plan's that the stack does not declare: a
    green CI that covers only those never decides `merge`, the local checks do.
    `ci_red_on_base` (GH-371) is the failing required names that are also red on the base
    branch's latest CI report (`ci.red_on_base`): `()` when none, when that report was not read,
    or in a `MergeFacts` built without it; only the landing reads it.
    `ci_unreported` (GH-485) is the required names `ci.unreported` finds no check run for (the
    report's workflow runs all completed), `ci_reported` the names the report did carry: `()`
    in a `MergeFacts` built without them, and then the gate waits as it always did.
    `ci_untrusted` (GH-239) is `None` when `touched_paths` is unknown and `True` when the
    diff touches the CI's own definition (`CI_DEFINITION_PREFIX`): a CI whose definition the
    change itself could have edited proves nothing, so it never decides `merge`.
    `ci_dispatched` (GH-462) is `rules.ci_dispatched`'s reading of the document's `full_checks`
    record against the pull request head: a passed run of the base's workflow, dispatched for
    this head, lifts that refusal (`ci_trusted`). `None` is what a `MergeFacts` built without it
    reads, the poller's, and means no dispatched verdict.
    `failed_step` is the step of the recorded `merge_checks` that failed, which only the
    landing reads. `adr_collision` (GH-229) is what `application.adr_collision` found: the
    `Renaming` that fixes an own ADR whose number master took, an `Ambiguous` one, or `None`
    (no collision, or the diff touches no `docs/adr/` path so nothing was read).
    `masters_covered` (GH-353, ADR-0045 addendum) is `master_gain.masters_covered`'s verdict on
    the masters the recorded check rows ran on: `True` every one is the current master or
    only behind by an inert gain, `False` something is in doubt, and `None` (what a
    `MergeFacts` built without it reads, the poller's) leaves the recorded `checks_master`
    to be compared with `current_master`, exactly as before. `github_conflicting` (GH-395) is
    `rules.github_conflicting`'s reading: GitHub reads `CONFLICTING` on the head, whatever the
    base. Only `ci_never_coming` reads it. `close_docs` is the document's record of the
    close-time capability commit (`head_reviewed` reads it), `None` when there is none.
    The `ci_*` facts below are read only when the stack declares `ci:` (GH-463). `merge_ci` is
    the document's fresh-run pairs (`task.MergeCiRecord`), `()` for a document that has none;
    `ci_covered` is `merge_ci.masters_covered_ci`'s verdict on the recorded GitHub pass or the
    green fresh run (None: not read, which is not covered); `ci_dispatch_declared` whether the
    stack names a workflow to dispatch for an untrusted head. `ci_subject` says what `ci_head`
    and `ci_verdict` are about: `pr_head` the pull request's own CI (as always) or `tested`
    the fresh run on the latest pair's `tested` commit, which `merge_ci.run_stands` then
    compares with the head, `ci_run_inert` being its reading of what master gained since the
    pair's master (None: not read). `open_escalation` (GH-784) is `merge_hold.open_escalation`'s
    reading, assembled by the merge application: `False` is the only value that is clear, `True` an
    open owner escalation and `None` one that could not be shown closed; it has no default, so a
    caller that builds a `MergeFacts` says which it means."""

    task_id: str
    status: str | None
    reviewed_unit_approved: bool
    reviewed_head: str | None
    open_blocking: int
    open_important: int
    pr_state: str | None
    pr_head: str | None
    in_eval_set: bool | None
    touched_paths: tuple[str, ...] | None
    attempts: int
    checks_head: str | None
    checks_master: str | None
    checks_passed: bool | None
    current_master: str | None
    open_escalation: bool | None
    # True only when the issue thread was needed to judge `open_escalation` and the read failed;
    # derived in one place, `poll._merge_facts`, and read only by `auto_merge_decision`.
    thread_unread: bool = False
    merge_failures: int = 0
    merge_failure: MergeFailure | None = None
    merge_transient: int = 0
    merge_transient_since_s: float | None = None
    ci_required: tuple[str, ...] = ()
    ci_head: str | None = None
    ci_verdict: ci.CiVerdict | None = None
    ci_unreadable: ci.CiUnreadable | None = None
    ci_fresh: bool | None = None
    ci_waited_s: float | None = None
    ci_unreported: tuple[str, ...] = ()
    ci_reported: tuple[str, ...] = ()
    ci_untrusted: bool | None = None
    ci_dispatched: bool | None = None
    followups_filed: bool = False
    failed_step: presubmit.FailedStep | None = None
    adr_collision: adr_numbers.Renaming | adr_numbers.Ambiguous | adr_dated.Undated | None = None
    # GH-611: how the product names its ADRs, read at the round's master by the same read that
    # found the collision; `None` when there is none.
    adr_naming: Literal["numbered", "dated"] | None = None
    masters_covered: bool | None = None
    conflicts: bool | None = None
    open_outside: int = 0
    important_pass_done: bool = False
    perf_convened: bool = False
    perf_verdict: Literal["approved", "returned", "unverified"] | None = None
    perf_head: str | None = None
    # GH-766 part 5: the `drawing_checks` record, read only by `drawing_merge_facts`. Without
    # one `drawing_checked` is False and the other two say nothing.
    drawing_checked: bool = False
    drawing_head: str | None = None
    drawing_open: int = 0
    # GH-1400: the record has no row and a stored 0 (`DrawingRecordFacts.empty`), and what the
    # head's own change owes: the screens due on it (`application.drawing_probe.screens_due_since`),
    # `None` when unread. Only an empty record with a moved head and a 0 here is let through.
    drawing_empty: bool = False
    drawing_screens_due: int | None = None
    criteria_regressed: tuple[str, ...] | None = ()
    ci_plan_only: tuple[str, ...] = ()
    ci_red_on_base: tuple[str, ...] = ()
    github_conflicting: bool = False
    close_docs: CloseDocs | None = None
    # GH-1142: why `in_eval_set` is `None`, for the poll line and the refusal comment only;
    # `auto_merge_decision` never reads it.
    eval_set_unread: EvalSetUnread | None = None
    # GH-453: what the CI says about the jobs that cover the checks the latest `full_checks`
    # record of this very head deferred (`deferral_state`), `None` when it deferred none.
    deferral: ci.CoveringState | None = None
    deferral_jobs: tuple[str, ...] = ()
    # GH-463: a `ci:` product's fresh GitHub run in place of the local checks.
    ci_subject: Literal["pr_head", "tested"] = "pr_head"
    merge_ci: tuple[MergeCiRecord, ...] = ()
    ci_dispatch_declared: bool = False
    ci_covered: bool | None = None
    ci_run_inert: bool | None = None
    # GH-1481: a green landing batch tested the tree this merge would leave; only the verb's
    # `application.batch_cover` answers it, and only `_ci_run_decision` reads it.
    batch_covered: bool = False
    # GH-855: the stacked start's facts; `None` for a task that is not stacked, which decides as
    # it always did and triggers no stacking read.
    stack: stacking.StackFacts | None = None


@dataclass(frozen=True)
class CiGate:
    """The check names that gate a merge: `names` the stack's declared ones first, then the
    plan's, without duplicates; `plan_only` the plan's that the stack does not declare."""

    names: tuple[str, ...]
    plan_only: tuple[str, ...]


def ci_gate_names(declared: tuple[str, ...], plan_required: Sequence[str]) -> CiGate:
    """The one place the names that gate a merge are decided (GH-371, ADR-0045 addendum):
    every `MergeFacts.ci_required`, `MergeFacts.ci_plan_only` and the review's CI read takes
    them from here. The plan's names are joined to the stack's, never replacing them."""
    names = tuple(dict.fromkeys(declared))
    plan_only = tuple(name for name in dict.fromkeys(plan_required) if name not in names)
    return CiGate((*names, *plan_only), plan_only)


def _required_path_met(entry: str, touched_path: str) -> bool:
    """An entry ending in `/` (and longer than that one character) names a directory: any
    touched path that starts with it meets it. Any other entry needs an exact match. No
    normalisation: the entry and the path are compared as written."""
    if entry.endswith("/") and len(entry) > 1:
        return touched_path.startswith(entry)
    return touched_path == entry


def required_paths_missing(required: Sequence[str], touched: Sequence[str]) -> tuple[str, ...]:
    """The plan's `required_paths` when the integrated diff touches none of them, else the
    empty tuple (also when nothing is required). An entry ending in `/` names a directory,
    met by any touched path under it."""
    if not required or any(
        _required_path_met(entry, path) for entry in required for path in touched
    ):
        return ()
    return tuple(required)


_DECISION_NUMBER = re.compile(r"^### Decision (\d+)", re.M)


def required_paths_in_force(state: TaskState) -> list[str]:
    """The plan's `required_paths` as the integrate check reads them (GH-538): the `paths` of
    the last revision whose `revises` equals the plan's list exactly and in order, else the
    plan's own list (`[]` when it has none). A revision left over from before a re-plan stops
    matching on its own, so nothing ever has to clear it."""
    plan = list(state.get("required_paths") or [])
    for revision in reversed(state.get("required_paths_revisions") or []):
        if list(revision["revises"]) == plan:
            return list(revision["paths"])
    return plan


def latest_decision(state: TaskState) -> int | None:
    """The highest `### Decision N` in the `Human` section, numbered as `human_section`
    numbers them; `None` when no decision is on record."""
    found = _DECISION_NUMBER.findall(state.get("sections", {}).get(HUMAN, ""))
    return max(map(int, found)) if found else None


def path_revision(
    state: TaskState,
    unit: str,
    paths: Sequence[str],
    decision: int,
    reason: str,
    at: str,
) -> PathRevision | str:
    """The record of a revision of the plan's `required_paths` (GH-538), or the one closed
    reason it is refused, in this order: `not_reviewed_unit`, `nothing_to_revise` (the plan
    requires no paths), `no_decision`, `not_latest`, `decision_used` (an earlier revision cites
    it), `unchanged` (the list in force), `adds_paths` (longer than the plan's), and
    `forbidden_path` (an entry `forbidden_paths` refuses). `revises` is the plan's own list,
    never the one in force, so the record stays bound to the list it revised."""
    plan = list(state.get("required_paths") or [])
    latest = latest_decision(state)
    refusal = (
        "not_reviewed_unit"
        if unit != reviewed_unit_name(state)
        else "nothing_to_revise"
        if not plan
        else "no_decision"
        if latest is None
        else "not_latest"
        if decision != latest
        else "decision_used"
        if any(r["decision"] == decision for r in state.get("required_paths_revisions") or [])
        else "unchanged"
        if list(paths) == required_paths_in_force(state)
        else "adds_paths"
        if len(paths) > len(plan)
        else "forbidden_path"
        if forbidden_paths(paths)
        else None
    )
    if refusal is not None:
        return refusal
    return {
        "revises": plan,
        "paths": list(paths),
        "decision": decision,
        "reason": reason,
        "at": at,
    }


def revision_hint(state: TaskState) -> str:
    """What the system's required-paths row adds to its evidence (GH-538): the latest human
    decision when no revision cites it, `""` otherwise. The row's claim text never changes."""
    latest = latest_decision(state)
    if latest is None or any(
        r["decision"] == latest for r in state.get("required_paths_revisions") or []
    ):
        return ""
    return (
        f"a human decision ({latest}) is on record and no revision cites it; if it moves or "
        f"drops one of these paths, revise with `revision_decision: {latest}` and quote it in "
        "`revision_reason`"
    )


def required_paths_markdown(state: TaskState) -> str:
    """What the review prompt's `{{required_paths}}` shows for the reviewed unit (GH-538): the
    list in force, the latest decision and the one rule, in three lines. `""` when the plan
    requires no paths, because then there is nothing a decision could move."""
    if not state.get("required_paths"):
        return ""
    latest = latest_decision(state)
    in_force = ", ".join(f"`{p}`" for p in required_paths_in_force(state)) or "(none)"
    cited = latest is not None and any(
        r["decision"] == latest for r in state.get("required_paths_revisions") or []
    )
    decision = (
        "no human decision is on record"
        if latest is None
        else f"the latest human decision is {latest}, " + ("already cited" if cited else "uncited")
    )
    return (
        f"The plan's required paths in force (the diff must touch at least one): {in_force}.\n"
        f"{decision.capitalize()}.\n"
        "Revise them only to move or drop a path, never to add one, citing the latest uncited "
        "decision in `revision_decision` and quoting it in `revision_reason`."
    )


@dataclass(frozen=True)
class MergeDecision:
    """`merge`: call `Tracker.merge`. `run_checks`: the recorded checks do not cover this
    head on this master and attempts remain. `ci_run` (GH-463): the same for a product that
    declares `ci:`, where the answer is one fresh GitHub run of the head on the current master
    and never a local check. `wait`: the CI is not decidable yet, or a transient merge delay is
    pending (`merge_delay_left` tells them apart); nothing is refused, counted or written, and
    the next round asks again. `refuse`: leave it,
    `reason` says why."""

    kind: Literal["merge", "run_checks", "ci_run", "wait", "refuse"]
    reason: MergeRefusal | None


# The section QA Performance's runs carry: its role label, closed in ADR-0008 (GH-318).
_QA_PERFORMANCE_SECTION = "QA Performance"


def perf_merge_facts(
    state: TaskState,
) -> tuple[bool, Literal["approved", "returned", "unverified"] | None, str | None]:
    """`(convened, verdict, head)` for `MergeFacts`, the only reader of them (GH-318,
    ADR-0060). `convened` is the plan's own `performance` being non-empty -- never the
    branch's stack. `verdict` and `head` are the latest QA Performance run's `perf_verdict`
    and `perf_head`; `None` for both when the task has no such run, or its latest one carries
    none. A task whose plan did not convene reads `(False, None, None)` whatever its runs say."""
    if not state.get("performance"):
        return (False, None, None)
    latest = None
    for run in state.get("runs", []):
        if run.get("section", run["role"]) == _QA_PERFORMANCE_SECTION:
            latest = run
    if latest is None:
        return (True, None, None)
    return (True, latest.get("perf_verdict"), latest.get("perf_head"))


def _drawing_rows(record: Mapping[str, object]) -> list[Mapping[str, object]] | None:
    """The rows of a `drawing_checks` record when it is a list of mappings that each carry a
    `str` verdict, else `None`: the record is malformed."""
    rows = record.get("rows")
    if not isinstance(rows, list):
        return None
    if not all(isinstance(row, Mapping) and isinstance(row.get("verdict"), str) for row in rows):
        return None
    return rows


@dataclass(frozen=True)
class DrawingRecordFacts:
    """What `drawing_merge_facts` reads off a `drawing_checks` record, for `MergeFacts`
    (`drawing_checked`, `drawing_head`, `drawing_open`, `drawing_empty`). `empty` is True only
    for a well-formed record with no row at all and a stored open of the `int` 0 (GH-1400):
    nothing a new head could depart from."""

    checked: bool
    head: str | None
    open: int
    empty: bool


def drawing_merge_facts(state: TaskState) -> DrawingRecordFacts:
    """The `DrawingRecordFacts` for `MergeFacts`, the only reader of the `drawing_checks` record
    (GH-766 part 5). `checked` is the record being present at all, so a present one never reads
    as absent, whatever it holds. `head` is the stored head when it is a `str`. `open` is the
    larger of the stored count (an `int` >= 0, else 1) and the rows still open by
    `drawing.row_is_open`, so a stored 0 over an unverified row is open; a `rows` that is not a
    list of mappings with a `str` verdict makes it at least 1. `empty` is a well-formed `rows`
    that is `[]` with a stored `open` that is the `int` 0 (GH-1400). Nothing but this function
    judges the record; no record reads `DrawingRecordFacts(False, None, 0, False)`."""
    if "drawing_checks" not in state:
        return DrawingRecordFacts(False, None, 0, False)
    record = state["drawing_checks"]
    if not isinstance(record, Mapping):
        return DrawingRecordFacts(True, None, 1, False)
    head = record.get("head")
    head_str = head if isinstance(head, str) else None
    stored = record.get("open")
    stored_open = stored if isinstance(stored, int) and not isinstance(stored, bool) else 1
    rows = _drawing_rows(record)
    if rows is None or stored_open < 0:
        return DrawingRecordFacts(True, head_str, max(stored_open, 1), False)
    counted = sum(
        1 for row in rows if drawing.row_is_open(str(row["verdict"]), row.get("settled") is True)
    )
    return DrawingRecordFacts(
        True, head_str, max(stored_open, counted), not rows and stored_open == 0
    )


_DRAWING_REF_MAX = 240
_DRAWING_UNREADABLE = "Drawing check record unreadable"


def drawing_body_lines(state: TaskState) -> list[str]:
    """One fixed line of the pull request body per open row of the `drawing_checks` record
    (GH-766 part 5): `Drawing not verified: <subject> <ref>` for an `unverified` row and
    `Drawing departure not settled: <subject> <ref>` for an open `departs` one, `ref` flattened
    to one line and cut at 240 characters. A malformed record is the single line `Drawing check
    record unreadable`; no record, none. A held pull request always says why."""
    if "drawing_checks" not in state:
        return []
    record = state["drawing_checks"]
    rows = _drawing_rows(record) if isinstance(record, Mapping) else None
    if rows is None:
        return [_DRAWING_UNREADABLE]
    lines: list[str] = []
    for row in rows:
        verdict = str(row["verdict"])
        if not drawing.row_is_open(verdict, row.get("settled") is True):
            continue
        head = "Drawing departure not settled:" if verdict == "departs" else "Drawing not verified:"
        ref = " ".join(str(row.get("ref", "")).split())[:_DRAWING_REF_MAX]
        subject = " ".join(str(row.get("subject", "")).split())
        lines.append(f"{head} {subject} {ref}".rstrip())
    return lines


def reviewed_unit(state: TaskState) -> Subtask | None:
    """The subtask whose approval stands for the whole task: the `integration` one when
    the plan had several, else the only one. `None` for several subtasks with no
    integration yet, or none at all."""
    subtasks = state.get("subtasks", {})
    if INTEGRATION in subtasks:
        return subtasks[INTEGRATION]
    if len(subtasks) == 1:
        return next(iter(subtasks.values()))
    return None


CI_DEFINITION_PREFIX = ".github/"


def guarded_path(path: str, task_id: str) -> bool:
    """Whether `path` is the system's own record and configuration (`.agentic/**`, but the
    task's own document, which every delivery writes), the standards or the workflows.
    Since GH-239 it no longer keeps a pull request from merging: the landing records the
    guarded change in the pull request body instead."""
    if path == f".agentic/tasks/{task_id}.md":
        return False
    return path.startswith((".agentic/", CI_DEFINITION_PREFIX)) or path == "CODING_STANDARDS.md"


def ci_untrusted(touched_paths: Sequence[str] | None) -> bool | None:
    """Whether the CI's verdict may be a product of the change itself: `None` when the
    paths are unknown, `True` when any is under `CI_DEFINITION_PREFIX`. Fail closed: only
    `False` lets a green CI decide a `merge`."""
    if touched_paths is None:
        return None
    return any(path.startswith(CI_DEFINITION_PREFIX) for path in touched_paths)


def ci_dispatched(record: FullChecksRecord | None, pr_head: str | None) -> bool:
    """Whether a recorded `full_checks` verdict of a dispatched run of the base's workflow
    stands for `pr_head` (GH-462): the record exists, passed, was judged by `ci_dispatch`, and
    names the same commit as the pull request head, both as whole ids. The only place the sha
    of a dispatched record is compared; a short id, another head or any other `ran_on` never
    stands."""
    if record is None or record["passed"] is not True or record.get("ran_on") != "ci_dispatch":
        return False
    return (
        full_commit_id(record["head"])
        and full_commit_id(pr_head)
        and same_commit(record["head"], pr_head)
    )


def ci_trusted(untrusted: bool | None, dispatched: bool | None) -> bool:
    """Whether a green CI may decide a `merge` (GH-462): its definition is not the change's
    own (`untrusted is False`), or a dispatched run of the base's workflow judged this head
    (`dispatched is True`). Anything unknown is not trusted."""
    return untrusted is False or dispatched is True


def drawing_settles(
    record: DrawingRecordFacts,
    close_docs: CloseDocs | None,
    head: str | None,
    screens_due: int | None,
) -> bool:
    """Whether the `drawing_checks` record `record` settles `head`: it holds a full head and
    nothing open, and it either covers the head (`head_reviewed`) or (GH-1400) it is empty and
    the head's own change owes no screen (`screens_due == 0`; `None` is unread and never
    settles). The one copy of these conditions (GH-1401): the merge gate (`_drawing_covers`) and
    the landing carry (`_carries`) both decide through it."""
    if not full_commit_id(record.head) or record.open != 0:
        return False
    if head_reviewed(record.head, close_docs, head):
        return True
    return record.empty and screens_due == 0


def drawing_carry_probe_wanted(
    record: DrawingRecordFacts, close_docs: CloseDocs | None, head: str | None
) -> bool:
    """Whether reading the screens a head owes could change `drawing_settles` (GH-1401): the
    answer differs between an unread count and a zero one. Derived from the predicate, so the
    two never disagree about when a read is worth its diff."""
    return drawing_settles(record, close_docs, head, None) != drawing_settles(
        record, close_docs, head, 0
    )


def _drawing_covers(facts: MergeFacts) -> bool:
    """Whether the `drawing_checks` record settles `facts.pr_head`, through `drawing_settles`."""
    record = DrawingRecordFacts(
        facts.drawing_checked, facts.drawing_head, facts.drawing_open, facts.drawing_empty
    )
    return drawing_settles(record, facts.close_docs, facts.pr_head, facts.drawing_screens_due)


def merge_transient_spent(facts: MergeFacts) -> bool:
    """Whether this head spent its `MERGE_TRANSIENT_MAX` transient merge failures."""
    return facts.merge_transient >= MERGE_TRANSIENT_MAX


def merge_delay_left(facts: MergeFacts) -> float | None:
    """The seconds left of the transient merge delay, or None when nothing is pending."""
    return _delay_left(facts.merge_transient, facts.merge_transient_since_s)


def recorded_delay_left(record: object, now: datetime) -> float | None:
    """`merge_delay_left` as a `merge_failures` record alone tells it, read for the record's own
    head, for a caller that has not read the pull request. A head that moved since can only make
    this longer than the decision's, never shorter."""
    head = record.get("head") if isinstance(record, Mapping) else None
    facts = merge_failure_facts(record, head, now)
    return _delay_left(facts["merge_transient"], facts["merge_transient_since_s"])


def _delay_left(transients: int, since_s: float | None) -> float | None:
    if since_s is None:
        return None
    left = transient_merge_delay(transients) - since_s
    return left if left > 0 else None


def auto_merge_decision(facts: MergeFacts) -> MergeDecision:
    """The one place the conditions of an automatic merge live (GH-178, ADR-0045); no
    adapter, CLI or poller re-derives any of them. Checked in this order and refused at the
    first that fails: `not_ready`, `thread_unread` (the flag is set), `open_escalation` (the fact
    is not `False`: `None` is never clear, GH-784), `pr_not_open`, `adr_number_taken`,
    `not_approved`, `head_not_reviewed`, `perf_unverified` (only when `perf_convened`),
    `drawing_unsettled` (only when `drawing_checked`), `criteria_unreadable`
    (`criteria_regressed is None`), `criteria_over_cap` (it is not empty), `open_findings_blocking`,
    `open_findings`, `eval_set_unreadable`, `eval_set`, `stacking.refusal` (only when `stack` is
    not `None`: `stack_parent_unmerged`, `stack_restack_due` or `stack_base_orphaned`, GH-855; a
    task that is not stacked is decided as it always was), `merge_conflict` (only when
    `conflicts is True`; unread or clean change nothing), `merge_failed` (either bound spent),
    a `wait` while a transient merge delay is pending (GH-1518), then, only when the
    product declares its CI or the plan requires checks (`ci_required`): `ci_unreadable`, a `wait`
    for a head that is not the reviewed one, `ci_failed` and
    `ci_missing` -- or, when GitHub reads the head as conflicting and no required check has a
    result (`ci_never_coming`), `ci_blocked_by_conflict` at once instead of the wait (GH-395),
    a green and fresh CI being the `merge` itself when it covers a name the stack
    declares (a green stale one, or one that covers only the plan's names -- `ci_plan_only` --
    goes on to the checks, GH-371);
    then `checks_failed` (only when the recorded checks cover this head on this master;
    otherwise the next check) and
    `attempts_exhausted`. A CI that cannot be decided yet is a `wait` until
    `ci.CI_WAIT_MAX_S` have passed since its anchor, a refusal after. `master_moved` is not
    here: the merge verb gives it, after its last fetch. A recorded pass covers the current
    master when the recorded `checks_master` is it (`masters_covered` None) or when
    `masters_covered` says every row's master is only behind by an inert gain (GH-353); a
    `False` is not covered even if `checks_master` is current, since a rerun stamps it with
    the newest master. The checks last: they are the costly
    fact, so nothing is run for a pull request that is refused anyway, and a run is asked
    for only when the recorded one does not cover this head on this master. `attempts`
    bounds those runs per head (`MERGE_ATTEMPTS_MAX`), here and nowhere else; `merge_failures`
    bounds the failed merge calls per head (`MERGE_CALLS_MAX`) and `merge_transient` the
    transient ones (`MERGE_TRANSIENT_MAX`), here and nowhere else, ahead of the checks so a
    spent head is not sent back to run them when master moves. The class
    of the last failure (`merge_failure`) is never read."""
    if facts.status != "ready_for_review":
        return MergeDecision("refuse", "not_ready")
    if facts.thread_unread:
        return MergeDecision("refuse", "thread_unread")
    if facts.open_escalation is not False:
        return MergeDecision("refuse", "open_escalation")
    if facts.pr_state != "OPEN":
        return MergeDecision("refuse", "pr_not_open")
    if facts.adr_collision is not None:
        return MergeDecision("refuse", "adr_number_taken")
    if not facts.reviewed_unit_approved:
        return MergeDecision("refuse", "not_approved")
    if not (
        full_commit_id(facts.pr_head)
        and head_reviewed(facts.reviewed_head, facts.close_docs, facts.pr_head)
    ):
        return MergeDecision("refuse", "head_not_reviewed")
    if facts.perf_convened and not (
        facts.perf_verdict == "approved"
        and full_commit_id(facts.perf_head)
        and same_commit(facts.perf_head, facts.pr_head)
    ):
        return MergeDecision("refuse", "perf_unverified")
    if facts.drawing_checked and not _drawing_covers(facts):
        return MergeDecision("refuse", "drawing_unsettled")
    if facts.criteria_regressed is None:
        return MergeDecision("refuse", "criteria_unreadable")
    if facts.criteria_regressed:
        return MergeDecision("refuse", "criteria_over_cap")
    if facts.open_blocking > 0:
        return MergeDecision("refuse", "open_findings_blocking")
    if (
        facts.open_important > 0 and not facts.important_pass_done and not facts.followups_filed
    ) or (facts.open_outside > 0 and not facts.followups_filed):
        return MergeDecision("refuse", "open_findings")
    if facts.in_eval_set is None:
        return MergeDecision("refuse", "eval_set_unreadable")
    if facts.in_eval_set:
        return MergeDecision("refuse", "eval_set")
    if facts.stack is not None and (stacked := stacking.refusal(facts.stack, facts.conflicts)):
        return MergeDecision("refuse", stacked)
    if facts.conflicts is True:
        return MergeDecision("refuse", "merge_conflict")
    if facts.merge_failures >= MERGE_CALLS_MAX or merge_transient_spent(facts):
        return MergeDecision("refuse", "merge_failed")
    if merge_delay_left(facts) is not None:
        return MergeDecision("wait", None)
    if facts.ci_required:
        gate = _ci_gate(facts)
        if gate is not None and gate.kind != "merge":
            return gate
        if (held := _deferral_gate(facts)) is not None:
            return held
        # A deferral no job covers (skipped, missing) is no CI verdict: the checks run here.
        if gate is not None and facts.deferral != "uncovered":
            return gate
    if declares_ci(facts):
        return _ci_run_decision(facts)
    covers = (
        facts.checks_passed is not None
        and facts.checks_head == facts.pr_head
        and facts.current_master is not None
        and _master_covered(facts)
    )
    if covers:
        if facts.checks_passed:
            return MergeDecision("merge", None)
        return MergeDecision("refuse", "checks_failed")
    if facts.attempts >= MERGE_ATTEMPTS_MAX:
        return MergeDecision("refuse", "attempts_exhausted")
    return MergeDecision("run_checks", None)


def declares_ci(facts: MergeFacts) -> bool:
    """Whether the stack declares `ci:` (GH-463): a required name the plan did not add. Such a
    product never runs its suite locally at merge; the plan's names alone do not make it one."""
    return bool(set(facts.ci_required) - set(facts.ci_plan_only))


def _ci_run_decision(facts: MergeFacts) -> MergeDecision:
    """What replaces `run_checks` for a product that declares `ci:` (GH-463), in this order:
    `merge` when a GitHub pass covers the head on the current master (#353,
    `merge_ci.masters_covered_ci`) and is trusted; `ci_untrusted_no_dispatch` at once for a head
    that touches the CI's definition when the stack has no `ci_dispatch`; `ci_stale_exhausted`
    once its bound is spent; `ci_run` while the head's `no_verdict` pair of the current master
    can still be reread (`merge_ci.rereadable`, until a terminal reread spends it);
    `ci_no_verdict` once its bound is spent; else `ci_run`, one fresh GitHub run. Both `ci_run`
    answers are `merge` for a member a green landing batch covers (`batch_covered`, GH-1481,
    ADR-0121), unless its trust is not known to hold (`ci_untrusted` not `False`) or its plan
    requires names of its own (`ci_plan_only`), which the batch run does not vouch for."""
    if facts.ci_covered is True and _covered_trusted(facts):
        return MergeDecision("merge", None)
    if facts.ci_untrusted is True and not facts.ci_dispatch_declared:
        return MergeDecision("refuse", "ci_untrusted_no_dispatch")
    batched = facts.batch_covered and batch_may_cover(facts)
    run = MergeDecision("merge" if batched else "ci_run", None)
    counts = merge_ci.pair_counts(facts.merge_ci, facts.pr_head)
    if counts.stale >= ci.CI_STALE_PAIRS_MAX:
        return MergeDecision("refuse", "ci_stale_exhausted")
    if merge_ci.rereadable(facts.merge_ci, facts.pr_head, facts.current_master) is not None:
        return run
    if counts.no_verdict >= ci.CI_NO_VERDICT_PAIRS_MAX:
        return MergeDecision("refuse", "ci_no_verdict")
    return run


def batch_may_cover(facts: MergeFacts) -> bool:
    """Whether a green landing batch run may stand in for this member's own CI (GH-1481,
    ADR-0121): its trust is known to hold and its plan requires no name of its own."""
    return facts.ci_untrusted is False and not facts.ci_plan_only


def _covered_trusted(facts: MergeFacts) -> bool:
    """Whether a covering GitHub pass may decide a `merge` (invariant 6 of GH-463): the head does
    not touch the CI's definition (`ci_untrusted is False`), or the pass is a dispatched run of
    the base's workflow -- the `full_checks` one (`ci_dispatched`) or the latest fresh pair's,
    which counts only once it ended `green`: a dispatched pair master overtook (`stale`) or that
    gave no verdict vouches for nothing."""
    latest = merge_ci.latest(facts.merge_ci, facts.pr_head)
    return ci_trusted(facts.ci_untrusted, facts.ci_dispatched) or (
        latest is not None and latest["mode"] == "dispatch" and latest.get("outcome") == "green"
    )


def _master_covered(facts: MergeFacts) -> bool:
    """The master conjunct of a recorded pass covering the head: the verb's reading of the
    rows' masters when it made one, else the record's own `master` against the current one."""
    if facts.masters_covered is None:
        return facts.checks_master == facts.current_master
    return facts.masters_covered


def merge_conflicts_from(
    pull_request: PullRequest | None,
    pr_head: str | None,
    current_master: str | None,
    probe: bool | None,
    *,
    recorded: bool,
) -> bool | None:
    """The only place a conflict becomes `MergeFacts.conflicts` (GH-326, GH-492), from three
    readings, in this order. GitHub's `CONFLICTING` counts, `True` whatever the probe says,
    only when it was read on the head (`head_oid`) and on the base tip (`base_oid`) this
    decision is made on (`pr_head`, `current_master`). Then `recorded`: git itself found a
    conflict on this exact head and master (`merge_conflict.applies`, decided by the caller),
    which is `True` over `MERGEABLE` and over `UNKNOWN`. Anything else -- `MERGEABLE`,
    `UNKNOWN` (still computing: read again on the next poll), no reading, a stale head, a
    different or absent base tip -- is the `probe`'s value, unchanged: `UNKNOWN` is unread,
    never clean. `recorded` has no default, so every caller states what it passes."""
    if (
        pull_request is not None
        and pull_request.mergeable == "CONFLICTING"
        and same_commit(pull_request.head_oid, pr_head)
        and same_commit(pull_request.base_oid, current_master)
    ):
        return True
    if recorded:
        return True
    return probe


def github_conflicting(pull_request: PullRequest | None, pr_head: str | None) -> bool:
    """Whether GitHub reads the pull request as `CONFLICTING` on `pr_head`, whatever base it
    was read against (GH-395). The only other reader of `mergeable` besides
    `merge_conflicts_from`: GitHub runs no `pull_request` workflow on such a head, so it is
    the fact that explains a required check that never reports. It is not a definite
    conflict with the current master; a base read behind it still gets the probe's word."""
    return (
        pull_request is not None
        and pull_request.mergeable == "CONFLICTING"
        and same_commit(pull_request.head_oid, pr_head)
    )


def ci_never_coming(facts: MergeFacts) -> bool:
    """Whether the CI will never report on this head (GH-395): its report was read, is of the
    head being decided (full sha, `same_commit`), none of the required names has any result
    (all of them are in `CiVerdict.missing`), and GitHub reads the head as conflicting, so it
    runs no CI on it. Anything else -- unreadable, another head, a red or a partly reported
    CI, no required name -- is not decided here."""
    verdict = facts.ci_verdict
    return (
        facts.github_conflicting
        and bool(facts.ci_required)
        and facts.ci_unreadable is None
        and verdict is not None
        and full_commit_id(facts.ci_head)
        and same_commit(facts.ci_head, facts.pr_head)
        and set(facts.ci_required) <= set(verdict.missing)
    )


def conflict_probe_wanted(facts: MergeFacts) -> bool:
    """Whether the conflict probe is worth running for `facts`: the only answer to that
    question, derived from the order of `auto_merge_decision` and never from a list of
    refusals. It is worth it exactly when a definite conflict would be the decision, that is,
    when no refusal ahead of the conflict already rules the pull request out."""
    return auto_merge_decision(replace(facts, conflicts=True)) == MergeDecision(
        "refuse", "merge_conflict"
    )


def drawing_probe_wanted(facts: MergeFacts) -> bool:
    """Whether the screens-due read is worth running for `facts` (GH-1400): the only answer to
    that question, derived from the order of `auto_merge_decision`. It is worth it exactly when
    not knowing is `drawing_unsettled` and a 0 would not be, that is, an empty record that does
    not cover the head and no refusal ahead of the drawing one."""
    unread = auto_merge_decision(replace(facts, drawing_screens_due=None))
    clean = auto_merge_decision(replace(facts, drawing_screens_due=0))
    return unread == MergeDecision("refuse", "drawing_unsettled") and clean != unread


def criteria_probe_wanted(facts: MergeFacts) -> bool:
    """Whether the criteria read is worth running for `facts` (GH-334): the only answer to
    that question, derived from the order of `auto_merge_decision`. It is worth it exactly
    when a regression would be the decision, that is, when no refusal ahead of
    `criteria_over_cap` already rules the pull request out."""
    return auto_merge_decision(replace(facts, criteria_regressed=("x",))) == MergeDecision(
        "refuse", "criteria_over_cap"
    )


def stack_probe_wanted(facts: MergeFacts) -> bool:
    """Whether reading the stacking facts is worth it for `facts` (GH-855): the only answer to
    that question, derived from the order of `auto_merge_decision`. It is worth it exactly when
    a parent that is not known to have landed would be the decision, that is, when no refusal
    ahead of the stacking check already rules the pull request out. The placeholder holds a
    record and no other fact, so it never says a thing the reads would."""
    return auto_merge_decision(replace(facts, stack=stacking.unread_facts())) == MergeDecision(
        "refuse", "stack_parent_unmerged"
    )


def gain_probe_wanted(facts: MergeFacts) -> bool:
    """Whether reading what master gained is worth it for `facts` (GH-353): the only answer
    to that question, derived from the order of `auto_merge_decision`. It is worth it
    exactly when a covered verdict would change the decision, that is, when no refusal ahead
    of the checks and no CI that merges already settles the pull request, and the recorded
    pass or the attempts left leave it open."""
    return auto_merge_decision(
        replace(facts, masters_covered=True, ci_covered=True)
    ) != auto_merge_decision(replace(facts, masters_covered=False, ci_covered=False))


def adr_probe_wanted(facts: MergeFacts) -> bool:
    """Whether the ADR-collision read is worth running for `facts` (GH-262): the only answer
    to that question, derived from the order of `auto_merge_decision` and never from a list
    of refusals. It is worth it exactly when a collision would be the decision, that is,
    when no refusal ahead of `adr_number_taken` already rules the pull request out. The
    order is the decision's own, so a collision on an unapproved head is still read."""
    taken = adr_numbers.Renaming((("docs/adr/0000-x.md", "docs/adr/0001-x.md"),), {})
    return auto_merge_decision(replace(facts, adr_collision=taken)) == MergeDecision(
        "refuse", "adr_number_taken"
    )


def deferral_state(states: Sequence[ci.CoveringState]) -> ci.CoveringState:
    """The one state of the jobs that cover a record's deferred checks (GH-453): `red` if any
    is, else `pending`, else `uncovered`, else `covered`. An empty list is `uncovered`: a
    deferral nobody can name a job for covers nothing."""
    if "red" in states:
        return "red"
    if "pending" in states:
        return "pending"
    if "uncovered" in states or not states:
        return "uncovered"
    return "covered"


def _deferral_gate(facts: MergeFacts) -> MergeDecision | None:
    """What a deferral says to the merge (GH-453): a red covering job is a red CI check, a
    pending one waits as the CI wait does (never a local run); covered and uncovered decide
    nothing here."""
    if facts.deferral == "red":
        return MergeDecision("refuse", "ci_failed")
    if facts.deferral == "pending":
        spent = facts.ci_waited_s is not None and facts.ci_waited_s >= ci.CI_WAIT_MAX_S
        return MergeDecision("refuse", "ci_missing") if spent else MergeDecision("wait", None)
    return None


def _ci_confirmed(facts: MergeFacts) -> bool:
    """Whether the wait has run long enough for `ci.unreported` to be believed (GH-485): two
    polls into it, so the same complete answer was given twice. No anchor is not confirmed."""
    return facts.ci_waited_s is not None and facts.ci_waited_s >= 2 * ci.CI_POLL_S


def _ci_gate(facts: MergeFacts) -> MergeDecision | None:
    """The CI's part of `auto_merge_decision`: `None` means a green CI that is not fresh,
    which goes on to the local checks, as does any green CI whose definition is untrusted and
    any green CI that covers only names the plan required (`ci_plan_only`): those are a
    necessary condition of a merge, never a sufficient one (GH-371)."""
    spent = facts.ci_waited_s is not None and facts.ci_waited_s >= ci.CI_WAIT_MAX_S
    if facts.ci_unreadable is not None:
        return MergeDecision("refuse", "ci_unreadable") if spent else MergeDecision("wait", None)
    verdict = facts.ci_verdict
    fresh_run = (
        merge_ci.latest(facts.merge_ci, facts.pr_head) if facts.ci_subject == "tested" else None
    )
    if facts.ci_subject == "tested":
        about_head = merge_ci.run_belongs(fresh_run, facts.pr_head, facts.ci_head)
    else:
        about_head = full_commit_id(facts.ci_head) and same_commit(facts.ci_head, facts.pr_head)
    if verdict is None or not about_head:
        return MergeDecision("wait", None)
    if verdict.state == "red":
        return MergeDecision("refuse", "ci_failed")
    if verdict.state == "pending":
        if ci_never_coming(facts):
            return MergeDecision("refuse", "ci_blocked_by_conflict")
        if facts.ci_unreported and _ci_confirmed(facts):
            return MergeDecision("refuse", "ci_unknown_names")
        return MergeDecision("refuse", "ci_missing") if spent else MergeDecision("wait", None)
    declared = set(facts.ci_required) - set(facts.ci_plan_only)
    if facts.ci_subject == "tested":
        # A fresh run stands by `merge_ci.run_stands`, and is trusted when the base's workflow
        # judged it or the head does not touch the CI's definition.
        stands = merge_ci.run_stands(
            fresh_run, facts.pr_head, facts.current_master, facts.ci_run_inert, ran=facts.ci_head
        )
        trusted = (fresh_run is not None and fresh_run["mode"] == "dispatch") or (
            facts.ci_untrusted is False
        )
        if declared and stands and trusted:
            return MergeDecision("merge", None)
        return None
    if declared and facts.ci_fresh is True and ci_trusted(facts.ci_untrusted, facts.ci_dispatched):
        return MergeDecision("merge", None)
    return None


def pr_abandoned(state: str | None) -> bool:
    """The merge-candidacy predicate: whether a pull request read as `state` was closed
    unmerged, which is the one state `gather_merges` stops reporting a task on. It decides
    only that, never whether a task is closed: `agentic close` and the poller's close
    sweep keep their own reads of the pull request. `None` (unreadable) is not abandoned."""
    return state == "CLOSED"


# Entrega con una rama remota que divergió (ADR-0011, addendum GH-204): the one place that
# decides whether delivery may replace what `origin` holds under the task branch. The
# facts -- the remote tip, whether HEAD or one of the task's own archives contains it, the
# pull requests on the branch -- are gathered by `deliver`, once and in that order; this
# only reads them.

PushRefusal = Literal["open_pull_request", "merged_pull_request", "unowned_divergence"]


class _BranchPullRequest(Protocol):
    """What `push_plan` reads of a pull request on the task branch: the application's
    `BranchPullRequest` satisfies it, so the domain imports nothing of it."""

    @property
    def number(self) -> int: ...

    @property
    def state(self) -> str: ...


@dataclass(frozen=True)
class PushPlan:
    """`kind` is what delivery does with the push. `old_sha` is the remote tip the plan
    was made against (`None` when `origin` has no such branch): it is the lease of a
    `replace` and, on a `refuse`, the sha the reason names; no other kind uses it."""

    kind: Literal["push", "replace", "refuse"]
    old_sha: str | None = None
    reason: PushRefusal | None = None


def push_plan(
    remote_tip: str | None,
    remote_in_head: bool,
    prs: Sequence[_BranchPullRequest],
    remote_in_own_archive: bool,
) -> PushPlan:
    """A remote branch that is absent, or that HEAD already contains, is a plain push. A
    diverged one is replaced only when it is certainly the system's own to replace: every
    pull request that was ever on it was closed unmerged, or there is none and the tip is
    in one of this task's own archives. An open or a merged pull request forbids a replace
    in every case."""
    if remote_tip is None or remote_in_head:
        return PushPlan("push", remote_tip)
    if any(pr.state == "OPEN" for pr in prs):
        return PushPlan("refuse", remote_tip, "open_pull_request")
    if any(pr.state == "MERGED" for pr in prs):
        return PushPlan("refuse", remote_tip, "merged_pull_request")
    if prs or remote_in_own_archive:
        return PushPlan("replace", remote_tip)
    return PushPlan("refuse", remote_tip, "unowned_divergence")


def replace_record(recorded: str | None, plan: PushPlan, recorded_in_remote: bool) -> str | None:
    """The `replaced_remote_tip` the task document holds from here on. A `replace` records
    its own sha. A `push` keeps the recorded one only when the remote does not contain it
    (`recorded_in_remote` False): that remote is the one our replace pushed, so the replace
    landed and a later step failed. Anything else -- a lost lease whose remote still is the
    old sha, a refusal -- clears it."""
    if plan.kind == "replace":
        return plan.old_sha
    if plan.kind == "push" and recorded and not recorded_in_remote:
        return recorded
    return None


def _numbers(prs: Sequence[_BranchPullRequest], state: str | None = None) -> str:
    return ", ".join(f"#{pr.number}" for pr in prs if state is None or pr.state == state)


def push_refused_reason(plan: PushPlan, prs: Sequence[_BranchPullRequest], branch: str) -> str:
    """Why delivery did not push, for the escalation: the branch, the remote sha it
    observed and the pull requests that decided it."""
    where = f"remote `{branch}` is at `{plan.old_sha}` and has diverged from the task branch"
    match plan.reason:
        case "open_pull_request":
            return (
                f"{where}; open pull request {_numbers(prs, 'OPEN')} is on it, so it is "
                f"never overwritten. Resolve that pull request, then resume to deliver again"
            )
        case "merged_pull_request":
            return (
                f"{where}; pull request {_numbers(prs, 'MERGED')} on it was merged, so it is "
                f"never overwritten. Decide what the remote branch should hold, then resume"
            )
        case _:
            return (
                f"{where}, with no pull request on it and not in any archive of this task, "
                f"so it is somebody else's work and is never overwritten. Decide what the "
                f"remote branch should hold, then resume"
            )


def replaced_note(sha: str, prs: Sequence[_BranchPullRequest], branch: str) -> str:
    """The line that makes a replace recoverable: the PR body's preface, the delivery
    comment and the escalation after it all carry it."""
    seen = ""
    if prs:
        label = "closed PR" if len(prs) == 1 else "closed PRs"
        seen = f"{label} {_numbers(prs)}; "
    return (
        f"Replaced remote `{branch}` at `{sha}` ({seen}recover with "
        f"`git push origin {sha}:refs/heads/recovered/{branch}`)"
    )


# The estimate (ADR-0054): the thresholds a plan must fit under before it builds, and the
# factor of the safety cap. They live here and nowhere else; every other module asks
# `estimate_fits` or `estimate_cap` and never repeats a number.
SPLIT_COST_USD = 150
ESTIMATE_CAP_FACTOR = 2
# How many levels a split may go (GH-592): a task splits into parts (depth 1) and a part that
# is still over the budget splits again (depth 2). A part at this depth does not split: its
# oversized plan goes to the human with the plan kept.
MAX_SPLIT_DEPTH = 2


def estimate_fits(
    cost_usd: float,
    files: int,
    reference_usd: float | None,
    size: PlanSize | None = None,
    ratio: size_budget.Ratio = UNPROVEN_RATIO,
) -> bool:
    """Whether a plan's estimate is small enough to build as one task. It decides on the
    larger of the declared cost and the history's reference (the p90 of the bucket, when
    the bucket has one), never on the declared cost alone: the same model estimates and
    plans, so the estimate cannot be its own judge. That cost line is the secondary check;
    with a declared `size` the primary one is the size budget, the hand-written figures
    judged times the floor `ratio` (`size_budget.judged`). A plan with no size, written
    before the size fields, is judged as it always was: the cost line and `files` against
    the legacy file limit."""
    cost = cost_usd if reference_usd is None else max(cost_usd, reference_usd)
    if cost > SPLIT_COST_USD:
        return False
    if size is None:
        return size_budget.legacy_fits(files)
    return size_budget.fits(size_budget.judged(size, ratio))


# The marker every issue the partition opens carries (ADR-0054): an HTML comment, invisible
# once rendered, that names the task, the part and the depth of the part (GH-592). It is what
# a retry looks for among the open issues before opening one, and what tells a task it is
# itself a part. The depth is optional: a marker written before it reads as depth 1.
_SPLIT_MARKER = re.compile(r"<!-- agentic-split: (\S+) part (\d+)(?: depth (\d+))? -->")


def split_marker(task_id: str, part: int, depth: int) -> str:
    """The marker of part `part` (1 is the first) of task `task_id`'s partition, which sits
    at depth `depth` (1 for a part of a task that is not a part, 2 for a part of a part)."""
    return f"<!-- agentic-split: {task_id} part {part} depth {depth} -->"


def split_part_of(body: str) -> tuple[str, int, int] | None:
    """The `(task id, part, depth)` the body's marker names, or `None` when it has none: a
    body with a marker is a part of a partition. A marker with no depth, written before
    parts could split again, is at depth 1."""
    match = _SPLIT_MARKER.search(body)
    if match is None:
        return None
    return match.group(1), int(match.group(2)), int(match.group(3) or 1)


def split_marker_ids(body: str) -> tuple[str, ...]:
    """The task id of every `agentic-split` marker the body carries, in order. The stacking
    judgement (GH-858) needs exactly one, so a body that holds two reads as ambiguous."""
    return tuple(found.group(1) for found in _SPLIT_MARKER.finditer(body))


# How a part is sliced (GH-592): the rules every slice of a split answers to. No number of the
# size budget is repeated here; the budget is `size_budget.budget_text`.
SLICING_RULES = (
    "Slice vertically: every part is independently mergeable and master stays green and "
    "shippable after each one. User-visible behaviour that is not finished stays unreachable "
    "until its last part (out of the navigation, or behind a flag), and each part's `guard` "
    "says how. A migration that converts or moves existing data is a part of its own, "
    "`kind: migration`, idempotent or after a part that writes both shapes (dual-write); "
    "readers switch after it and the removal of the old shape comes later. A part depends on "
    "another only for code that part creates, and with a single part no other depends on, that "
    "part's pull request closes the parent's issue."
)


def split_part_text(part_of: tuple[str, int, int] | None) -> str:
    """What the planning Tech Lead is told about its task being a part of a partition
    (ADR-0054, GH-592): empty for a task that is not one. A part at depth 1 that is over the
    size budget writes `parts` like any task; at the depth cap (`MAX_SPLIT_DEPTH`) it writes
    subtasks only and the system asks the human if they are still over the budget. The
    budget itself is rendered elsewhere (`size_budget.budget_text`), never repeated here."""
    if part_of is None:
        return ""
    task_id, part, depth = part_of
    head = f"This task is part {part} of task {task_id}, at split depth {depth}. "
    if depth < MAX_SPLIT_DEPTH:
        return (
            f"{head}If it does not fit the size budget, write `parts` as a task does: a part "
            f"splits again, up to depth {MAX_SPLIT_DEPTH}. Otherwise write subtasks. In both "
            "cases estimate honestly; do not shrink the estimate or inflate it to pick a path. "
            f"{SLICING_RULES}"
        )
    return (
        f"{head}This is the deepest a split goes: write subtasks only and never `parts`. If "
        "your subtasks do not fit the size budget, write them anyway and the system asks the "
        "human what to cut. In either case estimate honestly; do not shrink the estimate or "
        "inflate it to pick a path."
    )


def plan_shape_text(plan_shape: str) -> str:
    """What the planning Tech Lead is told about the `plan_shape` arm (GH-471): empty under
    `free`, so the prompt renders byte for byte as it did before the arm; under `single`,
    the one rule the plan check enforces (`schemas.PLAN_SHAPE_REFUSAL`). A plan that does
    not fit one task is still split into parts, never into several subtasks."""
    if plan_shape == DEFAULT_PLAN_SHAPE:
        return ""
    return (
        "This task is planned in a single shape: write exactly one subtask, with an empty "
        "`integration`. Put the whole work in that one brief, in dependency order. A plan "
        "that does not fit one task is still split into `parts`.\n"
    )


# The Tech Lead prompts' instructions to split an over-the-line plan into `parts`, kept
# here as the wording of a task that is not a part, so a part never reads them: a part
# is never split again (ADR-0054). Each is the exact text the prompt carried before it
# became a placeholder, so a task that is not a part renders it byte for byte.
_PARTS_REMEDY = (
    "as one task: write it as `parts` (see `### Parts`) instead of subtasks. Do not shrink the\n"
    "   estimate to make it fit; a plan that fits and carries `parts` is refused too."
)
# Where tracker work goes when a plan has parts (GH-350), the one text that states it: both
# Tech Lead prompts render it and the validator's refusal of `subtasks` next to `parts`
# appends it, so the three never drift. A multi-line passage, indented like the prompt line
# its placeholder sits on.
TRACKER_WITH_PARTS = (
    "A plan with parts carries no `tracker_items`. The system itself re-points to the last\n"
    "   part every open issue whose body has a line, outside a code fence, saying\n"
    "   `Blocked by: #<this issue>`, so do not write those items. A part's own tracker work\n"
    "   goes in that part's body."
)
_PARTS_STEP = (
    "8. `### Parts`, only when the estimate does not fit: at least two parts, each a small\n"
    "   task of its own that lands and shows in the product by itself. Parts preferably run at\n"
    "   the same time. Each part has a `title`, a `body` (its whole description: the person who\n"
    "   builds it has not seen this plan) and `depends_on`, the numbers of earlier parts (1 is\n"
    "   the first) whose code it needs: it calls, imports, extends or migrates something that\n"
    "   part creates. Ordering for neatness, a shared document or 'reads better in sequence' is\n"
    "   not a dependency. Every edge carries its reason in `depends_on_reasons`, one line per\n"
    "   entry in the same order, naming what the other part creates. Files that independent\n"
    "   parts both touch go in `overlap_risk`, one line naming them, never as an edge: the\n"
    "   landing queue handles conflicts between independent pull requests. Leave it empty\n"
    "   otherwise. A migration always has its edge, with a reason. A part's `guard`, with no\n"
    "   edges, must hold if the part lands alone, in any order among its siblings; a guard that\n"
    "   waits for a sibling is an edge with a reason.\n"
    "   Write no subtasks then, and `### Subtasks` is not needed. A part that is still over the\n"
    "   size budget splits again. If the section `## Human` says to narrow this task, plan the\n"
    "   narrower task. Work that lands after the merge (a post-merge workflow, a bot\n"
    "   commit) is still a subtask of this task, never a part."
)
_PARTS_FIELD = (
    "- `parts`: one entry per part with `title`, `body`, `depends_on` (only for code the part\n"
    "  needs from an earlier one), `depends_on_reasons` (one line per edge) and `overlap_risk`\n"
    "  (files an independent part also touches, or empty), ONLY when the estimate does not\n"
    "  fit; then `subtasks` is empty. Empty when the plan fits."
)


def _at_depth_cap(part_of: tuple[str, int, int] | None) -> bool:
    return part_of is not None and part_of[2] >= MAX_SPLIT_DEPTH


def part_size_ratio(
    history: cost_history.History, part_of: tuple[str, int, int] | None
) -> size_budget.Ratio:
    """The ratio the declared size of a task is judged at, from its own marker (`part_of`):
    `size_budget.NO_MARGIN` for a part at the depth cap, which has no split left, and the
    history's (`cost_history.size_ratio`) for everything else."""
    if _at_depth_cap(part_of):
        return size_budget.NO_MARGIN
    return cost_history.size_ratio(history)


def part_fit(
    data: dict[str, Any],
    history: cost_history.History,
    part_of: tuple[str, int, int] | None,
) -> FitDecision:
    """Whether a delivered plan fits, at the ratio its task is judged at (`part_size_ratio`)."""
    return plan_fits(data, history, size_ratio=part_size_ratio(history, part_of))


def parts_remedy_text(part_of: tuple[str, int, int] | None) -> str:
    """The end of the prompt's sentence on a plan over the size limit: to write `parts`,
    except for a part at the depth cap, which writes its subtasks anyway."""
    if not _at_depth_cap(part_of):
        return _PARTS_REMEDY
    return (
        "without the human's decision: write your subtasks anyway and do not shrink the\n"
        "   estimate to make it fit; the system asks the human what to cut."
    )


def parts_step_text(part_of: tuple[str, int, int] | None) -> str:
    """The prompt's step on writing `### Parts`: empty for a part at the depth cap."""
    return "" if _at_depth_cap(part_of) else _PARTS_STEP


def parts_field_text(part_of: tuple[str, int, int] | None) -> str:
    """The prompt's line on the `parts` output field: for a part at the depth cap, that it
    stays empty."""
    if not _at_depth_cap(part_of):
        return _PARTS_FIELD
    return "- `parts`: always empty, because this task is at the deepest level a split goes."


def last_part_numbers(parts: Sequence[PartRecord]) -> list[int]:
    """The parts no other part depends on (1 is the first), in order: where an issue that
    waited on the whole task has to wait instead, so it starts when the split is done."""
    needed = {dep for part in parts for dep in part["depends_on"]}
    return [n for n in range(1, len(parts) + 1) if n not in needed]


def tracker_hash(items: Sequence[str]) -> str:
    """The first twelve hex digits of the sha256 of the stripped items joined by newlines:
    what tells one checklist from another (GH-336)."""
    return tracker_items.digest(items)


def tracker_marker(task_id: str, items: Sequence[str]) -> str:
    """The marker the checklist comment ends with: an HTML comment naming the task and the
    hash of the items, so "already posted" is never decided from the task id alone."""
    return f"<!-- agentic-tracker: {task_id} {tracker_hash(items)} -->"


def tracker_posted(raw: object) -> TrackerPosted | None:
    """The `tracker_checklist_posted` record, or `None` for "nothing posted yet" (GH-342).

    The graph channel is a reducer one, so it starts at `TrackerPosted()` == `{}` for every
    task, and a document from before GH-336 has no key at all: neither is a record. Only a
    dict whose `at` and `hash` are both strings is one. Stricter than `estimate_in_force`
    on purpose: truthiness lets a partial record through, and the caller then subscripts
    `["hash"]` on it. This is the one reader; no code subscripts the raw value."""
    if not isinstance(raw, dict):
        return None
    at, hash_ = raw.get("at"), raw.get("hash")
    if isinstance(at, str) and isinstance(hash_, str):
        return {"at": at, "hash": hash_}
    return None


TRACKER_FAILURE_ITEMS = 20
TRACKER_FAILURE_ITEM_CHARS = 200


def tracker_failure_block(items: Sequence[object], exc_class: str, relative: str) -> str:
    """The bounded list a delivery carries when the checklist comment could not be
    confirmed (GH-342, ADR-0062 addendum); `''` when no item has text.

    Total over any item value: each is coerced with `str()`, its whitespace collapsed so a
    line stays a line, empty ones skipped; at most `TRACKER_FAILURE_ITEMS` items of
    `TRACKER_FAILURE_ITEM_CHARS` characters, then a pointer to the task document. It names
    the exception class only, and carries nothing that could pass for the checklist
    comment: the `agentic-tracker:` marker text is defused in the items."""
    texts = [" ".join(str(item).split()) for item in items]
    texts = [_MARKER_TEXT.sub("agentic-tracker :", text) for text in texts if text]
    if not texts:
        return ""
    lines = [
        f"- [ ] {_cut(text, TRACKER_FAILURE_ITEM_CHARS)}" for text in texts[:TRACKER_FAILURE_ITEMS]
    ]
    block = (
        f"The tracker checklist comment could not be confirmed (`{exc_class}`); if it is not "
        "on the issue, this is your list:\n\n" + "\n".join(lines)
    )
    omitted = len(texts) - TRACKER_FAILURE_ITEMS
    if omitted > 0:
        block += f"\n\nand {omitted} more, in the task document at `{relative}`"
    return block


def owner_rules_block(items: Sequence[OwnerRuleElsewhere]) -> str:
    """The bounded checklist of owner rules the `owner_rules` step could not write (GH-431),
    for the ready comment: one checkbox per rule, the same bounds as the tracker-work list
    (ADR-0062); `''` when there is none."""
    texts = [
        f"Owner's rule not written ({item['cls']}): {' '.join(item['rule'].split())}"
        for item in items
    ]
    texts = [_MARKER_TEXT.sub("agentic-tracker :", text) for text in texts]
    lines = [f"- [ ] {_cut(t, TRACKER_FAILURE_ITEM_CHARS)}" for t in texts[:TRACKER_FAILURE_ITEMS]]
    if not lines:
        return ""
    block = "Owner rules the system could not write in this repo; they are yours:\n\n" + "\n".join(
        lines
    )
    if (omitted := len(texts) - TRACKER_FAILURE_ITEMS) > 0:
        block += f"\n\nand {omitted} more, in the task document"
    return block


_MARKER_TEXT = re.compile(r"agentic-tracker:", re.IGNORECASE)


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def estimate_cap(cost_usd: float) -> float:
    """The task's safety cap for an estimate in force: a multiple of it."""
    return cost_usd * ESTIMATE_CAP_FACTOR


def estimate_in_force(state: Mapping[str, Any]) -> float | None:
    """The cost estimate that governs the task now: the last revision a human decided
    on, else the plan's own estimate, else `None` -- a document from before estimates
    existed has none, which is "no estimate" and never zero."""
    revisions = state.get("estimate_revisions")
    if revisions:
        return float(revisions[-1]["cost_usd"])
    estimate = state.get("estimate")
    if estimate:
        return float(estimate["cost_usd"])
    return None


def estimate_cap_reached(spent_usd: float, state: Mapping[str, Any]) -> bool:
    """Whether what the task spent reached the safety cap of its estimate in force, its
    shadow reviews' cost left out (`cost_without_shadow`). A task with no estimate (a
    document from before them) has no such cap: it never stops here."""
    estimate = estimate_in_force(state)
    return estimate is not None and cost_without_shadow(spent_usd, state) >= estimate_cap(estimate)


def estimate_to_cover(spent_usd: float) -> float:
    """The estimate a task must be given to go on after spending `spent_usd`: anything
    above it has a safety cap beyond what was spent."""
    return spent_usd / ESTIMATE_CAP_FACTOR


def unfinished_subtasks(state: Mapping[str, Any]) -> list[str]:
    """The subtasks not approved yet: what is left to build and review."""
    subtasks = state.get("subtasks") or {}
    return [sid for sid, sub in subtasks.items() if sub.get("status") != "approved"]


def reestimate(state: Mapping[str, Any], history_median: float | None) -> float:
    """The estimate a task stopped at its estimate cap proposes: what it spent plus its
    unfinished subtasks, each at the mean cost of this task's approved ones (a subtask's
    cost is its Developer and review runs). With no approved subtask, the median of the
    history's bucket; with neither, twice what was spent."""
    spent = float(state.get("cost_usd", 0.0))
    subtasks = state.get("subtasks") or {}
    approved = [sid for sid, sub in subtasks.items() if sub.get("status") == "approved"]
    left = len(unfinished_subtasks(state))
    runs = state.get("runs") or []

    def cost_of(sid: str) -> float:
        sections = (developer_section(sid), review_section(sid))
        return float(sum(run["cost_usd"] for run in runs if run.get("section") in sections))

    if approved:
        each = sum(cost_of(sid) for sid in approved) / len(approved)
    elif history_median is not None:
        each = history_median
    else:
        return spent * 2
    return spent + left * each


def estimate_cap_reached_reason(
    role_name: str, spent_usd: float, cap_usd: float, left: int, proposed_usd: float
) -> str:
    """The escalation text of the estimate cap. Its own phrase, never `cap_reached`'s: the
    flat task cap (ADR-0004) keeps its text and the comment that raises it."""
    return (
        f"{role_name} stopped by the estimate cap: {spent_usd:.2f} of {cap_usd:.2f} USD spent, "
        f"{left} subtask(s) left, proposed estimate {proposed_usd:.2f} USD"
    )


def delivered_files(changed_files: int) -> dict[str, int]:
    """The patch that records how many files the pull request changed, the actual the
    estimate is compared with. The only place that names the key."""
    return {"actual_files": changed_files}


# GH-344 blocker-resolution: a closed task that landed through slices resolves a blocker
# with no merge commit of its own, and a stalled queue says which closed issues stall it.
# `poll` judges each blocker (git and `gh` are its I/O) and hands the verdicts here.

BlockerReason = Literal["no_merge_recorded", "merge_not_in_upstream", "slices_not_in_upstream"]

# How one blocker stands (`poll._blocker_verdict`): `resolved`, `open`, a doubt (`unknown`),
# or a closed issue the system cannot rest a resolution on.
BlockerVerdict = Literal["resolved", "open", "unknown"] | BlockerReason

_BLOCKER_REASON_TEXT: dict[BlockerReason, str] = {
    "no_merge_recorded": "no merge recorded",
    "merge_not_in_upstream": "merge not in upstream",
    "slices_not_in_upstream": "slices not in upstream",
}


@dataclass(frozen=True)
class BlockerReport:
    """What one candidate's blockers came to: `open` ones still open, `closed_unresolved`
    ones closed but with nothing the system can rest a resolution on (and why), and
    `unknown` ones (or the candidate itself, when its blockers could not be read) whose
    judgement failed. The launch predicate is `bool(report)`: any field blocks."""

    open: tuple[int, ...] = ()
    closed_unresolved: tuple[tuple[int, BlockerReason], ...] = ()
    unknown: tuple[int, ...] = ()
    # The one Ready same-split parent a stacked start would build on (GH-858, ADR-0103): an
    # issue number, never a sha. Outside `__bool__` on purpose -- it is a reading, not a
    # verdict: nothing resolves a blocker but `_blocker_verdict`'s merged-in-upstream check.
    stacked_on: int | None = None

    def __bool__(self) -> bool:
        return bool(self.open or self.closed_unresolved or self.unknown)


def slices_landed_heads(document: TaskState) -> tuple[str, ...] | None:
    """The `reviewed_head` of every unit but the integration one, when the document is
    closed through slices (`closed_by_slices`, written by `landing.close_patch` only after
    each of these was found an ancestor of the upstream): the heads a blocker check
    re-verifies. `None` when nothing was recorded, there are no units, or a unit has no head."""
    if not document.get("closed_by_slices"):
        return None
    subtasks = document.get("subtasks", {})
    heads = [subtasks[name].get("reviewed_head") for name in subtasks if name != INTEGRATION]
    landed = tuple(head for head in heads if isinstance(head, str) and head)
    if not heads or len(landed) != len(heads):
        return None
    return landed


def queue_blocked_line(reports: Sequence[BlockerReport]) -> str | None:
    """The one line that replaces `nothing to do this round` when every candidate is
    blocked and some are blocked by a closed issue the system cannot resolve. Reason texts
    come from the codes, never from `gh`. A candidate with only `unknown` blockers adds no
    mention and does not suppress the line."""
    if not reports or not all(reports) or not any(r.closed_unresolved for r in reports):
        return None
    reasons: dict[int, BlockerReason] = {}
    for report in reports:
        for number, reason in report.closed_unresolved:
            reasons.setdefault(number, reason)
    named = ", ".join(f"#{n} ({_BLOCKER_REASON_TEXT[reasons[n]]})" for n in sorted(reasons))
    return f"agentic: poll: queue blocked by closed issues it cannot resolve: {named}"


def split_parent_state(
    parts: Sequence[tuple[str, str | None, BlockerVerdict]],
) -> Literal["done", "waiting", "abandoned"]:
    """What a split parent's parts come to, each given as (issue state, `state_reason`,
    blocker verdict). The `state_reason` is read before the verdict (GH-619): a part closed
    `NOT_PLANNED` reads `resolved` as a blocker, but it never landed, so it is never done.
    Any such part is `abandoned`; every part `CLOSED`/`COMPLETED` and `resolved` is `done`;
    anything else, an empty list and any `unknown` verdict included, is `waiting`."""
    if any(state == "CLOSED" and reason == "NOT_PLANNED" for state, reason, _ in parts):
        return "abandoned"
    if parts and all(
        state == "CLOSED" and reason == "COMPLETED" and verdict == "resolved"
        for state, reason, verdict in parts
    ):
        return "done"
    return "waiting"


# --- GH-344 close-after-merge ---
# The one place that says when a task's still-open issue is closed by the system
# (ADR-0062, addendum GH-344). Every other module asks `close_after_merge`.

_MERGED_OUTCOMES = frozenset({"merged", "merged_with_changes", "auto_merged"})


def close_after_merge(document: Mapping[str, object]) -> bool:
    """Whether the system closes this task's issue as completed. The caller already knows
    the issue is open. True for a merged outcome with a recorded merge commit, or for slices
    that closed the task (`closed_by_slices`). Never for `closed`, a missing outcome,
    `tracker_only` or a split: those either merged nothing or are the human's to close. A
    split parent is closed by the split sweep (`split_sweep.sweep`, GH-619), never here. It
    does not read `closed_at`, so a failed close is retried until the issue reads closed."""
    commit = document.get("merge_commit")
    if document.get("delivery_outcome") in _MERGED_OUTCOMES and isinstance(commit, str) and commit:
        return True
    slices = document.get("closed_by_slices")
    return isinstance(slices, list) and bool(slices)


# --- GH-420 poller warning ---
# When the product checkout cannot fast-forward to its fetched upstream, the stack the system
# reads from it is stale. The one place that says why is `fast_forward_blocked`.

MAX_BLOCK_PATHS = 5


@dataclass(frozen=True)
class FastForwardBlock:
    """Why `git merge --ff-only <tip>` would fail in the product checkout: `diverged` (HEAD
    is not an ancestor of the tip) or `would_overwrite` (an untracked or modified file would
    be replaced by the tip). `paths` are the files git would name, sorted and capped at
    `MAX_BLOCK_PATHS`; empty when diverged."""

    reason: Literal["diverged", "would_overwrite"]
    paths: tuple[str, ...]


def fast_forward_blocked(
    ancestor: bool, changed: frozenset[str], dirty: frozenset[str]
) -> FastForwardBlock | None:
    """`ancestor`: HEAD is an ancestor of the tip. `changed`: the paths that differ between
    HEAD and the tip. `dirty`: the untracked or modified paths of the checkout. None when a
    fast-forward would succeed."""
    if not ancestor:
        return FastForwardBlock("diverged", ())
    clash = sorted(changed & dirty)
    if clash:
        return FastForwardBlock("would_overwrite", tuple(clash[:MAX_BLOCK_PATHS]))
    return None


# --- The early size check (GH-999) ---
# Whether the check is still due, and the only reader of the record it leaves in the state
# (`early_split`). `early_size_due` is the single predicate; `early_measured` reads the cause alone.
# The decision on a declared size is `early_split.verdict`.


def early_measured(state: TaskState) -> bool:
    """Whether the early check already has its answer: some row of `early_split` has a cause
    other than `sizer_failed`, or at least two rows are `sizer_failed` (one retry, counted by
    rows). The only reader of the record, and it reads the cause alone."""
    causes = [row.get("cause") for row in state.get("early_split", [])]
    failed = sum(1 for cause in causes if cause == "sizer_failed")
    return failed >= 2 or len(causes) > failed


def _not_a_feature(state: TaskState) -> bool:
    return state.get("type") != "feature"


def _not_full_path(state: TaskState) -> bool:
    return not task_path.is_full(state)


def _is_part_of_a_split(state: TaskState) -> bool:
    return split_part_of(state.get("description", "")) is not None


def _is_promoted(state: TaskState) -> bool:
    return bool(state.get("promotion"))


def _is_evaluation(state: TaskState) -> bool:
    return "evaluation" in state


def _ran_a_plan_role(state: TaskState) -> bool:
    return any(phase_of(run.get("section", run["role"])) == "plan" for run in state.get("runs", []))


def _holds_plan_record(state: TaskState) -> bool:
    return any(
        (
            state.get("plan_route"),
            state.get("estimate"),
            state.get("planned_size"),
            state.get("subtasks"),
            state.get("parts"),
        )
    )


def _plan_is_due(state: TaskState) -> bool:
    return bool(state.get("plan_due") or state.get("fit_question"))


_LADDER_SECTIONS = frozenset(
    role.name for role in (UX_DESIGNER, UX_LEAD, UI_DESIGNER, UI_LEAD, PM_CONSOLIDATOR, TECH_WRITER)
)


def _ladder_started(state: TaskState) -> bool:
    return any(run.get("section", run["role"]) in _LADDER_SECTIONS for run in state.get("runs", []))


# The task is not the kind of work the check is for.
_OUT_OF_SCOPE: tuple[Callable[[TaskState], bool], ...] = (
    _not_a_feature,
    _not_full_path,
    spec_delivery,
    _is_part_of_a_split,
    _is_promoted,
    _is_evaluation,
)
# The plan already started, so the check came too late to be the first word on size.
_PLAN_STARTED: tuple[Callable[[TaskState], bool], ...] = (
    _ran_a_plan_role,
    _holds_plan_record,
    _plan_is_due,
)
_LADDER_STARTED: tuple[Callable[[TaskState], bool], ...] = (_ladder_started,)


def early_size_due(state: TaskState) -> bool:
    """Whether the early check is still due for this task: false for anything but a `feature`
    on path `full` without a spec; for a part of a split, a promoted task, or an evaluation
    run; for a task whose plan or design ladder already started; and once `early_measured`."""
    return not any(
        exclusion(state)
        for exclusion in (*_OUT_OF_SCOPE, *_PLAN_STARTED, *_LADDER_STARTED, early_measured)
    )
