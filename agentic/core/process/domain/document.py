"""The single per-task document: YAML frontmatter plus one Markdown section per role.

PjM owns the frontmatter, which is what gets processed mechanically. Roles own
the sections. The file lives in `.agentic/tasks/` of the product repo; the GitHub
issue is derived from it (ADR-0001). This module renders and parses the text; the
`TaskDocuments` port puts it on disk.

Layout: `## <section>` headings at column 0 delimit sections. Roles are told to
use `###` and below inside their own section, so the split is unambiguous.

The document is the raw record of the task (ADR-0006): a delivery superseded by a
return keeps its section as `## <role> (vN)`, written right before the current
one, and the frontmatter lists every run with its Claude Code session id.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, cast, get_args

import yaml

from . import size_budget, spec_delivery, tracker_items
from .landing_order import LANE_MERGES_MAX, YieldReason, admitted_decision, instant
from .legacy_names import rename_legacy_roles
from .security_surface import SECURITY_AREAS
from .task import (
    HEAD_YIELDS_MAX,
    NOT_LANE,
    AssumptionRow,
    CarveCause,
    CarveOutcome,
    CarveRecord,
    DepartureRecord,
    DesignAnswerRecord,
    DesignCause,
    DesignDirectionRecord,
    DesignOption,
    DesignQuestionRecord,
    DesignQuestionTombstone,
    FormatHold,
    FormatIssueRecord,
    FormatReleased,
    GateState,
    HoldCause,
    Letter,
    RefusalRule,
    ReplacedPart,
    RerootedAs,
    RoleRun,
    assumption_text,
)

TASKS_SUBDIR = Path(".agentic/tasks")
# Where an evaluation run's document is kept once its root is gone (GH-470): outside
# `TASKS_SUBDIR`, so no scanner of the tasks sees it.
EVAL_DOCS_SUBDIR = Path(".agentic/eval/docs")
ORIGINAL = "Original request"
# What the human decided on each escalation, written by the system on a resume (ADR-0003).
HUMAN = "Human"
# The departures from an approved drawing (GH-766), derived from `drawing_departures` and never a
# stored section: `render` writes it, `parse` drops it, every role reads it.
DRAWING_DEPARTURES = "Drawing departures"

_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.S)
_SECTION = re.compile(r"^## (.+?)\s*$", re.M)
_VERSION = re.compile(r"^(.*) \(v(\d+)\)$")
_HEADING = re.compile(r"^(#{2,})(?=\s)", re.M)


def demote(text: str) -> str:
    """Push `##` and deeper headings one level down, so a request pasted from an issue
    cannot open sections of its own."""
    return _HEADING.sub(r"#\1", text)


def relative_path(task_id: str, *, subdir: Path = TASKS_SUBDIR) -> Path:
    """Where the document lives, relative to the product root. `subdir` defaults to
    `TASKS_SUBDIR`, so every existing call site stays byte-identical; the stack
    review's own corpus (`.agentic/stack-reviews/`, ADR-0034) is the one caller that
    passes another, through `FilesystemTaskDocuments(subdir=...)`."""
    return subdir / f"{task_id}.md"


# Frontmatter keys that do not follow the domain's names: a document already written
# is data, and renaming its keys would make a paused task resume with an empty count
# (`resume.from_document` reads the frontmatter back into the state). The same rule the
# metrics follow (ADR-0008, addendum; ADR-0018, and issue #53). State field -> key.
TASK_PATH_KEYS = (
    "initial_path",
    "path",
    "path_cause",
    "path_label",
    "promotion",
    "path_routed",
    "size",
)
RECORDED_AS = {"changes_requested": "returns", "change_history": "return_history"}
SUBTASK_RECORDED_AS = {"change_category": "return_category"}
# The keys whose block value `record_closure` may replace: the system's own record of a
# landing (GH-239), which `render` and `record_closure` both write as the one flow line
# `_flow_line` builds (GH-242). A document that still carries it as a block is migrated by
# the next write; every other key keeps the surgery guarantee. `pause_log` (a block) and
# `escalated` (a string yaml wrapped over lines) are the two the migration of a stranded
# diagnose rewrites in place (GH-257): the log whole, the escalation cleared.
# `landed_slices` is the landing's own list of slices it merged ahead of the task's pull
# request (GH-297): written whole through `record_closure` every time one lands.
# `closed_by_slices` (GH-334) is the list of those slices' pull requests, written with the
# task's `closed_at` when every unit landed through them. `tracker_checklist_posted`
# (GH-336) is the `{at, hash}` record of the checklist comment: `render` writes it as a block
# when a run posted it, and the poller's closure replaces it whole. `flake_comments`
# (ADR-0066) is the list of flake issues the landing already commented on for this task;
# `flakes` is the task's flake records, which the merge gate and the landing slice replace
# whole with `add_flakes`' result. `tracker_failures` (GH-389) is the best-effort tracker
# writes that failed, which a merge child (no state owner) replaces whole with
# `add_tracker_failures`' result. `merge_ci` (GH-463) is the merge gate's fresh-run pairs, which
# the merge child writes whole with `add_merge_ci`' result. `worktree_release_lapse` (GH-820) is the
# one `{at, cause}` row a merge that could not remove the task's worktrees leaves; read by nothing.
# `stack_pauses` (GH-899) is the list of waits of a stacked child, which the poller's hold replaces
# whole with `add_stack_pauses`' result. `format_issue` (GH-1011) is the issue filed per refusal
# rule, replaced whole with `add_format_issues`' result.
RECORD_KEYS: frozenset[str] = frozenset(
    {
        "landing",
        "pause_log",
        "escalated",
        "landed_slices",
        "closed_by_slices",
        "tracker_checklist_posted",
        "full_checks",
        "merge_ci",
        "merge_conflict",
        "merge_refusal",
        "flake_comments",
        "flakes",
        "tracker_failures",
        "format_issue",
        "lead_time",
        "head_yields",
        "lane_admitted",
        "lane_merges",
        "stack_pauses",
        "worktree_release_lapse",
        "stack_unfetchable",
        "replaced_parts",
        "rerooted_as",
        "merge_batch",
        "batch_spent",
        "batch_green",
    }
)
_LANDING_PLACEHOLDER = "<landing-flow-line>"
# The record keys `render` writes as one flow line, swapped in for a placeholder: a list the
# landing keeps about itself, which `record_closure` then replaces whole (GH-242, GH-297).
_FLOW_KEYS = (
    "landing",
    "landed_slices",
    "full_checks",
    "merge_ci",
    "merge_conflict",
    "merge_refusal",
    "flakes",
    "tracker_failures",
    "format_issue",
    "lead_time",
    "head_yields",
    "lane_admitted",
    "lane_merges",
    "stack_unfetchable",
    "worktree_release_lapse",
    "closed_by_slices",
    "replaced_parts",
    "rerooted_as",
    "merge_batch",
    "batch_spent",
    "batch_green",
)


def _recorded(subtask: dict[str, Any]) -> dict[str, Any]:
    return {SUBTASK_RECORDED_AS.get(k, k): v for k, v in subtask.items()}


_BATCH_KEYS = ("merge_batch", "batch_spent", "batch_green")


def _batch_fields(state: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    """The landing batch keys of `state` that hold a non-empty mapping, unparsed: what each
    means is `landing_batch`'s. Anything else is not a record, and `_flow_line` cannot take it."""
    return {
        key: value for key in _BATCH_KEYS if isinstance(value := state.get(key), Mapping) and value
    }


_HEAD_INSTANTS = ("head_turn_at", "head_seen_at", "head_yielded_at")
_HEAD_KEYS = (*_HEAD_INSTANTS, "head_charged_s", "head_yields")


def _head_yield_ok(entry: object) -> bool:
    return (
        isinstance(entry, Mapping)
        and entry.get("reason") in get_args(YieldReason)
        and instant(entry.get("at")) is not None
        and isinstance(entry.get("head"), str)
    )


def _head_fields(source: Mapping[str, Any]) -> dict[str, Any]:
    """The head budget's keys (GH-621) of `source` as the document keeps them, the only place
    they are validated, called by `render` and by `from_frontmatter`. A key is kept when its
    normalized value is not `None` (so `0.0` and `[]` survive) and omitted otherwise: a seconds
    charge that is not a finite number `>= 0` (a bool is not one) or an instant that is naive or
    unparsable is dropped, as is a yield entry with an unknown reason, a naive `at` or a `head`
    that is not a string. The charge is whole seconds; only the last `HEAD_YIELDS_MAX` yields
    stay. Never raises."""
    out: dict[str, Any] = {}
    for key in _HEAD_INSTANTS:
        if (value := source.get(key)) is not None and instant(value) is not None:
            out[key] = value
    charged = source.get("head_charged_s")
    if (
        isinstance(charged, int | float)
        and not isinstance(charged, bool)
        and math.isfinite(charged)
        and charged >= 0
    ):
        out["head_charged_s"] = float(round(charged))
    yields = source.get("head_yields")
    if isinstance(yields, list):
        kept = [dict(e) for e in yields if _head_yield_ok(e)]
        out["head_yields"] = kept[-HEAD_YIELDS_MAX:]
    return out


_LANE_KEYS = ("lane_admitted", "lane_recorded", "lane_merges")


def _lane_entry(entry: object, keys: tuple[str, ...]) -> dict[str, Any] | None:
    """`entry` as `{key: value}` for `keys` (an `int` `issue` or `head_issue`, `str` shas, an
    aware instant), `None` when it is not whole; a `bool` is not an issue. A `decision` that is a
    `LaneDecision` is kept, any other value is dropped: an older entry has none."""
    if not isinstance(entry, Mapping):
        return None
    out: dict[str, Any] = {}
    for key in keys:
        value = entry.get(key)
        if key in ("issue", "head_issue"):
            ok = isinstance(value, int) and not isinstance(value, bool)
        elif key in ("at", "merged_at"):
            ok = instant(value) is not None
        else:
            ok = isinstance(value, str) and bool(value)
        if not ok:
            return None
        out[key] = value
    decision = admitted_decision(entry.get("decision"))
    if decision is not None:
        out["decision"] = decision
    return out


def _lane_fields(source: Mapping[str, Any]) -> dict[str, Any]:
    """The fast lane's keys (GH-681, informative) of `source` as the document keeps them, the only
    place they are validated, called by `render` and by `from_frontmatter`. `lane_admitted` is
    kept when it holds an `int` `head_issue`, `str` `pr_head` and `master` and an aware `at`;
    its `decision`, when a `LaneDecision`, is kept with it;
    `lane_recorded` when it is an aware instant or `not_lane`; `lane_merges` as its whole entries
    only, the last `LANE_MERGES_MAX`, and omitted when none is left. `None` and anything malformed
    read as absent. Never raises."""
    out: dict[str, Any] = {}
    admitted = _lane_entry(source.get("lane_admitted"), ("head_issue", "pr_head", "master", "at"))
    if admitted is not None:
        out["lane_admitted"] = admitted
    recorded = source.get("lane_recorded")
    if recorded == NOT_LANE or instant(recorded) is not None:
        out["lane_recorded"] = recorded
    merges = source.get("lane_merges")
    if isinstance(merges, list):
        kept = [
            e
            for item in merges
            if (e := _lane_entry(item, ("issue", "pr_head", "master", "merged_at"))) is not None
        ]
        if kept:
            out["lane_merges"] = kept[-LANE_MERGES_MAX:]
    return out


def drawing_section(rows: Sequence[DepartureRecord] | None) -> str:
    """The text of the `Drawing departures` section for `rows`, `""` when there are none. The
    lines are `drawing_answer.section_lines`; imported here because `drawing_answer` imports
    `rules`, which imports this module."""
    from . import drawing_answer

    if not rows:
        return ""
    return "\n".join(f"- {line}" for line in drawing_answer.section_lines(rows))


_ANSWER_BY = ("comment", "flag")


def _departure_rows(raw: object, source: object) -> list[DepartureRecord]:
    """The stored `drawing_departures` rows, each `answer` validated as `DepartureAnswer | None`
    (`verdict` accept or reject, `by` comment or flag, `at` a string). Raises `ValueError`."""
    if not isinstance(raw, list):
        raise ValueError(f"{source}: drawing_departures is not a list")
    for row in raw:
        answer = row.get("answer") if isinstance(row, Mapping) else None
        if answer is None and isinstance(row, Mapping):
            continue
        if not (
            isinstance(answer, Mapping)
            and answer.get("verdict") in ("accept", "reject")
            and answer.get("by") in _ANSWER_BY
            and isinstance(answer.get("at"), str)
        ):
            raise ValueError(f"{source}: drawing_departures has a row with a bad answer: {row!r}")
    return cast(list[DepartureRecord], raw)


_ESCALATION_CAUSES = ("drawing_departure", "drawing_cap")
_ESCALATION_STAGES = ("plan", "delivery")


def _escalation_record(raw: object) -> dict[str, Any] | None:
    """The stored `drawing_escalation` read back as `{round, numbers, cause}` plus `stage` when it
    is `plan`, `unverified` (a list of strings) and `unverified_at` (a string) when present;
    `None` when it is not whole (`round` an int of at least 1, `numbers` a list of ints, `cause`
    and `stage` from their closed sets), so a hand-edited record is dropped, as an invalid size
    record is, and never fails the load. A malformed `unverified` or `unverified_at` is dropped
    alone, as a bad optional field, and the record stays."""
    if not isinstance(raw, Mapping):
        return None
    round_, numbers, cause, stage = (raw.get(k) for k in ("round", "numbers", "cause", "stage"))
    if not (
        isinstance(round_, int)
        and not isinstance(round_, bool)
        and round_ >= 1
        and isinstance(numbers, list)
        and all(isinstance(n, int) and not isinstance(n, bool) for n in numbers)
        and cause in _ESCALATION_CAUSES
        and (stage is None or stage in _ESCALATION_STAGES)
    ):
        return None
    return {
        "round": round_,
        "numbers": numbers,
        "cause": cause,
        **({"stage": "plan"} if stage == "plan" else {}),
        **(
            {"unverified": unverified}
            if isinstance(unverified := raw.get("unverified"), list)
            and unverified
            and all(isinstance(p, str) for p in unverified)
            else {}
        ),
        **({"unverified_at": at} if isinstance(at := raw.get("unverified_at"), str) and at else {}),
    }


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _plan_held_record(raw: object) -> dict[str, Any] | None:
    """The stored `plan_held` (GH-1004) as it was written, or `None` when it is not whole: not a
    mapping, a `plan` that is not one, `departures` that are not a list of mappings, a `round`
    that is not an int, or an `estimate` that is not a mapping with a numeric `cost_usd`. A
    hand-edited record is dropped as absent, as `_escalation_record` does, and never fails the
    load."""
    if not isinstance(raw, Mapping):
        return None
    plan, departures, round_, estimate = (
        raw.get(k) for k in ("plan", "departures", "round", "estimate")
    )
    cost = estimate.get("cost_usd") if isinstance(estimate, Mapping) else None
    if not (
        isinstance(plan, Mapping)
        and isinstance(departures, list)
        and all(isinstance(d, Mapping) for d in departures)
        and _is_int(round_)
        and isinstance(cost, int | float)
        and not isinstance(cost, bool)
    ):
        return None
    return dict(raw)


def _format_issue_rows(raw: object) -> list[FormatIssueRecord]:
    """The records of a stored `format_issue` list that are whole: a `rule` of `RefusalRule` and a
    non-empty `str` `url` and `at`. Any other record is dropped, and a value that is not a list
    reads as none: a hand-edited document never fails to load for it."""
    rules = get_args(RefusalRule)
    return [
        {"rule": item["rule"], "url": item["url"], "at": item["at"]}
        for item in (raw if isinstance(raw, list) else [])
        if isinstance(item, Mapping)
        and item.get("rule") in rules
        and all(isinstance(item.get(k), str) and item[k] for k in ("url", "at"))
    ]


def _is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value)


def _retake_counts(raw: object) -> dict[RefusalRule, int]:
    """The stored `format_retakes` (GH-1019) without what is not whole: a key that is not a
    `RefusalRule`, and a count that is not an int (a `bool` is not) or is negative. Anything
    that is not a map, and an empty one, reads as no counts."""
    rules = get_args(RefusalRule)
    return {
        rule: count
        for rule, count in (raw.items() if isinstance(raw, Mapping) else [])
        if rule in rules and _is_int(count) and count >= 0
    }


def _format_hold(raw: object) -> dict[str, str] | None:
    """The stored `format_hold` (GH-1019), or `None` when it is not whole: not a map, a `rule`
    that is not a `RefusalRule`, a `cause` that is not a `HoldCause`, or an `at` that is not a
    non-empty string. `issue_url` and `noted_at` are each kept only as a non-empty string."""
    if not (
        isinstance(raw, Mapping)
        and raw.get("rule") in get_args(RefusalRule)
        and raw.get("cause") in get_args(HoldCause)
        and _is_text(raw.get("at"))
    ):
        return None
    optional = {k: raw[k] for k in ("issue_url", "noted_at") if _is_text(raw.get(k))}
    return {"rule": raw["rule"], "cause": raw["cause"], "at": raw["at"], **optional}


def _design_direction(raw: object) -> DesignDirectionRecord | None:
    """The stored `design_direction`, or `None` when it is not whole: not a map, a `state` that is
    not a `GateState`, or a `commit` that is neither a non-empty string nor null."""
    if not (isinstance(raw, Mapping) and raw.get("state") in get_args(GateState)):
        return None
    commit = raw.get("commit")
    if commit is not None and not _is_text(commit):
        return None
    runs = raw.get("runs")
    kept: DesignDirectionRecord = {"commit": commit, "state": raw["state"]}
    if isinstance(runs, int) and not isinstance(runs, bool) and runs >= 0:
        kept["runs"] = runs
    return kept


_LETTERS = get_args(Letter)


def _design_options(raw: object) -> list[DesignOption] | None:
    """The stored options of a design question, or `None` when they are not whole: one to three
    maps, their letters strictly increasing from `A`, each `text` non-empty text and each
    `references` a list of non-empty text."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= len(_LETTERS):
        return None
    options: list[DesignOption] = []
    for item in raw:
        if not (
            isinstance(item, Mapping)
            and item.get("letter") in _LETTERS
            and _is_text(item.get("text"))
            and isinstance(item.get("references"), list)
            and all(_is_text(r) for r in item["references"])
            and (not options or item["letter"] > options[-1]["letter"])
        ):
            return None
        options.append(
            {"letter": item["letter"], "text": item["text"], "references": list(item["references"])}
        )
    return options


def _design_answer(raw: object, offered: set[str]) -> DesignAnswerRecord | None:
    """The stored answer of a design question, or `None` when it is not whole: `closed_by` a
    known value, `runs` a non-bool int >= 0 and, for a letter answer, a letter that was offered
    with its text; an owner rule answer carries neither."""
    if not (
        isinstance(raw, Mapping)
        and isinstance(raw.get("runs"), int)
        and not isinstance(raw["runs"], bool)
        and raw["runs"] >= 0
    ):
        return None
    if raw.get("closed_by") == "owner_rule":
        return {"letter": None, "text": None, "closed_by": "owner_rule", "runs": raw["runs"]}
    if (
        raw.get("closed_by") == "letter"
        and raw.get("letter") in offered
        and _is_text(raw.get("text"))
    ):
        return {
            "letter": raw["letter"],
            "text": raw["text"],
            "closed_by": "letter",
            "runs": raw["runs"],
        }
    return None


def _design_question(raw: Mapping[str, Any], number: int) -> DesignQuestionRecord | None:
    """One stored design question whole, or `None`: `choice` non-empty text, readable options, a
    `recommended` letter among them and an `asked_commit` that is text or null. A broken `answer`
    drops only the answer; `malformed` is kept only as `true`."""
    options = _design_options(raw.get("options"))
    commit = raw.get("asked_commit")
    if (
        options is None
        or not _is_text(raw.get("choice"))
        or raw.get("recommended") not in {o["letter"] for o in options}
        or not (commit is None or _is_text(commit))
    ):
        return None
    question: DesignQuestionRecord = {
        "number": number,
        "choice": raw["choice"],
        "options": options,
        "recommended": raw["recommended"],
        "asked_commit": commit,
    }
    if answer := _design_answer(raw.get("answer"), {o["letter"] for o in options}):
        question["answer"] = answer
    if raw.get("malformed") is True:
        question["malformed"] = True
    return question


def _design_questions(raw: object) -> list[DesignQuestionRecord | DesignQuestionTombstone]:
    """The stored `design_questions`, in order. An entry whose number is not readable (an int >= 1,
    a `bool` is not) is skipped, a repeated number is dropped at its second appearance, and an
    entry with a readable number but anything else broken is kept as a tombstone, so a number is
    never reused. Anything that is not a list reads as none."""
    entries: list[DesignQuestionRecord | DesignQuestionTombstone] = []
    seen: set[int] = set()
    for item in raw if isinstance(raw, list) else []:
        number = item.get("number") if isinstance(item, Mapping) else None
        if not isinstance(number, int) or isinstance(number, bool) or number < 1 or number in seen:
            continue
        seen.add(number)
        entries.append(_design_question(item, number) or {"number": number, "unreadable": True})
    return entries


def _format_released(raw: object) -> list[FormatReleased]:
    """The stored `format_released` (GH-1020) without the entries that are not whole, in order:
    an entry is whole when it is a map, `issue_url` and `at` are non-empty strings and
    `closing_commit` is `None` or a non-empty string. Anything that is not a list reads as none."""
    return [
        FormatReleased(
            issue_url=item["issue_url"], closing_commit=item.get("closing_commit"), at=item["at"]
        )
        for item in (raw if isinstance(raw, list) else [])
        if isinstance(item, Mapping)
        and _is_text(item.get("issue_url"))
        and _is_text(item.get("at"))
        and (item.get("closing_commit") is None or _is_text(item.get("closing_commit")))
    ]


def _replaced_parts(raw: object) -> list[ReplacedPart]:
    """The stored `replaced_parts` without the entries that are not whole, in order: an entry is
    whole when it is a map whose `part`, `issue` and `by` are positive ints (a `bool` is not one).
    The first entry per `issue` wins. Anything that is not a list reads as none. Never raises:
    the poller loads every document with no `except`."""
    kept: dict[int, ReplacedPart] = {}
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, Mapping):
            continue
        part, issue, by = item.get("part"), item.get("issue"), item.get("by")
        # `type(...) is int`: a bool is an int to `isinstance` and is not a number here.
        if (
            type(part) is int
            and type(issue) is int
            and type(by) is int
            and min(part, issue, by) > 0
        ):
            kept.setdefault(issue, ReplacedPart(part=part, issue=issue, by=by))
    return list(kept.values())


def _rerooted_as(raw: object) -> RerootedAs | None:
    """The stored `rerooted_as`, or `None` when it is not whole: a map whose `issue` is a
    positive int (a `bool` is not one) and whose `at` is non-empty text. Only those two fields
    are kept. `at` is not parsed: its writer owns the format. Never raises, for the reason
    `_replaced_parts` gives."""
    if not isinstance(raw, Mapping):
        return None
    issue, at = raw.get("issue"), raw.get("at")
    if type(issue) is not int or issue <= 0 or not isinstance(at, str) or not _is_text(at):
        return None
    return RerootedAs(issue=issue, at=at)


def _pause_entry(raw: object) -> object:
    """A stored `pause_log` entry; a failure entry whose `rule` is not a `RefusalRule` loses
    that key alone (GH-1019), every other entry is kept as it was."""
    if not (isinstance(raw, Mapping) and raw.get("kind") == "failure" and "rule" in raw):
        return raw
    if raw["rule"] in get_args(RefusalRule):
        return raw
    return {k: v for k, v in raw.items() if k != "rule"}


def _assumption_rows(raw: object) -> list[AssumptionRow]:
    """The rows of a stored `assumptions` list that `assumption_text` accepts, deduplicated by
    canonical text with the first row kept. A row that is not `{role, text}` strings, or whose
    text the rule refuses, is dropped: a hand-edited document never fails to load for it."""
    rows: dict[str, AssumptionRow] = {}
    for item in raw if isinstance(raw, list) else []:
        if not (isinstance(item, Mapping) and isinstance(item.get("role"), str)):
            continue
        text = item.get("text")
        if isinstance(text, str) and (canonical := assumption_text(text)) is not None:
            rows.setdefault(canonical, {"role": item["role"], "text": canonical})
    return list(rows.values())


_CARVE_STRINGS = ("at", "issue_url", "repointed_at", "commented_at")
_CARVE_MAPPINGS = ("data", "fit")
_CARVE_BOOLS = ("labels_unread",)
_CARVE_CLOSED = {"outcome": get_args(CarveOutcome), "cause": get_args(CarveCause)}


def _carve_record(raw: object, source: object) -> CarveRecord:
    """The `carve_out` record read back (GH-719): only the declared keys of `CarveRecord`, so a key
    a later part adds is neither refused nor copied forward. Raises `ValueError(f"{source}: ...")`
    on a record that is not a mapping, a `data`/`fit` that is not one, a string field that is not a
    `str`, a flag that is not a `bool`, or an `outcome`/`cause` outside its closed set: a closed
    record never reads back as an unfinished one."""
    if not isinstance(raw, Mapping):
        raise ValueError(f"{source}: carve_out is not a mapping")
    out: dict[str, Any] = {}
    for key in _CARVE_MAPPINGS:
        if key in raw:
            if not isinstance(raw[key], Mapping):
                raise ValueError(f"{source}: carve_out.{key} is not a mapping")
            out[key] = dict(raw[key])
    for key in _CARVE_STRINGS:
        if key in raw:
            if not isinstance(raw[key], str):
                raise ValueError(f"{source}: carve_out.{key} is not a string")
            out[key] = raw[key]
    for key in _CARVE_BOOLS:
        if key in raw:
            if not isinstance(raw[key], bool):
                raise ValueError(f"{source}: carve_out.{key} is not a boolean")
            out[key] = raw[key]
    for key, allowed in _CARVE_CLOSED.items():
        if key in raw:
            if raw[key] not in allowed:
                raise ValueError(f"{source}: carve_out.{key} {raw[key]!r} is not one of {allowed}")
            out[key] = raw[key]
    return cast(CarveRecord, out)


def from_frontmatter(data: dict[str, Any], source: object = "document") -> dict[str, Any]:
    """The inverse of what `render` writes: the frontmatter under the state's names,
    with the 2026-10-05 role-rename alias applied last (`legacy_names.
    rename_legacy_roles`), so a document written before that rename seeds the same
    sections, pairs and return counts under the new names. `source` is `parse`'s own,
    for the alias's `ValueError` alone; `render`/`record_closure` never call this with
    anything to translate the other way, by design (ADR-0040's role, renamed)."""
    inverse = {key: field for field, key in RECORDED_AS.items()}
    state = {inverse.get(k, k): v for k, v in data.items()}
    subtask_inverse = {key: field for field, key in SUBTASK_RECORDED_AS.items()}
    if isinstance(subtasks := state.get("subtasks"), dict):
        state["subtasks"] = {
            sid: {subtask_inverse.get(k, k): v for k, v in sub.items()}
            for sid, sub in subtasks.items()
        }
    for key in _HEAD_KEYS:
        state.pop(key, None)
    state.update(_head_fields(data))
    for key in _LANE_KEYS:
        state.pop(key, None)
    state.update(_lane_fields(data))
    # The typed tracker items come back through their own parser, so a bad one fails the load
    # with its reason: nothing is dropped silently.
    if "tracker_items" in state:
        try:
            state["tracker_items"] = tracker_items.parse(state["tracker_items"])
        except ValueError as error:
            raise ValueError(f"{source}: {error}") from error
    if "carve_out" in state:
        state["carve_out"] = _carve_record(state["carve_out"], source)
    if "assumptions" in state:
        state["assumptions"] = _assumption_rows(state["assumptions"])
    # A stored `null` would be dropped by `resume.state_from` and read as nothing declared.
    if "security_surfaces" in state and state["security_surfaces"] is None:
        state["security_surfaces"] = list(SECURITY_AREAS)
    # The document codec is the one place that reads the stored list itself: it sanitises it on
    # parse (GH-1011). Every consumer of the records goes through `task.format_issue_for`.
    if "format_issue" in state:
        state["format_issue"] = _format_issue_rows(state["format_issue"])
    # The format retakes and their hold (GH-1019): read tolerantly, a key that is not whole
    # reads as absent, and a pause entry loses a bad `rule` alone.
    if "format_retakes" in state:
        if counts := _retake_counts(state["format_retakes"]):
            state["format_retakes"] = counts
        else:
            del state["format_retakes"]
    if "format_hold" in state:
        if (hold := _format_hold(state["format_hold"])) is None:
            del state["format_hold"]
        else:
            state["format_hold"] = hold
    if "format_released" in state:
        if released := _format_released(state["format_released"]):
            state["format_released"] = released
        else:
            del state["format_released"]
    if "replaced_parts" in state:
        if replaced := _replaced_parts(state["replaced_parts"]):
            state["replaced_parts"] = replaced
        else:
            del state["replaced_parts"]
    if "rerooted_as" in state:
        if (rerooted_as := _rerooted_as(state["rerooted_as"])) is None:
            del state["rerooted_as"]
        else:
            state["rerooted_as"] = rerooted_as
    # The design direction gate's record and cause: read tolerantly, one that is not whole reads
    # as absent.
    if "design_direction" in state:
        if (direction := _design_direction(state["design_direction"])) is None:
            del state["design_direction"]
        else:
            state["design_direction"] = direction
    if state.get("design_cause") not in get_args(DesignCause):
        state.pop("design_cause", None)
    if "design_questions" in state:
        if questions := _design_questions(state["design_questions"]):
            state["design_questions"] = questions
        else:
            del state["design_questions"]
    if isinstance(state.get("pause_log"), list):
        state["pause_log"] = [_pause_entry(entry) for entry in state["pause_log"]]
    if "drawing_departures" in state:
        state["drawing_departures"] = _departure_rows(state["drawing_departures"], source)
    if "drawing_escalation" in state:
        if (escalation := _escalation_record(state["drawing_escalation"])) is None:
            del state["drawing_escalation"]
        else:
            state["drawing_escalation"] = escalation
    if "plan_held" in state:
        if (held := _plan_held_record(state["plan_held"])) is None:
            del state["plan_held"]
        else:
            state["plan_held"] = held
    # The size records come back as `size_budget`'s own types; one that is not whole is
    # dropped, so a document older than the fields reads as "no size", never as zero.
    for key, record in (
        (size_budget.PLANNED_KEY, size_budget.PlanSize),
        (size_budget.ACTUAL_KEY, size_budget.ActualSize),
    ):
        if key in state:
            read = record.from_frontmatter(state)
            if read is None:
                del state[key]
            else:
                state[key] = read
    return rename_legacy_roles(state, source)


def render(
    state: dict[str, Any],
    system_commit: str | None = None,
    plugins: dict[str, str] | None = None,
    system_version: str | None = None,
    *,
    system_baseline: str | None = None,
) -> str:
    """The document text. `system_commit` is the system's commit, for the prompt
    version record (ADR-0005), and `plugins` the skills plugin version (ADR-0013); the
    port that knows the disk supplies both. `system_version` is the joinable version
    label (`telemetry.system_version`, the one place that computes it): written as its
    own top-level key only when a producer handed one in, never as an empty string or a
    null -- a document written before this task, or by a bare-constructed adapter, gets
    today's document plus nothing. `system_baseline` (`telemetry.system_baseline`,
    ADR-0030) follows the exact same rule, one key beside the other, so `eval compare`
    (the next issue) never has to resolve a tag backwards from a commit. Keyword-only:
    four `str | None` version-record arguments in a row are indistinguishable
    positionally to a reader and to mypy alike, and a swap here would write a baseline
    where the version belongs with nothing to catch it."""
    head = _head_fields(state)
    lane = _lane_fields(state)
    batch = _batch_fields(state)
    frontmatter = {
        "id": state["id"],
        "title": state["title"],
        "type": state.get("type"),
        "status": state.get("status", "open"),
        "current_role": state.get("current_role"),
        "flags": state.get("flags", {}),
        # Written under their old names on purpose: see `RECORDED_AS`.
        "returns": state.get("changes_requested", {}),
        "return_history": state.get("change_history", []),
        "escalated": state.get("escalated"),
        "escalation_class": state.get("escalation_class"),
        "questions_for_human": state.get("questions_for_human", []),
        "proposed_invariants": state.get("proposed_invariants", []),
        "discard_reason": state.get("discard_reason"),
        # When it ended without a delivery (`rules.finished`), written only when set.
        **({"finished_at": f} if (f := state.get("finished_at")) else {}),
        "branch": state.get("branch"),
        "pull_request": state.get("pull_request"),
        # The remote sha a delivery replaced (GH-204), written only when set so a document
        # without a replace is byte-identical to one written before it.
        **(
            {"replaced_remote_tip": replaced}
            if (replaced := state.get("replaced_remote_tip"))
            else {}
        ),
        # The approved head still owed to the remote (GH-373), written only when set, so a
        # document without one is byte-identical to one written before.
        **({"publish_owed": owed} if (owed := state.get("publish_owed")) else {}),
        # The capability files PM committed at close (`task.CloseDocs`), written only when
        # set so a document without them is byte-identical to one written before. The merge
        # gate reads it from here.
        **({"close_docs": docs} if (docs := state.get("close_docs")) else {}),
        # The capability files owed to the task branch until the verifier set commits them
        # (GH-469), written only when set so a document without them is byte-identical.
        **({"pending_close_docs": p} if (p := state.get("pending_close_docs")) else {}),
        # The owner-rules step's observation (GH-431): the head it last saw and the rules it
        # could not write here, each written only when set so a document without them is
        # byte-identical to one written before.
        **({"owner_rules_seen": s} if (s := state.get("owner_rules_seen")) else {}),
        **({"owner_rules_elsewhere": e} if (e := state.get("owner_rules_elsewhere")) else {}),
        # Where the CI wait is measured from (GH-216): written only when a delivery set
        # them, so a document without them is byte-identical to one written before.
        **({"pushed_head": pushed} if (pushed := state.get("pushed_head")) else {}),
        **({"pushed_at": pushed_at} if (pushed_at := state.get("pushed_at")) else {}),
        # The head a review published to the CI ref ahead of `full_checks` (GH-465) and when:
        # the push fact, never a verdict. Written only when set, cleared with `None`, so a
        # document without one is byte-identical to one written before.
        **({"ci_speculation": s} if (s := state.get("ci_speculation")) else {}),
        # The one rerun of a cancelled CI run of a head (GH-539): written only when set.
        **({"ci_cancel_rerun": r} if (r := state.get("ci_cancel_rerun")) else {}),
        # The fresh run dispatched for a ghost (GH-601): written only when set.
        **({"ci_ghost_dispatch": g} if (g := state.get("ci_ghost_dispatch")) else {}),
        # What the release reaped when the task closed (GH-282, ADR-0052), written only when
        # something was, so a document without one is byte-identical to one written before.
        **({"reaped_at_cleanup": r} if (r := state.get("reaped_at_cleanup")) else {}),
        # The criteria files past the line cap when delivered (GH-295), written only when one
        # was, so a document without one is byte-identical to one written before.
        **({"criteria_over_cap": c} if (c := state.get("criteria_over_cap")) else {}),
        # The landing's record (GH-239), written only when set so a document without one is
        # byte-identical to one written before.
        # A placeholder here, swapped for the flow line below (`_flow_line`).
        **({"landing": _LANDING_PLACEHOLDER} if state.get("landing") else {}),
        # The slices the landing merged ahead of the pull request (GH-297): the same shape.
        **({"landed_slices": _LANDING_PLACEHOLDER} if state.get("landed_slices") else {}),
        # The full-tier run (GH-358): the integrated head, its record (one flow line) and the
        # head `deliver` last refused, each written only when set, so a product without tiers
        # gets today's document.
        **({"task_head": h} if (h := state.get("task_head")) else {}),
        **({"full_checks": _LANDING_PLACEHOLDER} if state.get("full_checks") else {}),
        **({"full_checks_healed": h} if (h := state.get("full_checks_healed")) else {}),
        # The merge gate's fresh GitHub runs (GH-463): one flow line, replaced whole by the
        # merge child, which has no state owner.
        **({"merge_ci": _LANDING_PLACEHOLDER} if state.get("merge_ci") else {}),
        # The conflict git found building a fresh pair (GH-492): one flow line, replaced whole.
        **({"merge_conflict": _LANDING_PLACEHOLDER} if state.get("merge_conflict") else {}),
        # The refusal the merge verb wrote nothing else for (GH-500): one flow line, replaced whole.
        **({"merge_refusal": _LANDING_PLACEHOLDER} if state.get("merge_refusal") else {}),
        # The lead time a closed task keeps (GH-599, `lead_time`): one flow line, so a later merge
        # replaces `{unknown: no_merge}` in place through `record_closure`.
        **({"lead_time": _LANDING_PLACEHOLDER} if state.get("lead_time") else {}),
        # The flakes the gates observed (ADR-0066) and the flake issues already commented on:
        # each written only when non-empty, `flakes` as one flow line like the records above.
        **({"flakes": _LANDING_PLACEHOLDER} if state.get("flakes") else {}),
        # The best-effort tracker writes that failed (GH-389): closed class, target and time,
        # written only when there is one, as one flow line so `record_closure` replaces it.
        **({"tracker_failures": _LANDING_PLACEHOLDER} if state.get("tracker_failures") else {}),
        # The issue filed per refusal rule (GH-1011): one flow line, written only when there is one.
        **({"format_issue": _LANDING_PLACEHOLDER} if state.get("format_issue") else {}),
        **({"flake_comments": c} if (c := state.get("flake_comments")) else {}),
        # The wait on an unfetchable stacked head (GH-885), the worktree removal a merge could not
        # make (GH-820) and the pull requests of the slices that closed the task (GH-334): each
        # written only when truthy, as one flow line, so `record_closure` replaces it in place.
        **({"stack_unfetchable": _LANDING_PLACEHOLDER} if state.get("stack_unfetchable") else {}),
        **(
            {"worktree_release_lapse": _LANDING_PLACEHOLDER}
            if state.get("worktree_release_lapse")
            else {}
        ),
        **({"closed_by_slices": _LANDING_PLACEHOLDER} if state.get("closed_by_slices") else {}),
        # The parent a stacked task was started on (GH-855), raw: `None` is no record, any other
        # value (even a malformed `{}`) is the record as written, so `stacking.parse_stack_parent`
        # judges the same record after a reload as before it.
        **({"stack_parent": p} if (p := state.get("stack_parent")) is not None else {}),
        # The objects escalation (GH-1296), raw like the record above: `rules.objects_escalated`
        # judges the same record after a reload as before it.
        **({"objects_pause": p} if (p := state.get("objects_pause")) is not None else {}),
        # The replaced parts of a split, which the split sweep follows to their successors.
        **({"replaced_parts": _LANDING_PLACEHOLDER} if state.get("replaced_parts") else {}),
        # Where the task's work moved to, written only when it is recorded.
        **({"rerooted_as": _LANDING_PLACEHOLDER} if state.get("rerooted_as") else {}),
        # The landing batch's records (ADR-0121), one flow line each.
        **dict.fromkeys(batch, _LANDING_PLACEHOLDER),
        # The split sweep's own record (GH-619), ISO UTC strings, each written only when set.
        **({"split_repointed_at": s} if (s := state.get("split_repointed_at")) else {}),
        **({"split_closed_at": s} if (s := state.get("split_closed_at")) else {}),
        **({"split_abandoned_at": s} if (s := state.get("split_abandoned_at")) else {}),
        # The spec a delivery is built against (GH-594), whole: every `SpecContract` field,
        # including the `commit` the spec guard moves. `{}`, the graph's default, writes nothing.
        **({"spec": s} if (s := state.get("spec")) else {}),
        **({"adr_renumbered": r} if (r := state.get("adr_renumbered")) else {}),
        **({"auto_merge_guarded": g} if (g := state.get("auto_merge_guarded")) else {}),
        **({"followups_filed": True} if state.get("followups_filed") else {}),
        # The restorations of an archived task (GH-406): each row cuts the `landing` list
        # (`rules.live_landing`). Written only when there is one, so every document without
        # a restore is byte-identical to one written before.
        **({"restorations": r} if (r := state.get("restorations")) else {}),
        # What each review pass of a unit covered (GH-589, ADR-0089): carried, resolution or
        # full, with its cause. Written only when there is a row, so every document of a task
        # reviewed before it is byte-identical to one written before; parsed back under the
        # same name. Nothing reads it to decide.
        **({"review_scopes": r} if (r := state.get("review_scopes")) else {}),
        # The restack cost and the parent waits of a stacked task (GH-897): written only when
        # there is a row, so a document that was never stacked is byte-identical to one written
        # before; parsed back under the same names, nothing reads them to decide.
        **({"stack_restacks": r} if (r := state.get("stack_restacks")) else {}),
        **({"reintegrations": r} if (r := state.get("reintegrations")) else {}),
        **({"stack_pauses": r} if (r := state.get("stack_pauses")) else {}),
        # The verdicts of the early size check: written only when there is a row, so every
        # document written before it is byte-identical; parsed back under the same name, and
        # read only by `rules.early_measured`.
        **({"early_split": r} if (r := state.get("early_split")) else {}),
        # The planned split tree (GH-1449): each key only when it says something, so every
        # document without one is byte-identical; parsed back under the same names.
        **({"split_tree": t} if (t := state.get("split_tree")) and t.get("nodes") else {}),
        **({"late_split": True} if state.get("late_split") else {}),
        **({"split_plan_posted_at": r} if (r := state.get("split_plan_posted_at")) else {}),
        # What reading the CI logs of a red `full_checks` run gave (GH-741): hashes and closed
        # causes only, written only when there is a row, parsed back under the same name.
        **({"full_checks_reads": r} if (r := state.get("full_checks_reads")) else {}),
        # The shadow reviews of the integration review under `review_mode` `single` (GH-473) and
        # how long the node waited for them: written only when set, so every document under
        # another mode is byte-identical to one written before them. Parsed back under the
        # same names by `parse`.
        **(
            {"shadow_reviews": [_rounded_shadow(r) for r in shadows]}
            if (shadows := state.get("shadow_reviews"))
            else {}
        ),
        **(
            {"shadow_wait_s": round(waited, 4)}
            if (waited := state.get("shadow_wait_s")) is not None
            else {}
        ),
        # The departures from an approved drawing (GH-766), numbered rows written only when
        # there is one, so every document without one is byte-identical to one written before;
        # parsed back under the same name.
        **({"drawing_departures": d} if (d := state.get("drawing_departures")) else {}),
        # The drawing-departure escalations so far (GH-766): `{round, numbers, cause}` and `stage`
        # only when it is `plan`, written only when there is one, so a document without one is
        # byte-identical to one written before; parsed back under the same name.
        **(
            {"drawing_escalation": e}
            if (e := _escalation_record(state.get("drawing_escalation")))
            else {}
        ),
        # The plan held while the owner answers its own departures (GH-1004), written whenever the
        # key is there and not `None`, never otherwise, so a document without it is byte-identical
        # to one written before. Kept out of `RECORD_KEYS` and `_FLOW_KEYS`; `parse` drops a
        # record that is not whole.
        **({"plan_held": h} if (h := state.get("plan_held")) is not None else {}),
        # The drawing checks of the verified head (GH-766 part 5), written whenever the key is
        # there and never when it is absent, so a document without it is byte-identical to one
        # written before. `parse` keeps it as written; only `rules.drawing_merge_facts` judges it.
        **({"drawing_checks": c} if (c := state.get("drawing_checks")) is not None else {}),
        # The landing order's stamp and the head's anchor (GH-588), written only when set.
        **({"landing_queued_at": q} if (q := state.get("landing_queued_at")) else {}),
        **({"head_since_at": q} if (q := state.get("head_since_at")) else {}),
        **({"head_since_head": q} if (q := state.get("head_since_head")) else {}),
        **{
            key: _LANDING_PLACEHOLDER if key == "head_yields" and value else value
            for key, value in head.items()
        },
        # The fast lane's record (GH-681): the admission and the merges are flow lines, the mark
        # a scalar; each written only when set and valid.
        **{
            key: _LANDING_PLACEHOLDER if key in ("lane_admitted", "lane_merges") else value
            for key, value in lane.items()
        },
        **({"landing_restarts": n} if (n := state.get("landing_restarts")) else {}),
        **({"landing_cost_carried": c} if (c := state.get("landing_cost_carried")) else {}),
        # The clean restarts of a task (GH-593): the count per pair, the restart still owed to the
        # dispatch, the run floor of each restarted section and the findings the restart closed.
        # Each written only when set, so a task that never restarted is byte-identical to one
        # written before; parsed back under the same names, which is how a resume sees them.
        **({"restarts": r} if (r := state.get("restarts")) else {}),
        **({"restart_pending": r} if (r := state.get("restart_pending")) else {}),
        **({"session_floor": r} if (r := state.get("session_floor")) else {}),
        **({"repeat_floor": r} if (r := state.get("repeat_floor")) else {}),
        **({"restart_settled": r} if (r := state.get("restart_settled")) else {}),
        "subtasks": {sid: _recorded(sub) for sid, sub in state.get("subtasks", {}).items()},
        "invariants": state.get("invariants", []),
        "integration_brief": state.get("integration_brief", ""),
        # The scenarios the plan convened QA Performance for (GH-318, ADR-0060), written
        # only when there are some, so a document of a plan that convenes none is
        # byte-identical to one written before.
        **({"performance": p} if (p := state.get("performance")) else {}),
        # The checks and paths the plan requires (GH-371), written only when there are some.
        **({"ci_required": c} if (c := state.get("ci_required")) else {}),
        **({"required_paths": r} if (r := state.get("required_paths")) else {}),
        # The security areas the plan declared: only an empty list is left out, so a malformed
        # value is read back as doubt and never as nothing declared.
        **({"security_surfaces": s} if (s := state.get("security_surfaces", [])) != [] else {}),
        # The approved API break's reason (GH-610), only when the plan recorded one.
        **({"api_break": r} if (r := state.get("api_break")) else {}),
        # The revisions of that list after a human decision (GH-538), only when there are some.
        **({"required_paths_revisions": v} if (v := state.get("required_paths_revisions")) else {}),
        # Every finding of every review, raw: the `Tech Lead: findings` section below is
        # the folded, open half of this, which is what the next role reads (issue #42).
        "findings": state.get("findings", []),
        "settled_findings": state.get("settled_findings", []),
        # What approvals settled (`rules.settled_on_approval`), only when non-empty: a
        # document without one is byte-identical to one written before GH-201. Under its
        # own name, never through `RECORDED_AS`.
        **({"approval_settled": approved} if (approved := state.get("approval_settled")) else {}),
        # What `PM: final validation` runs settled (`plan_settlement`, GH-374), the same way:
        # only when non-empty, under its own name.
        **({"plan_settled": planned} if (planned := state.get("plan_settled")) else {}),
        "cost_usd": round(state.get("cost_usd", 0.0), 4),
        # The plan's estimate and what follows from it (ADR-0054), written only when the
        # state carries them, so a document from before them is byte-identical.
        **({"estimate": e} if (e := state.get("estimate")) else {}),
        **({"estimate_revisions": e} if (e := state.get("estimate_revisions")) else {}),
        **({"proposed_estimate": e} if (e := state.get("proposed_estimate")) else {}),
        **({"actual_files": n} if (n := state.get("actual_files")) is not None else {}),
        # The planned and the measured size (GH-592): `size_budget` defines the keys and the
        # shape, and only they are written, so a document without them is byte-identical.
        **(planned.to_frontmatter() if (planned := state.get("planned_size")) else {}),
        **(measured.to_frontmatter() if (measured := state.get("actual_size")) else {}),
        # The partition of a plan that did not fit (ADR-0054), written only when set.
        **({"parts": e} if (e := state.get("parts")) else {}),
        **({"split_issues": e} if (e := state.get("split_issues")) else {}),
        # The depth-2 carve-out record (GH-719), written only when non-empty so a document
        # without one is byte-identical to one written before; `parse` reads it back through
        # `_carve_record`.
        **({"carve_out": e} if (e := state.get("carve_out")) else {}),
        # What the human must do on the issue tracker (GH-336), written only when non-empty so
        # a document of a plan without one is byte-identical to one written before. Read back
        # by `parse` under the same name: the state's key is the frontmatter's.
        **({"tracker_checklist": e} if (e := state.get("tracker_checklist")) else {}),
        **({"tracker_checklist_posted": e} if (e := state.get("tracker_checklist_posted")) else {}),
        # The typed tracker items (GH-620), what was done for each and the hashes of the ones
        # the current pause raised: each written only when non-empty, so a document without
        # them is byte-identical to one written before. Read back under the same names.
        **({"tracker_items": e} if (e := state.get("tracker_items")) else {}),
        **({"tracker_actions_done": e} if (e := state.get("tracker_actions_done")) else {}),
        **({"tracker_human": e} if (e := state.get("tracker_human")) else {}),
        # GH-784: when resume closed a pause without building the owner's answer, written only
        # when set so a document without it is byte-identical; read back under the same name.
        **({"owner_decision_unbuilt": e} if (e := state.get("owner_decision_unbuilt")) else {}),
        # GH-960: the last decision acted on and its route, written only when set.
        **({"owner_decision_seen": e} if (e := state.get("owner_decision_seen")) else {}),
        **({"owner_decision_route": e} if (e := state.get("owner_decision_route")) else {}),
        # The delivery assumptions and the cause of a spec delivery's `questions` pause
        # (GH-594): each written only when set, so a document without a spec is byte-identical.
        # `from_frontmatter` reads them back through `assumption_text`.
        **({"spec_cause": e} if (e := state.get("spec_cause")) else {}),
        # What the design direction gate last read and why a pause asks for it, each written only
        # when set, so a document of a task that never met the gate is byte-identical.
        **(
            {
                "design_direction": {"commit": e["commit"], "state": e["state"]}
                | ({"runs": e["runs"]} if "runs" in e else {})
            }
            if (e := state.get("design_direction"))
            else {}
        ),
        # The design questions (GH-1357), written only when there are any; a tombstone as its
        # number alone.
        **(
            {
                "design_questions": [
                    {"number": q["number"], "unreadable": True} if "unreadable" in q else q
                    for q in e
                ]
            }
            if (e := state.get("design_questions"))
            else {}
        ),
        **({"design_cause": e} if (e := state.get("design_cause")) else {}),
        # Why a spec was refused (GH-594), written only when set.
        **({"spec_refusal": e} if (e := state.get("spec_refusal")) else {}),
        # What became of the draft Spec PM returned (GH-594 part 5a), written only when set.
        **({"spec_draft": e} if (e := state.get("spec_draft")) else {}),
        # The measurement record of a spec delivery (GH-594), kept once written even without
        # `state["spec"]`; read only by `eval compare`.
        **({"spec_delivery": True} if spec_delivery.recorded(state) else {}),
        **({"assumptions": e} if (e := state.get("assumptions")) else {}),
        **({"fit_waived": True} if state.get("fit_waived") else {}),
        # A part at the depth cap admitted without the size margin: written only when true.
        **({"no_size_margin": True} if state.get("no_size_margin") else {}),
        **({"fit_question": True} if state.get("fit_question") else {}),
        # A re-plan owed after the owner's decision (GH-798): written only when true, so a
        # document without it is byte-identical to one written before; absent reads false.
        **({"plan_due": True} if state.get("plan_due") else {}),
        # The GitHub rate-limit pause's instants (GH-989), written only when set, so a
        # document the limit never paused is byte-identical to one written before them.
        **({"rate_limit_paused_at": e} if (e := state.get("rate_limit_paused_at")) else {}),
        **({"rate_limit_noticed_at": e} if (e := state.get("rate_limit_noticed_at")) else {}),
        # The format retakes and their hold (GH-1019), written only when there is one: counts in
        # the declaration order of the rules, the hold's fields in a fixed one.
        **({"format_retakes": r} if (r := _ordered_counts(state.get("format_retakes"))) else {}),
        **({"format_hold": h} if (h := _ordered_hold(state.get("format_hold"))) else {}),
        # The holds released on their own (GH-1020), the list of what `format_hold` once was,
        # written only when non-empty and in insertion order.
        **(
            {"format_released": r} if (r := _ordered_released(state.get("format_released"))) else {}
        ),
        "prompts": state.get("prompts", {}),
        # The playbook section hash each role first ran with, and any later one
        # (ADR-0043), written under their own names and only when non-empty, so a task
        # with no playbook is byte-identical to a document written before them.
        **({"playbooks": playbooks} if (playbooks := state.get("playbooks")) else {}),
        **({"playbooks_changed": changed} if (changed := state.get("playbooks_changed")) else {}),
        # The review-mode/ephemeral-arm switches this run ran under
        # (`shared.configuration.experiment_snapshot`), omitted entirely when empty --
        # the switches are at their default -- so a default-path document stays
        # byte-identical to one written before this task (issue #28).
        **({"experiment": experiment} if (experiment := state.get("experiment")) else {}),
        # The arm this task was given by its product's experiment (GH-470), written only
        # when assigned, so a document of an unassigned task is byte-identical to one
        # written before it. Parsed back under the same name by `parse`.
        **({"assignment": assigned} if (assigned := state.get("assignment")) else {}),
        # The route the plan took (GH-472, ADR-0086), written only when the sizer ran, so a
        # document of any other task is byte-identical to one written before it. Parsed
        # back under the same name by `parse`.
        **({"plan_route": routed} if (routed := state.get("plan_route")) else {}),
        # The path the task takes (GH-591, `task_path`), written only when classify set it, so a
        # document of a task from before it is byte-identical. Parsed back under the same names.
        **{key: value for key in TASK_PATH_KEYS if (value := state.get(key))},
        # Marks an evaluation run (GH-470), written only when set, so a real task's document
        # is byte-identical to one written before it. Parsed back under the same name.
        **({"evaluation": evaluated} if (evaluated := state.get("evaluation")) else {}),
        # Whether the request entered with a `## Decided` heading and so runs one-round
        # interviews (`rules.entering`): written only when true, so a document without it
        # is byte-identical to one written before the cap existed, and reads as not decided.
        **({"decided": True} if state.get("decided") else {}),
        "plugins": plugins or {},
        "system_commit": system_commit,
        **({"system_version": system_version} if system_version else {}),
        **({"system_baseline": system_baseline} if system_baseline else {}),
        "runs": [_rounded_run(r) for r in state.get("runs", [])],
        "failures": [
            dict(f, cost_usd=round(f.get("cost_usd", 0.0), 4)) for f in state.get("failures", [])
        ],
        # The poller's own append-only register (issue #137): written under its own
        # name, like `invariants` or `findings`, never renamed through `RECORDED_AS`.
        "pause_log": state.get("pause_log", []),
        # The design branch's own register (ADR-0040): written under its own name too,
        # never renamed through `RECORDED_AS`. Omitted would still read back as `[]`
        # through `.get`, but every other append-only register is always written, so
        # this one is too, for the same reason `findings` always is.
        "design_items": state.get("design_items", []),
    }

    dumped = yaml.safe_dump(frontmatter, allow_unicode=True, sort_keys=False).strip()
    normalized: dict[str, Mapping[str, Any]] = {
        "head_yields": head,
        "lane_admitted": lane,
        "lane_merges": lane,
        **dict.fromkeys(_BATCH_KEYS, batch),
    }
    for key in _FLOW_KEYS:
        if value := normalized.get(key, state).get(key):
            placeholder = yaml.safe_dump({key: _LANDING_PLACEHOLDER}).strip()
            dumped = dumped.replace(placeholder, _flow_line(key, value), 1)
    parts = [
        "---",
        dumped,
        "---",
        "",
        f"# {state['title']}\n",
        f"## {ORIGINAL}\n\n{demote(state['description'].strip())}\n",
    ]
    for name, text in ordered(state.get("sections", {})).items():
        parts.append(f"## {name}\n\n{text.strip()}\n")
    if departures := drawing_section(state.get("drawing_departures")):
        parts.append(f"## {DRAWING_DEPARTURES}\n\n{departures}\n")
    return "\n".join(parts)


def _ordered_counts(counts: Mapping[RefusalRule, int] | None) -> dict[str, int]:
    """`format_retakes` with its keys in the declaration order of `RefusalRule`, so the same
    counts always render the same text; `{}` for none."""
    return {rule: counts[rule] for rule in get_args(RefusalRule) if counts and rule in counts}


def _ordered_hold(hold: FormatHold | None) -> dict[str, str]:
    """`format_hold` with its fields in a fixed order; `{}` for none."""
    if not hold:
        return {}
    ordered: dict[str, str] = {"rule": hold["rule"], "cause": hold["cause"], "at": hold["at"]}
    if url := hold.get("issue_url"):
        ordered["issue_url"] = url
    if noted := hold.get("noted_at"):
        ordered["noted_at"] = noted
    return ordered


def _ordered_released(released: list[FormatReleased] | None) -> list[dict[str, str | None]]:
    """`format_released` with each entry's fields in a fixed order, `closing_commit` written even
    when null, the entries in insertion order; `[]` for none."""
    return [
        {"issue_url": e["issue_url"], "closing_commit": e["closing_commit"], "at": e["at"]}
        for e in released or []
    ]


def _rounded_shadow(record: Mapping[str, Any]) -> dict[str, Any]:
    """A shadow record with its money to four decimals, like a run's."""
    return dict(record, cost_usd=round(record["cost_usd"], 4))


def _rounded_run(run: RoleRun) -> dict[str, Any]:
    """Money in the frontmatter to four decimals. A run recorded before the split by
    model has no `cost_by_model`, and one recorded before this task has no
    `subagent_cost_usd`; both stay without one."""
    rounded = dict(run, cost_usd=round(run["cost_usd"], 4))
    if "cost_by_model" in run:
        rounded["cost_by_model"] = {m: round(c, 4) for m, c in run["cost_by_model"].items()}
    if "subagent_cost_usd" in run:
        rounded["subagent_cost_usd"] = round(run["subagent_cost_usd"], 4)
    if "failed_cost_usd" in run:
        rounded["failed_cost_usd"] = round(run["failed_cost_usd"], 4)
    return rounded


def ordered(sections: dict[str, str]) -> dict[str, str]:
    """Sections in delivery order: each role's `(vN)` versions, ascending, then its current."""
    versions: dict[str, list[tuple[int, str]]] = {}
    for name in sections:
        if match := _VERSION.match(name):
            versions.setdefault(match.group(1), []).append((int(match.group(2)), name))
    result: dict[str, str] = {}
    for name in sections:
        if _VERSION.match(name):
            continue
        for _, old in sorted(versions.pop(name, [])):
            result[old] = sections[old]
        result[name] = sections[name]
    for orphans in versions.values():  # a version without a current section: keep it anyway
        for _, old in sorted(orphans):
            result[old] = sections[old]
    return result


def record_closure(raw: str, values: Mapping[str, object]) -> str:
    """Line-level surgery on the frontmatter block: replace the line of a top-level
    scalar key `values` owns, append when it is absent, everything else -- the body
    included -- byte-for-byte. A `safe_load`/`safe_dump` round-trip of the whole
    document is rejected on purpose: it reformats floats, quoting and block style of
    keys nobody asked it to touch, which is what would happen to a finished Corrida's
    `runs` and `failures` on every close.

    Raises `ValueError` when the frontmatter block cannot be found, or when a key
    `values` must replace is not written as a single scalar line (a block value, which
    this surgery cannot safely overwrite in place). The one exception is a key in
    `RECORD_KEYS`: its key line and every continuation line become the one flow line."""
    match = _FRONTMATTER.match(raw)
    if not match:
        raise ValueError("record_closure: missing frontmatter")
    lines = match.group(1).split("\n")
    pending = dict(values)
    i = 0
    while i < len(lines):
        for key in list(pending):
            if not lines[i].startswith(f"{key}:"):
                continue
            end = i + 1
            while end < len(lines) and _is_continuation(lines[end]):
                end += 1
            if end > i + 1 and key not in RECORD_KEYS:
                raise ValueError(f"record_closure: {key!r} is not a single scalar line")
            lines[i:end] = [_scalar_line(key, pending.pop(key))]
            break
        i += 1
    lines.extend(_scalar_line(key, value) for key, value in pending.items())
    block = "\n".join(lines)
    return raw[: match.start(1)] + block + raw[match.end(1) :]


def _is_continuation(line: str) -> bool:
    """Whether `line` continues the block value of the key on the line before it: an
    indented mapping or sequence entry, or a `- ` item at the same column as its own
    key -- the indentless block-sequence shape `yaml.safe_dump` gives `runs` and
    `failures` (no top-level frontmatter key starts with `-`, so this reads unambiguously
    as a continuation, never as the next key)."""
    return line[:1] in (" ", "\t") or line.startswith("-")


_PLAIN_KEY = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*):(?:[ \t]+(.*))?$")
_DATE_TIME = re.compile(r"\d{4}-\d{2}-\d{2}[T ]")
_EMPTY_VALUES = frozenset({"", "null", "~", "''", '""', "[]", "{}"})
# Line breaks to PyYAML that the scan, which splits on `\n`, would read past.
_OTHER_BREAKS = re.compile("[\x85\u2028\u2029]")


@dataclass(frozen=True)
class Summary:
    """What `summarize` reads from a frontmatter without loading it. `keys` are the raw
    frontmatter names with a non-empty value. An `opaque` document holds a line the scan does
    not know, so it may have any key. `needs_parse` says only `parse` can tell the assignment."""

    closed: bool
    opaque: bool
    keys: frozenset[str]
    assignment: Mapping[str, Any] | None
    needs_parse: bool


@dataclass(frozen=True)
class _Block:
    """One column-0 key: its line number, the line after its block, the value written on its
    own line and whether later lines continue it."""

    start: int
    end: int
    value: str
    continued: bool


def summarize(raw: str) -> Summary:
    """`raw`'s frontmatter scanned by lines. Every shape the scan does not know errs towards
    a live document that has the key. One known exception: `security_surfaces: null` is read
    as empty, though `from_frontmatter` turns it into the full area list."""
    match = _FRONTMATTER.match(raw)
    if match is None:
        return Summary(False, True, frozenset(), None, True)
    lines = match.group(1).split("\n")
    blocks, opaque = _blocks(lines)
    opaque = opaque or _OTHER_BREAKS.search(match.group(1)) is not None
    keys = frozenset(
        key
        for key, found in blocks.items()
        if any(b.continued or b.value not in _EMPTY_VALUES for b in found)
    )
    closed = not opaque and _is_closed(blocks.get("closed_at", []))
    assignment, needs_parse = _assignment(lines, blocks.get("assignment", []))
    return Summary(closed, opaque, keys, assignment, needs_parse or opaque)


def _blocks(lines: list[str]) -> tuple[dict[str, list[_Block]], bool]:
    """The blocks of every plain column-0 key, and whether some column-0 line is none of a
    key, a comment, a blank or a continuation."""
    found: dict[str, list[_Block]] = {}
    opaque = False
    for start, line in enumerate(lines):
        if _is_filler(line) or _is_continuation(line):
            continue
        match = _PLAIN_KEY.match(line)
        if match is None:
            opaque = True
            continue
        end = _block_end(lines, start)
        continued = any(not _is_filler(later) for later in lines[start + 1 : end])
        value = (match.group(2) or "").strip()
        found.setdefault(match.group(1), []).append(_Block(start, end, value, continued))
    return found, opaque


def _is_filler(line: str) -> bool:
    """A blank line or a column-0 comment: neither starts nor continues a value."""
    return not line.strip() or line.startswith("#")


def _block_end(lines: list[str], start: int) -> int:
    """The next column-0 line after `start` that is not blank, a comment or a continuation."""
    end = start + 1
    while end < len(lines) and (_is_filler(lines[end]) or _is_continuation(lines[end])):
        end += 1
    return end


def _is_closed(found: list[_Block]) -> bool:
    """Exactly one `closed_at`, on one line, holding an ISO date-time, bare or quoted."""
    if len(found) != 1 or found[0].continued:
        return False
    value = found[0].value
    if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1]
    if not _DATE_TIME.match(value):
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _assignment(lines: list[str], found: list[_Block]) -> tuple[Mapping[str, Any] | None, bool]:
    """The `assignment` mapping from its block alone, and whether that was not enough."""
    if not found:
        return None, False
    if len(found) > 1:
        return None, True
    try:
        loaded = yaml.safe_load("\n".join(lines[found[0].start : found[0].end]))
    except (yaml.YAMLError, ValueError, TypeError, LookupError, AttributeError, RecursionError):
        # PyYAML also raises these: a tag over a value it cannot read, or very deep nesting.
        return None, True
    value = loaded.get("assignment") if isinstance(loaded, dict) else loaded
    if value is None:
        return None, False
    return (value, False) if isinstance(value, dict) else (None, True)


def _flow_line(key: str, value: Mapping[str, Any] | list[Any] | tuple[Any, ...]) -> str:
    """A record the system keeps about itself (`merge_checks`, GH-178; `landing`, GH-239,
    a list of them) as one flow-style line, so it replaces in place like any scalar and
    parses back as a mapping or a list. The only place that chooses the shape, for
    `render` and `record_closure` alike (GH-242)."""
    plain = dict(value) if isinstance(value, Mapping) else list(value)
    flow = yaml.safe_dump(plain, default_flow_style=True, width=10**6).strip()
    return f"{key}: {flow}"


def _scalar_line(key: str, value: object) -> str:
    if isinstance(value, Mapping | list | tuple):
        return _flow_line(key, value)
    dumped: str = yaml.safe_dump({key: value}, default_flow_style=False, sort_keys=False)
    line, _, rest = dumped.partition("\n")
    if rest.strip():
        raise ValueError(f"record_closure: {key!r} value is not a single scalar line")
    return line


def parse(raw: str, source: object = "document") -> dict[str, Any]:
    """Inverse of `render`: frontmatter fields plus `description` and `sections`."""
    match = _FRONTMATTER.match(raw)
    if not match:
        raise ValueError(f"{source}: missing frontmatter")
    body = raw[match.end() :]

    sections: dict[str, str] = {}
    headings = list(_SECTION.finditer(body))
    for i, heading in enumerate(headings):
        end = headings[i + 1].start() if i + 1 < len(headings) else len(body)
        sections[heading.group(1)] = body[heading.end() : end].strip()

    # `sections` rides along into `from_frontmatter` so its own alias application
    # (`legacy_names.rename_legacy_roles`) translates the section keys too, in the
    # same pass as `current_role`/`changes_requested`/etc: one call site, not two.
    raw_frontmatter = yaml.safe_load(match.group(1)) or {}
    raw_frontmatter["sections"] = sections
    data = from_frontmatter(raw_frontmatter, source)
    data["description"] = data["sections"].pop(ORIGINAL, "")
    data["sections"].pop(DRAWING_DEPARTURES, None)  # derived from the rows on every render
    return data
