"""The `owner_rules` node (GH-431): a system step, no role and no model, that writes the rules
the owner marked (`Owner's rule:`) in the issue's comments into the task's own checkout.

Reached from `rules.after_integrate` once every unit is approved and before `full_checks`
(`rules.owner_rules_due`: the head it last observed is not the current one); always back to
the fan-in. It reads the issue's comments, keeps those whose author is the configured
`AGENTIC_OWNER_LOGIN` (none when unset: nothing is written), appends each rule to the product's
decisions file (or the system's, which the repo has only if it is agentic-system itself), commits
only those files on the task branch and records the commit in `close_docs`, so
`rules.head_reviewed` covers it. A rule that cannot be written here (a system rule in a product
without the system file, or one that broke a text limit) is kept in `owner_rules_elsewhere` for
the ready comment. A failure to read the tracker or to commit is a note in the document, never
an escalation.

The owner's design picks (GH-1395) travel the same way: with a question of `design_questions`
answered by letter, the step also writes one line per pick into the `## Decisiones` of the
product's design direction file, through `Knowledge.direction_decisions`, even when the owner
rules cannot be read or none parse (the note stays). It never creates that file or its folder:
a missing file, or one without a single `## Decisiones`, leaves a `design_heading` row, and one
that would pass its line cap a `design_lines_cap` row, both only told in the ready comment. The
direction file goes in the same commit and `close_docs` as the owner rules, and unchanged text
commits nothing."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from agentic.shared.configuration import Configuration
from agentic.shared.owner_decisions import OWNER_DECISIONS

from ..domain import rules, tracker_refs
from ..domain.roles import DEVELOPER_INTEGRATOR
from ..domain.task import OwnerRuleElsewhere, TaskState
from .checkouts import SetupFailed, task_checkout_in_thread
from .ports import DirectionDecision, GitError, OwnerRuleEntry, Ports
from .run_role import finish

SECTION = "Owner rules"
PRODUCT_FILE, SYSTEM_FILE = OWNER_DECISIONS
_UNSET = "owner rules not written: AGENTIC_OWNER_LOGIN unset"
_UNREAD = "owner rules not written: the issue's comments could not be read"
_UNCOMMITTED = "owner rules not written: the commit failed"


async def owner_rules(state: TaskState, cfg: Configuration, ports: Ports) -> TaskState:
    seen = _compare_head(state)
    if state.get("pull_request"):
        # A landing pass reaching the fan-in again: rules given under an open pull request are
        # the owner's small issue's channel, and a landing head carries no close-time cover.
        return finish(state, {"owner_rules_seen": seen}, ports)
    picks = _direction_entries(state, ports)
    note: str | None = None
    entries: list[OwnerRuleEntry] = []
    elsewhere: list[OwnerRuleElsewhere] = []
    parsed = False
    if not cfg.owner_login:
        if not picks:
            return finish(state, _observed(state, seen, _UNSET), ports)
        note = _UNSET
    else:
        try:
            comments = ports.tracker.timestamped_comments(state["id"])
        except Exception:
            if not picks:
                return finish(state, _observed(state, seen, _UNREAD), ports)
            note = _UNREAD
        else:
            entries, elsewhere = ports.knowledge.owner_parse(comments, cfg.owner_login)
            parsed = bool(entries or elsewhere)
            if not parsed and not picks:
                return finish(state, _observed(state, seen), ports)
    try:
        task = await task_checkout_in_thread(state, cfg, ports)
    except SetupFailed as unprepared:
        return finish(state, unprepared.patch(DEVELOPER_INTEGRATOR), ports)
    files: dict[str, list[OwnerRuleEntry]] = {}
    if parsed:
        system_here = (task.path / SYSTEM_FILE).exists()
        target = SYSTEM_FILE if system_here else PRODUCT_FILE
        # A system rule goes to the system's file only where it exists; elsewhere it is told.
        written = [e for e in entries if e.scope == "product" or system_here]
        elsewhere = [
            *elsewhere,
            *({"rule": e.text, "cls": "system"} for e in entries if e not in written),
        ]
        files = {target: written} if written else {}
    patch = _write(state, cfg, ports, task.path, files, elsewhere, seen, picks, note)
    return finish(state, patch, ports)


def _direction_entries(state: TaskState, ports: Ports) -> list[DirectionDecision]:
    """The owner's picks to log: the records of `design_questions` answered by letter. A
    tombstone, an open question and one the owner's rule closed are not picks."""
    issue = tracker_refs.issue_number(state["id"])
    if issue is None:
        return []
    date = datetime.fromisoformat(ports.now()).astimezone(UTC).date().isoformat()
    picks: list[DirectionDecision] = []
    for question in state.get("design_questions", []):
        if "unreadable" in question:
            continue
        answer = question.get("answer")
        if answer is None or answer["closed_by"] != "letter":
            continue
        text = f"{question['choice']}: {answer['letter']} — {answer['text']}"
        picks.append(DirectionDecision(question["number"], issue, date, text))
    return picks


def _write(
    state: TaskState,
    cfg: Configuration,
    ports: Ports,
    root: Path,
    files: dict[str, list[OwnerRuleEntry]],
    elsewhere: list[OwnerRuleElsewhere],
    seen: str | None,
    picks: list[DirectionDecision],
    note: str | None,
) -> TaskState:
    changed: list[str] = []
    for relative, entries in files.items():
        target = root / relative
        before = target.read_text(encoding="utf-8") if target.exists() else ""
        after = ports.knowledge.owner_append(before, entries)
        if after != before:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(after, encoding="utf-8")
            changed.append(relative)
    if picks:
        direction, told = _write_picks(ports, root, picks)
        changed.extend(direction)
        elsewhere = [*elsewhere, *told]
    patch = _observed(state, seen, note)
    if elsewhere:
        patch["owner_rules_elsewhere"] = elsewhere
    if not changed:
        return patch
    try:
        head = ports.workspace.commit_paths(root, changed, f"{state['id']}: owner rules")
    except GitError:
        ports.workspace.restore_clean(root)
        return _observed(state, seen, _UNCOMMITTED)
    reviewed = _reviewed_head(state)
    close = rules.extend_close_docs(state.get("close_docs"), reviewed, head, changed)
    if head is None or close is None:
        return patch
    patch["close_docs"] = close
    # A tiered product re-stamps `task_head` with the commit at the next fan-in; one without
    # tiers compares against the reviewed head, which the commit does not move.
    patch["owner_rules_seen"] = head if state.get("task_head") else seen
    return patch


def _write_picks(
    ports: Ports, root: Path, picks: list[DirectionDecision]
) -> tuple[list[str], list[OwnerRuleElsewhere]]:
    """The picks written into the direction file the checkout already has (never created): the
    path when its text changed, and the rows of what could not be written."""
    relative = ports.knowledge.direction_path
    target = root / relative
    # Bytes, not `read_text`: its universal newlines would turn a CRLF file into LF and the
    # writer keeps every byte of what it is given.
    before = target.read_bytes().decode("utf-8") if target.is_file() else None
    outcome = ports.knowledge.direction_decisions(before, picks)
    if outcome.outcome == "written":
        after = outcome.text
        if after is None or after == before:
            return [], []
        target.write_text(after, encoding="utf-8", newline="")
        return [relative], []
    if outcome.outcome == "over_cap":
        where = f" (design-direction.md would reach {outcome.lines} lines, cap {outcome.cap})"
        return [], [_told("design_lines_cap", pick, where) for pick in picks]
    return [], [_told("design_heading", pick, "") for pick in picks]


def _told(
    cls: Literal["design_heading", "design_lines_cap"], pick: DirectionDecision, where: str
) -> OwnerRuleElsewhere:
    token = f"Design {pick.number} (GH-{pick.issue})"
    return {"cls": cls, "rule": f"design pick {token}{where}: {pick.text}"}


def _observed(state: TaskState, seen: str | None, note: str | None = None) -> TaskState:
    """Nothing written: the head compared is observed, and a `close_docs` made on another
    reviewed head is dropped."""
    patch: TaskState = {"owner_rules_seen": seen}
    close = state.get("close_docs")
    if close and not rules.same_commit(close["parent"], _reviewed_head(state)):
        patch["close_docs"] = None
    if note:
        patch["sections"] = {SECTION: rules.system_note(note)}
    return patch


def _reviewed_head(state: TaskState) -> str | None:
    name = rules.reviewed_unit_name(state)
    return state.get("subtasks", {}).get(name, {}).get("reviewed_head") if name else None


def _compare_head(state: TaskState) -> str | None:
    """The head `rules.owner_rules_due` compares `owner_rules_seen` with."""
    return state.get("task_head") or _reviewed_head(state)
