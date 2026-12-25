"""The return limit and the clean restart (GH-593): pure, no I/O.

README §3: a pair that reaches its return limit does not escalate the first time. A Tech Lead→
Developer pair restarts its subtask once from a clean context with a rewritten brief, and the
restarted attempt has its own counter; only its second limit escalates. This module is the one
place that decides which of the three happens (`on_return_limit`), the one condition for a restart
(`eligible`), and the one constructor of its patch (`restart_patch`). `rules` re-exports them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal, NamedTuple

from .roles import Pair, developer_section, pair_for
from .task import (
    INTEGRATION,
    UNSTAGEABLE,
    ChangesRequested,
    FindingRecord,
    RestartSettledRow,
    Subtask,
    TaskState,
)

# Restarts one pair may use: the restarted attempt that also reaches its limit escalates.
RESTARTS_MAX = 1

ReturnLimit = Literal["count", "restart", "escalate"]

OWNER_CITABLE_HEADING = "Owner-citable (cite exactly one of these in needs_owner.cites):"

# The keys of a subtask a restart drops: everything the archived attempt's review and returns
# wrote. What identifies the subtask (id, title, brief, seams, depends_on, screens, branch, base)
# and `approved_once` stay.
_ATTEMPT_KEYS = frozenset(
    (
        "reviewed_head",
        "reviewed_head_carried_from",
        "reason",
        "change_category",
        "returned_by",
        "returned_with",
        "conflicts",
        "conflicted_paths",
        # The review's flag goes with its rows; the surface is the plan's and the diff's, and stays.
        "security_axis",
    )
)


def restart_section(subtask_id: str) -> str:
    """The section a restart writes: the rewritten brief the restarted Developer is built from."""
    return f"Restart {subtask_id}"


def remaining_changes(state: TaskState, pair: Pair, limit: int) -> int:
    """Returns `pair` may still use before the limit decides."""
    return limit - state.get("changes_requested", {}).get(pair.key, 0)


def attempt(state: TaskState, pair: Pair) -> int:
    """Which attempt a return of `pair` belongs to: `2` once the pair restarted, `1` before.
    What a `change_history` entry carries (`ChangesRequested.attempt`) when it is above 1."""
    return 1 + state.get("restarts", {}).get(pair.key, 0)


def _approved_once(subtask: Subtask) -> bool:
    """Whether the subtask was ever approved. The flag is the fact; a document written before it
    existed is read the old way: `approved` now, or reviewed once and then returned by a verifier
    other than the review."""
    if subtask.get("approved_once") or subtask.get("status") == "approved":
        return True
    return bool(subtask.get("reviewed_head")) and subtask.get("returned_by", "review") != "review"


def eligible(state: TaskState, pair: Pair, subtask_id: str) -> bool:
    """Whether `pair` at its limit restarts `subtask_id` instead of escalating. The only place the
    condition is written: the pair is the subtask's own Tech Lead→Developer one (never the
    integration's), the subtask was never approved, nobody but the review returned it, no pull
    request exists yet, and the pair has restarts left."""
    if subtask_id == INTEGRATION or pair.key != pair_for(subtask_id).key:
        return False
    subtask = state.get("subtasks", {}).get(subtask_id)
    if subtask is None or _approved_once(subtask):
        return False
    if subtask.get("returned_by") not in (None, "review"):
        return False
    if state.get("pull_request"):
        return False
    return state.get("restarts", {}).get(pair.key, 0) < RESTARTS_MAX


def on_return_limit(
    state: TaskState, pair: Pair, limit: int, subtask_id: str | None = None
) -> ReturnLimit:
    """What a return of `pair` does: `count` while it has returns left, `restart` at the limit
    when `eligible`, `escalate` otherwise. Every module that used to compare a pair's returns with
    its limit asks this instead."""
    if remaining_changes(state, pair, limit) > 0:
        return "count"
    if subtask_id is not None and eligible(state, pair, subtask_id):
        return "restart"
    return "escalate"


def finding_key(finding: FindingRecord) -> tuple[str, str]:
    """The `(file, category)` a finding falls on: what a repeated return is compared by."""
    return finding["location"].split(":", 1)[0], finding["category"]


def repeated_return(
    before: Sequence[FindingRecord],
    after: Sequence[FindingRecord],
    review_settled: bool,
    history: Sequence[ChangesRequested],
    pair: Pair,
    attempt: int,
    floor: int,
    *,
    version: int,
    system: Sequence[FindingRecord] = (),
) -> bool:
    """Whether review pass `version` returns what the previous one already returned (GH-1489),
    which escalates whatever returns are left. `before` is the unit's open blocking rows before
    this review, `after` the blocking rows the reviewer raised now and `system` the ones the
    system appended; `review_settled` says this review closed a row of `before`.

    All must hold: the previous pass of `pair` and `attempt` is a return in `history` above
    `floor` (an entry with `by` is the landing's reopen, not a review; one without `version`
    stands for pass 1), nothing was settled, the reviewer raised something, and every new row
    falls on a `finding_key` of `before`. Fewer rows is never enough, and no text is read."""
    previous = version - 1
    if review_settled or not after or previous <= floor:
        return False
    if not any(
        h["pair"] == pair.key
        and "by" not in h
        and h.get("attempt", 1) == attempt
        and h.get("version", 1) == previous
        for h in history
    ):
        return False
    known = {finding_key(row) for row in before}
    return all(finding_key(row) in known for row in (*after, *system))


def _rows(findings: Sequence[FindingRecord]) -> list[str]:
    return [f"- {f['location']}: {f['claim']} ({f['category']})" for f in findings]


def _repeated(findings: Sequence[FindingRecord], history: Sequence[ChangesRequested]) -> list[str]:
    """What came back more than once, categories first then files, each once in order seen."""
    categories = [h["category"] for h in history] + [f["category"] for f in findings]
    files = [f["location"].split(":", 1)[0] for f in findings]
    lines = [f"- category {c}" for c in dict.fromkeys(categories) if categories.count(c) > 1]
    lines += [f"- file {p}" for p in dict.fromkeys(files) if files.count(p) > 1]
    return lines


def brief(
    original: str,
    findings_first: Sequence[FindingRecord],
    findings_second: Sequence[FindingRecord],
    history: Sequence[ChangesRequested],
) -> str:
    """The rewritten brief of a restarted subtask: the original brief, both passes' findings (place,
    claim, category), the reasons of the two returns, and what did not work (the categories and
    files that came back). Deterministic, and it adds no role: same inputs, same text."""
    reasons = [f"- {h['reason']}" for h in history]
    repeated = _repeated([*findings_first, *findings_second], history)
    didnt = (
        "\n".join(repeated)
        if repeated
        else "- nothing repeated: the two passes found different things"
    )
    parts = [
        f"## Original brief\n\n{original}",
        "## First pass: findings\n\n" + ("\n".join(_rows(findings_first)) or "- none recorded"),
        "## Second pass: findings\n\n" + ("\n".join(_rows(findings_second)) or "- none recorded"),
        "## Why it was returned\n\n" + ("\n".join(reasons) or "- none recorded"),
        f"## What did not work\n\n{didnt}",
    ]
    return "\n\n".join(parts)


def _last_run(state: TaskState, section: str) -> int:
    """The `version` of the last run that wrote `section`, `0` when none did."""
    runs = state.get("runs", [])
    return max((r.get("version", 0) for r in runs if r.get("section") == section), default=0)


def settle_open(
    state: TaskState, subtask_ids: Sequence[str], reason: Literal["restarted", "owner_decision"]
) -> list[RestartSettledRow]:
    """The one constructor of `RestartSettledRow`s: one row per unit, discarding as `reason` the
    open findings it raised so far. The bar is one above the unit's highest finding version, and
    a record at the bar or above stays open, so a unit that is reviewed again (an id reused after
    a restart or a decision, `integration` included) starts clean."""
    rows: list[RestartSettledRow] = []
    for unit in subtask_ids:
        raised = [f["version"] for f in state.get("findings", []) if f["subtask"] == unit]
        rows.append(
            {
                "subtask": unit,
                "version": 1 + max(raised, default=0),
                "outcome": "discarded",
                "reason": reason,
            }
        )
    return rows


def restart_patch(
    state: TaskState, subtask_id: str, pair: Pair, brief_text: str, archived_head: str
) -> dict[str, Any]:
    """The one patch of a clean restart: the pair's `restarts` one up and its returns back to
    zero, the subtask as a new pending attempt (no review, no return, no head), its saved session
    forgotten, its open findings discarded as `restarted`, `restart_pending` for the archive and
    the dispatch to finish, and the rewritten brief as the `Restart <subtask>` section. Every
    restart goes through here, so none can leave the counters apart."""
    used = state.get("restarts", {}).get(pair.key, 0) + 1
    kept = state.get("subtasks", {}).get(subtask_id, {})
    fresh: dict[str, Any] = {k: v for k, v in kept.items() if k not in _ATTEMPT_KEYS}
    fresh["status"] = "pending"
    fresh["attempt"] = used + 1
    section = developer_section(subtask_id)
    return {
        "restarts": {pair.key: used},
        "changes_requested": {pair.key: 0},
        "subtasks": {subtask_id: fresh},
        "session_floor": {section: _last_run(state, section)},
        "restart_settled": settle_open(state, [subtask_id], "restarted"),
        "restart_pending": {"subtask": subtask_id, "archived_head": archived_head},
        "sections": {restart_section(subtask_id): brief_text},
    }


def archive_ref(branch: str, used: int, system_commit: str) -> str:
    """Where a restart parks the archived attempt's branch: `archive/restart<k>-<commit>/<branch>`.
    Not under `archive/run<N>-`, so `rules.next_archive_run` never counts it as a `--fresh` run."""
    return f"archive/restart{used}-{system_commit}/{branch}"


def restarted_fresh(subtask: Mapping[str, Any]) -> bool:
    """Whether the subtask's current attempt was born from a restart and has not delivered yet:
    the Developer it starts is built from the `Restart <subtask>` section alone."""
    return bool(subtask.get("attempt", 1) > 1 and subtask.get("status") == "pending")


class Dropped(NamedTuple):
    """How many `needs_owner` markers `verified_markers` removed, and why."""

    cites: int
    malformed: int


def citable(state: TaskState) -> list[str]:
    """What a `needs_owner` marker may cite (GH-1487): the plan's invariants, numbered as
    `rules.invariants_markdown` numbers them, the system's own paths and the delivery's spec.
    The one list both the reviewer's block and the verification read."""
    spec = state.get("spec")
    return [
        *(f"invariant:{n}" for n, _ in enumerate(state.get("invariants", []), 1)),
        *(f"forbidden:{prefix}" for prefix in UNSTAGEABLE),
        *([f"spec:{spec['path']}"] if spec else []),
    ]


def citable_block(entries: Sequence[str]) -> str:
    """The block of the review's prompt: the heading and one entry per line, bare, so that an
    entry is copied as it is compared."""
    return "\n".join([OWNER_CITABLE_HEADING, *entries])


def owner_cites_ok(cites: Sequence[str], citable: Sequence[str]) -> bool:
    """Whether there is a cite and each one is character for character on the list."""
    return bool(cites) and all(cite in citable for cite in cites)


def _one_line(text: str) -> bool:
    return bool(text.strip()) and text.splitlines() == [text]


def _well_formed(severity: str, marker: Mapping[str, Any]) -> bool:
    options = marker["options"]
    return (
        severity == "blocking"
        and _one_line(marker["question"])
        and 2 <= len(options) <= 4
        and all(_one_line(option) for option in options)
    )


def verified_markers(
    findings: Sequence[dict[str, Any]], citable: Sequence[str]
) -> tuple[list[dict[str, Any]], Dropped]:
    """`findings`, already lowered, with each `needs_owner` that does not hold up set to `None`;
    the finding itself stays as it was. A marker is counted once: as malformed (or on a finding
    that does not block) before its cites are looked at."""
    kept: list[dict[str, Any]] = []
    cites = malformed = 0
    for item in findings:
        marker = item.get("needs_owner")
        if marker is None:
            kept.append(item)
        elif not _well_formed(item["severity"], marker):
            malformed += 1
            kept.append({**item, "needs_owner": None})
        elif not owner_cites_ok(marker["cites"], citable):
            cites += 1
            kept.append({**item, "needs_owner": None})
        else:
            kept.append(item)
    return kept, Dropped(cites, malformed)


def dropped_lines(dropped: Dropped) -> str:
    """The System lines of the review's section, each led by its blank line; empty when nothing
    was dropped."""
    lines = (
        (dropped.cites, "needs_owner cite(s) dropped (not in the owner-citable list)"),
        (
            dropped.malformed,
            "needs_owner marker(s) dropped (malformed, or the finding is not blocking)",
        ),
    )
    return "".join(f"\n\nSystem: {n} {what}" for n, what in lines if n)
