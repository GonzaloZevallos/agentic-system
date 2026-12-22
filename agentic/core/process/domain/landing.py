"""Aterrizaje (GH-239, ADR-0048): what the system does with an approved pull request that
`rules.auto_merge_decision` refused to merge, instead of leaving it for a human.

`auto_merge_decision` stays the only place that decides *whether* to merge;
`landing_step` is the only place that decides *what to do instead*, from the refusal and
the budgets already spent. No adapter, poller, CLI or executor chooses a recovery action
from a refusal by itself. Pure: facts in, a step out; the I/O of each step is the
application's."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher
from itertools import zip_longest
from typing import Any, Literal, NamedTuple, Protocol, get_args

from . import ci, conflict_lane, merge_ci, presubmit, pull_request, rules, stacking
from .adr_numbers import Ambiguous, Renaming
from .docs import Docs, owned
from .document import HUMAN
from .landing_order import Turn
from .roles import DEVELOPER, LANDING_DIAGNOSER
from .task import (
    UPSTREAM_KEY,
    VERDICT_KEY,
    VERDICT_SYNC,
    AdrDecidedBy,
    AdrDecisionOutcome,
    Carried,
    CarryRefusal,
    CiLogRecord,
    DiagnosisVerdict,
    FailureReason,
    FlakeRecord,
    JobLogCause,
    LandedSlice,
    LandedSliceRef,
    LandingEntry,
    MergeCiRecord,
    OutOfBoundsLine,
    ReintegrationCause,
    ReintegrationMode,
    ReintegrationRecord,
    ReleasePatch,
    RenumberCause,
    RenumberMode,
    RenumberOutcome,
    ReviewScope,
    ReviewScopeRecord,
    ScopeCause,
    SlicesClosedPatch,
    StackRestack,
    Subtask,
    SubtaskStatus,
    TaskState,
)

LandingStepKind = Literal[
    "wait",
    "sync_master",
    "re_review",
    "fix",
    "fix_important",
    "rerun",
    "file_followups_and_land",
    "renumber",
    "land_slice",
    "diagnose",
    "settle",
    "escalate_ledger",
    "escalate_adr",
    "apply_adr_decision",
    "fix_pr_body",
    "escalate_api_break",
    "regenerate_master",
    "escalate",
    "none",
]
"""What the landing does about a refusal (`settle` and `escalate_ledger`, GH-374, spend no model
and no pass: `settle` writes the `plan_settled` rows the live PM approval covers, `escalate_ledger`
asks the human once about the `PM: final validation` rows it does not cover). `wait` (the next tick
decides again), `sync_master` (merge the upstream into the task branch), `re_review` (a Tech
Lead review of the head), `fix` (a Developer pass on `units`), `fix_important` (the one final
pass on the task's own open `important` findings, GH-294), `rerun` (the CI or the checks, once
per head), `file_followups_and_land` (file the `outside` findings, then merge), `renumber`
(rename the ADR whose number master took and rewrite the references inside the branch's own work,
GH-229), `land_slice` (GH-297: land the approved units that apply cleanly on master as a
slice of their own, then go on with the rest; `LandingStep.units` is the slice), `diagnose`
(the terminal path: the landing diagnoser, then a restart; `restart_why` says why no slice
was possible), `escalate` (GH-371: every failing required check is also red on the base branch,
so the task escalates to the human with no model run), `escalate_adr` (an `adr_number_taken`
collision the renumbering rule cannot settle -- ambiguous, or its cap spent -- asks the human
once per head, with no model run and no restart), `apply_adr_decision` (GH-544: the owner
decided on that question; the rule recomputes the renumbering and a Developer pass edits only the
lines it cannot decide, a model step charged to neither `LANDING_PASSES_MAX` nor the syncs) and
`none` (nothing the system can do: the human's). `fix_pr_body` (GH-610: the product's required
body line is missing and the task recorded the reason: edit the body, close and reopen the pull
request so a fresh `pull_request` run reads it; no model, no pass, once per head) and
`escalate_api_break` (the same failure with no recorded reason: ask the owner once per head).
`regenerate_master` (GH-1249, ADR-0048): a conflict with master that the product's generated docs
can settle is settled by regenerating them, with no model; chosen only by `_regenerate_or_sync`,
once per (task, upstream sha) (`LANDING_REGENERATIONS_MAX`), spends no pass and no sync."""


RestartWhy = Literal["single_unit", "no_clean_slice", "slice_refused", "unreadable"]
"""Why a landing that exhausted its budgets restarts instead of landing a slice (GH-297):
`single_unit` (fewer than two approved units still to land, nothing to split), `no_clean_slice`
(no strict prefix of them is clean against master), `slice_refused` (the only clean ones were
refused twice) and `unreadable` (the facts could not be read). Closed: the restart comment
names one of them."""

FOLLOWUP_TITLE_PREFIX = "Follow-up of #"
"""How the title of a follow-up issue begins (`landing_fix` composes it; measurement reads
it to tell a follow-up task from an original one)."""

CONFLICTING_SYNC_REFUSALS: tuple[rules.MergeRefusal, ...] = ("checks_failed", "merge_conflict")
"""The refusals under which a recorded `sync_master` was a conflicting one, hence a model pass."""

HUMAN_OWNED_REFUSALS: frozenset[rules.MergeRefusal] = frozenset(
    {
        "pr_not_open",
        "eval_set",
        "perf_unverified",
        "drawing_unsettled",
        "criteria_over_cap",
        "criteria_unreadable",
        "ci_untrusted_no_dispatch",
        "open_escalation",
        "stack_base_orphaned",
    }
)
"""The refusals that leave the task to a person (GH-588): `landing_step` answers `none` to each,
whatever the budgets, and `waits_on_human` reads the same set, so a task under one is never the
head of its product's landing order. The only list of them; `not_ready` is `none` too but is not
here: the task is not yet at the landing, and nobody has anything to decide."""

STACK_ESCALATION: dict[rules.MergeRefusal, str] = {
    "stack_parent_unmerged": (
        "The parent this task is stacked on has not reached the base branch, or a head it "
        "needs, the parent's or this task's own, can no longer be fetched. Merge the parent by "
        "hand, or relaunch this task from the base branch."
    ),
    "stack_restack_due": (
        "The parent landed, but taking the base branch into this task's branch did not settle "
        "within the landing's budget. Merge the base branch into it by hand, or relaunch this "
        "task from the base branch."
    ),
    "stack_base_orphaned": (
        "The parent this task is stacked on was rebuilt, closed without merging, or merged "
        "without a merge commit, so the commit this task was built on will never reach the base "
        "branch. Relaunch this task from the base branch."
    ),
}
"""What a stacked task's escalation says (GH-859), one fixed text per refusal, keyed by the
refusal value: never a word of the parent, its issue or the record. `stack_restack_due` is the
one the landing escalates (its sync budget ran out); `stack_base_orphaned` is owned by a person
and answers `none`, so its text is the one the merge comment shares."""

STACK_EXHAUSTED_TEXT = (
    "This task is stacked on a parent and its landing budget ran out while the merge was "
    "refused for `{refusal}`. A stacked task is never diagnosed, restarted or sliced: fix the "
    "branch by hand, or relaunch this task from the base branch."
)
"""The escalation of a stacked task whose budget ran out on a refusal that is not about the
stack (GH-859): fixed text, the closed refusal value is the only thing filled in."""


def run_kind_of(step: LandingStepKind | None, refusal: rules.MergeRefusal | None) -> rules.RunKind:
    """The kind a `land` child registers under for the step it is about to carry out
    (`None` for the recoveries that have no step). Only `land_checks` or `land_model`; a
    step this table does not name is `land_model`, the kind that counts against the cap.
    `sync_master` is always `land_model`, even a clean one: it reopens the task and spawns a
    resume when the merge overlaps the reviewed paths, conflicts at run time, or a sync or
    push fails, and none of that is known before it runs. `refusal` is kept for a step whose
    kind may depend on it. A `sync_master` after a `sync` verdict of the diagnoser (GH-330) is
    the same step and the same kind."""
    match step:
        case "rerun" | "file_followups_and_land":
            return "land_checks"
        case "fix_important":
            return "land_model"
        case (
            "land_slice"
            | "settle"
            | "escalate"
            | "escalate_ledger"
            | "escalate_adr"
            | "fix_pr_body"
            | "escalate_api_break"
            | "regenerate_master"
        ):
            return "land_checks"
        case "apply_adr_decision":
            return "land_model"
        case _:
            return "land_model"


def run_kind_admits(
    registered: rules.RunKind, step: LandingStepKind | None, refusal: rules.MergeRefusal | None
) -> bool:
    """Whether a `land` child registered as `registered` may carry out `step` (`None` for
    the recoveries). A `land_model` child may do anything; any other kind only a step that
    `run_kind_of` says spends no model, so a child the poller did not count against the cap
    never starts a pass that would have."""
    return registered == "land_model" or run_kind_of(step, refusal) == "land_checks"


LANDING_PASSES_MAX = 3
"""Model passes per task, counted in `LandingSpent.passes`: `re_review` and `fix` only. A
`sync_master`, conflicting or not, is never charged here (GH-330): master churn the task does
not control must not spend the task's own budget for its reviews and fixes."""

LANDING_CONFLICT_SYNCS_MAX = 2
"""Conflicting `sync_master` (answering `CONFLICTING_SYNC_REFUSALS`) per upstream sha, counted
in `LandingSpent.conflicting_syncs_for_upstream` inside the `sync_epoch`; declared, not measured.
A new master sha starts a fresh budget. A verdict sync (`LANDING_VERDICT_SYNCS_MAX`) is exempt."""

LANDING_VERDICT_SYNCS_MAX = 1
"""`sync_master` per upstream sha that follows a `sync` verdict of the diagnoser, counted in
`LandingSpent.verdict_syncs_for_upstream`; declared, not measured. A second diagnosis for the
same sha reads as `unlandable`: the verdict is a guess, and it is trusted once."""

LANDING_IMPORTANT_PASSES_MAX = rules.LANDING_IMPORTANT_PASSES_MAX
"""`fix_important` passes per task (GH-294), before or after the pull request, read as
`LandingSpent.important_passes` (`rules.important_pass_spent`) and charged to
`LANDING_PASSES_MAX` not at all; declared, not measured. Re-exported from `rules`, which
owns the budget and the question of whether it is spent."""

LANDING_SYNCS_MAX = 6
"""`sync_master` of every kind per task, clean, conflicting or following a verdict, counted in
`LandingSpent.syncs` inside the `sync_epoch`: the ceiling across master moves."""

LANDING_RENUMBERS_MAX = 3
"""`renumber` steps per task (GH-229), counted from the `landing` list and charged neither to
`LANDING_SYNCS_MAX` nor to `LANDING_PASSES_MAX`; declared, not measured. A fourth collision
is the `diagnose`: no further push."""

LANDING_ADR_DECISIONS_MAX = 2
"""`apply_adr_decision` entries per collision, keyed by (head, moves) (GH-544, GH-570), whose
`outcome` is a spent one (`_ADR_DECISION_SPENT`: not `stale_moves`, and, GH-582, not `git_failed`,
`no_collision` or `ambiguous` either: those say the owner's decision was never tried), counted over
all entries by `adr_decisions_spent`, so a restoration does not hand the budget back; declared, not
measured. Charged to neither
`LANDING_PASSES_MAX` nor the syncs, and the step never reaches `exhausted()`."""

ADR_EDIT_BOUNDS = 3
"""The version of the set of lines an `apply_adr_decision` pass may edit (GH-576). Every entry
records it as `bounds`, one without it is version 1, and `adr_decisions_spent` counts only the
entries of this version. Any change that widens or narrows that set
(`adr_numbers.DecidedRenaming.spots` and `bound`, rule (d) among them) raises it in the same diff,
and raising it is the only way to give decision slots back. Declared, not measured."""

ADR_AUTO_APPLY = True
"""Whether the landing applies a renumbering the rule settles on its own (D-be76583a), without
asking the owner: the off switch of `adr_auto_due`. Declared, not measured."""

ADR_AUTO_SPOTS_MAX = 10
"""The most `spots` (own lines the grammar cannot decide) a collision may have for the system to
apply it without an owner (D-be76583a); `landing_adr` checks it once the collision is recomputed,
and more spots end the attempt `ambiguous`, which spends no slot and asks the question as before.
Declared, not measured."""

OUT_OF_BOUNDS_SHOWN_MAX = 5
"""The most `{path, line}` rows of an `out_of_bounds` apply a landing entry keeps (GH-576); the
rest are counted in `out_of_bounds_more`."""

OUT_OF_BOUNDS_PATH_MAX = 200
"""The longest path an `out_of_bounds` row shows; a longer one is counted, never shown."""

LANDING_PR_BODY_FIXES_MAX = 1
"""`fix_pr_body` steps per head (GH-610): the body is written, the pull request closed and
reopened once; a second look at the same head is the human's. Spends no pass and no sync."""

LANDING_API_BREAK_REASKS_MAX = 1
"""Times the `escalate_api_break` question is published again after an owner's answer that did
not sanitize (`api_break_answer`); declared, not measured."""

LANDING_UNSYNCED_MAX = 2
"""`sync_master` passes closed without their upstream (`lacks`) per upstream sha; declared, not
measured. The second is the `diagnose`: a branch that cannot take master in is not retried."""

LANDING_REGENERATIONS_MAX = 1
"""`regenerate_master` entries per (task, upstream sha) (GH-1249), counted in
`LandingSpent.regenerations_for_upstream` over every one of that sha, open or closed, whatever its
outcome, and never keyed by head: the regeneration commit moves the head and must not hand the
quota back. Spends none of `LANDING_PASSES_MAX`, `LANDING_SYNCS_MAX`,
`LANDING_CONFLICT_SYNCS_MAX` or `LANDING_UNSYNCED_MAX`; declared, not measured."""

entry_closed = rules.entry_closed
"""Whether a `landing` entry is finished, re-exported from `rules`, which owns the reading."""

RESTART_DEPTH_MAX = 1
"""Restarts of one issue by the landing; a second exhaustion escalates."""

LANDING_RESUME_SPAWNS_MAX = 2
"""Resume children spawned per landing entry; a third look at one reopening is the human's."""

LANDING_RESUME_GRACE_S = 300
"""Seconds a spawned resume has to record its first run before it is presumed dead; declared,
not measured."""


@dataclass(frozen=True)
class LandingStep:
    """`kind` is the step, `refusal` the reason it answers. `units` is the subtasks a `fix`
    reopens; empty means the reviewed unit of the document."""

    kind: LandingStepKind
    refusal: rules.MergeRefusal
    units: tuple[str, ...] = ()
    # Only on a `diagnose` that `slice_or_restart` decided: the reason no slice was landed.
    restart_why: RestartWhy | None = None
    # Only on the `escalate` of `ci_unknown_names` (GH-485): the sorted names no check run carries.
    names: tuple[str, ...] = ()
    # Only on the `escalate` of `stack_parent_unmerged` (GH-885): the `since` of the
    # unfetchable-head clock that ran out, so a released wait that expires again is asked again on
    # the same head.
    stack_since: str | None = None


@dataclass(frozen=True)
class LandingSpent:
    """What the task document says is already spent: model `passes` (`re_review` and `fix`
    only) and `syncs` of every kind (counted from the `landing` list), `reruns_on_head`
    (entries of kind `rerun` on the current head), the delivered `diagnoses`, and the seconds
    waited on an undecidable gate (`None`: no anchor); `renumbers` is the `renumber` entries on
    the list."""

    passes: int
    syncs: int
    reruns_on_head: int
    # Delivered `diagnose` entries on the list; `last_verdict` is what the latest one reads as.
    diagnoses: int
    waited_s: float | None
    # `renumber` entries across all heads (GH-229): the cap's own counter.
    renumbers: int = 0
    # `sync_master` entries closed with `lacks` equal to the current upstream sha (GH-267).
    unsynced_for_upstream: int = 0
    # `fix_important` entries on the list (GH-294): the final pass's own counter.
    important_passes: int = 0
    # GH-330, all by the current upstream sha and inside the `sync_epoch`: conflicting syncs
    # (`LANDING_CONFLICT_SYNCS_MAX`) and syncs that followed a `sync` verdict
    # (`LANDING_VERDICT_SYNCS_MAX`).
    conflicting_syncs_for_upstream: int = 0
    verdict_syncs_for_upstream: int = 0
    # The latest delivered diagnosis says `sync` for the current upstream sha and no
    # `sync_master` for it has been recorded since.
    verdict_sync_due: bool = False
    # What the latest delivered diagnosis reads as (`None`: none, or none inside the epoch).
    # A `sync` already served for its own sha, or without a sha to sync to, reads as
    # `unlandable`; so does an entry written before verdicts existed.
    last_verdict: DiagnosisVerdict | None = None
    # The recorded `merge_checks` of the current head holds a red check whose last row is the
    # gate's own rerun (ADR-0066): the failure already repeated, so the landing's `rerun` would
    # be a third run. `False` for a record written before the gate reran, which keeps `rerun`.
    checks_rerun_on_head: bool = False
    # GH-395: `sync_master` entries answering `ci_blocked_by_conflict` on the current head and
    # upstream sha (the pair): the one sync a conflicting head's missing CI is owed.
    conflict_ci_syncs_on_pair: int = 0
    # GH-442: a CI release (`released_by_ci`) was recorded for the current head and upstream sha
    # and neither its `sync_master` nor its `rerun` has been recorded since; and whether the head
    # holds the upstream sha (`Workspace.is_ancestor`, `None`: unreadable, or not asked).
    ci_release_due: bool = False
    head_has_upstream: bool | None = None
    # GH-463: the `ci_no_verdict` escalation of the head was released (`released_no_verdict`)
    # and the pair it granted is not yet spent: the table waits instead of escalating again.
    no_verdict_released: bool = False
    # GH-544: whether the review an applied decision owes was not yet recorded
    # (`adr_review_owed`): that one `re_review` is not refused by `LANDING_PASSES_MAX`, though it
    # counts as a pass.
    adr_review_owed: bool = False
    # Whether the `unlandable` verdict still binds (`verdict_in_force`): `False` once a human
    # released the escalation it raised, or the head moved on a task that is not escalated.
    # `True` when there is no such verdict to read. It never refills a budget.
    verdict_in_force: bool = True
    # GH-611: `renumber` entries of the current head that ended `declined` (a dated rename that
    # cannot be made on this head: final, the owner is asked).
    declined_on_head: int = 0
    # GH-1249: `regenerate_master` entries of the current upstream sha, open or closed, whatever
    # their outcome (`LANDING_REGENERATIONS_MAX`); never keyed by head.
    regenerations_for_upstream: int = 0
    # GH-1249: a `regenerate_master` entry of the current head was closed without `resolved_at`: the
    # one attempt that head gets failed, whatever the upstream is now.
    regeneration_failed_on_head: bool = False
    # GH-1304: the conflict lane's own session counters (`conflict_lane_sessions`): lane
    # `sync_master` entries of the current upstream sha, and over the whole list. No other counter
    # of the spent budgets counts a lane entry.
    conflict_lane_sessions_on_sha: int = 0
    conflict_lane_sessions: int = 0

    @property
    def unlandable(self) -> bool:
        """A diagnosis was delivered, the latest one does not name a sync and its verdict still
        binds: the human's."""
        return self.diagnoses > 0 and self.last_verdict != VERDICT_SYNC and self.verdict_in_force


def verdict_in_force(
    entry: Mapping[str, object],
    head: str | None,
    escalated: bool,
    pause_log: object,
) -> bool:
    """Whether the `unlandable` verdict of `entry` (the latest delivered `diagnose` that read
    as such) still binds. The one place that decides it. It stops binding only when

    - the landing released it (`released_at`), or
    - the task is not `escalated` and a `resumed` entry of `pause_log` is later than the
      escalation that followed the diagnosis (the first `escalation` entry at or after its
      `at`; without a readable one, than the diagnosis itself), or
    - the task is not `escalated`, the entry names a head and `head` is a readable different
      commit (`rules.same_commit`).

    Every instant is compared as an aware datetime: one that cannot be read, or has no offset,
    leaves the verdict binding. While the task is `escalated`, a new head does not free it.
    No release refills any budget."""
    if entry.get("released_at"):
        return False
    if escalated:
        return True
    entry_head = entry.get("head")
    if isinstance(entry_head, str) and head is not None and not rules.same_commit(entry_head, head):
        return False
    return not _resumed_after(_aware(entry.get("at")), pause_log)


def _resumed_after(diagnosed: datetime | None, pause_log: object) -> bool:
    """A `resumed` entry of `pause_log` is later than the escalation that followed the
    diagnosis made at `diagnosed` (or than the diagnosis, with no readable escalation)."""
    if diagnosed is None or not isinstance(pause_log, list):
        return False
    log = [e for e in pause_log if isinstance(e, Mapping)]
    anchor = next(
        (
            at
            for e in log
            if e.get("kind") == "escalation"
            and (at := _aware(e.get("at"))) is not None
            and at >= diagnosed
        ),
        diagnosed,
    )
    return any(
        e.get("kind") == "resumed" and (at := _aware(e.get("at"))) is not None and at > anchor
        for e in log
    )


NonCodeCause = Literal["pr_body", "ci_not_run"]
"""Why a task's approved head fails for something outside its code (GH-610): `pr_body` (the
product's required body line is missing, or the run that failed on it predates the fix) or
`ci_not_run` (the CI never produced a verdict for a head whose workflow could have run)."""


@dataclass(frozen=True)
class NonCodeState:
    """What `landing_step` needs about a failure that is not code, computed by the caller:
    the `cause` (`non_code_failure`), whether the task recorded the reason of its API break
    (`reason_recorded`), whether the `fix_pr_body` of this head was already taken (`fix_done`),
    whether the body declares the line now (`body_declares`, `pull_request.declares`), the
    report's `runs_completed` and whether the `escalate_api_break` question of this head was
    already published (`asked`)."""

    cause: NonCodeCause | None = None
    reason_recorded: bool = False
    fix_done: bool = False
    body_declares: bool = False
    runs_completed: bool | None = None
    asked: bool = False


_CI_NOT_RUN_REFUSALS = ("ci_missing", "ci_unreadable", "eval_set_unreadable")


def non_code_failure(
    refusal: rules.MergeRefusal,
    facts: rules.MergeFacts,
    *,
    api_break_line: presubmit.ApiBreakLine | None,
    body_declares: bool,
    reopened_at: str | None,
) -> NonCodeCause | None:
    """The cause of the refusal when it is not code (GH-610), decided only by the names of the
    check and of its step, never by the text of a log; a step that is absent, truncated or
    unreadable (`failed_step` is `None`) gives `None`.

    - `ci_not_run`: `refusal` is one of `ci_missing`, `ci_unreadable`, `eval_set_unreadable` and
      the head does not touch the CI's definition (`rules.ci_untrusted` is `False`, the predicate
      of `ci_fallback: untrusted`; unknown paths are not a cause).
    - `pr_body`: the product declares `api_break_line`, a run of its `check` is red with
      `failed_step == step`, and the body does not declare the line, or it does but no such run
      began after the `reopened_at` of the head's `fix_pr_body` (the red run read the old body)."""
    if refusal in _CI_NOT_RUN_REFUSALS:
        return "ci_not_run" if rules.ci_untrusted(facts.touched_paths) is False else None
    if api_break_line is None or facts.ci_verdict is None:
        return None
    runs = ci.runs_of(facts.ci_verdict.failing, [api_break_line.check])[api_break_line.check]
    at_step = [run for run in runs if run.failed_step == api_break_line.step]
    if not at_step:
        return None
    if not body_declares:
        return "pr_body"
    reopened = _aware(reopened_at)
    if reopened is not None and any(
        (started := _aware(run.started_at)) is not None and started > reopened for run in at_step
    ):
        return None
    return "pr_body"


def landing_step(
    refusal: rules.MergeRefusal,
    facts: rules.MergeFacts,
    spent: LandingSpent,
    blocking_owners: tuple[str, ...],
    *,
    turn: Turn,
    important_units: tuple[str, ...] = (),
    slicing: Slice | RestartWhy | Callable[[], SliceInputs] | None = None,
    ledger_only: bool = False,
    pending: Sequence[object] = (),
    escalated: bool = False,
    adr_escalated: bool = False,
    names_escalated: bool = False,
    adr_decision_due: bool = False,
    adr_auto_due: bool = False,
    non_code: NonCodeState | None = None,
    regenerable: bool = False,
) -> LandingStep:
    """The step for `refusal`. `ledger_only` (`plan_settlement.ledger_only`), `pending`
    (`plan_settlement.pending`) and `escalated` (an `escalate_ledger` entry for this head and
    refusal is recorded) are computed by the caller: a ledger-only `open_findings_blocking` is
    `settle` while `pending` is not empty, then one `escalate_ledger`, then `none`; and an
    exhausted budget under it is that escalation, never a slice or a restart. `adr_escalated`
    (a *resolved* `escalate_adr` entry for this head and refusal is recorded) does the same for
    an `adr_number_taken` the renumbering cannot settle: one `escalate_adr`, then `none`, and
    never `exhausted()`, so no diagnose, slice or restart. `adr_decision_due` (`adr_decision_due`:
    the owner decided on that question and a slot is free) makes it `apply_adr_decision`, GH-544;
    so does `adr_auto_due` (D-be76583a: the rule settles it and no question was ever asked), with
    no owner.
    A model pass or a
    sync past its budget is the exhaustion: the `land_slice` when `slicing` is a `Slice`, else
    the `diagnose` carrying `slicing` as its `restart_why` (`None`: as before GH-297). A task
    whose latest diagnosis is `unlandable` has no step left (`none`); one whose diagnosis said
    `sync` and has not been synced yet (`verdict_sync_due`) gets the `sync_master` whatever the
    refusal, within the task-wide and unsynced budgets and exempt from the per-sha conflict cap.
    `blocking_owners` is the units that own the open blocking records (`blocking_owners`);
    `important_units` the ones the final important pass reopens (`important_owners`); `slicing`
    is what the exhaustion decides a slice from: a ready `slice_or_restart` answer, or a
    provider of the `SliceInputs` that is called, and handed to `slice_or_restart`, only when a
    budget has run out, so a healthy landing reads no git for it. This is the only place
    `slice_or_restart`
    is called. `turn` (GH-588, required) is whether the task leads its product's landing order
    (`head`: everything above) or waits for its turn (`waiting`): a waiting task is left as it
    is, `none` where the head would be `none` (a person's, or not yet at the landing) and `wait`
    for every other refusal, so it never reaches a budget, a pass, a slice or a restart.
    `non_code` (GH-610) is the failure that is not code (`non_code_failure`) and the facts its
    step reads: while its `cause` is not `None`, `exhausted()` never ends in a `diagnose` or a
    `land_slice`, and `ci_failed` takes the step that fixes `pr_body` before any `rerun`.
    The `conflict_lane` turn (GH-1304) is a non-head member of the landing order resolving its
    own conflict with master in parallel. Its branch answers only `none`, `wait` or
    `sync_master`, never a `diagnose`, `restart`, `land_slice`, `re_review`, `fix`, `escalate`
    or `regenerate_master`. It reads the lane caps first (`conflict_lane_sessions_on_sha`,
    `conflict_lane_sessions`: spent is `none`), then only what `_sync` reads; so the task's own
    head sync budgets (`syncs`, `unsynced_for_upstream`, `conflicting_syncs_for_upstream`) and
    `unlandable` also freeze the lane, by decision: stricter, never looser. A conflict refusal
    is the `sync_master`; every other refusal is exactly the `waiting` answer."""

    # Whatever the caller computed, only this refusal is ledger state (invariant: every other
    # refusal keeps its output).
    ledger_only = ledger_only and refusal == "open_findings_blocking"

    def step(kind: LandingStepKind, units: tuple[str, ...] = ()) -> LandingStep:
        return LandingStep(kind, refusal, units)

    def ask_once() -> LandingStep:
        return step("none") if escalated else step("escalate_ledger")

    state = non_code or NonCodeState()

    def pr_body_step() -> LandingStep:
        """The step that fixes a `pr_body` cause (GH-610), in order: wait while runs are live (or
        the report cannot say), then write the recorded reason once per head, or ask for it once
        per head; a fix already taken waits for its fresh run, and gives up to the human when the
        wait ran out or the body still lacks the line."""
        waited = spent.waited_s
        if state.runs_completed is not True:
            return (
                step("escalate")
                if waited is not None and waited >= ci.CI_WAIT_MAX_S
                else step("wait")
            )
        if state.reason_recorded:
            if not state.fix_done:
                return step("fix_pr_body")
            if state.body_declares and not (waited is not None and waited >= ci.CI_WAIT_MAX_S):
                return step("wait")
            return step("escalate")
        return step("none") if state.asked else step("escalate_api_break")

    def exhausted() -> LandingStep:
        """The one place every budget that ran out ends (invariant: nothing else lists
        the conditions of a slice or a restart)."""
        if state.cause == "pr_body":
            return pr_body_step()
        if state.cause == "ci_not_run":
            return step("escalate")
        if ledger_only:
            return ask_once()
        if facts.stack is not None:
            # GH-859: a stacked task never gets a diagnose, a slice or a restart: a restart
            # would rebuild the branch the parent's commits are on. The budget ending is the
            # escalation.
            return step("escalate")
        answer = slice_or_restart(slicing()) if callable(slicing) else slicing
        if isinstance(answer, Slice):
            return step("land_slice", answer.units)
        return LandingStep("diagnose", refusal, restart_why=answer)

    def pass_(kind: LandingStepKind, units: tuple[str, ...] = ()) -> LandingStep:
        return step(kind, units) if spent.passes < LANDING_PASSES_MAX else exhausted()

    def waiting_answer() -> LandingStep:
        return step("none") if refusal in HUMAN_OWNED_REFUSALS | {"not_ready"} else step("wait")

    if spent.unlandable:
        return step("none")
    if turn == "conflict_lane":
        # GH-1304: a lane resolves its conflict with master and nothing else; the caps first.
        if (
            spent.conflict_lane_sessions_on_sha >= conflict_lane.CONFLICT_LANE_SESSIONS_PER_SHA
            or spent.conflict_lane_sessions >= conflict_lane.CONFLICT_LANE_SESSIONS_MAX
        ):
            return step("none")
        if refusal in ("merge_conflict", "ci_blocked_by_conflict") or (
            refusal == "checks_failed" and facts.failed_step == "conflict"
        ):
            return _regenerate_or_sync(
                step,
                lambda: step("none"),
                spent,
                regenerable=False,
                conflicting=refusal != "ci_blocked_by_conflict",
            )
        return waiting_answer()
    if turn == "waiting":
        # GH-588: only the head of the order is integrated and landed. Placed before the
        # planning defect below, which escalates, and a waiting task escalates nothing.
        return waiting_answer()
    if refusal == "ci_unknown_names":
        # GH-485: a planning defect, never a failed check. One `escalate` per (head, names)
        # (`names_escalated`), then nothing; it spends no budget and never goes to
        # `exhausted()`: no diagnose, slice or restart. After an `unlandable` diagnosis the
        # human already owns the task, so that `none` above stands.
        if names_escalated:
            return step("none")
        return LandingStep("escalate", refusal, names=tuple(sorted(facts.ci_unreported)))
    if spent.verdict_sync_due:
        return _verdict_sync(step, exhausted, spent)
    if refusal in HUMAN_OWNED_REFUSALS:
        return step("none")
    match refusal:
        case "not_ready":
            return step("none")
        case "eval_set_unreadable" | "ci_missing" | "ci_unreadable":
            waited = spent.waited_s
            return (
                exhausted() if waited is not None and waited >= ci.CI_WAIT_MAX_S else step("wait")
            )
        case "ci_blocked_by_conflict":
            # GitHub runs no CI on a head that conflicts with its base: never a wait. One
            # sync per (head, upstream) pair, off the conflict cap (a confirmed conflict's);
            # a second one for the same pair is the diagnose.
            if spent.conflict_ci_syncs_on_pair >= 1:
                return exhausted()
            return _regenerate_or_sync(
                step, exhausted, spent, regenerable=regenerable, conflicting=False
            )
        case "ci_stale_exhausted":
            # GH-463: master overtook the fresh runs of this head; it takes master in instead.
            return _sync(step, exhausted, spent, conflicting=False)
        case "ci_no_verdict":
            # GH-463: GitHub gave no verdict for a fresh run; the release is the landing's.
            # Released this very round (`no_verdict_released`): nothing to do but persist it.
            return step("wait") if spent.no_verdict_released else step("escalate")
        case "not_approved" | "head_not_reviewed":
            if spent.adr_review_owed:
                return step("re_review")  # GH-544: the review an applied decision owes, once
            return pass_("re_review")
        case "open_findings_blocking":
            if ledger_only:
                return step("settle") if pending else ask_once()
            return pass_("fix", blocking_owners)
        case "open_findings":
            if (
                facts.open_important > 0
                and not facts.important_pass_done
                and spent.important_passes < LANDING_IMPORTANT_PASSES_MAX
            ):
                return step("fix_important", important_units)
            return step("file_followups_and_land")
        case "ci_failed":
            if spent.ci_release_due:
                # GH-442: the base's CI went green after the escalation, which released it.
                # The head takes master in, or is rerun once for the pair; never decided by a
                # model, and an ancestry that cannot be read is a wait.
                if spent.head_has_upstream is None:
                    return step("wait")
                if spent.head_has_upstream is False:
                    return _sync(step, exhausted, spent, conflicting=False)
                # A red the body causes is never rerun: the old event would read the old body.
                return pr_body_step() if state.cause == "pr_body" else step("rerun")
            if _red_on_base_only(facts):
                return step("escalate")
            if state.cause == "pr_body":
                return pr_body_step()
            return step("rerun") if spent.reruns_on_head == 0 else pass_("fix", blocking_owners)
        case "checks_failed":
            if facts.failed_step == "conflict":
                return _regenerate_or_sync(
                    step, exhausted, spent, regenerable=regenerable, conflicting=True
                )
            if spent.checks_rerun_on_head:
                return pass_("fix", blocking_owners)
            return step("rerun") if spent.reruns_on_head == 0 else pass_("fix", blocking_owners)
        case "merge_conflict":
            return _regenerate_or_sync(
                step, exhausted, spent, regenerable=regenerable, conflicting=True
            )
        case "attempts_exhausted":
            return _sync(step, exhausted, spent, conflicting=False)
        case "adr_number_taken":
            if facts.adr_naming == "dated" and facts.adr_collision is not None:
                # GH-611, the owner's rule: a product that names ADRs by date renames the
                # branch's numbered ADR and asks nobody, whatever was asked or decided before;
                # never `apply_adr_decision`. A decline is final on the head, the cap is spent
                # by retries as well; then one question, then nothing.
                if spent.renumbers < LANDING_RENUMBERS_MAX and spent.declined_on_head == 0:
                    return step("renumber")
                return step("none") if adr_escalated else step("escalate_adr")
            # A clean renaming has its own capped step; anything else -- an ambiguous result,
            # or a renaming past its cap -- is asked once of the human and never restarted: no
            # Developer picks an ADR number, and a restart would meet the same number again.
            if isinstance(facts.adr_collision, Renaming) and (
                spent.renumbers < LANDING_RENUMBERS_MAX
            ):
                return step("renumber")
            if adr_decision_due or adr_auto_due:
                return step("apply_adr_decision")
            return step("none") if adr_escalated else step("escalate_adr")
        case "merge_failed":
            return exhausted()
        case "master_moved":
            return step("wait")
        case "stack_parent_unmerged":
            # GH-859: waiting for the parent costs nothing; a slow Head yields by `HEAD_BUDGET`.
            # GH-885: a head that cannot be fetched is waited on for `STACK_UNFETCHABLE_WAIT` only
            # (the caller computed `unfetchable_expired`), then it is the stacked escalation.
            if facts.stack is not None and facts.stack.unfetchable_expired is True:
                return LandingStep("escalate", refusal, stack_since=facts.stack.unfetchable_since)
            return step("wait")
        case "stack_restack_due":
            # GH-859: one merge of master into the child, never a rebase (the parent's commits
            # stay where they are); past the sync budgets it is the escalation (`exhausted`).
            return _sync(step, exhausted, spent, conflicting=False)
        case "thread_unread":
            # The issue thread could not be read this round: nobody's to act on, nothing to spend
            # or write (no landing entry, no backoff). The next round reads it again; a Head whose
            # read keeps failing yields by `HEAD_BUDGET`.
            return step("wait")
        case _:
            # Only a refusal of `HUMAN_OWNED_REFUSALS` gets here (answered above); a new refusal
            # that is neither listed nor given a case fails `test_every_none_refusal_is_owned`.
            return step("none")


def _red_on_base_only(facts: rules.MergeFacts) -> bool:
    """Whether every failing required check is also red on the base branch (GH-371): the
    refusal is then not the task's to fix. False without a verdict to cover or a name red on
    the base."""
    if not facts.ci_red_on_base or facts.ci_verdict is None or not facts.ci_verdict.failing:
        return False
    verdict = facts.ci_verdict
    names = verdict.red_names
    if not names:
        # A verdict built by hand without `red` (every production one carries it, GH-535):
        # the matcher names the declared checks its failing runs belong to.
        claimed = ci.runs_of(verdict.failing, facts.ci_required)
        names = tuple(name for name, runs in claimed.items() if runs)
    return bool(names) and set(names) <= set(facts.ci_red_on_base)


def _sync(
    step: Callable[..., LandingStep],
    exhausted: Callable[[], LandingStep],
    spent: LandingSpent,
    *,
    conflicting: bool,
) -> LandingStep:
    """`sync_master` while the sync budgets last: the task-wide one, the unsynced one and, for
    a sync known to conflict, the per-sha conflict one. No pass budget is asked (GH-330)."""
    if (
        spent.syncs >= LANDING_SYNCS_MAX
        or spent.unsynced_for_upstream >= LANDING_UNSYNCED_MAX
        or (conflicting and spent.conflicting_syncs_for_upstream >= LANDING_CONFLICT_SYNCS_MAX)
    ):
        return exhausted()
    return step("sync_master")


def _regenerate_or_sync(
    step: Callable[..., LandingStep],
    exhausted: Callable[[], LandingStep],
    spent: LandingSpent,
    *,
    regenerable: bool,
    conflicting: bool,
) -> LandingStep:
    """The step of a confirmed conflict (GH-1249): `regenerate_master` while the caller can
    regenerate, the sha's quota (`LANDING_REGENERATIONS_MAX`) is not spent and the head has no
    failed regeneration of its own; otherwise exactly the `_sync` it was. The one place that
    chooses it and lists what falls through (a failed or spent regeneration, whatever the cause:
    `generate_failed`, `checks_red`, `mixed`, `unknown`). It reads none of the sync budgets."""
    if (
        regenerable
        and spent.regenerations_for_upstream < LANDING_REGENERATIONS_MAX
        and not spent.regeneration_failed_on_head
    ):
        return step("regenerate_master")
    return _sync(step, exhausted, spent, conflicting=conflicting)


def _verdict_sync(
    step: Callable[..., LandingStep], exhausted: Callable[[], LandingStep], spent: LandingSpent
) -> LandingStep:
    """The `sync_master` a `sync` verdict asks for: only the task-wide and the unsynced budgets
    can refuse it, never the per-sha conflict one."""
    if spent.syncs >= LANDING_SYNCS_MAX or spent.unsynced_for_upstream >= LANDING_UNSYNCED_MAX:
        return exhausted()
    return step("sync_master")


def after_diagnosis(
    verdict: DiagnosisVerdict | None,
    spent: LandingSpent,
    restart_depth: int,
    ledger_only: bool = False,
    restored: bool = False,
    non_code: bool = False,
) -> Literal["sync_master", "restart", "escalate"]:
    """What a delivered diagnosis leads to, the only place a verdict becomes an action
    (GH-330): `sync_master` for a `sync` verdict while the sha's verdict-sync budget and the
    task-wide and unsynced ones last; otherwise `restart` while `restart_depth` is under
    `RESTART_DEPTH_MAX`, else `escalate`. `unlandable` and a missing verdict (a document
    written before verdicts) take the second path. A `ledger_only` refusal (GH-374) never
    restarts: no code change resolves ledger state, so it escalates. Neither does a `restored`
    task (`rules.restored`, GH-406): bringing it back from its archive is the human choosing not
    to start over, so what is not a sync is the human's again. A `non_code` failure (GH-610: the
    pull request body, a CI that did not run) never restarts either: nothing a rebuilt branch
    contains fixes it, so it escalates; a `sync` verdict is still taken, as it needs no code."""
    if (
        verdict == VERDICT_SYNC
        and spent.verdict_sync_due
        and spent.verdict_syncs_for_upstream < LANDING_VERDICT_SYNCS_MAX
        and spent.syncs < LANDING_SYNCS_MAX
        and spent.unsynced_for_upstream < LANDING_UNSYNCED_MAX
    ):
        return "sync_master"
    if ledger_only or restored or non_code:
        return "escalate"
    return "restart" if restart_depth < RESTART_DEPTH_MAX else "escalate"


def blocking_owners(state: TaskState) -> tuple[str, ...]:
    """The subtasks that own an open `blocking` record, in the order the table first raised
    them: the units a `fix` reopens, wherever the approval stands (a sibling's blocking
    record is not settled by the integration's approval). A name that is not a subtask of
    the document is no owner."""
    owners: list[str] = []
    for row in rules.open_findings(state):
        if row["severity"] != "blocking":
            continue
        owners.extend(name for name in rules.row_owners(state, row) if name not in owners)
    return tuple(owners)


def important_owners(state: TaskState) -> tuple[str, ...]:
    """The units the final important pass reopens: the owners of the task's own open
    `important` rows (`rules.important_partition`) and, when a `plan` row is open, the
    reviewed unit. An `outside` row owns none."""
    part = rules.important_partition(state)
    units = list(part.owned)
    if part.plan and (reviewed := rules.reviewed_unit_name(state)) and reviewed not in units:
        units.append(reviewed)
    return tuple(units)


def review_carries(
    conflicted: bool,
    merge_paths: Iterable[str],
    branch_paths: Iterable[str],
    landed_paths: Iterable[str] = (),
) -> bool:
    """Whether the Tech Lead's verdict on the branch stands for the head after a sync: the
    merge was clean and the paths it brought in are disjoint from the branch's own. The
    paths a landed slice of this very task brought (`landed_paths`, GH-297) are not master's
    doing and do not count against the branch."""
    if conflicted:
        return False
    return (set(merge_paths) - set(landed_paths)).isdisjoint(branch_paths)


RESOLUTION_LINES_MAX = 600
"""Lines of resolution text the reviewer is sent (GH-589, ADR-0089). Above it the pass is
`full` with cause `over_cap`: the text is never truncated. Declared, not measured."""


StepKind = Literal["upstream_merge", "own_commit", "foreign_merge", "regeneration"]
"""What one commit of the chain is: an upstream merge, the branch's own commit, a merge of
something else, or a one-parent commit the system recorded as a regeneration (GH-976)."""


@dataclass(frozen=True)
class ScopeStep:
    """One commit on the first-parent chain from the accepted tip to the head. `text` is the
    remerge-diff of a merge, or the diff of an own commit; `""` when there is none. `paths` are
    the paths the step adds beyond git's own merge of its parents: for a merge the paths of its
    remerge-diff (empty when clean), for a one-parent commit the paths it touches. A step with
    `text` and no `paths` is one whose paths could not be told, and is never covered."""

    sha: str
    kind: StepKind
    text: str
    paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class ScopeFacts:
    """What `review_scope` decides from, gathered by the application. `reviewed` is the
    accepted tip (`None`: no review yet); `readable` is False when git could not say, and
    `unreadable_cause` then names why; `reviewed_is_ancestor` says the accepted tip is an
    ancestor of the head; `system_merge` says the system made the merge of the upstream
    itself (informational: a clean merge carries whoever made it); `steps` is the
    first-parent chain from the accepted tip to the head, oldest first; `docs` is the
    product's docs block at the task base, `None` when it declares none or no step needed it."""

    reviewed: str | None
    readable: bool
    unreadable_cause: Literal["unreadable", "no_remerge_diff"] | None
    reviewed_is_ancestor: bool
    system_merge: bool
    steps: tuple[ScopeStep, ...]
    docs: Docs | None = None


_DIFF_HEADER = "diff --git "


def diff_paths(text: str) -> tuple[str, ...] | None:
    """The paths a diff names, from its `diff --git a/X b/Y` headers: both sides of each, once,
    in first-seen order; `()` for the empty text. `None` when a path cannot be told for sure: a
    header with a quoted path, one whose ` b/` split is ambiguous or absent, or a non-empty
    text with no header at all."""
    if not text:
        return ()
    found: dict[str, None] = {}
    headers = 0
    for line in text.splitlines():
        if not line.startswith(_DIFF_HEADER):
            continue
        headers += 1
        rest = line[len(_DIFF_HEADER) :]
        splits = [m.start() for m in re.finditer(" b/", rest)]
        if '"' in rest or not rest.startswith("a/") or len(splits) != 1:
            return None
        found[rest[2 : splits[0]]] = None
        found[rest[splits[0] + 3 :]] = None
    return tuple(found) if headers else None


@dataclass(frozen=True)
class ScopeVerdict:
    """What a review pass covers: `scope`, the single `cause` that gave it, and for
    `resolution` the text the reviewer reads (`""` otherwise). `touched` is the paths the
    chain's steps touch, filled only by `review_scope` and only for `carried` (`()` otherwise)."""

    scope: ReviewScope
    cause: ScopeCause
    text: str
    touched: tuple[str, ...] = ()


def verifier_carry_ok(verdict: ScopeVerdict, remit: rules.CarryRemit) -> bool:
    """Whether a verifier may be skipped on a head carried on `verdict` (GH-1229): only a
    `carried` verdict, and only when none of the paths it touched falls under the verifier's
    remit. The one place that compares paths against a remit (string prefix); pure, it
    reads neither git nor any recorded `review_scopes` row."""
    if verdict.scope != "carried":
        return False
    return not any(path.startswith(prefix) for path in verdict.touched for prefix in remit.prefixes)


def _full(cause: ScopeCause) -> ScopeVerdict:
    return ScopeVerdict("full", cause, "")


def _covered(step: ScopeStep, docs: Docs | None) -> bool:
    """Whether the step adds nothing but what the docs command owns: it has paths and every
    one is under `docs.paths`. The one place `docs.owned` is applied to a step's paths."""
    return docs is not None and bool(step.paths) and all(owned(docs, p) for p in step.paths)


def review_scope(facts: ScopeFacts) -> ScopeVerdict:
    """What the review of a head covers (GH-589, GH-976, ADR-0089): the only place that decides
    carried / resolution / full. The first condition that holds wins, each one names one
    cause. An effective own commit is an own commit, or a regeneration that is not covered; a
    chain whose only steps with text are covered carries as `regenerated`. The text of a
    `resolution` is never truncated: above `RESOLUTION_LINES_MAX` the pass is `full`."""
    steps = facts.steps
    kinds = [step.kind for step in steps]
    if facts.reviewed is None:
        return _full("first")
    if not facts.readable:
        return _full(facts.unreadable_cause or "unreadable")
    if not facts.reviewed_is_ancestor:
        return _full("rewritten")
    if not steps or (
        "upstream_merge" not in kinds and any(kind != "regeneration" for kind in kinds)
    ):
        return _full("no_merge")
    if "foreign_merge" in kinds:
        return _full("foreign_merge")
    effective = [
        step.kind == "own_commit"
        or (step.kind == "regeneration" and not _covered(step, facts.docs))
        for step in steps
    ]
    if "upstream_merge" in kinds and any(effective[: kinds.index("upstream_merge")]):
        return _full("own_before_merge")
    texted = [step for step in steps if step.text]
    touched = tuple(dict.fromkeys(path for step in steps for path in step.paths))
    if not any(effective) and not texted:
        return ScopeVerdict("carried", "clean", "", touched)
    if (
        not any(effective)
        and facts.docs is not None
        and all(_covered(s, facts.docs) for s in texted)
    ):
        return ScopeVerdict("carried", "regenerated", "", touched)
    shown = [
        step
        for step, own in zip(steps, effective, strict=True)
        if step.text or step.kind == "own_commit" or own
    ]
    text = "\n".join(
        f"## {step.sha[:12]} ({step.kind})\n{step.text or '(no changes)'}".rstrip("\n")
        for step in shown
    )
    if len(text.splitlines()) > RESOLUTION_LINES_MAX:
        return _full("over_cap")
    return ScopeVerdict("resolution", "resolved", text)


def scope_patch(
    subtasks: Mapping[str, Subtask],
    unit: str,
    verdict_scope: ReviewScope,
    cause: ScopeCause,
    base: str | None,
    head: str,
    at: str,
) -> tuple[dict[str, Subtask], ReviewScopeRecord]:
    """The single writer of what a review pass left (GH-589): `subtasks` with `unit`'s
    `reviewed_head` moved to `head` -- and `reviewed_head_carried_from` set to `base` only
    when the scope is `carried`, cleared otherwise -- and the `ReviewScopeRecord` for the
    same pass. The caller puts both in one patch, so the head and its record never part.
    `at` is ISO 8601 UTC, given by the caller."""
    unit_state: Subtask = {**subtasks[unit], "reviewed_head": head}
    if verdict_scope == "carried" and base is not None:
        unit_state["reviewed_head_carried_from"] = base
    else:
        unit_state.pop("reviewed_head_carried_from", None)
    record: ReviewScopeRecord = {
        "unit": unit,
        "head": head,
        "base": base,
        "scope": verdict_scope,
        "cause": cause,
        "at": at,
    }
    return {**subtasks, unit: unit_state}, record


SLICE_REFUSALS_MAX = 2
"""Times one exact set of units may be refused as a slice before `slice_or_restart` stops
proposing it (GH-297); declared, not measured."""


@dataclass(frozen=True)
class Slice:
    """A set of approved units the landing merges on their own (GH-297): a strict prefix of
    the pending ones in topological order, closed under `depends_on`."""

    units: tuple[str, ...]


@dataclass(frozen=True)
class SliceUnit:
    """An approved unit and the units it depends on, as the plan says."""

    name: str
    depends_on: tuple[str, ...] = ()


@dataclass(frozen=True)
class SliceInputs:
    """The facts `slice_or_restart` decides from, gathered by the application. `approved` is
    the approved units in plan order; `carries` says per unit whether `review_carries` holds
    against what master changed since its base; `integration_paths` is what the integrator's
    work touches (`None`: it could not be built); `unit_paths` what each unit touches;
    `landed` the units whose `reviewed_head` is already an ancestor of master (`slice_landed`);
    `refused` the failed `land_slice` entries per set of units (`refused_slices`);
    `blocking_units` the units that own an open blocking row; `readable` whether every fact
    above could be read."""

    approved: tuple[SliceUnit, ...]
    carries: Mapping[str, bool]
    integration_paths: frozenset[str] | None
    unit_paths: Mapping[str, frozenset[str]]
    landed: frozenset[str]
    refused: Mapping[tuple[str, ...], int]
    blocking_units: frozenset[str]
    readable: bool
    stacked: bool = False


def _pending(inputs: SliceInputs) -> list[SliceUnit]:
    return [unit for unit in inputs.approved if unit.name not in inputs.landed]


def _topological(pending: Sequence[SliceUnit], landed: frozenset[str]) -> list[SliceUnit]:
    """`pending` with every unit after the ones it depends on, plan order among the free
    ones. A unit whose dependency is neither landed nor pending (not approved), or that is
    in a cycle, never comes out: nothing that needs it can be landed either."""
    done = set(landed)
    ordered: list[SliceUnit] = []
    waiting = list(pending)
    while True:
        ready = next((u for u in waiting if all(d in done for d in u.depends_on)), None)
        if ready is None:
            return ordered
        ordered.append(ready)
        done.add(ready.name)
        waiting.remove(ready)


def _clean(inputs: SliceInputs, unit: SliceUnit) -> bool:
    paths = inputs.unit_paths.get(unit.name)
    return (
        inputs.integration_paths is not None
        and paths is not None
        and inputs.carries.get(unit.name) is True
        and unit.name not in inputs.blocking_units
        and paths.isdisjoint(inputs.integration_paths)
    )


def slice_or_restart(inputs: SliceInputs) -> Slice | RestartWhy:
    """The one place a landing decides to land a slice or to restart (GH-297). The slice is
    the largest strict prefix of the pending units (approved, not landed), in topological
    order, whose units all carry, own no open blocking row, touch none of the integrator's
    paths and were not refused `SLICE_REFUSALS_MAX` times as that exact set. Otherwise the
    closed reason: `unreadable`, `single_unit`, `no_clean_slice`, or `slice_refused` when
    the clean prefixes were all refused."""
    if not inputs.readable:
        return "unreadable"
    if inputs.stacked:
        # GH-859: a slice is cut from the task's branch, which a stacked task shares with its
        # parent; no unit is looked at.
        return "no_clean_slice"
    pending = _pending(inputs)
    if len(pending) < 2:
        return "single_unit"
    if inputs.integration_paths is None:
        return "no_clean_slice"
    ordered = _topological(pending, inputs.landed)
    clean = 0
    while clean < len(ordered) and _clean(inputs, ordered[clean]):
        clean += 1
    candidates = [
        tuple(unit.name for unit in ordered[:size])
        for size in range(min(clean, len(pending) - 1), 0, -1)
    ]
    if not candidates:
        return "no_clean_slice"
    for units in candidates:
        if _refusals(inputs.refused, units) < SLICE_REFUSALS_MAX:
            return Slice(units)
    return "slice_refused"


def _refusals(refused: Mapping[tuple[str, ...], int], units: tuple[str, ...]) -> int:
    return sum(count for key, count in refused.items() if set(key) == set(units))


def integration_blocked(inputs: SliceInputs) -> bool:
    """Whether some pending unit touches the integrator's paths: what the restart comment
    calls `(integration work)`. Unknown integration paths block nothing."""
    if inputs.integration_paths is None:
        return False
    return any(
        not inputs.unit_paths.get(unit.name, frozenset()).isdisjoint(inputs.integration_paths)
        for unit in _pending(inputs)
    )


def slice_landed(units: Iterable[str], ancestry: Mapping[str, bool]) -> bool:
    """Whether every unit's `reviewed_head` is an ancestor of master (`ancestry` per unit,
    from `Workspace.is_ancestor`): git's word, never `landed_slices` alone. A unit whose
    ancestry was not read, or no unit at all, has not landed."""
    names = tuple(units)
    return bool(names) and all(ancestry.get(name) is True for name in names)


def abandoned_by_slices(
    units: Sequence[str],
    ancestry: Mapping[str, bool | None],
    *,
    pr_abandoned: bool,
    status: str | None,
    escalated: str | None,
    pull_request: str | None,
    abandoned_ref: str,
) -> Literal["close", "rerun"] | None:
    """What the poller does with a task whose pull request was read closed unmerged
    (`pr_abandoned`) and which landed slices (GH-334). `units` are the plan's subtasks,
    `integration` excluded; `ancestry` says per unit whether its `reviewed_head` is an
    ancestor of master (`None`: git could not be read). Git's word, never `landed_slices`
    alone: any unit with unread ancestry, or no unit at all, decides nothing, so an unread
    ancestry never closes. `close` when every unit landed. `rerun` otherwise, only for a
    task still `ready_for_review`, not escalated, whose document points at the very pull
    request read closed; a task a person or another path moved on is left alone."""
    if not pr_abandoned or not units:
        return None
    states = [ancestry.get(unit) for unit in units]
    if any(state is None for state in states):
        return None
    if all(state is True for state in states):
        return "close"
    if status == "ready_for_review" and not escalated and pull_request == abandoned_ref:
        return "rerun"
    return None


def slice_refs(landed: Sequence[LandedSlice] | None) -> list[str]:
    """The pull requests of the slices in a `landed_slices` list, in the order they landed;
    the unit ids of a record that kept no pull request. Whatever a hand-edited document holds
    that is not a record is skipped."""
    refs: list[str] = []
    for item in landed or ():
        if not isinstance(item, Mapping):
            continue
        reference, units = item.get("pull_request"), item.get("units")
        if isinstance(reference, str) and reference:
            refs.append(reference)
        elif isinstance(units, list):
            refs.extend(unit for unit in units if isinstance(unit, str))
    return refs


def slices_closed(refs: Sequence[str], at: str) -> SlicesClosedPatch:
    """The document patch that closes a task whose every unit landed through slices (GH-334):
    `closed_at` and `closed_by_slices` (the slices' pull requests). Never `delivery_outcome`:
    nobody judged a delivery, so no reader may count it as one."""
    return {"closed_at": at, "closed_by_slices": list(refs)}


def slice_facts(
    slice_: Slice,
    state: TaskState,
    *,
    task_id: str,
    slice_head: str | None,
    built_clean: bool,
    contains_reviewed: Mapping[str, bool],
    carries: Mapping[str, bool],
    pr_state: str | None,
    pr_head: str | None,
    in_eval_set: bool | None,
    touched_paths: tuple[str, ...] | None,
    current_master: str | None,
    attempts: int = 0,
    checks_head: str | None = None,
    checks_master: str | None = None,
    checks_passed: bool | None = None,
    merge_failures: int = 0,
    merge_failure: rules.MergeFailure | None = None,
    failed_step: presubmit.FailedStep | None = None,
    ci_required: tuple[str, ...] = (),
    ci_plan_only: tuple[str, ...] = (),
    ci_head: str | None = None,
    ci_verdict: ci.CiVerdict | None = None,
    ci_unreadable: ci.CiUnreadable | None = None,
    ci_fresh: bool | None = None,
    ci_waited_s: float | None = None,
    ci_unreported: tuple[str, ...] = (),
    ci_reported: tuple[str, ...] = (),
    followups_filed: bool = False,
    important_pass_done: bool = False,
) -> rules.MergeFacts:
    """The `MergeFacts` of a slice's pull request, the only builder of them (GH-297);
    `rules.auto_merge_decision` alone decides whether it merges. The head stands as reviewed
    only when every unit is approved, carries, has its `reviewed_head` contained in the slice
    and the slice built clean; a unit that does not carry leaves `head_not_reviewed`. Only the
    rows owned by the slice's units are counted, and `open_outside` is 0: a row of a unit left
    out is that unit's. `pr_state`/`pr_head` are the slice pull request's, the checks and the
    CI are over the slice's own paths, `in_eval_set` is the task's."""
    units = slice_.units
    subtasks = state.get("subtasks", {})
    approved = bool(units) and all(
        subtasks.get(name, {}).get("status") == "approved" for name in units
    )
    reviewed = (
        approved
        and built_clean
        and all(carries.get(name) is True and contains_reviewed.get(name) is True for name in units)
    )
    owned = [
        row for row in rules.open_findings(state) if set(rules.row_owners(state, row)) & set(units)
    ]
    perf_convened, perf_verdict, perf_head = rules.perf_merge_facts(state)
    drawing_record = rules.drawing_merge_facts(state)
    return rules.MergeFacts(
        task_id=task_id,
        # GH-859: only `stacking` reads the record. No fact of the parent is read for a slice, so
        # a readable record is every fact unknown (`stack_parent_unmerged`) and an unreadable
        # one is `stack_base_orphaned`: a slice of a stacked task never merges.
        stack=stacking.facts_of(state),
        status=state.get("status"),
        # GH-784: a slice lands only from the task's own landing, which the merge decision of the
        # task already held when an owner escalation was open; the slice adds no read of it.
        open_escalation=False,
        # A slice reads no thread, so `thread_unread` keeps its default `False`.
        reviewed_unit_approved=approved,
        reviewed_head=slice_head if reviewed else None,
        open_blocking=sum(1 for row in owned if row["severity"] == "blocking"),
        open_important=sum(1 for row in owned if row["severity"] == "important"),
        open_outside=0,
        important_pass_done=important_pass_done,
        pr_state=pr_state,
        pr_head=pr_head,
        in_eval_set=in_eval_set,
        touched_paths=touched_paths,
        ci_untrusted=rules.ci_untrusted(touched_paths),
        ci_dispatched=rules.ci_dispatched(state.get("full_checks"), pr_head),
        attempts=attempts,
        checks_head=checks_head,
        checks_master=checks_master,
        checks_passed=checks_passed,
        current_master=current_master,
        merge_failures=merge_failures,
        merge_failure=merge_failure,
        failed_step=failed_step,
        ci_required=ci_required,
        ci_plan_only=ci_plan_only,
        ci_head=ci_head,
        ci_verdict=ci_verdict,
        ci_unreadable=ci_unreadable,
        ci_fresh=ci_fresh,
        ci_waited_s=ci_waited_s,
        ci_unreported=ci_unreported,
        ci_reported=ci_reported,
        followups_filed=followups_filed,
        perf_convened=perf_convened,
        perf_verdict=perf_verdict,
        perf_head=perf_head,
        drawing_checked=drawing_record.checked,
        drawing_head=drawing_record.head,
        drawing_open=drawing_record.open,
        drawing_empty=drawing_record.empty,
    )


def refused_slices(entries: Sequence[Mapping[str, object]]) -> dict[tuple[str, ...], int]:
    """The failed `land_slice` entries of the `landing` list per set of units (`slice_units`
    in the order recorded): finished without `resolved_at`. Input of `SliceInputs.refused`."""
    counts: dict[tuple[str, ...], int] = {}
    for entry in entries:
        units = entry.get("slice_units")
        if (
            entry.get("step") == "land_slice"
            and rules.entry_closed(entry)
            and not entry.get("resolved_at")
            and isinstance(units, list)
            and all(isinstance(unit, str) for unit in units)
        ):
            key = tuple(str(unit) for unit in units)
            counts[key] = counts.get(key, 0) + 1
    return counts


def sync_epoch(entries: Sequence[Mapping[str, object]]) -> list[Mapping[str, object]]:
    """The `landing` entries a sync budget counts (GH-297): those after the last resolved
    `land_slice` entry, since a landed slice gives the rest a master worth syncing with
    again. `passes` is not counted from here, ever; with no `land_slice` entry this is
    every entry."""
    last = max(
        (
            index
            for index, entry in enumerate(entries)
            if entry.get("step") == "land_slice" and entry.get("resolved_at")
        ),
        default=-1,
    )
    return list(entries[last + 1 :])


@dataclass(frozen=True)
class LineChange:
    """One changed line of a rewrite: the `path` it is in, the line as it was (`old`) and as
    it is (`new`), either empty when the line was added or removed."""

    path: str
    old: str
    new: str


def line_changes(path: str, old: str, new: str) -> list[LineChange]:
    """The lines that differ between two texts of `path`, paired in order; the side a line
    has no counterpart on is empty."""
    before, after = old.splitlines(), new.splitlines()
    found: list[LineChange] = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
        if tag != "equal":
            found.extend(
                LineChange(path, x, y)
                for x, y in zip_longest(before[i1:i2], after[j1:j2], fillvalue="")
            )
    return found


def renumber_carries(changes: Sequence[LineChange]) -> bool:
    """Whether the Tech Lead's verdict stands for the head after a renumber (GH-229): every
    changed line is under `docs/` or is, on both sides, a `#` comment line once its leading
    whitespace is stripped. A docstring, a string literal or a trailing comment is code that
    runs or is read by a tool, so it does not carry. The twin of `review_carries`, which
    decides the same for a sync merge."""

    def comment(line: str) -> bool:
        return not line.strip() or line.lstrip().startswith("#")

    return all(
        change.path.startswith("docs/") or (comment(change.old) and comment(change.new))
        for change in changes
    )


def already_dispatched(
    landing: Sequence[Mapping[str, object]],
    head: str,
    step: str,
    upstream: str | None,
    *,
    unstarted: bool = False,
    names: Sequence[str] = (),
    decision_at: str | None = None,
    stack_since: str | None = None,
) -> bool:
    """Whether `(head, step)` is already in the document's `landing` list: the idempotency
    key, written before the dispatch. A diagnose entry that never delivered is an attempt
    (`diagnose_retry`), not a taken step; so is a sync closed with `lacks` (GH-267), which
    the unsynced budget counts instead. A `sync_master` entry blocks only when its `upstream`
    is also `upstream` (GH-330): a sync for an earlier master sha never blocks the one for the
    current sha; an entry without an `upstream` (written before) blocks on its head. A delivered
    diagnose whose verdict is `sync` never blocks: the next diagnosis is the second look at the
    sha. A `land_slice` is never taken for good (GH-297): an open one is continued by its
    executor, a refused one is retried until `SLICE_REFUSALS_MAX`, and a landed one leaves
    other units to land on the same head. An `escalate_adr` is taken only once it is resolved
    (GH-412): an entry recorded without its comment posted does not silence the next round.
    With `unstarted` (`rules.landing_pass` says the pass is `unstarted`, GH-450) the last entry
    is recorded and the executor never reopened anything, so it is not taken and `land` runs it
    again on the same entry. An `escalate` asked with `names` (GH-485) is taken only by an entry
    that recorded the same names, so a new set of wrong names is asked again on the same head. An
    `escalate_adr` is taken as `adr_asked` says (GH-544), and an `apply_adr_decision` only by an
    entry of the same head recorded for the same `decision_at`, or, with no `decision_at`, by the
    rule's own (`decided_by: rule`, D-be76583a). An `escalate` of
    `stack_parent_unmerged` that carries `stack_since` (GH-885) is taken when the caller passes no
    `stack_since` or the entry's own, and not taken for another one: a released wait that ran out
    again is asked again on the same head. An entry without `stack_since` is taken as before."""

    stamped = _release_time(landing, head) if step == "rerun" else None

    unstarted_entry = landing[-1] if unstarted and landing else None

    def taken(entry: Mapping[str, object]) -> bool:
        if entry.get("head") != head or entry.get("step") != step or "lacks" in entry:
            return False
        if entry is unstarted_entry:
            return False  # GH-450: recorded, the executor never reopened anything
        if stamped is not None:
            # GH-442: a rerun recorded before the CI release is not the one the release owes.
            at = _aware(entry.get("at"))
            if at is not None and at < stamped:
                return False
        if step == "diagnose":
            return entry.get("delivered") is True and entry.get(VERDICT_KEY) != VERDICT_SYNC
        if step == "sync_master":
            recorded = entry.get(UPSTREAM_KEY)
            return not isinstance(recorded, str) or recorded == upstream
        if step == "escalate_adr":
            refusal = entry.get("refusal")
            return adr_asked(landing, head, refusal if isinstance(refusal, str) else None)
        if step == "apply_adr_decision":
            if decision_at is None:  # D-be76583a: the rule's own try, once per head
                return entry.get("decided_by") == "rule"
            return entry.get("decision_at") == decision_at
        if step == "escalate_api_break":
            return bool(entry.get("resolved_at"))  # GH-610: asked only once the comment is posted
        if step == "renumber":
            return entry.get("outcome") != "retry"  # GH-611: a transient end is tried again
        if (
            step == "escalate"
            and entry.get("refusal") == "stack_parent_unmerged"
            and "stack_since" in entry
        ):
            return stack_since is None or entry["stack_since"] == stack_since
        if step == "escalate" and names:
            return entry.get("names") == list(names)
        if step == "escalate" and entry.get("refusal") == "ci_no_verdict":
            return not entry.get("released_at")  # GH-463: a released pair owes a new escalation
        return True

    return step != "land_slice" and any(taken(entry) for entry in landing)


def adr_asked(entries: Sequence[Mapping[str, object]], head: str, refusal: str | None) -> bool:
    """Whether an `escalate_adr` question is still pending on `head` for `refusal` (GH-544): a
    *resolved* `escalate_adr` entry of that head and refusal placed after the last
    `apply_adr_decision` entry of the same head. The one reader of that fact: the table's
    `adr_escalated` and `already_dispatched` both call it, and nothing reads the entry's
    `resolved_at` on its own."""
    last_applied = max(
        (
            index
            for index, entry in enumerate(entries)
            if entry.get("step") == "apply_adr_decision" and entry.get("head") == head
        ),
        default=-1,
    )
    return any(
        entry.get("step") == "escalate_adr"
        and entry.get("head") == head
        and entry.get("refusal") == refusal
        and bool(entry.get("resolved_at"))
        and not entry.get("naming_released")  # GH-611: a numeric question the dated rule released
        for entry in entries[last_applied + 1 :]
    )


_ADR_DECISION_SPENT: frozenset[str] = frozenset(
    {"applied", "out_of_bounds", "role_failed", "checks_red", "still_colliding"}
)

GATE_TIER_UNREADABLE = "unreadable"
"""What `entry_of` keeps for a `gate_tier` that is not a string: still a `gate_tier`, so its
`checks_red` still spends its slot."""


def _moves_key(moves: object) -> tuple[tuple[str, str], ...] | None:
    """`moves` as a tuple of `(old, new)` tuples, whether it is a YAML list of lists or a
    `Renaming.moves`; `None` when it is not a sequence of pairs of strings."""
    if not isinstance(moves, Sequence) or isinstance(moves, str):
        return None
    pairs: list[tuple[str, str]] = []
    for pair in moves:
        if (
            isinstance(pair, str)
            or not isinstance(pair, Sequence)
            or len(pair) != 2
            or not all(isinstance(part, str) for part in pair)
        ):
            return None
        pairs.append((pair[0], pair[1]))
    return tuple(pairs)


def _bounds_of(entry: Mapping[str, object]) -> int:
    """The `ADR_EDIT_BOUNDS` an `apply_adr_decision` entry ran under: its `bounds` when an int
    (not a bool), 1 otherwise, which is how every entry written before GH-576 reads."""
    bounds = entry.get("bounds")
    return bounds if isinstance(bounds, int) and not isinstance(bounds, bool) else 1


def adr_decisions_spent(
    entries: Sequence[Mapping[str, object]], head: str, moves: Sequence[Sequence[str]]
) -> int:
    """The `apply_adr_decision` entries that used a slot of `LANDING_ADR_DECISIONS_MAX` for the
    collision (`head`, `moves`): those whose `outcome` is one of `_ADR_DECISION_SPENT` (the closed
    set but `stale_moves`, GH-570, `git_failed`, `no_collision` and `ambiguous`, GH-582) and whose
    `bounds` is `ADR_EDIT_BOUNDS` (GH-576: an apply that ran under other bounds gave its slot back;
    a missing `bounds` is 1). GH-585: `checks_timeout` is not in the set, and a `checks_red` with
    no `gate_tier` key at all (judged against the whole suite, before the apply gate ran the
    delivery tier) gives its slot back; one with any `gate_tier`, even an unknown one, counts. The
    one reader of `bounds` and of `gate_tier`, and the one
    counter of the cap: the step table, `release_asked` and the question the
    owner reads all call it. Read over all entries, as `renumbers` is, so a restoration does not
    give a slot back (GH-544).

    An apply belongs to the key when its `head` is `head` and its `decision_at` is the
    `released_at` of an `escalate_adr` entry of the same head whose recorded `moves`, normalized
    to tuples of `(old, new)` tuples, equal `moves` normalized. An apply that cannot be matched
    (no `decision_at`, no such question, a question with no `moves`) counts against every key of
    its head; one with no `head` counts against every key, so an older document is never looser
    than the per-task count was."""
    key = _moves_key(moves)
    spent = 0
    for entry in entries:
        if (
            entry.get("step") != "apply_adr_decision"
            or entry.get("outcome") not in _ADR_DECISION_SPENT
            or _bounds_of(entry) != ADR_EDIT_BOUNDS
            # GH-585: a checks_red judged against the product's whole suite (no `gate_tier`) gives
            # its slot back; any value of the key, even an unknown one, keeps it spent.
            or (entry.get("outcome") == "checks_red" and "gate_tier" not in entry)
        ):
            continue
        applied_on = entry.get("head")
        if applied_on is None:
            spent += 1
        elif applied_on == head and _answers(entries, entry, head, key):
            spent += 1
    return spent


def _answers(
    entries: Sequence[Mapping[str, object]],
    apply: Mapping[str, object],
    head: str,
    key: tuple[tuple[str, str], ...] | None,
) -> bool:
    """Whether `apply` (on `head`) counts against the collision `key`: it answers a question of
    that key, or answers none that can be told (`adr_decisions_spent`)."""
    decision_at = apply.get("decision_at")
    if not decision_at:
        return True
    recorded = [
        _moves_key(entry.get("moves"))
        for entry in entries
        if entry.get("step") == "escalate_adr"
        and entry.get("head") == head
        and entry.get("released_at") == decision_at
    ]
    if not recorded or recorded[-1] is None:
        return True
    return recorded[-1] == key


def adr_decision_due(
    live: Sequence[Mapping[str, object]],
    head: str,
    collision: Ambiguous | Renaming | None,
    every: Sequence[Mapping[str, object]],
) -> bool:
    """Whether an owner's decision on `head` is waiting for its `apply_adr_decision` (GH-544):
    the last `escalate_adr` entry of the head carrying `released_at` has no
    `apply_adr_decision` of the given `live` entries with that `decision_at`, `collision` is
    an `Ambiguous` with moves to apply, and the slots of that collision on `head` are not spent
    (`adr_decisions_spent` over `every` entry, so a restoration never gives a slot back,
    GH-570). The released entry need not carry `moves`: one written by GH-412 is eligible.
    Entries without `released_at`, or other heads', never count."""
    released_at = next(
        (
            entry.get("released_at")
            for entry in reversed(live)
            if entry.get("step") == "escalate_adr"
            and entry.get("head") == head
            and entry.get("released_at")
        ),
        None,
    )
    if released_at is None:
        return False
    if not isinstance(collision, Ambiguous) or not collision.moves:
        return False
    if adr_decisions_spent(every, head, collision.moves) >= LANDING_ADR_DECISIONS_MAX:
        return False
    return not any(
        entry.get("step") == "apply_adr_decision"
        and entry.get("head") == head
        and entry.get("decision_at") == released_at
        for entry in live
    )


def adr_auto_due(
    head: str,
    collision: Ambiguous | Renaming | None,
    every: Sequence[Mapping[str, object]],
) -> bool:
    """Whether the rule applies the renumbering of `head` on its own (D-be76583a): `ADR_AUTO_APPLY`
    is on, `collision` is an `Ambiguous` with moves whose reason is not `duplicate_own_number`, no
    `escalate_adr` question was ever recorded for `head` (over `every` entry, so a restoration does
    not give the automatic try back: once the owner was asked, or the try ended and asked, the
    owner decides) and the slots of that collision on `head` are not spent
    (`adr_decisions_spent`, the same cap as an owner's decision). Whether the `spots` fit
    `ADR_AUTO_SPOTS_MAX` is read where the collision is recomputed, `landing_adr`."""
    if not ADR_AUTO_APPLY or not isinstance(collision, Ambiguous) or not collision.moves:
        return False
    if collision.reason == "duplicate_own_number":
        return False
    if any(entry.get("step") == "escalate_adr" and entry.get("head") == head for entry in every):
        return False
    return adr_decisions_spent(every, head, collision.moves) < LANDING_ADR_DECISIONS_MAX


def adr_review_owed(entries: Sequence[Mapping[str, object]]) -> bool:
    """Whether the review an applied decision owes is still to be recorded (GH-544): the last
    `apply_adr_decision` with `outcome: applied` has no `re_review` entry after it, on any head,
    so a `sync_master` in between does not lose it. Feeds `LandingSpent.adr_review_owed`."""
    applied = max(
        (
            index
            for index, entry in enumerate(entries)
            if entry.get("step") == "apply_adr_decision" and entry.get("outcome") == "applied"
        ),
        default=None,
    )
    if applied is None:
        return False
    return not any(entry.get("step") == "re_review" for entry in entries[applied + 1 :])


def landing_open(state: TaskState) -> bool:
    """A landing pass is in flight: the last `landing` entry is not resolved and some
    subtask is reopened for it (`rules.landing_open`, where `resume_target` reads it)."""
    return rules.landing_open(state)


def landing_pass(state: TaskState) -> rules.LandingPass | None:
    """What the landing pass on the pull request is (`rules.landing_pass`, GH-450)."""
    return rules.landing_pass(state)


def landing_pass_live(state: TaskState) -> bool:
    """A landing pass a run must continue (`rules.landing_pass_live`, GH-450)."""
    return rules.landing_pass_live(state)


ESCALATING_STEPS = ("escalate", "escalate_adr", "escalate_ledger", "escalate_api_break")
"""The steps that ask a person once and leave the task to them until it is released."""


def waits_on_human(
    state: TaskState,
    head: str | None,
    refusal: rules.MergeRefusal | None,
    *,
    spent: LandingSpent,
    stopped: bool,
    needs_human: bool,
    stranded: bool,
) -> bool:
    """Whether the task belongs to a person (GH-588): the one definition, so the landing order
    never makes such a task its head, whatever its stamp or an open landing pass. True when the
    caller says the run `stopped`, `needs_human` or is `stranded`; the `refusal` is one of
    `HUMAN_OWNED_REFUSALS`; the document is `escalated` (a release clears it); `spent` says
    `unlandable` (the latest delivered diagnosis names no sync); or the last live `escalate`,
    `escalate_adr` or `escalate_ledger` entry of `head` carries no `released_at`. `spent` is the
    caller's `LandingSpent` of `head`: the diagnoses' reading is not repeated here. Pure."""
    if stopped or needs_human or stranded:
        return True
    if refusal in HUMAN_OWNED_REFUSALS or state.get("escalated") or spent.unlandable:
        return True
    asked = [
        entry
        for entry in live_entries(state)
        if entry.get("step") in ESCALATING_STEPS and entry.get("head") == head
    ]
    return head is not None and bool(asked) and not asked[-1].get("released_at")


def entry_of(raw: Mapping[str, object]) -> LandingEntry:
    """The `landing` entry `raw` says, each known key kept when it has its type."""
    out: LandingEntry = {}
    if isinstance(head := raw.get("head"), str):
        out["head"] = head
    if isinstance(step := raw.get("step"), str):
        out["step"] = step
    if isinstance(refusal := raw.get("refusal"), str):
        out["refusal"] = refusal
    if isinstance(at := raw.get("at"), str):
        out["at"] = at
    if isinstance(resolved := raw.get("resolved_at"), str):
        out["resolved_at"] = resolved
    for key in (
        UPSTREAM_KEY,
        "closed_at",
        "lacks",
        "slice_pull_request",
        "restart_why",
        "released_at",
        "ci_released",
        "naming_released",
        "decision_at",
        "head_after",
        "api_break_decided",
        "rejected",
        "stack_since",  # GH-885: the key `already_dispatched` reads must survive a rewrite
        "regeneration_settled",  # GH-1273: `regeneration_unsettled` reads it; a rewrite keeps it
    ):
        if isinstance(text := raw.get(key), str):
            out[key] = text
    for cause in (*get_args(ci.CiCause), *get_args(RenumberCause)):
        if raw.get("cause") == cause:
            out["cause"] = cause
    for refused in get_args(CarryRefusal):
        if raw.get("carry_refused") == refused:
            out["carry_refused"] = refused
    for mode in get_args(RenumberMode):
        if raw.get("mode") == mode:
            out["mode"] = mode
    if isinstance(cost := raw.get("cost_usd"), int | float) and not isinstance(cost, bool):
        out["cost_usd"] = float(cost)
    if isinstance(base := raw.get("cost_base"), int | float) and not isinstance(base, bool):
        out["cost_base"] = float(base)
    if isinstance(runs_base := raw.get("runs_base"), int) and not isinstance(runs_base, bool):
        out["runs_base"] = runs_base
    if isinstance(checks := raw.get("checks"), list) and all(isinstance(c, str) for c in checks):
        out["checks"] = [c for c in checks if isinstance(c, str)]
    if isinstance(seen := raw.get("lanes_seen"), int) and not isinstance(seen, bool):
        out["lanes_seen"] = seen
    if isinstance(spawns := raw.get("resume_spawns"), int) and not isinstance(spawns, bool):
        out["resume_spawns"] = spawns
    if isinstance(spawned := raw.get("resume_spawned_at"), str):
        out["resume_spawned_at"] = spawned
    if isinstance(units := raw.get("slice_units"), list) and all(isinstance(u, str) for u in units):
        out["slice_units"] = [u for u in units if isinstance(u, str)]
    if (verdict := verdict_of(raw.get(VERDICT_KEY))) is not None:
        out[VERDICT_KEY] = verdict
    if isinstance(delivered := raw.get("delivered"), bool):
        out["delivered"] = delivered
    if raw.get("before_pr") is True:
        out["before_pr"] = True
    if conflict_lane.is_conflict_lane(raw):  # GH-1304: a rewrite never makes a lane entry a head's
        out = conflict_lane.conflict_lane_entry(out)
    if isinstance(passed := raw.get("checks_passed"), bool):
        out["checks_passed"] = passed
    if isinstance(work := raw.get("integration_work"), bool):
        out["integration_work"] = work
    if (failure := _failure_of(raw.get("failure"))) is not None:
        out["failure"] = failure
    if (logs := _ci_logs_of(raw.get("ci_logs"))) is not None:
        out["ci_logs"] = logs
    # GH-544, `apply_adr_decision` entries; optional, read with `.get` everywhere.
    for outcome in (*get_args(AdrDecisionOutcome), *get_args(RenumberOutcome)):
        if raw.get("outcome") == outcome:
            out["outcome"] = outcome
    if raw.get("decided_by") in get_args(AdrDecidedBy):
        out["decided_by"] = "rule"
    if (moves := _moves_of(raw.get("moves"))) is not None:
        out["moves"] = moves
    # GH-570, an `apply_adr_decision` that ended `checks_red`: shaped here, never sanitized
    # (`presubmit.red_checks` did that when it built them).
    if (red := _red_checks_of(raw.get("red_checks"))) is not None:
        out["red_checks"] = red
    if "gate_tier" in raw:  # present is all `adr_decisions_spent` asks; unreadable reads as spent
        tier = raw.get("gate_tier")
        out["gate_tier"] = tier if isinstance(tier, str) else GATE_TIER_UNREADABLE
    if isinstance(asks := raw.get("reasks"), int) and not isinstance(asks, bool) and asks >= 0:
        out["reasks"] = asks
    if isinstance(more := raw.get("red_more"), int) and not isinstance(more, bool) and more > 0:
        out["red_more"] = more
    # GH-576, an `apply_adr_decision` entry: the version of the edit bounds it ran under and, when
    # it ended `out_of_bounds`, the rows that were out and how many more were left out.
    if isinstance(bounds := raw.get("bounds"), int) and not isinstance(bounds, bool) and bounds > 0:
        out["bounds"] = bounds
    if (rows := _out_of_bounds_lines_of(raw.get("out_of_bounds_lines"))) is not None:
        out["out_of_bounds_lines"] = rows
    if (
        isinstance(left := raw.get("out_of_bounds_more"), int)
        and not isinstance(left, bool)
        and left > 0
    ):
        out["out_of_bounds_more"] = left
    return out


def publishable_path(path: str) -> bool:
    """Whether `path` may be written in a tracker comment (GH-576): no control character, none of
    `presubmit.ID_FORBIDDEN` (a line break, a backtick, `{{`, `<!--`, `-->`), no link (`](` or
    `://`), not empty and no longer than `OUT_OF_BOUNDS_PATH_MAX`. The one predicate of the paths
    an `out_of_bounds` report shows."""
    return (
        0 < len(path) <= OUT_OF_BOUNDS_PATH_MAX
        and not any(ord(char) < 32 or ord(char) == 127 for char in path)
        and not any(bad in path for bad in presubmit.ID_FORBIDDEN)
        and "](" not in path
        and "://" not in path
    )


def out_of_bounds_detail(pairs: Sequence[tuple[str, int]]) -> tuple[list[OutOfBoundsLine], int]:
    """The `{path, line}` rows of an `out_of_bounds` apply to store and how many were left out
    (GH-576): every pair whose path is not `publishable_path` is dropped and counted, and at most
    `OUT_OF_BOUNDS_SHOWN_MAX` of the rest are kept, in order; the others are counted. A line of
    0 is the whole file. Never the text of a line."""
    shown: list[OutOfBoundsLine] = []
    left = 0
    for path, line in pairs:
        if publishable_path(path) and len(shown) < OUT_OF_BOUNDS_SHOWN_MAX:
            shown.append({"path": path, "line": line})
        else:
            left += 1
    return shown, left


def _out_of_bounds_lines_of(value: object) -> list[OutOfBoundsLine] | None:
    """`value` as the `out_of_bounds_lines` of an `apply_adr_decision` entry: its `{path, line}`
    rows with a string path and a non-negative int line, whatever else dropped (a document is
    edited by hand); `None` when none is left."""
    if not isinstance(value, list):
        return None
    rows: list[OutOfBoundsLine] = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        path, line = item.get("path"), item.get("line")
        if isinstance(path, str) and isinstance(line, int) and not isinstance(line, bool):
            if line >= 0:
                rows.append({"path": path, "line": line})
    return rows or None


def _red_checks_of(value: object) -> list[presubmit.RedCheck] | None:
    """`value` as the `red_checks` of an `apply_adr_decision` entry: `{name, tail, recovered,
    timed_out}` per check (`timed_out` False when absent), `None` when any is not shaped like that
    (a document is edited by hand)."""
    if not isinstance(value, list) or not value:
        return None
    kept: list[presubmit.RedCheck] = []
    for item in value:
        if not isinstance(item, Mapping):
            return None
        name, lines, recovered = item.get("name"), item.get("tail"), item.get("recovered")
        timed_out = item.get("timed_out", False)  # an entry written before GH-585 has none
        if (
            not isinstance(name, str)
            or not isinstance(lines, list)
            or not all(isinstance(line, str) for line in lines)
            or not isinstance(recovered, bool)
            or not isinstance(timed_out, bool)
        ):
            return None
        kept.append(
            {
                "name": name,
                "tail": [line for line in lines if isinstance(line, str)],
                "recovered": recovered,
                "timed_out": timed_out,
            }
        )
    return kept


def _moves_of(value: object) -> list[list[str]] | None:
    """`value` as the `moves` of an `apply_adr_decision` entry: `[old, new]` path pairs, `None`
    when it is not one."""
    if not isinstance(value, list):
        return None
    pairs = [
        [str(pair[0]), str(pair[1])]
        for pair in value
        if isinstance(pair, list | tuple)
        and len(pair) == 2
        and all(isinstance(path, str) for path in pair)
    ]
    return pairs if len(pairs) == len(value) else None


def _ci_logs_of(value: object) -> list[CiLogRecord] | None:
    """`value` as the `ci_logs` record of a diagnose entry (GH-449), `None` when it is not one:
    `{job, bytes, cause}` per job, the cause from the closed `ci.JobLogCause`. Anything else a
    document carries under the key is dropped, so no free text rides on the ledger."""
    if not isinstance(value, list):
        return None
    kept: list[CiLogRecord] = []
    for item in value:
        if not isinstance(item, Mapping):
            return None
        size, job = item.get("bytes"), item.get("job")
        cause = next((one for one in get_args(JobLogCause) if item.get("cause") == one), None)
        if cause is None or not isinstance(job, str):
            return None
        if not isinstance(size, int) or isinstance(size, bool):
            return None
        kept.append({"job": job, "bytes": size, "cause": cause})
    return kept


def _failure_of(value: object) -> FailureReason | None:
    """`value` as a `FailureReason`, `None` when it is not one: the closed set is the type's
    own, never a second list."""
    for reason in get_args(FailureReason):
        if value == reason:
            found: FailureReason = reason
            return found
    return None


def verdict_of(value: object) -> DiagnosisVerdict | None:
    """`value` as a `DiagnosisVerdict`, `None` when it is not one: the closed set is the
    type's own, never a second list."""
    for verdict in get_args(DiagnosisVerdict):
        if value == verdict:
            found: DiagnosisVerdict = verdict
            return found
    return None


def live_entries(raw: Mapping[str, object]) -> list[Mapping[str, object]]:
    """The document's `landing` entries of the run now living (GH-406): `rules.live_landing`,
    under the landing's own name. What came before a restoration is not among them. The
    readers of a terminal, idempotency or in-flight fact take their entries here."""
    return rules.live_landing(raw)


class LaneSessions(NamedTuple):
    """The lane's `sync_master` sessions: `on_sha` those of one upstream sha, `total` all."""

    on_sha: int
    total: int


def conflict_lane_sessions(
    entries: Iterable[Mapping[str, object]], upstream: str | None
) -> LaneSessions:
    """The conflict lane's sessions in `entries`, the document's whole raw `landing` list: only
    the lane entries of step `sync_master` count, a `regenerate_master` never does. `total` is
    over the whole list -- archived runs included, and a restoration never resets it. `on_sha`
    is those whose `upstream` equals `upstream`, 0 when it is `None`, so with no upstream only
    `total` caps the lane. The only counter of the lane's sessions."""
    sessions = [
        entry
        for entry in entries
        if conflict_lane.is_conflict_lane(entry) and entry.get("step") == "sync_master"
    ]
    on_sha = (
        sum(1 for entry in sessions if entry.get(UPSTREAM_KEY) == upstream)
        if upstream is not None
        else 0
    )
    return LaneSessions(on_sha=on_sha, total=len(sessions))


def diagnose_attempts(raw: Mapping[str, object]) -> list[LandingEntry]:
    """The diagnose entries of the document's live `landing` entries that never delivered,
    after the last one that did or that a human's decision released (`released_at`, GH-328):
    the attempts the retry calendar counts, oldest first."""
    kept = [entry_of(e) for e in live_entries(raw)]
    diagnoses = [e for e in kept if e.get("step") == "diagnose"]
    closed = [i for i, e in enumerate(diagnoses) if e.get("delivered") or e.get("released_at")]
    after = diagnoses[closed[-1] + 1 :] if closed else diagnoses
    return [e for e in after if not e.get("delivered")]


def diagnose_retry(
    raw: Mapping[str, object], now: datetime
) -> Literal["none", "due", "waiting", "escalate"]:
    """What the landing does about a diagnosis that did not deliver (GH-257): `none` when no
    attempt is waiting on one, `escalate` when the last attempt has no external `failure` or
    the calendar is spent, else `due` or `waiting` on the shared retake calendar
    (`rules.retake_calendar`), measured from the last attempt's own `at`. No run delivers
    between two attempts, so the chain is the flat 429 calendar and never the hourly week.
    Timestamps are compared as aware datetimes, never as strings: an unreadable or naive one
    waits."""
    attempts = diagnose_attempts(raw)
    if not attempts:
        return "none"
    last = attempts[-1]
    reason = last.get("failure")
    if reason is None or reason not in rules.EXTERNAL_REASONS:
        return "escalate"
    count = len(attempts)
    limit = rules.auto_resume_limit(_landing_view(raw), reason)
    since = _aware(last.get("at"))
    candidate = rules.ResumeCandidate(0, reason, since or now, count, limit, count)
    if rules.resume_exhausted(candidate):
        return "escalate"
    if since is None or now.tzinfo is None or now.utcoffset() is None:
        return "waiting"
    schedule, prior, slots = rules.retake_calendar(reason, count, count, limit)
    due = rules.next_attempt_at(since, prior, slots, now, schedule=schedule)
    return "due" if due is not None else "waiting"


def unescalated(raw: Mapping[str, object], *, at: str) -> dict[str, Any]:
    """The one patch that clears a landing step's escalation: the task is back at the status
    it had before it (`rules.resumed_status`) and the epoch is closed with a `resumed` entry
    made by `rules.resumed_entry` and stamped `at`, the instant the application layer read from
    its clock. Never writes `cost_usd`. No other module builds it."""
    return {
        "escalated": None,
        "escalation_class": None,
        "status": rules.resumed_status(_landing_view(raw)),
        "pause_log": [rules.resumed_entry(at=at)],
    }


def released(raw: Mapping[str, object], decision: str, at: str) -> ReleasePatch:
    """The one patch that releases a landing escalation on a human's `decision` (GH-328):
    `unescalated`, `released_at` stamped on the last diagnose entry (so `diagnose_attempts`
    starts counting again from the next one), and the decision as one more `### Decision` of
    the `Human` section, which the Landing Diagnoser reads. Written for `task.apply`: the
    `pause_log` marker is appended by its reducer, `sections` merges, `landing` is replaced
    whole. Typed as a `ReleasePatch` so `apply` takes it as it is. `{}` when the document is not
    escalated, so a second call writes nothing. Never writes `cost_usd`. No other module
    builds it."""
    reason = raw.get("escalated")
    if not reason:
        return {}
    cleared = unescalated(raw, at=at)
    entries = raw.get("landing")
    written = (
        [entry_of(e) for e in entries if isinstance(e, Mapping)]
        if isinstance(entries, list)
        else []
    )
    if (asked := asked_entry(raw)) is not None:
        # GH-544, GH-610: the question was `escalate_adr` or `escalate_api_break`; its entry
        # carries the release, so `adr_decision_due` finds the decision and the diagnose
        # calendar is left alone.
        last = max(
            (i for i, e in enumerate(written) if e.get("step") == asked.get("step")), default=None
        )
    else:
        last = max((i for i, e in enumerate(written) if e.get("step") == "diagnose"), default=None)
    if last is not None:
        written[last] = {**written[last], "released_at": at}
    return {
        "escalated": cleared["escalated"],
        "escalation_class": cleared["escalation_class"],
        "status": cleared["status"],
        "pause_log": cleared["pause_log"],
        "landing": written,
        "sections": {HUMAN: rules.human_section(_with_sections(raw), str(reason), decision)},
    }


ASKED_STEPS = ("escalate_adr", "escalate_api_break")
"""The steps whose escalation is released by the owner's answer on the issue (GH-544, GH-610)."""


def asked_entry(
    raw: Mapping[str, object], steps: Sequence[str] = ASKED_STEPS
) -> Mapping[str, object] | None:
    """The live entry of one of `steps` when `raw` is waiting on the owner's answer to it
    (GH-544, GH-610): the document is escalated and the last live entry is a resolved one of
    them. Recorded `moves` are not required, so an entry written before this step existed
    qualifies. Pure."""
    if not raw.get("escalated"):
        return None
    live = live_entries(raw)
    if not live:
        return None
    last = live[-1]
    if last.get("step") not in steps or not last.get("resolved_at"):
        return None
    return last


def adr_escalation_entry(raw: Mapping[str, object]) -> Mapping[str, object] | None:
    """`asked_entry` of an `escalate_adr` question alone (GH-544): the ADR readers' own view."""
    return asked_entry(raw, ("escalate_adr",))


ADR_RELEASE_SKEW = timedelta(seconds=2)
"""How far before the `escalate_adr` entry's `at` a comment may be created and still be the
question's. `at` is stamped by this machine and a comment's `created_at` by GitHub, each in
whole seconds on its own clock, so the two can differ by a second either way."""


def release_baseline(raw: Mapping[str, object]) -> datetime | None:
    """The instant the owner's question was not yet posted, for the escalation of `raw`
    (GH-544, GH-561, GH-610): the `at` of the `escalate_adr` or `escalate_api_break` entry when
    `asked_entry` holds --
    the step's start, before it posts its comment; `resolved_at` is stamped after the comment
    and never read here -- else the last diagnose's `at` (`diagnose_at`). `None` when it cannot
    be read as an aware time."""
    entry = asked_entry(raw)
    return _aware(entry.get("at") if entry is not None else diagnose_at(raw))


def owner_told(raw: Mapping[str, object], comments: Iterable[Commented], prefix: str) -> bool:
    """Whether a `prefix` comment tells the owner of the escalation of `raw` (the one place the
    owner-release comparison lives). For an `escalate_adr` question the comment must come after
    its `at` less `ADR_RELEASE_SKEW`, strictly; otherwise after the last diagnose, strictly
    (`escalated_after`). An unreadable baseline counts the comment, as `escalated_after` does."""
    baseline = release_baseline(raw)
    if baseline is not None and asked_entry(raw) is not None:
        baseline -= ADR_RELEASE_SKEW
    return escalated_after(comments, baseline.isoformat() if baseline is not None else None, prefix)


def recorded_api_break(plan_reason: str, entries: Sequence[Mapping[str, object]]) -> str | None:
    """The reason of the task's approved API break (GH-610): the plan's (`api_break`, already
    sanitized) when it has one, else the last `api_break_decided` of the live `entries`, which
    sanitized the owner's answer. `None` when the task recorded none."""
    if plan_reason.strip():
        return plan_reason.strip()
    decided = [
        text
        for entry in entries
        if entry.get("step") == "escalate_api_break"
        and isinstance(text := entry.get("api_break_decided"), str)
        and text
    ]
    return decided[-1] if decided else None


def pr_body_reopened_at(entries: Sequence[Mapping[str, object]], head: str) -> str | None:
    """When the system reopened the pull request of `head` after fixing its body (GH-610): the
    `resolved_at` of the last finished `fix_pr_body` entry of that head, `None` if there is none.
    The run that failed on the line must have begun after it for the line to have been read."""
    done = [
        text
        for entry in entries
        if entry.get("step") == "fix_pr_body"
        and entry.get("head") == head
        and isinstance(text := entry.get("resolved_at"), str)
        and text
    ]
    return done[-1] if done else None


AnswerOutcome = Literal["none", "decided", "reasked", "rejected"]
"""What an owner's comment did to an `escalate_api_break` question (`api_break_answer`)."""


@dataclass(frozen=True)
class ApiBreakAnswer:
    """The result of `api_break_answer`: the `outcome`, the `patch` to apply (`{}` for `none`),
    and for a refusal the closed `reason`. `reasked` says the question is to be published again,
    with that reason; `rejected` that the re-ask was spent and nothing is posted."""

    outcome: AnswerOutcome
    patch: ReleasePatch
    reason: pull_request.RejectReason | None = None


def api_break_answer(
    raw: Mapping[str, object], decision_line: str, at: str, *, prefix: str
) -> ApiBreakAnswer:
    """What the owner's comment `decision_line` does to the `escalate_api_break` question of
    `raw` (GH-610), read only by the first line that starts with `prefix`; `none` when the
    document is not waiting on that question or the comment has no such line.

    - a reason that sanitizes (`pull_request.api_break_reason`): `decided`, the release patch of
      `released` with `api_break_decided` written on the entry, so `fix_pr_body` follows;
    - one that does not, with `reasks` under `LANDING_API_BREAK_REASKS_MAX`: `reasked`, the entry
      gets `rejected: <reason>` and `reasks + 1`, the task stays escalated;
    - one that does not, re-ask spent: `rejected`, only `rejected` is annotated, nothing posted.
    A valid answer at any later time is `decided` again. Pure."""
    entry = asked_entry(raw, ("escalate_api_break",))
    declared = pull_request.declared_reason(decision_line, prefix)
    if entry is None or declared is None:
        return ApiBreakAnswer("none", {})
    sanitized = pull_request.api_break_reason(declared)
    entries = raw.get("landing")
    written = (
        [entry_of(e) for e in entries if isinstance(e, Mapping)]
        if isinstance(entries, list)
        else []
    )
    index = max(i for i, e in enumerate(written) if e.get("step") == "escalate_api_break")
    if not pull_request.is_reject_reason(sanitized):
        patch = released(raw, f"{prefix} {sanitized}", at)
        released_entries = patch.get("landing")
        if released_entries is None:
            return ApiBreakAnswer("none", {})
        released_entries[index] = {**released_entries[index], "api_break_decided": sanitized}
        return ApiBreakAnswer("decided", patch)
    reason = sanitized
    asked = written[index].get("reasks", 0)
    reask = asked < LANDING_API_BREAK_REASKS_MAX
    written[index] = {
        **written[index],
        "rejected": reason,
        "reasks": asked + 1 if reask else asked,
    }
    return ApiBreakAnswer("reasked" if reask else "rejected", {"landing": written}, reason)


def _last_escalate(
    entries: Sequence[Mapping[str, object]], head: str | None = None
) -> tuple[int, Mapping[str, object]] | None:
    """The last `escalate` entry of `entries` (of `head`, when given) and its position."""
    for index in range(len(entries) - 1, -1, -1):
        entry = entries[index]
        if entry.get("step") == "escalate" and (head is None or entry.get("head") == head):
            return index, entry
    return None


def ci_escalation_entry(raw: Mapping[str, object], head: str | None) -> Mapping[str, object] | None:
    """The live `escalate` entry when `raw` is a landing escalation only CI caused (GH-442), else
    `None`: the document is escalated, the last live `escalate` entry is for `ci_failed` on
    `head`, and nothing after it is anything but one `rerun` on the same head -- so no
    `escalate_ledger`, `escalate_adr` or delivered `diagnose` follows it. Pure."""
    if head is None or not raw.get("escalated"):
        return None
    live = live_entries(raw)
    found = _last_escalate(live)
    if found is None:
        return None
    index, entry = found
    if entry.get("refusal") != "ci_failed" or entry.get("head") != head:
        return None
    after = live[index + 1 :]
    if len(after) > 1 or any(e.get("step") != "rerun" or e.get("head") != head for e in after):
        return None
    return entry


def ci_escalation(raw: Mapping[str, object], head: str | None) -> bool:
    """Whether `raw` is escalated for CI alone on `head` (`ci_escalation_entry`): the one
    predicate the landing's release asks, so no caller holds a second copy of the condition."""
    return ci_escalation_entry(raw, head) is not None


def ci_no_verdict_entry(raw: Mapping[str, object], head: str | None) -> Mapping[str, object] | None:
    """The live `escalate` entry when `raw` is a landing escalation that only a missing GitHub
    verdict caused (GH-463), else `None`: the document is escalated and the last live `escalate`
    entry is for `ci_no_verdict` on `head`, with nothing recorded after it. The twin of
    `ci_escalation_entry`, and the one predicate the landing's release asks. Pure."""
    if head is None or not raw.get("escalated"):
        return None
    live = live_entries(raw)
    found = _last_escalate(live)
    if found is None:
        return None
    index, entry = found
    if entry.get("refusal") != "ci_no_verdict" or entry.get("head") != head:
        return None
    return entry if index == len(live) - 1 else None


def no_verdict_released(
    entries: Sequence[Mapping[str, object]], records: Sequence[MergeCiRecord], head: str
) -> bool:
    """Whether the `ci_no_verdict` escalation of `head` was released and still owes its pair
    (GH-463): the last `escalate` entry of the head is for `ci_no_verdict` and carries
    `released_at`, and so does the head's latest `merge_ci` record. A pair recorded after the
    release does not carry the stamp, so a second missing verdict escalates again."""
    found = _last_escalate(entries, head)
    if found is None or found[1].get("refusal") != "ci_no_verdict":
        return False
    if not found[1].get("released_at"):
        return False
    latest = merge_ci.latest(records, head)
    return latest is not None and bool(latest.get("released_at"))


def released_no_verdict(
    raw: Mapping[str, object], upstream: str | None, at: str, decision: str | None = None
) -> ReleasePatch:
    """The one patch that releases a `ci_no_verdict` escalation (GH-463), because the upstream
    moved (`decision` None) or on an owner's comment (`decision`, as `released` writes it): the
    escalation cleared, `released_at` (and `ci_released`, the upstream) stamped on the last
    `escalate` entry, and `released_at` on the head's latest `merge_ci` record, which grants the
    head one more no-verdict pair (`merge_ci.pair_counts`). `{}` when the document is not
    escalated for it, so a second call writes nothing. Never writes `cost_usd`."""
    entries = raw.get("landing")
    written = (
        [entry_of(e) for e in entries if isinstance(e, Mapping)]
        if isinstance(entries, list)
        else []
    )
    found = _last_escalate(written)
    if not raw.get("escalated") or found is None:
        return {}
    index, last = found
    head = last.get("head")
    stamped = entry_of(last)
    stamped["released_at"] = at
    if upstream is not None:
        stamped["ci_released"] = upstream
    written[index] = stamped
    if decision is not None:
        patch = released(raw, decision, at)
    else:
        cleared = unescalated(raw, at=at)
        patch = {
            "escalated": cleared["escalated"],
            "escalation_class": cleared["escalation_class"],
            "status": cleared["status"],
            "pause_log": cleared["pause_log"],
        }
    patch["landing"] = written
    records = raw.get("merge_ci")
    latest = merge_ci.latest(records if isinstance(records, list) else [], str(head))
    if latest is not None:
        copy = latest.copy()
        copy["released_at"] = at
        patch["merge_ci"] = [copy]
    return patch


def escalation_checks(entry: Mapping[str, object], required: tuple[str, ...]) -> tuple[str, ...]:
    """The check names an `escalate` entry was about: its `checks`, else `required` (the stack's
    gate names), for an entry written before it recorded them. Their absence is not an error."""
    checks = entry.get("checks")
    if isinstance(checks, list) and checks and all(isinstance(c, str) for c in checks):
        return tuple(str(c) for c in checks)
    return required


def ci_released_for(entry: Mapping[str, object], upstream: str | None) -> bool:
    """Whether `entry` carries the CI release of the pair ending in `upstream`."""
    return upstream is not None and entry.get("ci_released") == upstream


def released_by_ci(raw: Mapping[str, object], upstream: str, at: str) -> ReleasePatch:
    """The one patch that releases a landing escalation because the base's CI went green
    (GH-442): `unescalated`, and `ci_released` (the upstream sha) with `released_at` stamped on
    the last `escalate` entry, so the pair is released once. No `Human` text and no `### Decision`:
    nobody decided anything. `{}` when the document is not escalated or the entry already carries
    this pair, so a second call writes nothing. Never writes `cost_usd`. `released` stays the only
    builder of a release from a human's decision."""
    if not raw.get("escalated"):
        return {}
    entries = raw.get("landing")
    written = (
        [entry_of(e) for e in entries if isinstance(e, Mapping)]
        if isinstance(entries, list)
        else []
    )
    found = _last_escalate(written)
    if found is None or ci_released_for(found[1], upstream):
        return {}
    index, entry = found
    written[index] = {**entry_of(entry), "ci_released": upstream, "released_at": at}
    cleared = unescalated(raw, at=at)
    return {
        "escalated": cleared["escalated"],
        "escalation_class": cleared["escalation_class"],
        "status": cleared["status"],
        "pause_log": cleared["pause_log"],
        "landing": written,
    }


def naming_released_for(entry: Mapping[str, object], upstream: str | None) -> bool:
    """Whether `entry` carries the naming release of the pair ending in `upstream`."""
    return upstream is not None and entry.get("naming_released") == upstream


def numeric_adr_question(raw: Mapping[str, object]) -> Mapping[str, object] | None:
    """The live `escalate_adr` entry (`adr_escalation_entry`) when it asks about numeric `moves`:
    the question a product that names ADRs by date no longer has to ask (GH-611)."""
    entry = adr_escalation_entry(raw)
    return entry if entry is not None and bool(entry.get("moves")) else None


def released_by_naming(raw: Mapping[str, object], upstream: str, at: str) -> ReleasePatch:
    """The one patch that releases an unanswered numeric `escalate_adr` question because the
    stack at `upstream` declares `adr_naming: dated` (GH-611, the owner's rule): `unescalated`,
    and `naming_released` (the upstream sha) with `released_at` stamped on the question's entry,
    so the pair is released once. No `Human` text and no `### Decision`: nobody decided anything.
    `{}` when there is no numeric question or the entry already carries this pair. Never writes
    `cost_usd`. The twin of `released_by_ci`; whether the stack says `dated` is the caller's."""
    question = numeric_adr_question(raw)
    if question is None or naming_released_for(question, upstream):
        return {}
    entries = raw.get("landing")
    written = (
        [entry_of(e) for e in entries if isinstance(e, Mapping)]
        if isinstance(entries, list)
        else []
    )
    index = max((i for i, e in enumerate(written) if e.get("step") == "escalate_adr"), default=None)
    if index is None:
        return {}
    written[index] = {**written[index], "naming_released": upstream, "released_at": at}
    cleared = unescalated(raw, at=at)
    return {
        "escalated": cleared["escalated"],
        "escalation_class": cleared["escalation_class"],
        "status": cleared["status"],
        "pause_log": cleared["pause_log"],
        "landing": written,
    }


def _release_time(entries: Sequence[Mapping[str, object]], head: str | None) -> datetime | None:
    """When the last `escalate` entry of `head` was CI-released, `None` when it was not."""
    found = _last_escalate(entries, head)
    if found is None or not isinstance(found[1].get("ci_released"), str):
        return None
    return _aware(found[1].get("released_at"))


def ci_release_due(
    entries: Sequence[Mapping[str, object]], head: str | None, upstream: str | None
) -> bool:
    """Whether a CI release is waiting for its step (GH-442): the last `escalate` entry of `head`
    carries `ci_released` equal to `upstream`, no `sync_master` came after it and no `rerun` of
    the head was recorded since the release (a time that cannot be read counts as recorded)."""
    found = _last_escalate(entries, head) if head is not None else None
    if found is None or not ci_released_for(found[1], upstream):
        return False
    index, entry = found
    stamp = _aware(entry.get("released_at"))
    for later in entries[index + 1 :]:
        if later.get("step") == "sync_master":
            return False
        if later.get("step") == "rerun" and later.get("head") == head:
            at = _aware(later.get("at"))
            if stamp is None or at is None or at >= stamp:
                return False
    return True


def _with_sections(raw: Mapping[str, object]) -> TaskState:
    """`raw` as the state `rules.human_section` reads: its `sections` and questions only."""
    state: TaskState = {"id": "", "title": "", "description": ""}
    sections = raw.get("sections")
    if isinstance(sections, Mapping):
        state["sections"] = {str(k): v for k, v in sections.items() if isinstance(v, str)}
    return state


ESCALATED_COMMENT = "Escalated: "
"""How an escalation comment starts. A copy of `application.escalate.ESCALATED`, which a test
pins: the domain cannot import the application."""


class Commented(Protocol):
    """A tracker comment as `escalated_after` reads it: `application.ports.IssueComment`
    satisfies it as it is."""

    @property
    def body(self) -> str: ...

    @property
    def created_at(self) -> str: ...


def _diagnose_entries(raw: Mapping[str, object]) -> list[Mapping[str, object]]:
    return [e for e in live_entries(raw) if e.get("step") == "diagnose"]


def diagnose_at(raw: Mapping[str, object]) -> object:
    """The `at` of the document's last diagnose entry, as written (`None` without one)."""
    entries = _diagnose_entries(raw)
    return entries[-1].get("at") if entries else None


def _closing_epoch(raw: Mapping[str, object]) -> list[Mapping[str, object]] | None:
    """The `pause_log` entries after the last `resumed`, `None` when the log is not a list of
    mappings."""
    log = raw.get("pause_log")
    if not isinstance(log, list) or not all(isinstance(e, Mapping) for e in log):
        return None
    last = max((i for i, e in enumerate(log) if e.get("kind") == "resumed"), default=-1)
    return log[last + 1 :]


def _stranded_failure(raw: Mapping[str, object]) -> FailureReason | None:
    """The last failure of the epoch being closed, when the epoch is exactly the stranded
    shape: one or more `failure` entries, each external and from the diagnoser's own
    section, and an `escalation` entry that reads `failure`; `None` for any other epoch (a
    real escalation, another role's failure)."""
    epoch = _closing_epoch(raw)
    if epoch is None:
        return None
    failures = [e for e in epoch if e.get("kind") == "failure"]
    escalations = [e for e in epoch if e.get("kind") == "escalation"]
    if not failures or not escalations:
        return None
    if any(e.get("value") != "failure" for e in escalations):
        return None
    if any(
        e.get("section") != LANDING_DIAGNOSER.name or e.get("value") not in rules.EXTERNAL_REASONS
        for e in failures
    ):
        return None
    return _failure_of(failures[-1].get("value"))


def stranded_diagnose(raw: Mapping[str, object], escalated_after: bool) -> bool:
    """A document GH-257 stranded: the Landing Diagnoser's failed run escalated through the
    graph's own patch, outside the graph, and nobody was told (ADR-0048, addendum). True only
    for the whole legacy shape: waiting on a human as class `failure`, a pull request, the
    diagnoser the current role, the last diagnose entry with neither `delivered` nor
    `failure`, and an epoch of external failures of the diagnoser alone ending in the
    escalation. `escalated_after` (`escalated_after`) says a comment already told a human, so
    the stop is real and stays."""
    if escalated_after:
        return False
    pull_request = raw.get("pull_request")
    if (
        raw.get("status") != "waiting_on_human"
        or raw.get("escalation_class") != "failure"
        or not isinstance(pull_request, str)
        or not pull_request
        or raw.get("current_role") != LANDING_DIAGNOSER.name
    ):
        return False
    entries = _diagnose_entries(raw)
    if not entries or "delivered" in entries[-1] or "failure" in entries[-1]:
        return False
    return _stranded_failure(raw) is not None


def escalated_after(comments: Iterable[Commented], at: object, prefix: str) -> bool:
    """Whether a comment starting with `prefix` (the escalation's) was created after `at`:
    a human was told of this stop and it is theirs. Aware datetimes are compared, never
    strings; a naive or unreadable time on `at` or on a matching comment gives True, so the
    document stays escalated."""
    mine = [c for c in comments if c.body.startswith(prefix)]
    if not mine:
        return False
    since = _aware(at)
    if since is None:
        return True
    for comment in mine:
        created = _aware(comment.created_at.replace("Z", "+00:00"))
        if created is None or created > since:
            return True
    return False


def migration(raw: Mapping[str, object], *, at: str) -> dict[str, Any]:
    """The one write that frees a stranded document (`stranded_diagnose`): `unescalated`,
    plus the failure of the epoch it closes stamped on the last diagnose entry, so the
    ordinary retry takes it from there. `record_closure` replaces a key whole, so the
    `pause_log` is the history with the `resumed` marker, stamped `at`, appended. Never writes
    `cost_usd`."""
    patch = unescalated(raw, at=at)
    reason = _stranded_failure(raw)
    entries = raw.get("landing")
    written = (
        [dict(e) for e in entries if isinstance(e, Mapping)] if isinstance(entries, list) else []
    )
    last = max((i for i, e in enumerate(written) if e.get("step") == "diagnose"), default=None)
    if last is not None and reason is not None:
        written[last] = {**written[last], "failure": reason}
    log = raw.get("pause_log")
    patch["pause_log"] = [*(log if isinstance(log, list) else []), *patch["pause_log"]]
    patch["landing"] = written
    return patch


def _aware(value: object) -> datetime | None:
    """`value` as an aware datetime, or `None` when it is not an ISO string with an offset."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None and parsed.utcoffset() is not None else None


def _status_of(value: object) -> SubtaskStatus | None:
    match value:
        case "pending":
            return "pending"
        case "delivered":
            return "delivered"
        case "approved":
            return "approved"
        case "returned":
            return "returned"
    return None


def _landing_view(raw: Mapping[str, object]) -> TaskState:
    """The part of the document `rules.landing_open` reads -- the `landing` entries and each
    subtask's status -- as a `TaskState`, so the one definition of an open landing is reused.
    The entries are the live ones (`rules.live_landing`): what came before a restoration is
    not part of the view, so neither `landing_open` nor `resume_owed` reads it."""
    state: TaskState = {"id": "", "title": "", "description": ""}
    state["landing"] = [entry_of(entry) for entry in rules.live_landing(raw)]
    units = raw.get("subtasks")
    subtasks: dict[str, Subtask] = {}
    for name, unit in units.items() if isinstance(units, Mapping) else []:
        if isinstance(unit, Mapping) and (status := _status_of(unit.get("status"))):
            subtasks[str(name)] = {"status": status}
    state["subtasks"] = subtasks
    if isinstance(pull_request := raw.get("pull_request"), str) and pull_request:
        state["pull_request"] = pull_request
    return state


def resume_owed(raw: Mapping[str, object], now: datetime) -> bool:
    """A landing pass whose resume child is owed: the pass is `reopened` or `unfinished`
    (`rules.landing_pass`, GH-450), the task is not escalated, fewer than
    `LANDING_RESUME_SPAWNS_MAX` children were spawned for the last entry and the last one is
    older than `LANDING_RESUME_GRACE_S`. A `reopened` pass also needs that no run started since
    the spawn; an `unfinished` one does not (every unit is approved, so a role run after the
    spawn says nothing about the pass; the task lock says whether a child is alive). A timestamp
    that is present but unparseable or naive gives False: it cannot be shown that the child
    is gone. Timestamps are compared as aware datetimes, never as strings."""
    state = _landing_view(raw)
    kind = rules.landing_pass(state)
    if kind not in ("reopened", "unfinished") or raw.get("escalated"):
        return False
    last = state["landing"][-1]
    if last.get("resume_spawns", 0) >= LANDING_RESUME_SPAWNS_MAX:
        return False
    spawned_at = last.get("resume_spawned_at")
    if spawned_at is None:
        return True
    spawned = _aware(spawned_at)
    if spawned is None or now - spawned < timedelta(seconds=LANDING_RESUME_GRACE_S):
        return False
    if kind == "unfinished":
        return True
    runs = raw.get("runs")
    for run in runs if isinstance(runs, list) else []:
        if not isinstance(run, Mapping) or run.get("started_at") is None:
            continue
        started = _aware(run["started_at"])
        if started is None or started >= spawned:
            return False
    return True


def _last_index(entries: Sequence[Mapping[str, object]], lane: bool) -> int | None:
    """The index of the last entry of `entries` of the kind `lane` (a conflict-lane entry when
    true, a head entry when false), or `None` when there is none. The one place the five
    last-entry functions below pick their index."""
    for index in range(len(entries) - 1, -1, -1):
        if conflict_lane.is_conflict_lane(entries[index]) == lane:
            return index
    return None


def with_carry_refused(
    entries: Sequence[Mapping[str, object]], refused: CarryRefusal | None, *, lane: bool = False
) -> list[LandingEntry]:
    """`entries` with the last one of the kind `lane` carrying `carry_refused` (GH-1401, why a
    landing's carry was held back); unchanged when `refused` is `None`. Informational: nothing
    decides from it."""
    out = [entry_of(entry) for entry in entries]
    index = _last_index(out, lane)
    if refused is not None and index is not None:
        out[index]["carry_refused"] = refused
    return out


def with_regeneration_settled(
    entries: Sequence[Mapping[str, object]], head: str, *, lane: bool = False
) -> list[LandingEntry]:
    """`entries` with the last one of the kind `lane` carrying `regeneration_settled` (GH-1273):
    the pushed head whose regeneration was settled without carrying the verdict, the entry left
    open for the resume the reopened unit owes. `regeneration_unsettled` reads an entry with it
    as settled, so `land` does not settle it again."""
    out = [entry_of(entry) for entry in entries]
    index = _last_index(out, lane)
    if index is not None:
        out[index]["regeneration_settled"] = head
    return out


def with_cost_base(
    entries: Sequence[Mapping[str, object]],
    head: str,
    step: str,
    cost_base: float,
    runs_base: int,
    *,
    lane: bool = False,
) -> list[LandingEntry]:
    """`entries` with `cost_base` and `runs_base` (the task's `len(runs)` read with the same
    state as the cost, GH-897) set on the last entry, when it is keyed `(head, step)`; an earlier
    entry is never written to (GH-267). `lane` picks the last entry of that kind (the last lane
    entry, or the last head entry); the other kind is never written to."""
    out = [entry_of(entry) for entry in entries]
    index = _last_index(out, lane)
    if index is not None and out[index].get("head") == head and out[index].get("step") == step:
        out[index]["cost_base"] = cost_base
        out[index]["runs_base"] = runs_base
    return out


def stamp_head_turn(entries: Sequence[Mapping[str, object]]) -> list[LandingEntry]:
    """`entries` with `lanes_seen` set, on the last head entry, to the number of lane entries in
    the whole given list (GH-1347, ADR-0118): the raw total, which only grows and which a
    restoration cut does not move, so `rules.lane_last` can tell a lane entry written after the
    stamp from one it already saw. The stamp lands on the last head entry of the whole list, even
    one before a restoration cut. The caller applies it to the list it read in the same patch it
    writes, so no lane entry slips in between. The content is unchanged when there is no head
    entry or no lane entry; lane entries are never written to."""
    out = [entry_of(entry) for entry in entries]
    seen = sum(1 for entry in out if conflict_lane.is_conflict_lane(entry))
    index = _last_index(out, False)
    if index is not None and seen:
        out[index]["lanes_seen"] = seen
    return out


def resolve_open(
    entries: Sequence[Mapping[str, object]], at: str, cost_now: float, *, lane: bool = False
) -> list[LandingEntry]:
    """`entries` with the last one of the kind `lane`, when unresolved, closed at `at`: its
    `cost_usd` is `cost_now` less the `cost_base` it was written with. An already closed last
    entry, or none, leaves the list as it was."""
    out = [entry_of(entry) for entry in entries]
    index = _last_index(out, lane)
    if index is None or entry_closed(out[index]):
        return out
    out[index]["resolved_at"] = at
    out[index]["cost_usd"] = _spent_since_base(out[index], cost_now)
    return out


def close_unsynced(
    entries: Sequence[Mapping[str, object]],
    at: str,
    cost_now: float,
    lacks: str,
    *,
    lane: bool = False,
) -> list[LandingEntry]:
    """`resolve_open`'s twin for a sync whose delivered head lacks its upstream (GH-267): the
    last entry of the kind `lane`, when not closed, gets `closed_at`, `lacks` and its `cost_usd`;
    never `resolved_at`."""
    out = [entry_of(entry) for entry in entries]
    index = _last_index(out, lane)
    if index is None or entry_closed(out[index]):
        return out
    out[index]["closed_at"] = at
    out[index]["lacks"] = lacks
    out[index]["cost_usd"] = _spent_since_base(out[index], cost_now)
    return out


def close_failed(
    entries: Sequence[Mapping[str, object]], at: str, cost_now: float, *, lane: bool = False
) -> list[LandingEntry]:
    """`close_unsynced`'s twin for a `regenerate_master` that did not settle the conflict
    (GH-1249): the last entry of the kind `lane`, when not closed, gets `closed_at` and its
    `cost_usd`; never `lacks` (it is no sync that missed its upstream) and never `resolved_at`."""
    out = [entry_of(entry) for entry in entries]
    index = _last_index(out, lane)
    if index is None or entry_closed(out[index]):
        return out
    out[index]["closed_at"] = at
    out[index]["cost_usd"] = _spent_since_base(out[index], cost_now)
    return out


def regeneration_unsettled(
    entries: Sequence[Mapping[str, object]],
    reintegrations: Sequence[Mapping[str, object]],
    head: str | None,
    *,
    lane: bool = False,
) -> bool:
    """Whether a `regenerate_master` was cut after its push (GH-1249): the last `landing` entry
    of the kind `lane` is an open `regenerate_master` and `head` is the `regeneration` commit of
    a `mechanical` reintegration row, so the commit exists and only the entry's close is missing.
    A row that is not a mapping or whose `regeneration` is not a string is skipped, never a
    match."""
    index = _last_index(entries, lane)
    if index is None:
        return False
    last = entries[index]
    if (
        last.get("step") != "regenerate_master"
        or entry_closed(last)
        or last.get("regeneration_settled")
    ):
        return False
    return any(
        isinstance(row, Mapping)
        and row.get("mode") == "mechanical"
        and isinstance(regeneration := row.get("regeneration"), str)
        and rules.same_commit(regeneration, head)
        for row in reintegrations
    )


def restack_row(
    entry: Mapping[str, object], runs: Sequence[Mapping[str, object]], stacked: bool
) -> StackRestack | None:
    """The restack a closed `sync_master` entry records for a stacked task (GH-897), or `None`
    for a task that is not stacked, another step or an entry still open. `at` is the entry's own
    close stamp, `cost_usd` what it recorded. `tokens` is the sum of the runs' `tokens` over
    `runs[runs_base:n]`, `n = len(runs)` read once; with `runs_base` absent, negative or past `n`
    the key is left out ("not measured"), and a valid empty window gives `{}`."""
    if not stacked or entry.get("step") != "sync_master" or not rules.entry_closed(entry):
        return None
    at = entry.get("resolved_at") or entry.get("closed_at")
    upstream = entry.get(UPSTREAM_KEY)
    cost = entry.get("cost_usd")
    row: StackRestack = {
        "at": at if isinstance(at, str) else "",
        "upstream": upstream if isinstance(upstream, str) else "",
        "conflict": entry.get("refusal") in CONFLICTING_SYNC_REFUSALS,
        "cost_usd": float(cost)
        if isinstance(cost, int | float) and not isinstance(cost, bool)
        else 0.0,
    }
    n = len(runs)
    base = entry.get("runs_base")
    if isinstance(base, int) and not isinstance(base, bool) and 0 <= base <= n:
        tokens: dict[str, int] = {}
        for run in runs[base:n]:
            counted = run.get("tokens")
            for key, count in counted.items() if isinstance(counted, Mapping) else ():
                tokens[key] = tokens.get(key, 0) + count
        row["tokens"] = tokens
    return row


def reintegration_row(
    *,
    at: str,
    upstream: str,
    mode: ReintegrationMode,
    cause: ReintegrationCause,
    attempt_s: float,
    resumed: bool,
    generate_s: float | None = None,
    regeneration: str | None = None,
) -> ReintegrationRecord:
    """The `ReintegrationRecord` of one reintegration attempt (GH-994). A `mechanical` attempt
    never continues a session, so `mechanical` with `resumed` raises `ValueError`. `generate_s`
    and `regeneration` are left out of the row when `None` (not measured / no commit made)."""
    if mode == "mechanical" and resumed:
        raise ValueError("a mechanical reintegration cannot be resumed")
    row: ReintegrationRecord = {
        "at": at,
        "upstream": upstream,
        "mode": mode,
        "cause": cause,
        "attempt_s": attempt_s,
        "resumed": resumed,
    }
    if generate_s is not None:
        row["generate_s"] = generate_s
    if regeneration is not None:
        row["regeneration"] = regeneration
    return row


def session_kept(state: TaskState, unit: str) -> bool:
    """Whether the Developer of `unit` has a session to resume (GH-1463), by `rules.last_session`
    with the key `develop` uses, so a clean restart's `session_floor` is honoured. The
    integrator shares the Developer's role name, so this answers for it too."""
    return rules.last_session(state, DEVELOPER.name, rules.developer_section(unit)) is not None


def restack_close(
    before: Sequence[Mapping[str, object]],
    after: Sequence[Mapping[str, object]],
    state: Mapping[str, object],
    stacked: bool,
) -> StackRestack | None:
    """The row for the sync that closed between `before` and `after` (GH-897): `restack_row` of
    `after`'s last entry, only when `before`'s last entry was open and `after`'s is closed. The
    one caller of `restack_row` outside tests; `state` is the one `cost_usd` was read from."""
    if (
        not before
        or not after
        or rules.entry_closed(before[-1])
        or not rules.entry_closed(after[-1])
    ):
        return None
    runs = state.get("runs", [])
    return restack_row(after[-1], runs if isinstance(runs, list) else [], stacked)


def _spent_since_base(entry: LandingEntry, cost_now: float) -> float:
    return round(max(cost_now - entry.get("cost_base", cost_now), 0.0), 4)


def sync_verdict(
    entry: Mapping[str, object], contains: bool | None
) -> Literal["synced", "unsynced", "not_a_sync"]:
    """What a delivered `sync_master` entry achieved (GH-267): `contains` is the answer to
    whether the delivered head holds the entry's `upstream`. `not_a_sync` for another step or an
    entry without a string `upstream` (written before this rule: it keeps resolving as it did).
    Only `True` is `synced`; `False` and `None` (unreadable) are `unsynced`. Pure: no git."""
    if entry.get("step") != "sync_master" or not isinstance(entry.get(UPSTREAM_KEY), str):
        return "not_a_sync"
    return "synced" if contains is True else "unsynced"


def merge_owner(
    merge_head: str | None,
    upstream: str | None,
    head: str | None,
    entries: Sequence[Mapping[str, object]],
) -> Literal["none", "system", "foreign"]:
    """Whose merge a worktree's MERGE_HEAD is (GH-267): `none` without one, `system` when it is
    the round's `upstream`, the PR `head` or any `upstream` or `head` an entry recorded (through
    `rules.same_commit`), else `foreign`. Pure: no git."""
    if merge_head is None:
        return "none"
    known = [upstream, head]
    for entry in entries:
        known.extend(v for v in (entry.get(UPSTREAM_KEY), entry.get("head")) if isinstance(v, str))
    return "system" if any(rules.same_commit(merge_head, k) for k in known) else "foreign"


def followup_marker(task_id: str, lineage: int) -> str:
    """The first line of a follow-up issue body, which the deduplication reads back."""
    return f"<!-- agentic:followup task={task_id} lineage={lineage} -->"


def marker_lineage(body: str, task_id: str) -> int | None:
    """The lineage in `task_id`'s follow-up marker in `body`, or `None`. Matched byte for
    byte on the marker's own shape, never through the tracker's search."""
    found = re.search(
        rf"<!-- agentic:followup task={re.escape(task_id)} lineage=([0-9]+) -->", body
    )
    return int(found.group(1)) if found else None


def restart_depth(raw: Mapping[str, object]) -> int:
    """How many times the landing restarted this issue, from the task document."""
    value = raw.get("landing_restarts", 0)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def pull_request_label(reference: str) -> str:
    """A pull request as `#N` when its reference (the URL `Tracker.open_pull_request`
    returns, or `#N` already) ends in a number, else the reference as it is: the one
    spelling every message about a landed slice uses."""
    tail = reference.rstrip("/").rsplit("/", 1)[-1].lstrip("#")
    return f"#{tail}" if tail.isdigit() else reference


def carry_over(raw: Mapping[str, object]) -> Carried | None:
    """What the archived document `raw` hands the fresh run of a `--fresh` start (GH-239,
    GH-297): the restart depth and cost, the Landing Diagnoser's section (only when the
    landing restarted it), every human decision (the `Human` section whole, restart or not:
    a `--fresh` start is the case that matters) and the slices already landed. Read from the
    document, never counted from issue comments; `None` when nothing is carried."""
    restarts = restart_depth(raw)
    cost = raw.get("landing_cost_carried", 0.0)
    spent = float(cost) if isinstance(cost, int | float) and not isinstance(cost, bool) else 0.0
    sections = raw.get("sections")
    held = sections if isinstance(sections, Mapping) else {}
    diagnosis = held.get(LANDING_DIAGNOSER.name, "") if restarts else ""
    human = held.get(HUMAN, "")
    carried = Carried(
        restarts=restarts,
        cost=spent,
        diagnosis=diagnosis if isinstance(diagnosis, str) else "",
        human=human if isinstance(human, str) else "",
        landed=_landed_refs(raw.get("landed_slices")),
    )
    if not (restarts or carried.human):
        return None
    return carried


def _landed_refs(value: object) -> tuple[LandedSliceRef, ...]:
    """The readable entries of a `landed_slices` list: a `units` list of strings and a
    `pull_request` string; whatever else a hand-edited document holds is skipped."""
    if not isinstance(value, list):
        return ()
    refs: list[LandedSliceRef] = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        units, pull_request = item.get("units"), item.get("pull_request")
        if (
            isinstance(units, list)
            and all(isinstance(unit, str) for unit in units)
            and isinstance(pull_request, str)
        ):
            refs.append(LandedSliceRef(tuple(units), pull_request))
    return tuple(refs)


def marker_parent(body: str) -> tuple[str, int] | None:
    """`(task id, lineage)` of the follow-up marker in `body`, whichever task wrote it: a
    follow-up issue carries its parent's id, so a task whose own request holds one is
    itself a follow-up, and files nothing further (GH-239). `None` without a marker."""
    found = re.search(r"<!-- agentic:followup task=(\S+) lineage=([0-9]+) -->", body)
    return (found.group(1), int(found.group(2))) if found else None


def flake_marker(check: str) -> str:
    """The first line of a flake issue body, which the deduplication reads back: one open
    issue per check name, whichever task saw it flake."""
    return f"<!-- agentic:flake check={check} -->"


def flake_key(record: FlakeRecord) -> list[tuple[str, str]]:
    """The keys a flake record counts under (GH-464): `(check, test)` per test id, or
    `[(check, "")]` when it named none. The only function the marker, the threshold and the
    deduplication take a key from."""
    tests = record["tests"]
    return [(record["check"], test) for test in tests] if tests else [(record["check"], "")]


def _flake_instant(record: FlakeRecord) -> datetime | None:
    """The record's `at` as an aware UTC instant (a naive one is read as UTC), `None` when it
    has none or cannot be parsed: such a record does not count."""
    value = record.get("at")
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def keys_over_threshold(
    records_by_task: Mapping[str, Sequence[FlakeRecord]], now: datetime, tasks: int, days: int
) -> dict[tuple[str, str], list[str]]:
    """The flake keys over the issue threshold (GH-464), each with the ids of the tasks that
    count for it, in `records_by_task` order: a key is over when at least `tasks` distinct tasks
    have a record under it with `at >= now - days`. A record without a readable `at` does not
    count, a task counts once per key, and `now` is the caller's (an aware instant): nothing
    here reads a clock."""
    cutoff = now - timedelta(days=days)
    seen: dict[tuple[str, str], list[str]] = {}
    for task_id, records in records_by_task.items():
        for record in records:
            at = _flake_instant(record)
            if at is None or at < cutoff:
                continue
            for key in flake_key(record):
                if task_id not in seen.setdefault(key, []):
                    seen[key].append(task_id)
    return {key: ids for key, ids in seen.items() if len(ids) >= tasks}


# How long a flake filing waits for the per-product lock (GH-464), in seconds: a bound on the
# merge it runs inside, not a measure. A lock not taken in time skips the filing.
FLAKE_LOCK_WAIT_S = 10


@dataclass(frozen=True)
class IssueRef:
    """An open tracker issue as the flake path reads it: its URL, title and body. `labels` is the
    names of its labels (GH-1019: the poller's `needs-human` safety net reads them off the same
    read), `None` when the tracker did not say."""

    url: str
    title: str
    body: str
    labels: tuple[str, ...] | None = None


def flake_issue_for(issues: Sequence[IssueRef], check: str) -> IssueRef | None:
    """The first of `issues` that is the flake issue of `check` (GH-464): its body holds
    `flake_marker(check)` or its title is exactly `Flaky check: <check>`."""
    marker, title = flake_marker(check), f"Flaky check: {check}"
    return next((i for i in issues if marker in i.body or i.title == title), None)


# What a red job's log is reduced to for a diagnosis (GH-449): at most this many jobs, this
# many bytes per job and in all. Declared, not measured; the excerpt is one prompt's input.
CI_LOG_JOBS = 4
# One job's wait on a log read; a landing waits at most `CI_LOG_JOBS` times it.
CI_LOG_TIMEOUT_S = 30.0
CI_LOG_PER_JOB_BYTES = 16 * 1024
CI_LOG_TOTAL_BYTES = 48 * 1024
_CI_LOG_CONTEXT = 2
# `<job>\t<step>\t<timestamp> <text>` is how `gh run view --log-failed` prints a line; the
# pattern lives in `ci` (GH-740), the markers below are anchored after that prefix, so a line that
# merely quotes one (an `echo`) is no hit. Evidence: runs 40749888261 and 40684006672 of this
# repo, kept under `tests/fixtures/ci_logs/`.
_CI_LOG_PREFIX = ci.LOG_PREFIX
# `##[error]` is the Actions annotation of a failed step, `FAILED tests/` and `E   ` are pytest's
# summary and assertion lines, and the last three are what the `docs` check prints on stdout
# (`DOCS_STALE` and its two other exits in `.agentic/stack.yaml`) plus the hint `check.py` adds.
_CI_LOG_MARKER = re.compile(
    r"^(?:##\[error\]|FAILED tests/|E   |docs stale:|docs generate exited|docs: git status failed"
    r"|run `uv run python scripts/docs/generate\.py`)"
)
_CI_LOG_WRAPPER = re.compile(r"<(/?)(CiLog)", re.IGNORECASE)


def _ci_log_attribute(job: str) -> str:
    return re.sub(r'["<>\r\n]', "_", job)


def _ci_log_text(text: str) -> str:
    """`text` with anything that reads as the wrapper's own tag defused, so a log cannot
    close `<CiLog>` and speak outside it."""
    return _CI_LOG_WRAPPER.sub(lambda hit: f"<\\{hit.group(1)}{hit.group(2)}", text)


def hung_job_name(name: str) -> str:
    """A job name as the hung block shows it: control characters and newlines each become `_`
    and it is cut to `ci.FLAKE_ID_MAX_CHARS`. The line a caller builds starts with it."""
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", "_", name)[: ci.FLAKE_ID_MAX_CHARS]


def hung_job_block(lines: Sequence[tuple[str, str]]) -> str:
    """One `<CiLog job="...">` block per `(job name, line)`, joined by a newline: the one place
    that escapes and wraps what the Developer reads of a hung job. The name goes through
    `hung_job_name` and `_ci_log_attribute`; the line through `_ci_log_text`, which defuses a
    tag of the wrapper. Empty input is empty."""
    return "\n".join(
        f'<CiLog job="{_ci_log_attribute(hung_job_name(name))}">{_ci_log_text(line)}</CiLog>'
        for name, line in lines
    )


def _ci_log_rows(text: str) -> list[tuple[str, str, int]]:
    """`(step, text without its prefix, original size in bytes)` for every line of `text`."""
    rows: list[tuple[str, str, int]] = []
    for raw in text.splitlines():
        found = _CI_LOG_PREFIX.match(raw)
        assert found is not None  # every group of the pattern is optional
        rows.append((found.group("step") or "", raw[found.end() :], len(raw.encode()) + 1))
    return rows


def _within(rows: Sequence[tuple[str, str, int]], order: Iterable[int], room: int) -> list[int]:
    """The first of `order` that fit in `room` bytes, stopping at the first that does not."""
    kept: list[int] = []
    for index in order:
        room -= len(rows[index][1].encode()) + 1
        if room < 0:
            break
        kept.append(index)
    return sorted(kept)


def _ci_log_body(log: ci.JobLog, room: int) -> tuple[list[str], int]:
    """The lines of one read log to show within `room` bytes and the bytes of the original that
    stay out: first the marker lines with their context (the latest ones when they do not all
    fit), then the tail of the failed step, the last step the log has."""
    rows = _ci_log_rows(log.text)
    hit = {i for i, row in enumerate(rows) if _CI_LOG_MARKER.match(row[1])}
    context = {
        j
        for i in hit
        for j in range(max(i - _CI_LOG_CONTEXT, 0), min(i + _CI_LOG_CONTEXT, len(rows) - 1) + 1)
    }
    marked = _within(rows, sorted(context, reverse=True), room)
    room -= sum(len(rows[i][1].encode()) + 1 for i in marked)
    failed_step = rows[-1][0] if rows else ""
    tail_order = [
        i for i in range(len(rows) - 1, -1, -1) if rows[i][0] == failed_step and i not in marked
    ]
    tail = _within(rows, tail_order, room) if room > 0 else []
    shown = [*marked, *tail]
    kept = set(shown)
    left_out = sum(row[2] for i, row in enumerate(rows) if i not in kept)
    return [_ci_log_text(rows[i][1]) for i in shown], left_out


def _ci_log_blocks(
    logs: Sequence[ci.JobLog], body: Callable[[ci.JobLog, int], tuple[list[str], int]]
) -> str:
    """The per-job shell both excerpts share: at most `CI_LOG_JOBS` jobs, each capped at its
    share of `CI_LOG_TOTAL_BYTES`, in its `<CiLog job="...">` wrapper, a log that was not read
    as `log no leído: <cause>`, a read one as what `body(log, room)` chose to show, then
    `bytes omitidos: N`. `body` returns the lines and the bytes of the original left out."""
    chosen = list(logs[:CI_LOG_JOBS])
    if not chosen:
        return ""
    cap = min(CI_LOG_PER_JOB_BYTES, CI_LOG_TOTAL_BYTES // len(chosen))
    blocks: list[str] = []
    for log in chosen:
        opening = f'<CiLog job="{_ci_log_attribute(log.job)}">\n'
        closing = "</CiLog>\n"
        if log.cause != "read" or not log.text:
            cause = log.cause if log.cause != "read" else "empty"
            blocks.append(f"{opening}log no leído: {cause}\n{closing}")
            continue
        footer_room = len("bytes omitidos: 18446744073709551616\n")
        room = cap - len(opening.encode()) - len(closing) - footer_room
        lines, left_out = body(log, max(room, 0))
        omitted = left_out + log.truncated_bytes
        text = "".join(f"{line}\n" for line in lines)
        blocks.append(f"{opening}{text}bytes omitidos: {omitted}\n{closing}")
    return "".join(blocks)


def ci_log_excerpt(logs: Sequence[ci.JobLog]) -> str:
    """The failed jobs' logs as one text a diagnosis can cite (GH-449): at most `CI_LOG_JOBS`
    jobs, each in `<CiLog job="...">` and capped at `CI_LOG_PER_JOB_BYTES`, all together at
    `CI_LOG_TOTAL_BYTES`. A log that was read gives its marker lines, then the tail of its failed
    step, then `bytes omitidos: N`; one that was not gives `log no leído: <cause>`. Empty input
    gives the empty string. Pure; the text is for the prompt and is never stored."""
    return _ci_log_blocks(logs, _ci_log_body)


# How many failing tests `test_failure_excerpt` shows with their error; the rest are counted.
_CI_LOG_HEADERS_SHOWN = 5


def _header_rows(
    rows: Sequence[tuple[str, str, int]], headers: Sequence[ci.FailingHeader]
) -> list[int]:
    """The rows of the first `_CI_LOG_HEADERS_SHOWN` headers in the order they matter: each
    header line, then the first error line after it and before the next header, with its
    context, none twice."""
    starts = {header.line for header in headers}
    order: list[int] = []
    for header in headers[:_CI_LOG_HEADERS_SHOWN]:
        end = next((i for i in range(header.line + 1, len(rows)) if i in starts), len(rows))
        error = next(
            (i for i in range(header.line + 1, end) if ci.ERROR_LINE.match(rows[i][1])), None
        )
        order.append(header.line)
        if error is not None:
            order += range(
                max(error - _CI_LOG_CONTEXT, header.line + 1),
                min(error + _CI_LOG_CONTEXT, end - 1) + 1,
            )
    return list(dict.fromkeys(order))


def _test_failure_body(log: ci.JobLog, room: int) -> tuple[list[str], int]:
    """The lines of one read log to show within `room` bytes when it names failing tests: the
    first few headers, each with its error, a count of the others, then the tail of the failed
    step. A log with no header is `_ci_log_body`'s."""
    scan = ci.scan_headers(log.text)
    if not scan.headers and not scan.dropped:
        return _ci_log_body(log, room)
    rows = [(step, ci.strip_ansi(text), size) for step, text, size in _ci_log_rows(log.text)]
    more = max(len(scan.headers) - _CI_LOG_HEADERS_SHOWN, 0) + scan.dropped
    count = ""
    if more:
        count = f"{more} failing headers more"
        if scan.dropped:
            count += f" ({scan.dropped} without a usable id)"
        room = max(room - len(count.encode()) - 1, 0)
    marked = _within(rows, _header_rows(rows, scan.headers), room)
    room -= sum(len(rows[i][1].encode()) + 1 for i in marked)
    failed_step = rows[-1][0]
    tail_order = [
        i for i in range(len(rows) - 1, -1, -1) if rows[i][0] == failed_step and i not in marked
    ]
    tail = _within(rows, tail_order, room) if room > 0 else []
    kept = {*marked, *tail}
    left_out = sum(row[2] for i, row in enumerate(rows) if i not in kept)
    shown = [rows[i][1] for i in marked] + ([count] if count else []) + [rows[i][1] for i in tail]
    return [_ci_log_text(text) for text in shown], left_out


def test_failure_excerpt(logs: Sequence[ci.JobLog]) -> str:
    """The failed jobs' logs as `ci_log_excerpt` does, for a log that names its failing tests
    (GH-740): the first few failing headers, each with its first error line and context, how
    many headers more, then the tail of the failed step. A log with no recognised header gives
    what `ci_log_excerpt` gives. Pure; the text is for the prompt and is never stored."""
    return _ci_log_blocks(logs, _test_failure_body)
