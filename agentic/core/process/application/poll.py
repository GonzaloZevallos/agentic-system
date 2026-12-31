"""The poller's first slice (issue #137, README.md 14): a long-lived process per
product that keeps the queue moving without a human watching it. Each round closes
every task whose pull request already merged, retakes every pause an external API cut
caused once its own wait elapsed, and launches at most one more unblocked issue -- never
past the machine-wide effective run limit (`effective_limit.effective_limit`). Every
action is a detached `agentic close|resume|run|merge|land` child (`Launcher.spawn`); no
role ever runs in this process (the plan's own invariant). Only a child that can spend a
model session counts against that cap (`rules.counts_against_cap`): a merge child or a
checks-only land child takes no slot, so an approved pull request is never held behind
runs that last hours (GH-263); at most one such child is live per machine, and a merge
or land the plan holds back is said in the round's output, never silent.

`rules.poll_plan` decides the order and which issues qualify; this module only gathers
the facts it needs from the ports and carries out what it returns. `AUTO_RESUMED`,
`RETAKEN` and `AUTO_MERGED` are comment prefixes the system posts (`AUTO_MERGE_REFUSED`
lives in `refusal_note`), all registered into `resume.SYSTEM_COMMENTS` so a resume reads
them as the system's own, never a human's answer. A retake (GH-176) is the poller taking up a run a
reboot interrupted: it reads the run's lock through `RunLock.read`, never `acquire`, and
decides in `rules.interrupted_run`."""

from __future__ import annotations

import functools
import math
import sys
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol, assert_never, get_args

from agentic.shared.configuration import Configuration

from ..domain import (
    ci,
    document,
    exempt_queue,
    experiment,
    footprint,
    format_retakes,
    hold,
    issue_cache,
    landing_order,
    launch_order,
    merge_ci,
    merge_conflict,
    presubmit,
    rate_limit,
    rules,
    stacking,
    terminal_states,
)
from ..domain import drawing_probe as drawing_memo
from ..domain import landing as landing_rules
from ..domain import pull_memo as pull_memos
from ..domain import retakes as retake_rules
from ..domain import stacking as stacking_rules
from ..domain import thread_memo as thread_memos
from ..domain.adr_dated import Undated
from ..domain.adr_numbers import Ambiguous, Renaming
from ..domain.boot import boot_verdict
from ..domain.conflict_memo import ConflictMemo
from ..domain.github_budget import RESOURCES, is_fresh
from ..domain.landing import IssueRef, LandingStep, LandingStepKind
from ..domain.landing_batch import poller_may_launch
from ..domain.landing_order import Turn
from ..domain.pull_memo import PullMemo
from ..domain.retakes import (
    RESUMED_BY_POLLER,
    RETAKEN,
    RETAKEN_AFTER_CRASH,
    RETAKEN_LANE,
    RETAKEN_ORPHANED,
)
from ..domain.task import (
    INTEGRATION,
    HeadYield,
    PullRequest,
    RefusalRule,
    TaskState,
    TrackerFailure,
    add_head_yield,
    add_tracker_failures,
    apply,
    format_issue_for,
    refusal_noted_record,
)
from ..domain.terminal_states import OpenView, TerminalMemo
from ..domain.thread_memo import ThreadMemo
from . import (
    adr_collision,
    board_sync,
    ci_ref_sweep,
    close_issues,
    conflict_lane_round,
    footprint_round,
    format_hold,
    landing_batch_facts,
    landing_lane,
    landing_plan,
    notify,
    preflight,
    reflect_run,
    release,
    scratch_sweep,
    split_sweep,
    stack_hold,
    tracker_only,
    worktree_sweep,
)
from . import escalate as escalate_module
from .checkouts import task_base
from .conflict_record import (
    ConflictCarry,
    ConflictRound,
    begin_round,
    record_conflicts,
)
from .drawing_probe import DrawingCarry, screens_due_since
from .effective_limit import effective_limit
from .format_release import FormatReleaseCarry, release_fixed_holds
from .issue_reads import ServedRound, serve_round
from .master_health import MasterRedCarry
from .master_health import observe as observe_master_health
from .merge_trust_gate import ledger_documents
from .poll_batch import BatchStep, batch_owners
from .ports import (
    CheckoutCorrupt,
    GitError,
    GithubBudget,
    HeldListMayBeCut,
    IssueComment,
    LaunchAttempt,
    Launcher,
    ListMayBeCut,
    LiveSnapshot,
    LockRecord,
    OpenPullRequests,
    Ports,
    RunLock,
    RunRegistry,
    StackHint,
    TrackerCallFailed,
    TrackerRateLimited,
    TrackerRefused,
    TrackerTimedOut,
    TrackerTransient,
    TrackerUnreachable,
    Upstream,
)
from .refusal_note import POLLER_NOTED, note_refusal, read_comments, said
from .registration import REGISTER_WAIT_S, await_registration
from .round_reads import LabelWrites, QueueLabels, RoundReads
from .stack_facts import StackMemo, stack_facts

# How the system's own auto-resume comment starts (issue #137): registered into
# `resume.SYSTEM_COMMENTS` by `resume.py` itself (a deferred import there, to avoid the
# cycle this module would otherwise have with it) -- never read as the human's decision
# on the next `agentic resume`.
AUTO_RESUMED = "Auto-resumed: "

# How the comments of a retake start (GH-176, GH-308, GH-403): `RETAKEN` after a reboot,
# `RETAKEN_AFTER_CRASH` after the run raised under the graph, `RETAKEN_ORPHANED` for a run that
# left no lock. Defined in `domain/retakes.py`, the one place that counts them, and re-exported
# here for `resume.py`, which registers them in `resume.SYSTEM_COMMENTS`.

# The comment the automatic merge posts when it merges (GH-178, ADR-0045), registered into
# `resume.SYSTEM_COMMENTS` the same way. Defined here, imported by `resume.py`, so it is never
# read as a human's answer. The refusal's own prefix lives in `refusal_note`.
AUTO_MERGED = "Auto-merged: "

# The two comments the landing posts (GH-239, ADR-0048), registered into
# `resume.SYSTEM_COMMENTS` the same way: the step it takes for a head, and the restart of
# an issue it gave up on.
LANDING = "Landing: "
RESTARTED_BY_LANDING = "Restarted by landing: "

# The per-product lock key `agentic poll` takes (Tech Lead plan): one poller per
# product, the same `FilesystemRunLock` under the product's own `.agentic/runs`
# `run`/`resume`/`close` already use, just keyed by this literal instead of a task id.
LOCK_KEY = "poll"


def _parse_timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _since_last_escalated(comments: Sequence[IssueComment]) -> datetime | None:
    """`rules.next_attempt_at`'s own `since` for a retake: the last `Escalated:`
    comment's own `createdAt`, never a parsed "resets 7:30pm" (README.md, 14)."""
    from .escalate import ESCALATED

    last: IssueComment | None = None
    for comment in comments:
        if comment.body.startswith(ESCALATED):
            last = comment
    return _parse_timestamp(last.created_at) if last is not None else None


def _retaken_since_escalated(comments: Sequence[IssueComment]) -> bool:
    """Whether an `Auto-resumed:` comment follows the last `Escalated:` one: the pause's
    first retake after its stated reset (`rules.account_limit_due`) was already made."""
    from .escalate import ESCALATED

    last = -1
    for i, comment in enumerate(comments):
        if comment.body.startswith(ESCALATED):
            last = i
    return any(c.body.startswith(AUTO_RESUMED) for c in comments[last + 1 :])


def _last_non_system_index(
    comments: Sequence[IssueComment], system_comments: tuple[str, ...]
) -> int:
    last = -1
    for i, comment in enumerate(comments):
        if not comment.body.startswith(system_comments):
            last = i
    return last


def _last_system_index(comments: Sequence[IssueComment], system_comments: tuple[str, ...]) -> int:
    last = -1
    for i, comment in enumerate(comments):
        if comment.body.startswith(system_comments):
            last = i
    return last


def _prior_auto_resumes(comments: Sequence[IssueComment]) -> int:
    """How many `Auto-resumed:` comments followed the last comment that is not the
    system's own (`resume.SYSTEM_COMMENTS`, imported here only at call time to avoid
    the cycle `resume.py` importing `AUTO_RESUMED` from this module would otherwise
    make): a human comment resets the count, the same fact `resume.human_decision`
    already reads for a human's own answer."""
    from .resume import SYSTEM_COMMENTS

    last_non_system = _last_non_system_index(comments, SYSTEM_COMMENTS)
    return sum(
        1 for comment in comments[last_non_system + 1 :] if comment.body.startswith(AUTO_RESUMED)
    )


def _retake_budget(comments: Sequence[IssueComment]) -> retake_rules.Budget:
    """The task's retake budget (`retakes.budget`) over its comments: the system prefixes and
    the human's `Resumed: ` come from `resume`, imported here only at call time for the cycle
    `resume.py` importing from this module would otherwise make."""
    from .resume import RESUMED, SYSTEM_COMMENTS

    return retake_rules.budget(
        [(comment.body, _parse_timestamp(comment.created_at)) for comment in comments],
        SYSTEM_COMMENTS,
        RESUMED,
    )


def _retake_times(comments: Sequence[IssueComment]) -> list[datetime]:
    """The `createdAt` of the `Auto-resumed:` comments `_prior_auto_resumes` counts:
    the same set, with the time each one was posted."""
    from .resume import SYSTEM_COMMENTS

    last_non_system = _last_non_system_index(comments, SYSTEM_COMMENTS)
    return [
        _parse_timestamp(comment.created_at)
        for comment in comments[last_non_system + 1 :]
        if comment.body.startswith(AUTO_RESUMED)
    ]


def _interview_round_starts(raw: TaskState) -> list[datetime] | None:
    """When every round of every interview this epoch broke inside started, joined
    (a retake is productive if any of those interviews ran a round in its window);
    `None` when any start is missing or unreadable."""
    starts: list[datetime] = []
    for spec in rules.failed_interviews(raw):
        spec_starts = rules.round_starts(rules.interview_rounds(raw, spec))
        if spec_starts is None:
            return None
        starts.extend(spec_starts)
    return starts


def _account_limit_counts(
    raw: TaskState, comments: Sequence[IssueComment], chase: int
) -> tuple[int, bool]:
    """`(prior, ceiling_spent)` of an `account_limit` pause: `prior` counts only the
    retakes of the current account window (a delivered run proves the quota was back
    and opens a new one), falling back to the whole chase when any run's end is
    unreadable; the ceiling is spent once a retake ran an interview round. Pure reads
    of the document and the comments already fetched, never a new port call."""
    retakes = _retake_times(comments)
    ends = rules.run_ends(raw)
    prior = chase if ends is None else rules.window_probes(retakes, max(ends, default=None))
    productive = (
        rules.productive_retakes(retakes, _interview_round_starts(raw))
        if rules.failed_interviews(raw)
        else 0
    )
    return prior, rules.interview_ceiling_spent(raw, "account_limit", productive)


def _human_spoke_after_the_system(comments: Sequence[IssueComment]) -> bool:
    """Whether a comment that is not the system's own (`resume.SYSTEM_COMMENTS`)
    followed the system's own last one (Human decision, issue #137): a person is
    talking, and this pause is the human's from here on, exactly the fact
    `resume.human_decision` reads to build the decision itself -- this only needs
    whether there is one at all, never what it says."""
    from .resume import SYSTEM_COMMENTS

    last_system = _last_system_index(comments, SYSTEM_COMMENTS)
    return any(not c.body.startswith(SYSTEM_COMMENTS) for c in comments[last_system + 1 :])


class PullRound:
    """The poller round's view of its pull request reads (GH-1322): the `PullMemo` and the round's
    one listing of the open pull requests, read lazily at the first need, at most once, under
    caller `pr_list`. A listing that cannot be read (`None`, an error included) is `None` for the
    whole round and every read goes live. Only `run_once` builds one; `land`, `merge`, `resume`
    and `restore` never receive it and read live. The three declared differences from reading
    live are in `domain/pull_memo.py`."""

    def __init__(self, memo: PullMemo, ports: Ports) -> None:
        self.memo = memo
        self._ports = ports
        self._listing: OpenPullRequests | None = None
        self._read = False

    def listing(self) -> OpenPullRequests | None:
        if not self._read:
            self._read = True
            try:
                with self._ports.gh_calls.caller("pr_list"):
                    self._listing = self._ports.tracker.open_pull_requests()
            except (ValueError, OSError):
                self._listing = None
        return self._listing

    def listed_open(self, reference: str) -> bool:
        """Whether the complete listing has a row at exactly this URL: the pull request is open."""
        return pull_memos.row_of(self.listing(), reference) is not None

    def read(
        self, ports: Ports, reference: str, caller: Literal["closes", "pr_read"]
    ) -> PullRequest | None:
        """The pull request, from the memo when it is served, else live under `caller` (raising
        what the tracker raises) and then stored. A live read is never replaced by absence."""
        listing = self.listing()
        hit = pull_memos.served(self.memo, reference, listing)
        if hit is not None:
            return hit
        with ports.gh_calls.caller(caller):
            live = ports.tracker.pull_request(reference)
        pull_memos.store(self.memo, reference, live, pull_memos.row_of(listing, reference))
        return live


@dataclass(frozen=True)
class CiRound:
    """The CI reports of one poller round's landing candidates, read in one batch (GH-1333) and
    keyed by the reference's text. Only `gather_merges` builds one, as a local of the round: it is
    never in the loop carry, on an object or in a memo, so every round reads the CI live. An
    empty round behaves exactly like no round. `land`, `merge`, `resume` and `restore` never get
    one and read `ci_report` live."""

    reports: Mapping[str, ci.CiReport | ci.CiUnreadable]

    @classmethod
    def read(cls, ports: Ports, references: Sequence[str]) -> CiRound:
        """One `ci_reports` call under caller `pr_ci`, and no call for no reference."""
        if not references:
            return cls({})
        with ports.gh_calls.caller("pr_ci"):
            return cls(dict(ports.tracker.ci_reports(references)))

    def report(self, ports: Ports, reference: str) -> ci.CiReport | ci.CiUnreadable:
        """The batched report; a reference the batch lacks or could not read is read live, alone,
        under `pr_ci`."""
        batched = self.reports.get(reference)
        if isinstance(batched, ci.CiReport):
            return batched
        with ports.gh_calls.caller("pr_ci"):
            return ports.tracker.ci_report(reference)


def _walked(ports: Ports, snapshot: LiveSnapshot | None) -> Sequence[str]:
    """The ids a gatherer that skips closed documents loads (GH-1499): the snapshot's live ones,
    or every id without one. It only narrows: each document is judged once loaded."""
    return ports.documents.ids() if snapshot is None else snapshot.live_ids()


def _reopened(snapshot: LiveSnapshot, task_ids: Collection[str]) -> LiveSnapshot:
    """`snapshot` with `task_ids` live: documents this round saved after taking it, and the save
    drops `closed_at`."""
    documents = tuple(
        replace(d, summary=replace(d.summary, closed=False)) if d.task_id in task_ids else d
        for d in snapshot.documents
    )
    return replace(snapshot, documents=documents)


def gather_closes(
    ports: Ports, pulls: PullRound | None = None, *, snapshot: LiveSnapshot | None = None
) -> list[int]:
    """Every task whose pull request already merged and whose document has not
    recorded a closure yet (`agentic close`'s own candidates, read the same facts
    `cli._close_all` already does): closed once, since the next round no longer finds
    a document without `closed_at`. With the round's `pulls` (GH-1322) a reference listed open
    in a complete listing is not merged and is not read; any other reads through the memo, live
    under `closes`; the memo then keeps only the references seen here."""
    closes: list[int] = []
    seen: list[str] = []
    for task_id in _walked(ports, snapshot):
        number = ports.inbox.issue_of(task_id)
        if number is None:
            continue
        raw = ports.documents.load(task_id) or {}
        reference = raw.get("pull_request")
        if raw.get("closed_at") or not reference:
            continue
        seen.append(reference)
        try:
            if pulls is not None:
                if pulls.listed_open(reference):
                    continue
                pull_request = pulls.read(ports, reference, "closes")
            else:
                with ports.gh_calls.caller("closes"):
                    pull_request = ports.tracker.pull_request(reference)
        except (ValueError, OSError):
            continue
        if pull_request is not None and pull_request.state == "MERGED":
            closes.append(number)
    if pulls is not None:
        pull_memos.prune(pulls.memo, seen)
    return closes


def _recorded(raw: TaskState, key: str) -> dict[str, object]:
    """A record the merge verb wrote (`merge_checks`, `merge_attempts`),
    read with `.get`: absent on every document that never saw one, and anything that is not
    a mapping reads as absent too. `merge_checks` also holds `checks` (default `[]`) and
    `failed_step` (default None) since GH-212, read with `.get` and absent on older ones."""
    value = raw.get(key)
    return value if isinstance(value, dict) else {}


def _merge_facts(
    task_id: str,
    raw: TaskState,
    pull_request: PullRequest | None,
    eval_set: frozenset[int] | None,
    number: int,
    current_master: str | None,
    *,
    comments: Sequence[IssueComment] | None,
    now: datetime | None,
    eval_set_unread: rules.EvalSetUnread | None = None,
) -> rules.MergeFacts:
    """What the poller can know about a delivered task before any worktree exists, every
    fact off the product checkout's own document, the tracker and the upstream sha --
    never the pull request's copy of the document. `touched_paths` stays `None`: the diff
    is the verb's to read, in its worktree. `now` dates the transient merge delay and has no
    default (GH-1518); `None` reads no delay, for a caller that decides no merge."""
    unit = rules.reviewed_unit(raw)
    pr_head = pull_request.head_oid if pull_request is not None else None
    checks = _recorded(raw, "merge_checks")
    attempts = _recorded(raw, "merge_attempts")
    passed = checks.get("passed")
    count = attempts.get("count")
    step = checks.get("failed_step")
    partition = rules.important_partition(raw)
    perf_convened, perf_verdict, perf_head = rules.perf_merge_facts(raw)
    drawing_record = rules.drawing_merge_facts(raw)
    # GH-784: the one call of `merge.escalation_hold`, in the assembly the poller and the verb both
    # build their facts on (`merge` imports this module, so the import is late). `comments` is
    # the issue's thread, `None` only when the read failed (a caller that did not read passes `[]`).
    # The one derivation of `thread_unread`: a failed read counts only when the thread was needed.
    from .merge import escalation_hold, thread_needed

    return rules.MergeFacts(
        task_id=task_id,
        stack=stacking.facts_of(raw),
        status=raw.get("status"),
        open_escalation=escalation_hold(raw, comments),
        thread_unread=comments is None and thread_needed(raw),
        reviewed_unit_approved=unit is not None and unit.get("status") == "approved",
        reviewed_head=unit.get("reviewed_head") if unit is not None else None,
        close_docs=raw.get("close_docs"),
        open_blocking=sum(1 for row in rules.open_findings(raw) if row["severity"] == "blocking"),
        open_important=sum(len(rows) for rows in partition.owned.values()) + len(partition.plan),
        open_outside=len(partition.outside),
        important_pass_done=rules.important_pass_spent(raw, resolved_only=True),
        # GH-610: the system's own close of a body fix is not a `closed` result.
        pr_state=(
            None
            if pull_request is None
            else "OPEN"
            if rules.closed_for_body_fix(raw, pull_request.head_oid)
            else pull_request.state
        ),
        pr_head=pr_head,
        in_eval_set=None if eval_set is None else number in eval_set,
        eval_set_unread=eval_set_unread if eval_set is None else None,
        touched_paths=None,
        ci_untrusted=None,
        merge_ci=tuple(raw.get("merge_ci") or ()),
        attempts=count if isinstance(count, int) and attempts.get("head") == pr_head else 0,
        checks_head=_text(checks.get("head")),
        checks_master=_text(checks.get("master")),
        checks_passed=passed if isinstance(passed, bool) else None,
        current_master=current_master,
        followups_filed=raw.get("followups_filed") is True,
        **rules.merge_failure_facts(raw.get("merge_failures"), pr_head, now),
        failed_step=(
            step
            if checks.get("head") == pr_head and step in get_args(presubmit.FailedStep)
            else None
        ),
        perf_convened=perf_convened,
        perf_verdict=perf_verdict,
        perf_head=perf_head,
        drawing_checked=drawing_record.checked,
        drawing_head=drawing_record.head,
        drawing_open=drawing_record.open,
        drawing_empty=drawing_record.empty,
        # GH-395: GitHub's reading of this head, off the pull request already read.
        github_conflicting=rules.github_conflicting(pull_request, pr_head),
    )


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _seconds_since(anchor: str | None, now: datetime) -> float | None:
    """Seconds from an ISO timestamp to `now`; None for no anchor or one that does not
    parse, which the decision reads as an unknown wait, never a crash."""
    if not anchor:
        return None
    try:
        then = datetime.fromisoformat(anchor)
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=UTC)
    return (now - then).total_seconds()


def ci_gate(raw: TaskState, declared: tuple[str, ...]) -> rules.CiGate:
    """The check names that gate `raw`'s merge (GH-371): the stack's `declared` ones joined
    with the plan's `ci_required` by `rules.ci_gate_names`, the one place that decides it.
    Every caller that builds `MergeFacts` asks here, so none rebuilds the list its own way."""
    plan = raw.get("ci_required")
    return rules.ci_gate_names(declared, plan if isinstance(plan, list) else [])


def with_recorded_red(facts: rules.MergeFacts) -> rules.MergeFacts:
    """`facts` read the way `merge.with_ci_run` reads a decided red fresh run (GH-463), from the
    head's `merge_ci` pair instead of GitHub: `ci_subject` `tested`, the pair's `tested` sha as
    `ci_head` and a red verdict over the names the pair recorded as failing. Anything else (no
    red pair on the current master) leaves `facts` as they were."""
    pair = merge_ci.decided_red(facts.merge_ci, facts.pr_head, facts.current_master)
    if pair is None:
        return facts
    failing = tuple(
        ci.CiCheck(name, "COMPLETED", "FAILURE", "") for name in pair.get("failing", [])
    )
    claimed = ci.runs_of(failing, facts.ci_required)
    taken = {id(run) for runs in claimed.values() for run in runs}
    # The recorded names are the runs' own (`pytest (a)`): the declared name (`pytest`) is what
    # a record that names a check by its identity uses (GH-535). A recorded name no declared
    # name claims any more stays its own.
    red = tuple((name, runs) for name, runs in claimed.items() if runs) + tuple(
        (run.name, (run,)) for run in failing if id(run) not in taken
    )
    return replace(
        facts,
        ci_subject="tested",
        ci_head=pair["tested"],
        ci_verdict=ci.CiVerdict("red", failing, (), red=red),
        ci_unreadable=None,
        ci_fresh=True,
    )


def with_red_on_base(
    ports: Ports, facts: rules.MergeFacts, report: ci.CiReport | ci.CiUnreadable | None
) -> rules.MergeFacts:
    """`facts` plus `ci_red_on_base` (GH-371): when the head's CI is red, the base branch's
    latest report is read once and the failing names that are also red there are recorded.
    Anything else leaves `facts` as they were; an unreadable base report gives `()`."""
    verdict = facts.ci_verdict
    if verdict is None or verdict.state != "red" or not isinstance(report, ci.CiReport):
        return facts
    if not report.base_ref:
        return facts
    base = ports.tracker.branch_ci(report.base_ref)
    return replace(
        facts,
        ci_red_on_base=ci.red_names_on_base(base, facts.ci_required, report),
    )


def _landing_step(
    ports: Ports,
    cfg: Configuration | None,
    task_id: str,
    raw: TaskState,
    number: int,
    refusal: rules.MergeRefusal,
    facts: rules.MergeFacts,
    live: frozenset[LandingStepKind],
    now: datetime,
    turn: Turn,
) -> LandingStep | None:
    """The step worth a `land` child for a refused task (`landing_plan.pending`). An escalated
    document whose table step is the diagnose asks `landing_plan.release` (GH-328, GH-442; the
    tracker is read only for the CI shape or a failure with attempts); when it is released the
    step is the one `landing_plan.released_step` gives on the released view, the one `land`
    recomputes, so the child registers under the run kind of the step it will take."""
    if facts.pr_head is not None and landing_plan.open_fix(
        landing_plan.live_entries(raw), facts.pr_head
    ):
        # GH-610: a body fix left open (the pull request may be closed) is taken again.
        return landing_rules.LandingStep("fix_pr_body", refusal)
    regenerable = turn == "head" and landing_plan.regenerable_for(
        ports, raw, facts, facts.current_master
    )
    non_code = landing_plan.non_code_state(ports, raw, refusal, facts)
    waiting = cfg is not None and landing_plan.release_asked(
        raw,
        landing_plan.step_for(
            raw, refusal, facts, turn=turn, non_code=non_code, regenerable=regenerable
        ).kind,
        refusal=refusal,
        facts=facts,
    )
    outcome = (
        landing_plan.release(
            ports, cfg, task_id, raw, number, head=facts.pr_head, upstream=facts.current_master
        )
        if waiting and cfg is not None
        else None
    )
    if outcome is None or not outcome.released or cfg is None or facts.pr_head is None:
        return landing_plan.pending(
            raw,
            refusal,
            facts,
            live,
            now,
            False,
            turn=turn,
            non_code=non_code,
            regenerable=regenerable,
        )
    at = now.isoformat()
    ancestry = (
        landing_plan.head_ancestry(ports, cfg, facts.pr_head, facts.current_master)
        if facts.current_master is not None
        else None
    )
    patch = landing_plan.release_patch(raw, outcome, facts.current_master, at)
    view = apply(raw, patch) if patch else raw
    step = landing_plan.released_step(
        raw,
        outcome,
        facts,
        refusal,
        at=at,
        ancestry=ancestry,
        turn=turn,
        non_code=landing_plan.non_code_state(ports, view, refusal, facts),
    )
    if step.kind == "wait" and patch and refusal == "ci_no_verdict":
        # GH-463: the release of a `ci_no_verdict` escalation is persisted by a `land` child.
        return step
    if not landing_plan.takes_action(step.kind, live) or landing_rules.already_dispatched(
        landing_plan.live_entries(view),
        facts.pr_head,
        step.kind,
        facts.current_master,
        names=step.names,
        stack_since=step.stack_since,
    ):
        return None
    return step


def _instant(text: object) -> datetime | None:
    """`text` as an aware instant, `None` when it is not an ISO time."""
    if not isinstance(text, str):
        return None
    try:
        then = datetime.fromisoformat(text)
    except ValueError:
        return None
    return then if then.tzinfo is not None else then.replace(tzinfo=UTC)


def _turn_anchor(anchor: str | None, raw: TaskState, pr_head: str | None) -> str | None:
    """`anchor` or, when the poller recorded the instant this very head took the first place
    of the landing order (`head_since_*`, GH-588), the later of the two: a pull request that
    waited its turn with a CI nobody asked for is not late for it. A record of another head, or
    one that does not read, leaves `anchor` as it was."""
    since = _instant(raw.get("head_since_at"))
    if since is None or not rules.same_commit(raw.get("head_since_head"), pr_head):
        return anchor
    then = _instant(anchor)
    return anchor if then is not None and then >= since else since.isoformat()


def with_ci(
    facts: rules.MergeFacts,
    raw: TaskState,
    declared: tuple[str, ...],
    report: ci.CiReport | ci.CiUnreadable | None,
    fresh: bool | None = None,
    now: datetime | None = None,
) -> rules.MergeFacts:
    """`facts` plus the CI ones (GH-216), for the product that declares `declared` as its
    merge gate and the plan that requires `raw`'s `ci_required` (`ci_gate`, GH-371).
    `report` is None when none was read: the decision then waits, which is only ever asked
    after every earlier refusal has been ruled out. The classification is `ci.ci_state`'s
    and the freshness `ci.ci_fresh`'s: nothing here reads a check."""
    gate = ci_gate(raw, declared)
    names = gate.names
    if not names:
        return facts
    facts = replace(facts, ci_plan_only=gate.plan_only)
    now = now or datetime.now(UTC)
    if report is None:
        return replace(facts, ci_required=names)
    if isinstance(report, ci.CiUnreadable):
        anchor = _turn_anchor(
            ci.ci_wait_anchor(raw.get("pushed_head"), raw.get("pushed_at"), facts.pr_head, None),
            raw,
            facts.pr_head,
        )
        return replace(
            facts,
            ci_required=names,
            ci_unreadable=report,
            ci_waited_s=_seconds_since(anchor, now),
        )
    anchor = _turn_anchor(
        ci.ci_wait_anchor(
            raw.get("pushed_head"), raw.get("pushed_at"), facts.pr_head, report.opened_at
        ),
        raw,
        facts.pr_head,
    )
    return replace(
        facts,
        ci_required=names,
        ci_head=report.head_sha,
        ci_verdict=ci.ci_state(report, names),
        ci_unreported=ci.unreported(report, names, True),
        ci_reported=ci.reported_names(report),
        ci_fresh=fresh,
        ci_waited_s=_seconds_since(anchor, now),
    )


def ci_wait_line(
    number: int, facts: rules.MergeFacts, report: ci.CiReport | ci.CiUnreadable | None = None
) -> str:
    """The poller's line for a CI that is not decidable yet: what it waits on and for how
    long (`?` when the wait has no anchor). A pending check is named from `report`."""
    waited = "?" if facts.ci_waited_s is None else str(int(facts.ci_waited_s))
    if facts.ci_unreadable is not None:
        what = f"unreadable {facts.ci_unreadable.cause}"
    elif facts.ci_unreported:
        # GH-485: `ci.unreported` first -- a name no check run carries is not pending; the gate
        # refuses it once the wait is confirmed, so a line that waits is that confirmation.
        what = (
            f"unreported {', '.join(facts.ci_unreported)}: not a check-run name on this head, "
            "confirming"
        )
    elif facts.ci_verdict is not None and facts.ci_verdict.missing:
        what = f"missing {', '.join(facts.ci_verdict.missing)}"
        if facts.ci_plan_only and isinstance(report, ci.CiReport):
            carried = ", ".join(ci.reported_names(report)) or "none"
            what += f", the report carried {carried}"
    elif facts.ci_verdict is not None and facts.ci_verdict.state == "pending":
        names = (
            ci.pending_names(report, facts.ci_required) if isinstance(report, ci.CiReport) else ()
        )
        what = f"pending {', '.join(names)}" if names else "pending"
    else:
        what = "pending head"
    bound = f"{waited}s of {ci.CI_WAIT_MAX_S}"
    return f"agentic: poll: auto-merge #{number} -> waiting: ci {what} ({bound})"


def merge_retry_line(number: int, left_s: float) -> str:
    """The poller's line for a pending transient merge delay (GH-1518)."""
    seconds = math.ceil(left_s)
    return (
        f"agentic: poll: auto-merge #{number} -> waiting: merge retry after gh_transient "
        f"({seconds}s left)"
    )


ConflictSource = Literal["github", "probe", "recorded"]


def read_conflicts(
    ports: Ports,
    pull_request: PullRequest | None,
    head: str,
    master: str,
    *,
    recorded: bool,
    memo: ConflictRound | None = None,
) -> tuple[bool | None, ConflictSource]:
    """`MergeFacts.conflicts` for `head` on `master` (GH-326, GH-492), shared by the poller and
    the merge verb so both read it the same way: GitHub's reading, or the conflict git recorded
    for this exact pair (`recorded`), when `rules.merge_conflicts_from` takes it as a conflict
    -- git is then not asked -- and the merge-tree probe otherwise. The source is log text,
    nothing else. With the poller's `memo` (GH-1229), a clean or conflicting verdict it holds
    for this exact pair is served as a probe's without asking git; an unread or absent pair is
    probed as ever and the result observed. Without a memo nothing changes."""
    if rules.merge_conflicts_from(pull_request, head, master, None, recorded=False) is True:
        return True, "github"
    if recorded:
        return True, "recorded"
    if memo is not None:
        served = memo.served(head, master)
        if served is not None:
            return (
                rules.merge_conflicts_from(pull_request, head, master, served, recorded=False),
                "probe",
            )
    probe = ports.workspace.merge_conflicts(head, master)
    if memo is not None:
        memo.observe(head, master, probe)
    verdict = None if probe is None else probe.conflicts
    return rules.merge_conflicts_from(pull_request, head, master, verdict, recorded=False), "probe"


def read_criteria(ports: Ports, head: str, master: str) -> tuple[str, ...] | None:
    """`MergeFacts.criteria_regressed` for `head` against `master` (GH-334), shared by the
    poller and the merge verb: what the head adds past the criteria caps compared with the
    merge base, a local git fact. `merge_base` raises when either sha is unavailable, so a
    document the base lacks (counts 0) is never mistaken for one that could not be read:
    any `GitError` is `None`, unreadable, which the decision refuses."""
    try:
        base = ports.workspace.merge_base(head, master)
        return tuple(preflight.criteria_regressed(ports, base, head))
    except GitError:
        return None


CRITERIA_JOIN = " | "


class StackUnreadable(Exception):
    """The task's base has no readable stack: this task's problem, never the round's."""


@dataclass(frozen=True)
class MergeAssessment:
    """What the poller can decide about one delivered task: the facts, the decision over
    them, the CI report it read (if any) and the pull request it read."""

    facts: rules.MergeFacts
    decision: rules.MergeDecision
    report: ci.CiReport | ci.CiUnreadable | None
    pull_request: PullRequest | None
    # The conflict probe was asked and read `None` (GH-255): the decision is today's.
    conflict_unread: bool = False
    # Where a `True` conflict was read (GH-326), for the log line only.
    conflict_source: ConflictSource | None = None
    # GH-885: `stacking.unfetchable_patch` of this assessment, `None` when it changes nothing.
    unfetchable: dict[str, object] | None = None
    # The conflict git recorded applies to this exact (head, master) pair; never GitHub's reading.
    recorded_conflict: bool = False
    # `facts` as the CI gate reads them, before any CI answer: what a landing batch judges.
    gated_facts: rules.MergeFacts | None = None


@dataclass(frozen=True)
class Abandoned:
    """A pull request read closed unmerged (`rules.pr_abandoned`): nothing to merge. The read
    it carries is the only one made for that task this round (GH-334)."""

    pull_request: PullRequest


@dataclass(frozen=True)
class ThreadReads:
    """What the poller round hands the two thread reads that may be served from the round's
    `ThreadMemo` (GH-1212): the memo, the `updatedAt` stamp each queued issue had in the round's
    queue read (taken BEFORE any thread read) and the round's instant. Only `run_once` builds
    one; a caller without it (landing, resume, the merge verb) reads the thread live."""

    memo: ThreadMemo[IssueComment]
    stamps: Mapping[int, str]
    read_at: datetime


def _thread(
    ports: Ports, task_id: str, number: int, threads: ThreadReads | None
) -> list[IssueComment] | None:
    """The issue's comments for the merge decision and the poller's refusal note: served from
    the memo when the round's stamp equals the stored one, else `read_comments`. A list read is
    stored under the round's stamp (`thread_memos.store` refuses one too recent to trust); a
    failed read (`None`) is returned and stores nothing. Without `threads` it is exactly
    `read_comments`. The caller always gets a fresh list."""
    if threads is None:
        with ports.gh_calls.caller("thread"):
            return read_comments(ports, task_id)
    stamp = threads.stamps.get(number, "")
    hit = thread_memos.served(threads.memo, number, stamp)
    if hit is not None:
        return list(hit)
    with ports.gh_calls.caller("thread"):
        comments = read_comments(ports, task_id)
    if comments is not None:
        thread_memos.store(threads.memo, number, stamp, comments, threads.read_at)
    return comments


def _drawing_screens_due(
    ports: Ports, raw: TaskState, head: str, master: str, carry: DrawingCarry | None
) -> int | None:
    """The screens-due fact (GH-1400): served from the carry's memo for the exact pair, else read
    through `screens_due_since` when due (a new pair, or an unread one past its TTL) and
    observed. An unread pair not yet due is `None`, so it refuses without another read. Without
    a carry, a live read."""
    if carry is None:
        return screens_due_since(ports, raw, head, master)
    pair = (head, master)
    if not drawing_memo.due(carry.memo, pair):
        return drawing_memo.served(carry.memo, pair)
    value = screens_due_since(ports, raw, head, master)
    carry.memo = drawing_memo.observe(carry.memo, pair, value)
    return value


def assess_merge(
    ports: Ports,
    task_id: str,
    raw: TaskState,
    number: int,
    eval_set: frozenset[int] | None,
    current_master: str,
    *,
    cfg: Configuration | None,
    memo: StackMemo,
    now: datetime | None = None,
    eval_set_unread: rules.EvalSetUnread | None = None,
    threads: ThreadReads | None = None,
    conflicts_memo: ConflictRound | None = None,
    pulls: PullRound | None = None,
    ci_round: CiRound | None = None,
    drawing: DrawingCarry | None = None,
) -> MergeAssessment | Abandoned:
    """`rules.auto_merge_decision` over the facts the poller has, shared by `gather_merges`
    and `landing.land` so both decide the same way. `Abandoned` for a pull request closed
    unmerged; an unreadable one reads as not open; `StackUnreadable` for a base the stack
    cannot be read at. The pull request is read here, once.

    A stacked child (a document with `stack_parent`) that reaches the stacking row has its facts
    read through `stack_facts` (GH-860), once the pair is landable, memoised in `memo`: the
    caller owns the memo's window (a round, or one call). Without `cfg` there is no checkout to
    ask, so the facts stay unread and the child is refused; a document without the record makes
    no stacking read at all. Only the poller round passes `threads` (GH-1212): the merge-decision
    thread read may then be served from the round's memo; every other caller reads live. Only the
    poller round passes `pulls` (GH-1322): the pull request is then read through its memo, under
    `pr_read` when it reads live. Only the poller loop passes `drawing` (GH-1400): the screens-due
    fact of an empty drawing record on a moved head is then served from its memo per
    `(pr_head, master)` and read at most once while the pair holds; without it the fact is read
    live."""
    reference = raw.get("pull_request")
    try:
        if reference and pulls is not None:
            pull_request = pulls.read(ports, reference, "pr_read")
        elif reference:
            with ports.gh_calls.caller("pr_read"):
                pull_request = ports.tracker.pull_request(reference)
        else:
            pull_request = None
    except (ValueError, OSError):
        pull_request = None  # reads as not open: refused by the decision, with its line
    if (
        pull_request is not None
        and rules.pr_abandoned(pull_request.state)
        and not rules.closed_for_body_fix(raw, pull_request.head_oid)
    ):
        return Abandoned(pull_request)
    # GH-784: the thread is read only when the hold looks at it (`thread_needed`): a task refused
    # `not_ready`, or one the document alone answers, costs no read.
    from .merge import thread_needed

    now = now or datetime.now(UTC)
    facts = _merge_facts(
        task_id,
        raw,
        pull_request,
        eval_set,
        number,
        current_master,
        comments=_thread(ports, task_id, number, threads) if thread_needed(raw) else [],
        now=now,
        eval_set_unread=eval_set_unread,
    )
    # GH-492: the base reading of the conflict is GitHub's and the one git recorded for this
    # exact pair, so a recorded conflict refuses `merge_conflict` here, unlandable pair or not.
    recorded = merge_conflict.applies(raw.get("merge_conflict"), facts.pr_head, current_master)
    base_conflicts = rules.merge_conflicts_from(
        pull_request, facts.pr_head, current_master, None, recorded=recorded
    )
    if base_conflicts is True:
        facts = replace(facts, conflicts=True)
    try:
        declared = ports.stack.ci(task_base(raw, ports))
    except ValueError as exc:
        raise StackUnreadable(str(exc)) from exc
    gate = ci_gate(raw, declared)
    try:
        dispatch_declared = ports.stack.ci_dispatch(task_base(raw, ports)) is not None
    except ValueError:
        dispatch_declared = False

    def gated(candidate: rules.MergeFacts) -> rules.MergeFacts:
        # What the decision reads before the CI is: the names, so a refusal ahead of the CI
        # is the same one, and no verdict, so the CI itself is a `wait`.
        return replace(
            candidate,
            ci_required=gate.names,
            ci_plan_only=gate.plan_only,
            ci_dispatch_declared=dispatch_declared,
        )

    collision = _adr_collision(ports, raw, facts, current_master, memo)
    facts = replace(facts, adr_collision=collision, adr_naming=adr_collision.naming_of(collision))
    decision = rules.auto_merge_decision(gated(facts))
    if facts.pr_head is not None and rules.criteria_probe_wanted(gated(facts)):
        # GH-334: a head that grows a criteria document past its cap is refused before the
        # findings, the conflict and the CI. Git is asked only now, like the conflict probe.
        facts = replace(
            facts, criteria_regressed=read_criteria(ports, facts.pr_head, current_master)
        )
        decision = rules.auto_merge_decision(gated(facts))
    if facts.pr_head is not None and rules.drawing_probe_wanted(gated(facts)):
        # GH-1400: an empty drawing record on a moved head is settled only by the head's own
        # diff owing no screen; read it now, once per pair, and decide again.
        facts = replace(
            facts,
            drawing_screens_due=_drawing_screens_due(
                ports, raw, facts.pr_head, current_master, drawing
            ),
        )
        decision = rules.auto_merge_decision(gated(facts))
    if (
        cfg is not None
        and facts.pr_head is not None
        and facts.stack is not None
        and facts.stack.record is not None
        and not landing_plan.spent(raw, facts.pr_head, None).unlandable
        and rules.stack_probe_wanted(gated(facts))
    ):
        # GH-860: the parent's facts are read only now, with every refusal ahead of the stacking
        # row ruled out and the pair landable, like the conflict probe below.
        facts = replace(
            facts,
            stack=stack_facts(ports, cfg, facts.stack, current_master, facts.pr_head, memo),
        )
        decision = rules.auto_merge_decision(gated(facts))
    clock: dict[str, object] | None = None
    if facts.stack is not None:
        # GH-885: the wait on an unfetchable head. The patch is computed once, with or without the
        # probe (an escalated child's record is cleared even when nothing was read); the expiry
        # facts are filled only in a turn where a head was read missing. `landing_step` reads them,
        # the decision does not.
        clock, facts = _unfetchable_clock(raw, facts, now)
    unread = False
    source: ConflictSource | None = None
    if (
        facts.pr_head is not None
        and not landing_plan.spent(raw, facts.pr_head, None).unlandable
        and rules.conflict_probe_wanted(gated(facts))
    ):
        # GH-255: a head that does not merge with master is a conflict before it is a CI
        # fact. Git is asked only now, with every git-free refusal ahead of it ruled out.
        conflicts, source = read_conflicts(
            ports,
            pull_request,
            facts.pr_head,
            current_master,
            recorded=recorded,
            memo=conflicts_memo,
        )
        unread = conflicts is None
        facts = replace(facts, conflicts=conflicts)
        decision = rules.auto_merge_decision(gated(facts))
    report = None
    if gate.names and decision.kind != "refuse" and rules.merge_delay_left(facts) is None:
        # A pending merge delay (GH-1518) waits whatever the CI says, so nothing is read.
        # Every refusal ahead of the CI's is ruled out: only now is the report read.
        if ci_round is not None:
            report = ci_round.report(ports, str(reference))
        else:
            with ports.gh_calls.caller("pr_ci"):
                report = ports.tracker.ci_report(str(reference))
        facts = with_red_on_base(ports, with_ci(facts, raw, declared, report), report)
        decision = rules.auto_merge_decision(facts)
        if rules.declares_ci(facts) and decision.kind != "refuse":
            # GH-463: the gate's fresh run, once it ended red, is the CI fact of this head;
            # the merge child refuses `ci_failed` on it, so the landing must see the same.
            facts = with_recorded_red(facts)
            decision = rules.auto_merge_decision(facts)
    return MergeAssessment(
        facts,
        decision,
        report,
        pull_request,
        unread,
        source if facts.conflicts else None,
        unfetchable=clock or None,
        recorded_conflict=recorded,
        gated_facts=gated(facts),
    )


def _unfetchable_clock(
    raw: TaskState, facts: rules.MergeFacts, now: datetime
) -> tuple[dict[str, object], rules.MergeFacts]:
    """`stacking.unfetchable_patch` for a stacked child, and `facts` with the expiry read from the
    record the patch leaves, only when `heads_fetched is False` (the only turn `landing_step`
    asks it). The patch is `{}` when nothing changes."""
    stack = facts.stack
    if stack is None:
        return {}, facts
    patch = stacking.unfetchable_patch(raw, stack, facts.pr_head, now)
    if stack.heads_fetched is not False:
        return patch, facts
    after = apply(raw, patch) if patch else raw
    record = stacking.parse_unfetchable(after)
    since = None if record is None or isinstance(record, stacking.Unreadable) else record["since"]
    return patch, replace(
        facts,
        stack=replace(
            stack,
            unfetchable_expired=stacking.unfetchable_expired(record, now),
            unfetchable_since=since,
        ),
    )


def _abandoned_by_slices(
    ports: Ports,
    cfg: Configuration,
    task_id: str,
    raw: TaskState,
    number: int,
    reference: str,
    master: str,
    now: datetime,
    out: list[str],
    reruns: list[int] | None,
) -> None:
    """A task whose pull request closed unmerged and which landed slices (GH-334): git's
    ancestry of each unit's `reviewed_head` on `master` decides (`landing.abandoned_by_slices`).
    Every unit landed: the document closes (`closed_at`, `closed_by_slices`, never a
    `delivery_outcome`). Work left: the issue is a candidate for a fresh run. A task with no
    `landed_slices` record reads no git at all."""
    landed = raw.get("landed_slices")
    if not landed:
        return
    units = [name for name in raw.get("subtasks", {}) if name != INTEGRATION]
    heads = landing_plan.reviewed_heads(raw, units)
    ancestry: dict[str, bool | None] = {}
    for unit in units:
        if unit not in heads:
            ancestry[unit] = False
            continue
        try:
            ancestry[unit] = ports.workspace.is_ancestor(cfg.product_dir, heads[unit], master)
        except GitError:
            ancestry[unit] = None
    verdict = landing_rules.abandoned_by_slices(
        units,
        ancestry,
        pr_abandoned=True,
        status=raw.get("status"),
        escalated=raw.get("escalated"),
        pull_request=raw.get("pull_request"),
        abandoned_ref=reference,
    )
    if verdict == "close":
        refs = landing_rules.slice_refs(landed)
        patch: dict[str, object] = dict(landing_rules.slices_closed(refs, now.isoformat()))
        posted = False
        if items := raw.get("tracker_checklist"):
            # The checklist comes before the closure and its record rides in the same
            # write (GH-336): a comment that fails leaves the document open for the next tick.
            try:
                record = tracker_only.post_tracker_checklist(
                    ports, task_id, items, raw.get("tracker_checklist_posted")
                )
            except (ValueError, OSError) as exc:
                out.append(f"agentic: poll: #{number} -> checklist not posted: {exc}")
                return
            if record is not None:
                patch["tracker_checklist_posted"] = record
                posted = True
        try:
            ports.documents.record_closure(task_id, patch)
        except (ValueError, OSError) as exc:
            out.append(f"agentic: poll: #{number} -> not closed: {exc}")
            return
        labels = ", ".join(landing_rules.pull_request_label(ref) for ref in refs)
        out.append(
            f"agentic: poll: #{number} -> closed: every unit landed through slices ({labels})"
            + ("; tracker checklist posted" if posted else "")
        )
    elif verdict == "rerun" and reruns is not None:
        left = ", ".join(unit for unit in units if ancestry[unit] is False)
        reruns.append(number)
        out.append(f"agentic: poll: #{number} -> fresh run: slices left {left}")


def _adr_collision(
    ports: Ports, raw: TaskState, facts: rules.MergeFacts, master: str, memo: StackMemo
) -> Renaming | Ambiguous | Undated | None:
    """The collision the landing has to see to route `adr_number_taken` (GH-229), read on
    the same master sha the merge verb uses. Whether it is read at all is
    `rules.adr_probe_wanted`'s, derived from the decision's own order (GH-262: a refactor of
    where the order lives, it moves no read).

    Per tick, for each task that is `ready_for_review` with an `OPEN` pull request: one local
    `cat-file -e` for the head (when it is absent locally: that one, one `fetch --quiet origin
    <sha>` bounded by `FETCH_TIMEOUT_S`, and a second `cat-file -e`), one `git config --get`
    for the task's base (`task_base`, read once more than the one `assess_merge` already
    makes for the stack's CI) and one `diff --name-only`. When the diff touches `docs/adr/`,
    one `added_adrs` log more, and what `adr_collision.adr_collision` reads after it. Bounded
    by the number of open pull requests, not by data size. A diff or a read that fails is no
    collision here: the merge verb reads again and is the one that stops. A `GitError` out of the
    fetch is also a round fact (GH-1296): `memo.fetch_failed`, which the poller's heal reads; a
    `False` answer is not."""
    head = facts.pr_head
    if head is None or not rules.adr_probe_wanted(facts):
        return None
    try:
        fetched = ports.workspace.fetch_commit(head)
    except GitError:
        memo.fetch_failed = True
        return None
    try:
        if not fetched:
            return None
        touched = ports.workspace.changed_paths(task_base(raw, ports), head)
        if not adr_collision.touches_adrs(touched):
            return None
        return adr_collision.adr_collision(ports, master, head)
    except GitError:
        return None


def awaiting_merge(ports: Ports, *, snapshot: LiveSnapshot | None = None) -> bool:
    """Whether any task has a pull request and no closure: the one cheap read, on exactly
    what `gather_merges` itself filters on, that decides if the round needs the upstream
    sha at all (a fetch). Whether such a task may merge is `rules.auto_merge_decision`'s."""
    for task_id in _walked(ports, snapshot):
        raw = ports.documents.load(task_id) or {}
        if raw.get("pull_request") and not raw.get("closed_at"):
            return True
    return False


class OrderLock(Protocol):
    """The two reads of a run lock the landing order needs; a `RunLock` is one."""

    def read(self, task_id: str) -> LockRecord | None: ...

    def refusal(self, task_id: str) -> str | None: ...


@dataclass(frozen=True)
class OrderEntry:
    """One task of the round's first phase (GH-588): what was read of it and, when a pull request
    of it can lead the order, its `member`. `outcome` is `None` for a task a child already works
    on (busy or locked: read nothing), a `StackUnreadable`, an `Abandoned` or the assessment."""

    task_id: str
    number: int
    raw: TaskState
    outcome: MergeAssessment | Abandoned | StackUnreadable | None
    member: landing_order.Member | None
    turned: landing_order.Member | None = None
    """`member` after `landing_order.advance` (GH-621): what `landing_order.turn_patch` compares
    it with. `None` when it is not a member."""


@dataclass(frozen=True)
class LandingRound:
    """The first phase of `gather_merges`: every task with a pull request, in document order,
    the issue at the head of the product's landing order (`None`: nobody eligible) and the
    members that yielded to reach it (GH-621)."""

    entries: tuple[OrderEntry, ...]
    head: int | None
    yielded: tuple[landing_order.Yield, ...] = ()
    lanes: tuple[int, ...] = ()
    """The waiting members that may merge beside the head (GH-681, GH-1213): what
    `landing_order.lanes` answers once `landing_lane.lane_facts` has read the facts, `()` when
    there is none. Which of them open this round is `landing_order.lanes_open`'s."""
    lane_reasons: Mapping[int, landing_order.LaneReason] = field(default_factory=dict)
    """Why each waiting member that is clean has no lane: `landing_order.lanes`'s."""
    conflict_lanes: tuple[int, ...] = ()
    """The waiting members that resolve their own conflict beside the head (GH-1335): what
    `landing_order.advance` chose with the round's free slots, `()` with no free slot, with
    `max_conflict_lanes=0` or with `cfg` missing. Never combined with `lanes`."""


def _stamp(raw: TaskState) -> datetime | None:
    return _instant(raw.get("landing_queued_at"))


def _needs_human(ports: Ports, number: int, *, reads: RoundReads | None = None) -> bool:
    """Whether the issue carries `needs-human`: the one read of the issue per delivered task. An
    issue that cannot be read does not make its task a person's: the document says the rest.
    `reads` (GH-1238, GH-1277) serves the round's labels (`RoundReads.labels`: the queue read's
    when it said them and the round wrote none on the issue since, the round's snapshot
    otherwise), except a failed read: a cached failure reads as "not a person's", which fails
    open, so that number is read live and the answer is not kept. Without `reads` the issue is
    read live. A label another process writes after the queue read is seen next round."""
    try:
        with ports.gh_calls.caller("needs_human"):
            if reads is not None and not reads.failed(number):
                labels = reads.labels(number)
            else:
                labels = ports.tracker.issue_state(number).labels
    except (ValueError, OSError):
        return False
    return labels is not None and escalate_module.NEEDS_HUMAN in labels


def _released(
    ports: Ports,
    cfg: Configuration | None,
    task_id: str,
    number: int,
    raw: TaskState,
    assessed: MergeAssessment | None,
    stopped: bool,
) -> TaskState | None:
    """The document of an escalated task whose owner already answered, as the release `land`
    carries out for the head would leave it (`landing_plan.release_patch`), or `None`: the task
    is the system's again. The release is the one `_landing_step` asks, read the same way."""
    if cfg is None or assessed is None or stopped or not raw.get("escalated"):
        return None
    facts, decision = assessed.facts, assessed.decision
    refusal = decision.reason
    if decision.kind != "refuse" or refusal is None or facts.pr_head is None:
        return None
    if refusal in landing_rules.HUMAN_OWNED_REFUSALS:
        return None
    kind = landing_plan.step_for(raw, refusal, facts, turn="head").kind
    if not landing_plan.release_asked(raw, kind, refusal=refusal, facts=facts):
        return None
    outcome = landing_plan.release(
        ports, cfg, task_id, raw, number, head=facts.pr_head, upstream=facts.current_master
    )
    patch = landing_plan.release_patch(
        raw, outcome, facts.current_master, datetime.now(UTC).isoformat()
    )
    return apply(raw, patch) if patch else None


def _system_view(
    ports: Ports,
    cfg: Configuration | None,
    task_id: str,
    number: int,
    raw: TaskState,
    assessed: MergeAssessment | None,
    stopped: bool,
    stranded: bool,
) -> TaskState:
    """The document `waits_on_human` reads: `raw`, except that an escalation that is not a
    person's -- a stranded diagnose nobody was told of (GH-257, `land` retries it on the
    calendar), or one the owner released -- is read as not escalated. Everything else, the
    definition of a person's task included, is `waits_on_human`'s."""
    if stranded:
        return {key: value for key, value in raw.items() if key != "escalated"}
    return _released(ports, cfg, task_id, number, raw, assessed, stopped) or raw


def _seconds(value: object) -> float:
    """A recorded `head_charged_s`: a finite number `>= 0`, else nothing."""
    ok = isinstance(value, int | float) and not isinstance(value, bool) and value >= 0
    return float(value) if isinstance(value, int | float) and ok else 0.0


def _member(
    ports: Ports,
    cfg: Configuration | None,
    lock: OrderLock,
    task_id: str,
    number: int,
    raw: TaskState,
    assessed: MergeAssessment | None,
    *,
    busy: bool = False,
    now: datetime | None = None,
    resumes: Sequence[rules.ResumeCandidate] = (),
    reads: RoundReads | None = None,
) -> landing_order.Member:
    """`task_id`'s place in the order. `assessed` is `None` for a task a child works on: its
    refusal is not known and nothing is read; the document alone says whether it is a person's.
    `busy` is whether the task is at work (a live child of the product or a live run lock): the
    caller judged it once (`_landing_candidates`), and nothing asks the lock again here. The
    head-budget facts (GH-621) are read from the document and the assessment; nothing is derived
    from them here (`landing_order` does) and nothing is written."""
    now = now or datetime.now(UTC)
    live_pass = landing_rules.landing_pass_live(raw)
    facts = assessed.facts if assessed is not None else None
    decision = assessed.decision if assessed is not None else None
    pr_head = facts.pr_head if facts is not None else None
    record = lock.read(task_id) if assessed is not None else None
    stopped = record is not None and record.stopped_deliberately
    refusal = decision.reason if decision is not None and decision.kind == "refuse" else None
    stranded = assessed is not None and landing_plan.stranded_now(ports, task_id, raw)
    waits = landing_rules.waits_on_human(
        _system_view(ports, cfg, task_id, number, raw, assessed, stopped, stranded),
        pr_head,
        refusal,
        spent=landing_plan.spent(raw, pr_head, None),
        stopped=stopped,
        needs_human=assessed is not None and _needs_human(ports, number, reads=reads),
        stranded=False,
    )
    working = busy
    report = assessed.report if assessed is not None else None
    ci_running = (
        decision is not None
        and decision.kind == "wait"
        and isinstance(report, ci.CiReport)
        and rules.same_commit(report.head_sha, pr_head)
        and bool(report.running_runs)
    )
    master = facts.current_master if facts is not None else None
    unbacked = exempt_queue.backoff_ends(raw.get("merge_refusal"), pr_head, master) is None
    merge_due = decision is not None and decision.kind in ("merge", "run_checks") and unbacked
    # GH-1213: the merge verb is about to act on it (its decision is one of `LANE_DECISIONS`).
    head_merging = (
        decision is not None
        and landing_order.lane_decision_of(decision.kind, decision.reason) is not None
        and unbacked
    )
    turn_at = landing_order.instant(raw.get("head_turn_at"))
    yields = raw.get("head_yields")
    # GH-1335: the conflict lane's own facts, read where `landing_plan.spent` reads them: the
    # lane sessions are counted over the whole raw list against the round's master.
    lane_spent = landing_rules.conflict_lane_sessions(landing_plan.all_entries(raw), master)
    return landing_order.Member(
        number,
        _stamp(raw),
        live_pass,
        waits,
        turn_at=turn_at,
        charged_s=_seconds(raw.get("head_charged_s")),
        seen_at=landing_order.instant(raw.get("head_seen_at")),
        yielded_at=landing_order.instant(raw.get("head_yielded_at")),
        yields=len(yields) if isinstance(yields, list) else 0,
        steps_on_head=(
            landing_order.unproductive_steps(landing_plan.live_entries(raw), pr_head, turn_at)
            if pr_head is not None
            else 0
        ),
        busy=working,
        merge_due=merge_due,
        head_merging=head_merging,
        waits_on_ci=ci_running and not working,
        account_paused=rules.account_paused(resumes, now) and not working,
        # GH-838: the assessment's facts, read through the round's memo; none for a task a child
        # works on, so no stacking is read here.
        stack_held=stacking.held(facts.stack) if facts is not None else False,
        lane_sessions_on_sha=lane_spent.on_sha,
        lane_sessions=lane_spent.total,
        lane_open=rules.lane_open(raw),
        # GH-1404: the merge decision's own first refusal; nothing re-reads the document status.
        # `landing_order.order` drops it from the head election unless busy, live pass or lane.
        not_ready=refusal == "not_ready",
    )


def _gated_by_ci(ports: Ports, raw: TaskState, declared: dict[str, tuple[str, ...]]) -> bool:
    """Whether `assess_merge` can read this task's CI: a gate names checks (`ci_gate` over the
    stack's declaration at the task's base, read once per base into `declared`). A base the
    stack cannot be read at is not batched: the assessment refuses it before any CI read."""
    try:
        base = task_base(raw, ports)
        if base not in declared:
            declared[base] = ports.stack.ci(base)
    except ValueError:
        return False
    return bool(ci_gate(raw, declared[base]).names)


LandingCandidate = tuple[str, int, TaskState, bool]


def _landing_candidates(
    ports: Ports,
    skip: frozenset[int],
    busy: frozenset[str],
    lock: OrderLock,
    *,
    snapshot: LiveSnapshot | None = None,
) -> list[LandingCandidate]:
    """The landing-order members, ordered, as `(task_id, number, raw, assessable)` (GH-1333):
    every task with an issue outside `skip`, no `closed_at` and a pull request, each judged once
    over one load of its document. `assessable` is whether the round assesses it: not busy and
    no run lock. A busy or locked task is a member that is not assessable. The one place the
    round reads a lock or a document for the order, shared by `gather_merges` (which batches the
    CI over the assessable ones) and `evaluate_landing_order`."""
    out: list[LandingCandidate] = []
    for task_id in _walked(ports, snapshot):
        number = ports.inbox.issue_of(task_id)
        if number is None or number in skip:
            continue
        raw = ports.documents.load(task_id) or {}
        if raw.get("closed_at") or not raw.get("pull_request"):
            continue
        out.append((task_id, number, raw, task_id not in busy and lock.refusal(task_id) is None))
    return out


def evaluate_landing_order(
    ports: Ports,
    eval_set: frozenset[int] | None,
    current_master: str,
    lock: OrderLock,
    busy: frozenset[str] = frozenset(),
    cfg: Configuration | None = None,
    now: datetime | None = None,
    resumes: Sequence[rules.ResumeCandidate] = (),
    integrating: Mapping[str, str] | None = None,
    *,
    memo: StackMemo,
    skip: frozenset[int] = frozenset(),
    eval_set_unread: rules.EvalSetUnread | None = None,
    threads: ThreadReads | None = None,
    reads: RoundReads | None = None,
    conflicts_memo: ConflictRound | None = None,
    pulls: PullRound | None = None,
    candidates: Sequence[LandingCandidate] | None = None,
    ci_round: CiRound | None = None,
    available: int = 0,
    drawing: DrawingCarry | None = None,
    snapshot: LiveSnapshot | None = None,
) -> LandingRound:
    """The first phase (GH-588): `assess_merge` over every task with a pull request and no
    `closed_at`, and the head of the landing order over them (`landing_order.advance`, the one
    place that sorts). A pull request closed unmerged is not a member; a busy or locked task is,
    since a child at work is the head if it is the oldest. The one function `gather_merges` and
    `agentic land` share, so there is no second ordering.

    Read-only (GH-621): the members are read as the documents hold them, `landing_order.resumed`
    is applied once, then `advance`. Each entry keeps its `member` as read and what `advance` made
    of it (`turned`); the writer (`_record_turn`) compares the two. `now` defaults to the clock;
    `resumes` are the product's paused tasks, for `account_paused`. `integrating` maps the ids with
    a live child of an integrating kind (`landing_order.integrates`) to that kind: with the head
    among them, the fast lanes (GH-681) are read once (`_fast_lane`), without
    touching `member` or `turned`. `memo` is the window of the stacking reads (GH-860): the
    caller's.
    An issue in `skip` (GH-899, a stacked child the round holds) is no member and no entry: it is
    never assessed, never the head and never ordered. `threads` (GH-1212) is the poller round's
    thread memo, passed on to `assess_merge`; `agentic land` passes none. `candidates` (GH-1333)
    are the members `_landing_candidates` already judged, assessability included: the loop never
    reads a lock or a document again; without them it asks for them itself. `ci_round` is passed
    on to `assess_merge`. `available` (GH-1335) is the slots the round has free: with `cfg` and a
    `max_conflict_lanes` other than 0 the conflict lanes are chosen over them (`_conflict_lanes`);
    the default 0 is the round as it was."""
    now = now or datetime.now(UTC)
    if candidates is None:
        candidates = _landing_candidates(ports, skip, busy, lock, snapshot=snapshot)
    entries: list[OrderEntry] = []
    members: list[landing_order.Member] = []

    def add(
        task_id: str,
        number: int,
        raw: TaskState,
        outcome: MergeAssessment | Abandoned | StackUnreadable | None,
        member: landing_order.Member | None,
    ) -> None:
        entries.append(OrderEntry(task_id, number, raw, outcome, member))
        if member is not None:
            members.append(member)

    for task_id, number, raw, assessable in candidates:
        if not assessable:
            member = _member(
                ports,
                cfg,
                lock,
                task_id,
                number,
                raw,
                None,
                busy=True,
                now=now,
                resumes=resumes,
                reads=reads,
            )
            add(task_id, number, raw, None, member)
            continue
        try:
            assessed = assess_merge(
                ports,
                task_id,
                raw,
                number,
                eval_set,
                current_master,
                cfg=cfg,
                memo=memo,
                now=now,
                eval_set_unread=eval_set_unread,
                threads=threads,
                conflicts_memo=conflicts_memo,
                pulls=pulls,
                ci_round=ci_round,
                drawing=drawing,
            )
        except StackUnreadable as unreadable:
            # Its pull request is open and recorded: still a member (an unreadable base is
            # no reason to let a younger pull request pass it).
            member = _member(
                ports, cfg, lock, task_id, number, raw, None, now=now, resumes=resumes, reads=reads
            )
            add(task_id, number, raw, unreadable, member)
            continue
        member = None
        if conflicts_memo is not None and isinstance(assessed, MergeAssessment):
            if assessed.facts.pr_head is not None:
                conflicts_memo.heads[number] = (task_id, assessed.facts.pr_head)
        if not isinstance(assessed, Abandoned):
            member = _member(
                ports,
                cfg,
                lock,
                task_id,
                number,
                raw,
                assessed,
                now=now,
                resumes=resumes,
                reads=reads,
            )
        add(task_id, number, raw, assessed, member)
    resumed = landing_order.resumed(members, now)
    result, turned = landing_order.advance(resumed, now)
    lanes, lane_reasons = _fast_lane(
        ports, cfg, current_master, entries, turned, result.head, integrating or {}, now
    )
    conflict_lanes = (
        _conflict_lanes(
            ports,
            cfg,
            current_master,
            entries,
            resumed,
            result.head,
            integrating or {},
            available,
            now,
        )
        if cfg is not None and _lanes_on(cfg, available)
        else ()
    )
    after = iter(turned)
    return LandingRound(
        tuple(
            OrderEntry(e.task_id, e.number, e.raw, e.outcome, e.member, next(after))
            if e.member is not None
            else e
            for e in entries
        ),
        result.head,
        result.yielded,
        lanes,
        lane_reasons,
        conflict_lanes,
    )


def _lanes_on(cfg: Configuration, available: int) -> bool:
    """Whether the round may start conflict lanes at all: a free slot and a cap other than 0."""
    return available > 0 and cfg.max_conflict_lanes != 0


def _lane_members(
    entries: Sequence[OrderEntry], head: int | None, lines: Mapping[int, str] | None = None
) -> tuple[conflict_lane_round.LaneMember, ...]:
    """The members the conflict lanes may retake (GH-1335): each entry the round assessed, as
    `conflict_lane_round` reads it. `lines` are the waiting lines the round stored."""
    return tuple(
        conflict_lane_round.LaneMember(
            e.number, e.raw, False, e.number == head, (lines or {}).get(e.number, "")
        )
        for e in entries
        if isinstance(e.outcome, MergeAssessment)
    )


def _conflict_refusal(assessed: MergeAssessment) -> bool:
    """Whether the refusal is the conflict with master: `merge_conflict`, `ci_blocked_by_conflict`
    or `checks_failed` on the `conflict` step. The one mapping the poller owes
    `landing_order.Member.conflict_refusal`."""
    decision = assessed.decision
    return decision.kind == "refuse" and (
        decision.reason in ("merge_conflict", "ci_blocked_by_conflict")
        or (decision.reason == "checks_failed" and assessed.facts.failed_step == "conflict")
    )


def _conflict_lanes(
    ports: Ports,
    cfg: Configuration,
    current_master: str,
    entries: Sequence[OrderEntry],
    members: Sequence[landing_order.Member],
    head: int | None,
    integrating: Mapping[str, str],
    available: int,
    now: datetime,
) -> tuple[int, ...]:
    """The members that get a conflict lane beside `head` (GH-1335): `landing_order.advance`
    over `members` with the facts the lane reads (`conflicts`, `conflict_refusal`, `backed_off`
    and the paths of the head and of each conflicting member) and the slots the lane retakes leave
    (`conflict_lane_round.free_slots`). Nothing is read when no slot is left or no member is in
    conflict; the members the round persists are never these copies."""
    head_entry = next((e for e in entries if e.number == head), None)
    free = conflict_lane_round.free_slots(
        available, conflict_lane_round.retakes(_lane_members(entries, head))
    )
    if head is None or head_entry is None or free <= 0:
        return ()
    by_number = {e.number: e for e in entries}
    probes: dict[int, str] = {}
    read: list[landing_order.Member] = []
    for seen in members:
        entry = by_number.get(seen.issue)
        assessed = entry.outcome if entry is not None else None
        if entry is None or not isinstance(assessed, MergeAssessment) or seen.issue == head:
            read.append(seen)
            continue
        refusal = _conflict_refusal(assessed)
        pr_head = assessed.facts.pr_head
        read.append(
            replace(
                seen,
                conflicts=assessed.facts.conflicts,
                conflict_refusal=refusal,
                backed_off=pr_head is not None
                and exempt_queue.backed_off(
                    entry.raw.get("merge_refusal"), pr_head, current_master, now
                ),
            )
        )
        if assessed.facts.conflicts is True and refusal and pr_head is not None:
            probes[seen.issue] = pr_head
    if not probes:
        return ()
    outcome = head_entry.outcome
    lane_head = landing_lane.LaneHead(
        head,
        str(head_entry.raw.get("pull_request")),
        head_entry.raw,
        head_entry.task_id in integrating,
        outcome.facts.pr_head if isinstance(outcome, MergeAssessment) else None,
        any(m.issue == head and m.busy for m in members),
    )
    with_paths = landing_lane.conflict_paths(ports, current_master, read, lane_head, probes)
    order, _ = landing_order.advance(with_paths, now, free_slots=free, cap=cfg.max_conflict_lanes)
    return order.conflict_lanes


@dataclass
class ConflictLanes:
    """The conflict lanes of one `gather_merges` round (GH-1335), filled by it and read after the
    plan: the `available` slots the round may give them, the `candidates` it found (retakes first)
    and the `head` they sit beside."""

    available: int
    candidates: list[conflict_lane_round.ConflictLaneCandidate] = field(default_factory=list)
    head: int | None = None


@dataclass(frozen=True)
class _LaneReads:
    """What the round already computed of each waiting member, transcribed for the fast lane:
    the `candidates` (issue to pull request head) with the `decisions` they hold, and for each
    other member whose merge-tree read is clean why it is no candidate."""

    candidates: dict[int, str] = field(default_factory=dict)
    decisions: dict[int, landing_order.LaneDecision] = field(default_factory=dict)
    not_candidates: dict[int, Literal["not_merge_ready", "backed_off"]] = field(
        default_factory=dict
    )


def _lane_candidates(
    entries: Sequence[OrderEntry], head: int, current_master: str, now: datetime
) -> _LaneReads:
    """The waiting members the fast lane may read: assessed this round, with a conflict-free
    merge-tree read and not under a backoff for this pair, whose decision `(kind, reason)` is one
    `landing_order.lane_decision_of` admits (`LANE_DECISIONS`: this list is not repeated here).
    A member that reads clean and is not one carries why in `not_candidates`: `backed_off` when
    `exempt_queue.backed_off` says so for its pair, else `not_merge_ready`. Nothing is read: every
    fact is one `assess_merge` already produced."""
    reads = _LaneReads()
    for entry in entries:
        assessed = entry.outcome
        if (
            entry.member is None
            or entry.number == head
            or not isinstance(assessed, MergeAssessment)
            or assessed.facts.conflicts is not False
        ):
            continue
        pr_head = assessed.facts.pr_head
        backed_off = pr_head is not None and exempt_queue.backed_off(
            entry.raw.get("merge_refusal"), pr_head, current_master, now
        )
        decision = landing_order.lane_decision_of(assessed.decision.kind, assessed.decision.reason)
        if pr_head is not None and decision is not None and not backed_off:
            reads.candidates[entry.number] = pr_head
            reads.decisions[entry.number] = decision
        else:
            reads.not_candidates[entry.number] = "backed_off" if backed_off else "not_merge_ready"
    return reads


def _fast_lane(
    ports: Ports,
    cfg: Configuration | None,
    current_master: str,
    entries: Sequence[OrderEntry],
    members: Sequence[landing_order.Member],
    head_issue: int | None,
    integrating: Mapping[str, str],
    now: datetime,
) -> tuple[tuple[int, ...], dict[int, landing_order.LaneReason]]:
    """The fast lanes of a round (GH-681, GH-1213): the members that may merge beside the head and
    why each other clean member may not. `members` are as `advance` returned them, so the head of
    the round has been observed (a child run's save may have erased what the document held of it).
    Nothing is read unless a waiting member is a candidate; the facts are `landing_lane`'s and the
    predicate and its reasons `landing_order`'s.
    A clean member that is no candidate only carries the reason the round already computed
    (`_lane_candidates`). Read-only: it writes nothing and adds no member state."""
    head = next((m for m in members if m.issue == head_issue), None)
    head_entry = next((e for e in entries if e.number == head_issue), None)
    if cfg is None or head is None or head_entry is None:
        return (), {}
    reads = _lane_candidates(entries, head.issue, current_master, now)
    marked = landing_lane.mark_not_candidates(members, reads.not_candidates)
    read_head = head
    with_facts = marked
    if reads.candidates:
        outcome = head_entry.outcome
        lane_head = landing_lane.LaneHead(
            head.issue,
            str(head_entry.raw.get("pull_request")),
            head_entry.raw,
            head_entry.task_id in integrating,
            outcome.facts.pr_head if isinstance(outcome, MergeAssessment) else None,
            head.busy,
        )
        with_facts = landing_lane.lane_facts(
            ports,
            cfg.product_dir,
            current_master,
            marked,
            lane_head,
            reads.candidates,
            reads.decisions,
        )
        read_head = next(m for m in with_facts if m.issue == head.issue)
    return landing_order.lanes(with_facts, read_head, now)


LANE_TEXT: dict[landing_order.LaneReason, str] = {
    "lacks_master": "lacks master",
    "holds_master_unknown": "master unknown",
    "paths_overlap": "paths overlap #{head}",
    "head_not_integrating": "head not integrating",
    "head_paths_unknown": "head paths unknown",
    "head_sync_budget": "head sync budget",
    "member_paths_unknown": "paths unknown",
    "stack_parent_unmerged": "stacked parent unmerged",
    "not_merge_ready": "not merge ready",
    "backed_off": "backed off",
    "lane_overlap": "paths overlap another lane",
    "lanes_full": "lanes full",
    "no_head": "no head",
    "head_merging": "head merging",
}
"""What the poller says of each `LaneReason` after `clean`; `{head}` is the head's issue."""


def _head_child_kind(round_: LandingRound, integrating: Mapping[str, str] | None) -> str:
    """The kind of the live integrating child on the head of `round_`, `idle` when it has none (a
    lane opens beside an idle head too, GH-1213)."""
    for entry in round_.entries:
        if entry.number == round_.head and integrating is not None:
            return integrating.get(entry.task_id, "idle")
    return "idle"


def _yield_record(
    entry: OrderEntry, round_: LandingRound, now: datetime
) -> tuple[landing_order.YieldReason, HeadYield] | None:
    """The `{at, head, reason}` this round appends to `head_yields` for `entry`, with its reason,
    or `None` when this turn already holds one for the same head (idempotent per turn)."""
    gave_up = next((y for y in round_.yielded if y.member.issue == entry.number), None)
    if gave_up is None or entry.member is None:
        return None
    outcome = entry.outcome
    pr_head = outcome.facts.pr_head if isinstance(outcome, MergeAssessment) else None
    previous = entry.raw.get("head_yields")
    last = previous[-1] if isinstance(previous, list) and previous else None
    if isinstance(last, dict):
        at = landing_order.instant(last.get("at"))
        turn = entry.member.turn_at
        if rules.same_commit(last.get("head"), pr_head) and at and turn and at >= turn:
            return None
    return gave_up.reason, {"at": now.isoformat(), "head": pr_head or "", "reason": gave_up.reason}


def _record_turn(
    ports: Ports, entry: OrderEntry, round_: LandingRound, now: datetime, out: list[str]
) -> bool:
    """The one writer of the head budget (GH-621) and of the head's anchor (`head_since_*`,
    GH-588, read by `with_ci`), through `record_closure`. What is written is
    `landing_order.turn_patch`'s: the transitions, and the head's sighting at most every
    `HEAD_SEEN_EVERY`. The head also gets its anchor when the document does not hold it for its
    pull request head; a yield clears it, so a pull request that returns with the same sha is
    anchored again. A yield appends `{at, head, reason}` to `head_yields` (the last
    `HEAD_YIELDS_MAX`) unless this turn already holds one, and says so in exactly one line, after
    the write succeeded. A write a concurrent `save` loses is written again next round with a
    later instant, which only counts less. True when written."""
    if entry.member is None or entry.turned is None:
        return False
    patch = landing_order.turn_patch(entry.member, entry.turned, now)
    outcome = entry.outcome
    pr_head = outcome.facts.pr_head if isinstance(outcome, MergeAssessment) else None
    line: str | None = None
    if patch.pop(landing_order.YIELD_MARK, None) is not None:
        patch["head_since_at"] = patch["head_since_head"] = None
        if (recorded := _yield_record(entry, round_, now)) is not None:
            reason, row = recorded
            previous = entry.raw.get("head_yields")
            patch["head_yields"] = add_head_yield(
                [e for e in previous if isinstance(e, dict)] if isinstance(previous, list) else [],
                row,
            )
            line = (
                f"agentic: poll: landing order #{entry.number} -> yielded ({reason}) "
                f"to #{round_.head}"
            )
    if (
        entry.number == round_.head
        and pr_head is not None
        and (
            "head_yielded_at" in patch
            or not rules.same_commit(entry.raw.get("head_since_head"), pr_head)
        )
    ):
        patch["head_since_at"], patch["head_since_head"] = now.isoformat(), pr_head
    if not patch:
        return False
    try:
        ports.documents.record_closure(entry.task_id, patch)
    except (ValueError, OSError):
        return False
    if line is not None:
        out.append(line)
    return True


def _record_unfetchable(
    ports: Ports,
    entry: OrderEntry,
    busy: frozenset[str],
    lock: RunLock,
    out: list[str],
) -> bool:
    """The one writer of `stack_unfetchable` (GH-885), through `record_closure`: what
    `stacking.unfetchable_patch` made of this round's assessment, when it is not `{}`. The task is
    checked again at write time (a child or a lock that appeared since the assessment owns the
    document now). A write that fails is one line and never ends the round: the patch is computed
    again next round. True when written."""
    assessed = entry.outcome
    if not isinstance(assessed, MergeAssessment) or assessed.unfetchable is None:
        return False
    if entry.task_id in busy or lock.refusal(entry.task_id) is not None:
        return False
    try:
        ports.documents.record_closure(entry.task_id, assessed.unfetchable)
    except (ValueError, OSError) as exc:
        out.append(f"agentic: poll: #{entry.number} -> stack_unfetchable not recorded: {exc}")
        return False
    return True


def _already_noted(raw: TaskState, head: str, reason: str) -> bool:
    """Whether the document's `refusal_noted` is this (head, reason): the head by
    `rules.same_commit`, the reason by equality. An absent or unreadable record is not."""
    stored = raw.get("refusal_noted")
    if not isinstance(stored, Mapping):
        return False
    return stored.get("reason") == reason and rules.same_commit(_text(stored.get("head")), head)


def _note_refusal(
    ports: Ports,
    task_id: str,
    number: int,
    raw: TaskState,
    facts: rules.MergeFacts,
    reason: rules.MergeRefusal | None,
    turn: Turn,
    now: datetime,
    out: list[str],
    *,
    acts: bool,
    dry_run: bool,
    threads: ThreadReads | None = None,
) -> None:
    """GH-885: comments one of the four `POLLER_NOTED` refusals on the issue once per
    (head, reason) and records it in `refusal_noted`. `acts` is the round's: not held and the
    task not at work. The issue thread is the memory (`said`: any earlier comment of this head
    and reason, ever; the verb's own rule skips only after the LAST refusal comment, so A, B, A
    posts twice here); the record only avoids the read, so a pair unchanged costs no tracker
    call. A failed read posts and records nothing; a failed post lands in `tracker_failures`
    and records nothing; the next round tries again. The poller never posts a `Landing:` line:
    the closing sentence is `refusal_note.closing_for` over the step the table gives."""
    head = facts.pr_head
    if not acts or dry_run or reason is None or reason not in POLLER_NOTED or head is None:
        return
    if _already_noted(raw, head, reason):
        return
    comments = _thread(ports, task_id, number, threads)
    if comments is None:
        out.append(f"agentic: poll: auto-merge #{number} -> refusal note unread")
        return
    bodies = [comment.body for comment in comments]
    failure = None
    if not said(bodies, head, reason):
        step = landing_plan.step_for(raw, reason, facts, turn=turn)
        failure = note_refusal(ports, task_id, head, reason, facts, step, bodies)
    try:
        if failure is not None:
            # A fresh load: a row written since `raw` was read is not lost by this write.
            stored = (ports.documents.load(task_id) or {}).get("tracker_failures")
            rows = add_tracker_failures(
                stored if isinstance(stored, list) else [], [failure.record()]
            )
            ports.documents.record_closure(task_id, {"tracker_failures": rows})
            return
        at = now.astimezone(UTC).isoformat()
        ports.documents.record_closure(
            task_id, {"refusal_noted": refusal_noted_record(head, reason, at)}
        )
    except (ValueError, OSError):
        out.append(f"agentic: poll: auto-merge #{number} -> refusal note not recorded")
        return
    out.append(f"agentic: poll: auto-merge #{number} -> refusal noted: {reason}")


def gather_merges(
    ports: Ports,
    eval_set: frozenset[int] | None,
    current_master: str | None,
    lock: RunLock,
    lines: list[str] | None = None,
    lands: list[rules.LandCandidate] | None = None,
    live: frozenset[LandingStepKind] = landing_plan.LIVE_STEPS,
    now: datetime | None = None,
    busy: frozenset[str] = frozenset(),
    cfg: Configuration | None = None,
    reruns: list[int] | None = None,
    backed_off: list[int] | None = None,
    backoff_ends: dict[int, datetime] | None = None,
    held: bool = False,
    resumes: Sequence[rules.ResumeCandidate] = (),
    integrating: Mapping[str, str] | None = None,
    *,
    memo: StackMemo,
    dry_run: bool,
    skip: frozenset[int] = frozenset(),
    eval_set_unread: rules.EvalSetUnread | None = None,
    threads: ThreadReads | None = None,
    reads: RoundReads | None = None,
    conflicts_memo: ConflictRound | None = None,
    conflicting: set[int] | None = None,
    judged: dict[int, bool] | None = None,
    pulls: PullRound | None = None,
    drawing: DrawingCarry | None = None,
    conflict_lanes: ConflictLanes | None = None,
    snapshot: LiveSnapshot | None = None,
    collector: landing_batch_facts.Collector | None = None,
) -> list[int]:
    """Every delivered, unclosed task `rules.auto_merge_decision` finds worth a merge
    child -- `merge` or `run_checks` -- and a line appended to `lines` for each one it
    refuses, naming the reason (GH-178). A task whose run lock reads alive is skipped
    before anything else is read: a merge child already works on it, or a run does. So is a
    task in `busy`, the ids that have a live registered child of any kind for this product
    (GH-263): no second child for one task, whatever slots are free. An
    unreadable upstream sha leaves every task alone, since the checks could not be told
    from stale ones; an unreadable pull request reads as not open and is refused with its
    line, every round. A task whose pull request reads closed unmerged
    (`rules.pr_abandoned`) is skipped like one with no pull request, whatever its status:
    no candidate, no line, and nothing written to its document (only a human-run
    `agentic close` records a closure for it). This decides over the
    facts the poller has: the verb decides again, after its checks, with the diff's paths
    too, so a candidate here is a reason to look, never the merge. Every refusal it logs also
    asks `landing_step` (GH-239) what the system does instead; `lands`, when given, collects
    the issues whose step is in `live` and not yet in the document's `landing` list for this
    head, each as a `rules.LandCandidate` with the kind its child registers under
    (`landing.run_kind_of`). `wait` and `none` are never in `live`: they spawn nothing. A
    `not_ready` task whose reopened landing lost its resume child (`landing.resume_owed` at
    `now`, the round's time) is a `lands` candidate too (GH-242), as is a stranded diagnose;
    both have no step, so they are `land_model`. A task is in `found` or in `lands`, never
    both. A task whose pull request closed unmerged after slices landed for it (`cfg` given)
    is closed in its document when git says every unit landed, or its issue goes into
    `reruns` (when given) when work is left; each says so in one line (GH-334). A candidate
    whose `merge_refusal` still holds on its head and master (`exempt_queue.backed_off`, GH-500)
    goes into `backed_off` (when given) instead of the result: `rules.poll_plan` defers it. Its
    backoff's end, for any candidate of that pair, goes into `backoff_ends` (when given): the
    starvation clock starts there (`exempt_queue.backoff_ends`). A `held` round (GH-621) observes
    nothing: no turn is charged, seen or yielded and no yield is said (`_record_turn` is not
    called); it still decides and says its order lines. `memo` (GH-860) is the round's one
    `StackMemo`: the children of one parent share its reads. `skip` (GH-899) are the stacked
    children the round holds: they never enter the landing order, so none is assessed, noted,
    ordered, charged a turn or made the head. `conflicting` (when given) collects the issues of
    the assessed tasks whose recorded conflict applies to their current pair: the board's
    Motivo, output only. `threads` (GH-1212) is the round's thread memo for the merge-decision
    read and the refusal note. `judged` (when given, GH-1291) collects, for each task whose pull
    request the round assessed and that can lead the order, whether it waits on a person
    (`landing.waits_on_human`, as the order read it): footprint admission's only view of the merge
    pass. `collector` (GH-1691, when given) takes the pass's readings, order and queue for a
    landing batch: output only. `conflict_lanes` (GH-1335, when given) turns the conflict lanes on
    over its `available` slots:
    a waiting member chosen as a lane, or one whose lane is open (the retake), is no longer
    skipped with its waiting line but collected in `conflict_lanes.candidates` (the retakes first)
    with that line stored, to be printed after the plan if it is not slotted; it asks
    `_landing_step` for the `conflict_lane` turn, which reads and writes nothing."""
    out = lines if lines is not None else []
    now = now or datetime.now(UTC)
    if current_master is None:
        return []  # the round's own upstream note already says why
    found: list[int] = []
    # GH-1333: the members are judged once, and the CI of the assessable ones is read in one
    # batch: a local of this round, so no later round is served from it.
    candidates = _landing_candidates(ports, skip, busy, lock, snapshot=snapshot)
    declared: dict[str, tuple[str, ...]] = {}
    ci_round = CiRound.read(
        ports,
        [
            str(raw["pull_request"])
            for _, _, raw, assessable in candidates
            if assessable
            # GH-1518: a pending merge delay waits whatever the CI says, so it is not batched.
            and rules.recorded_delay_left(raw.get("merge_failures"), now) is None
            and _gated_by_ci(ports, raw, declared)
        ],
    )
    round_ = evaluate_landing_order(
        ports,
        eval_set,
        current_master,
        lock,
        busy,
        cfg,
        now,
        resumes,
        integrating,
        memo=memo,
        skip=skip,
        eval_set_unread=eval_set_unread,
        threads=threads,
        reads=reads,
        conflicts_memo=conflicts_memo,
        pulls=pulls,
        candidates=candidates,
        ci_round=ci_round,
        available=conflict_lanes.available if conflict_lanes is not None else 0,
        drawing=drawing,
        snapshot=snapshot,
    )
    if collector is not None:
        _collect_batch(collector, round_)
    lane_members: list[conflict_lane_round.LaneMember] = []
    lane_steps: dict[int, LandingStep] = {}

    def at_work(task_id: str) -> bool:
        return task_id in busy or lock.refusal(task_id) is not None

    if not held:
        # GH-681, informative: the lane's record, never read by a decision. Recording first, so
        # clearing never takes an admission a merge followed; a task at work is never written.
        landing_lane.record_lane_merges(
            ports, [entry.task_id for entry in round_.entries], now, at_work, out
        )
    lane_pending: list[tuple[OrderEntry, MergeAssessment, str | None]] = []
    head_member = next(
        (e.member for e in round_.entries if e.number == round_.head and e.member is not None),
        None,
    )
    for entry in round_.entries:
        task_id, number, raw = entry.task_id, entry.number, entry.raw
        assessed = entry.outcome
        if not held:
            _record_turn(ports, entry, round_, now, out)
            _record_unfetchable(ports, entry, busy, lock, out)
        if assessed is None:
            continue  # busy or locked: a child already works on it
        if isinstance(assessed, StackUnreadable):
            # A base the stack cannot be read at (gone, or a malformed key) is this task's
            # problem, never the round's: every other candidate is still decided (GH-216).
            out.append(
                f"agentic: poll: auto-merge #{number} -> left to the human: stack_unreadable"
            )
            continue
        reference = raw.get("pull_request")
        if isinstance(assessed, Abandoned):
            # Closed unmerged: nothing to merge. Silent and unwritten unless slices landed
            # for it (GH-334), which this very read decides, without asking the tracker again.
            if cfg is not None:
                _abandoned_by_slices(
                    ports,
                    cfg,
                    task_id,
                    raw,
                    number,
                    str(reference),
                    current_master,
                    now,
                    out,
                    reruns,
                )
            continue
        if conflicting is not None and assessed.recorded_conflict:
            conflicting.add(number)
        if judged is not None and entry.member is not None:
            judged[number] = entry.member.waits_on_human
        turn = landing_order.turn_of(number, round_.head)
        facts, decision, report, pull_request = (
            assessed.facts,
            assessed.decision,
            assessed.report,
            assessed.pull_request,
        )
        # GH-1404: with nobody leading, a `not_ready` task's refusal says why, not "no head".
        owned = (
            entry.member is not None
            and (entry.member.waits_on_human or (entry.member.not_ready and round_.head is None))
            and decision.kind == "refuse"
        )
        # The head whose conflict lane is still open belongs to `conflict_lane_round.retakes`, the
        # one owner of a lane entry, whatever `max_conflict_lanes` says (the cap limits new lanes,
        # not the finishing of an open one): its own turn below never spawns a `land` for it.
        lane_owned = turn == "head" and conflict_lanes is not None and rules.lane_open(raw)
        if lane_owned and conflict_lanes is not None and conflict_lanes.available > 0:
            lane_members.append(conflict_lane_round.LaneMember(number, raw, False, True, ""))
        if (
            lands is not None
            and turn != "head"
            and entry.member is not None
            and entry.member.not_ready
            and not (entry.member.busy or entry.member.live_pass or entry.member.lane_open)
            and decision.kind == "refuse"
            and decision.reason == "not_ready"
            and landing_order.queues_before(entry.member, head_member)
            and (
                landing_rules.landing_pass(raw) == "unstarted"
                or landing_plan.stranded_now(ports, task_id, raw)
            )
        ):
            # GH-1404: a `not_ready` task is never head, so the head turn cannot lead it to the
            # `land` child its unstarted pass or stranded diagnose is owed (GH-257, GH-450): once
            # its turn would have come (it queues before the head) it is a candidate from its own
            # place, and the ready head it no longer holds is merged beside it.
            lands.append(rules.LandCandidate(number, landing_rules.run_kind_of(None, None)))
        if turn == "waiting" and number not in round_.lanes and not owned:
            # GH-588: a pull request that is not the head of the order is left as it is,
            # approved: a clean merge-tree needs no pass, a conflict none until its turn.
            reading = (
                "unread" if facts.conflicts is None else "conflicts" if facts.conflicts else "clean"
            )
            behind = f"behind #{round_.head}" if round_.head is not None else "with no head"
            why = round_.lane_reasons.get(number)
            if why is None and entry.member is not None and entry.member.stack_held:
                # GH-838: a held child is never head, so its refusal is not read as one; say why.
                why = "stack_parent_unmerged"
            if why is not None:
                reading += ", " + LANE_TEXT[why].format(head=round_.head)
            waiting_line = f"agentic: poll: auto-merge #{number} -> waiting ({reading}) {behind}"
            if (
                conflict_lanes is not None
                and cfg is not None
                and _lanes_on(cfg, conflict_lanes.available)
                and _lane_candidate(
                    ports,
                    cfg,
                    round_,
                    entry,
                    assessed,
                    live,
                    now,
                    lane_members,
                    lane_steps,
                    waiting_line,
                )
            ):
                continue  # printed after the plan, if it is not slotted
            out.append(waiting_line)
            continue
        if assessed.conflict_unread:
            head = pull_request.head_oid if pull_request is not None else None
            out.append(f"agentic: poll: auto-merge #{number} -> conflict unread ({head})")
        if decision.kind == "wait":
            left = rules.merge_delay_left(facts)
            out.append(
                ci_wait_line(number, facts, report)
                if left is None
                else merge_retry_line(number, left)
            )
        elif decision.kind == "refuse":
            line = f"agentic: poll: auto-merge #{number} -> left to the human: {decision.reason}"
            if decision.reason == "eval_set_unreadable" and facts.eval_set_unread is not None:
                line += f" ({facts.eval_set_unread})"
            if decision.reason == "merge_conflict" and assessed.conflict_source is not None:
                line += f" ({assessed.conflict_source})"
            if decision.reason == "checks_failed":
                pr_head = pull_request.head_oid if pull_request is not None else None
                summary = presubmit.failed_checks_summary(_recorded(raw, "merge_checks"), pr_head)
                line += f" ({summary})" if summary else ""
            if decision.reason == "criteria_over_cap":
                line += f" ({CRITERIA_JOIN.join(facts.criteria_regressed or ())})"
            if decision.reason == "ci_failed" and facts.ci_verdict is not None:
                names = ", ".join(check.name for check in facts.ci_verdict.failing)
                line += f" ({names})"
            out.append(line)
            _note_refusal(
                ports,
                task_id,
                number,
                raw,
                facts,
                decision.reason,
                turn,
                now,
                out,
                acts=not held and not at_work(task_id),
                dry_run=dry_run,
                threads=threads,
            )
            if (
                lands is not None
                and decision.reason is not None
                and turn == "head"
                and not lane_owned
            ):
                # Every refusal logged above asks `landing_step` what to do instead; only a
                # built step not yet dispatched on this head is worth a `land` child.
                step = _landing_step(
                    ports, cfg, task_id, raw, number, decision.reason, facts, live, now, turn
                )
                if step is not None:
                    kind = landing_rules.run_kind_of(step.kind, decision.reason)
                    lands.append(rules.LandCandidate(number, kind))
                elif decision.reason == "not_ready" and (
                    landing_rules.resume_owed(raw, now)
                    or landing_rules.landing_pass(raw) == "unstarted"
                    or landing_plan.stranded_now(ports, task_id, raw)
                ):
                    # A `not_ready` task whose reopened pass lost its resume child owes
                    # one: `land` respawns it (GH-242). So does a stranded diagnose, which
                    # `land` frees and retries on the calendar (GH-257), and a pass recorded
                    # whose executor never reopened anything (`unstarted`, GH-450): `land`
                    # runs it on the same entry. No step: it can spend a model, so it counts.
                    lands.append(rules.LandCandidate(number, landing_rules.run_kind_of(None, None)))
        else:
            head = pull_request.head_oid if pull_request is not None else None
            refusal = raw.get("merge_refusal")
            ends = exempt_queue.backoff_ends(refusal, head, current_master)
            if backoff_ends is not None and ends is not None:
                backoff_ends[number] = ends
            if backed_off is not None and exempt_queue.backed_off(
                refusal, head, current_master, now
            ):
                backed_off.append(number)
            elif number in round_.lanes:
                # A lane is only decided once the whole round is read (`lanes_open`): its
                # backoff is booked above, like any member's, but it is found after the loop.
                lane_pending.append((entry, assessed, head))
            else:
                found.append(number)
    if conflict_lanes is not None:
        retaken = conflict_lane_round.retakes(lane_members)
        conflict_lanes.head = round_.head
        conflict_lanes.candidates = [
            *retaken,
            *conflict_lane_round.new_lanes(
                lane_members, round_.conflict_lanes, lane_steps.get, retaken
            ),
        ]
    found.extend(
        _open_lanes(
            ports,
            round_,
            lane_pending,
            lands or [],
            integrating,
            current_master,
            now,
            at_work,
            held,
            out,
        )
    )
    return found


def _spend_lane_budget(
    ports: Ports,
    sink: ConflictLanes,
    notices: dict[int, RetakesSpent],
    now: datetime,
) -> None:
    """The lane retakes of `sink` that the task's one retake budget still allows (GH-1404): a
    retake whose budget is spent is dropped and, unless the issue already carries the notice, is a
    `RetakesSpent` fact in `notices` (`needs-human` and one `Retakes spent: ` comment); one that is
    not yet due on `RETAKE_SCHEDULE` is dropped for this round. New lanes are not retakes."""
    kept: list[conflict_lane_round.ConflictLaneCandidate] = []
    for candidate in sink.candidates:
        if not candidate.retake:
            kept.append(candidate)
            continue
        comments = ports.tracker.timestamped_comments(ports.inbox.task_id(candidate.number))
        used = _retake_budget(comments)
        if retake_rules.spent(used):
            if _notice_pending(comments):
                notices[candidate.number] = RetakesSpent(
                    candidate.number, "lane", used.used, used.first_at, used.last_at
                )
        elif used.used == 0 or now >= retake_rules.due(used, now, timedelta(0)):
            kept.append(candidate)
    sink.candidates[:] = kept


def _lane_candidate(
    ports: Ports,
    cfg: Configuration | None,
    round_: LandingRound,
    entry: OrderEntry,
    assessed: MergeAssessment,
    live: frozenset[LandingStepKind],
    now: datetime,
    members: list[conflict_lane_round.LaneMember],
    steps: dict[int, LandingStep],
    waiting_line: str,
) -> bool:
    """Whether the waiting member `entry` is a conflict lane candidate (GH-1335): its lane is open
    (the retake) or `round_` chose it and `_landing_step` for the `conflict_lane` turn has a step.
    It is then added to `members` with its `waiting_line` and nothing is printed or written."""
    number = entry.number
    reason = assessed.decision.reason
    if rules.lane_open(entry.raw):
        members.append(
            conflict_lane_round.LaneMember(number, entry.raw, False, False, waiting_line)
        )
        return True
    turn = landing_order.turn_of(number, round_.head, round_.conflict_lanes)
    if turn == "waiting" or turn == "head" or assessed.decision.kind != "refuse" or reason is None:
        return False
    step = _landing_step(
        ports, cfg, entry.task_id, entry.raw, number, reason, assessed.facts, live, now, turn
    )
    if step is None:
        return False
    steps[number] = step
    members.append(conflict_lane_round.LaneMember(number, entry.raw, False, False, waiting_line))
    return True


def _open_lanes(
    ports: Ports,
    round_: LandingRound,
    pending: Sequence[tuple[OrderEntry, MergeAssessment, str | None]],
    lands: Sequence[rules.LandCandidate],
    integrating: Mapping[str, str] | None,
    current_master: str,
    now: datetime,
    at_work: Callable[[str], bool],
    held: bool,
    out: list[str],
) -> list[int]:
    """The lanes of the round that open beside its head (GH-1213) and the admission and line of
    each. `pending` are the members of `round_.lanes` that are not backed off, in lane order.
    None opens when the head's own merge is the round's exempt child: its decision is one the
    verb acts on (`head_merging`), or a step of it that costs no slot (`merge`, `land_checks`)
    is in `lands`; which child is exempt is `rules.counts_against_cap`'s. The members that do not
    open say they wait. The admissions of every other member are cleared (informative)."""
    head = round_.head
    head_entry = next((e for e in round_.entries if e.number == head), None)
    head_member = head_entry.member if head_entry is not None else None
    head_exempt = (head_member is not None and head_member.head_merging) or any(
        c.issue == head and not rules.counts_against_cap(c.kind) for c in lands
    )
    opened = landing_order.lanes_open([entry.number for entry, _, _ in pending], head_exempt)
    child = _head_child_kind(round_, integrating)
    found: list[int] = []
    for entry, assessed, pr_head in pending:
        number = entry.number
        if number not in opened:
            out.append(
                f"agentic: poll: auto-merge #{number} -> waiting (clean, head merging) behind "
                f"#{head}"
            )
            continue
        decision = assessed.decision
        admitted = landing_order.lane_decision_of(decision.kind, decision.reason)
        out.append(
            f"agentic: poll: auto-merge #{number} -> fast lane beside #{head} ({child}, {admitted})"
        )
        if not held and head is not None and pr_head is not None and admitted:
            landing_lane.admit(
                ports,
                entry.task_id,
                entry.raw,
                head,
                pr_head,
                current_master,
                admitted,
                now,
                at_work,
                out,
            )
        found.append(number)
    if not held:
        landing_lane.clear_admissions(
            ports,
            [(e.task_id, e.number) for e in round_.entries],
            set(opened),
            at_work,
            out,
        )
    return found


def _rate_limit_candidate(
    ports: Ports,
    raw: TaskState,
    number: int,
    reason: rules.ResumeKey,
    comments: Sequence[IssueComment],
    now: datetime,
) -> rules.ResumeCandidate | None:
    """The candidate of a GitHub rate-limit pause (GH-989), from the facts alone: `since` is the
    pause's own `at` (`rate_limit.pause_at`; it carries no `Escalated:` comment), `prior` and
    `chase_prior` the poller's retakes after it, `retaken` whether there was one and the stated
    reset carries the product's offset, so `rules.retake_due` lands on `rate_limit.retake_due_at`.
    `None` (the task is left out) when the pause has no readable `at`, when a person commented
    after it (`rate_limit.person_spoke`: the automatic retakes stop) or when its 12 h are spent
    (`rate_limit.rate_limit_exhausted`: `rate_limit_escalations` persists it)."""
    from .resume import SYSTEM_COMMENTS

    at = rate_limit.pause_at(raw)
    if at is None:
        return None
    stamped = [(c.body, _parse_timestamp(c.created_at)) for c in comments]
    if rate_limit.person_spoke(stamped, at, SYSTEM_COMMENTS):
        return None
    if rate_limit.rate_limit_exhausted(raw, now):
        return None
    prior = rate_limit.poller_retakes(stamped, at, RESUMED_BY_POLLER)
    resets_at = rate_limit.governing_reset(rules.stated_reset(raw), ports.stack.product())
    return rules.ResumeCandidate(
        number,
        reason,
        at,
        prior,
        rules.auto_resume_limit(raw, reason),
        prior,
        False,
        resets_at,
        prior > 0,
    )


# A `label` row of `tracker_failures` this recent means the `needs-human` write failed just now:
# the safety net of a format pause waits before it tries again (GH-1019).
LABEL_RETRY = timedelta(hours=1)


def _label_failed_recently(raw: TaskState, now: datetime) -> bool:
    """Whether `tracker_failures` holds a `label` row from the last `LABEL_RETRY`."""
    for row in raw.get("tracker_failures", []):
        if row["target"] != "label":
            continue
        at = _parse_timestamp(row["at"])
        if at is not None and now - at < LABEL_RETRY:
            return True
    return False


def _put_needs_human(
    ports: Ports,
    task_id: str,
    number: int,
    raw: TaskState,
    labels: Mapping[int, tuple[str, ...] | None],
    now: datetime,
) -> None:
    """The safety net of a format pause a person commented on (GH-1019): a retake is not coming,
    so the task is the human's and gets `needs-human`, a Nota (`Tracker.put_label`). Skipped when
    the labels the round already read carry it (an issue the read did not list is closed) or when
    a label write failed in the last hour; a failure goes to `tracker_failures`, from a fresh
    load, replacing the older `label` row so the hour counts from the last failure."""
    if number not in labels:
        return
    read = labels[number]
    if read is not None and escalate_module.NEEDS_HUMAN in read:
        return
    if _label_failed_recently(raw, now):
        return
    failure = ports.tracker.put_label(task_id, escalate_module.NEEDS_HUMAN)
    if failure is None:
        return
    fresh = ports.documents.load(task_id) or {}
    kept = [row for row in fresh.get("tracker_failures", []) if row["target"] != "label"]
    rows = add_tracker_failures(kept, [failure.record()])
    ports.documents.record_closure(task_id, {"tracker_failures": rows})


FormatCarried = tuple[str, tuple[RefusalRule, ...]]
"""What `gather_resumes` carries for a format candidate to `execute` (GH-1019): its format key (the
reason `auto_resumable` found) and the distinct rules of its epoch, both re-checked on the fresh
document before the retake is counted."""


def gather_resumes(
    ports: Ports,
    now: datetime,
    *,
    skip: frozenset[int] = frozenset(),
    format_rules: dict[int, FormatCarried] | None = None,
    labels: Mapping[int, tuple[str, ...] | None] | None = None,
    snapshot: LiveSnapshot | None = None,
) -> list[rules.ResumeCandidate]:
    """Every paused task `rules.auto_resumable` finds eligible, with the `since`/
    `prior`/`limit` `rules.next_attempt_at` needs, and the `chase_prior`/`ceiling_spent`
    `rules.resume_exhausted` decides over, and for an `account_limit` pause the stated reset
    (`rules.silent_limit_reset`, GH-1455) and whether it was retaken since
    (`rules.account_limit_due`'s
    inputs; ADR-0039, addendum GH-381). A task with no `Escalated:` comment
    at all (its document disagrees with the issue, or it has no issue) is skipped: there
    is no wait to measure `since` from. An issue in `skip` (GH-899: a stacked child the round
    holds) is not evaluated and its comments are not read."""
    resumes: list[rules.ResumeCandidate] = []
    for task_id in _walked(ports, snapshot):
        number = ports.inbox.issue_of(task_id)
        if number is None or number in skip:
            continue
        raw = ports.documents.load(task_id) or {}
        if raw.get("closed_at") or not raw.get("escalated"):
            continue
        if rules.format_held(raw):
            continue  # held on its format retakes (GH-1019): only a human's resume releases it
        reason = rules.auto_resumable(raw)
        if reason is None:
            continue
        comments = ports.tracker.timestamped_comments(task_id)
        if landing_plan.stranded(raw, comments):
            continue  # `land` owns it (GH-257): `resume` would refuse a task that is not paused
        if reason == "github_rate_limit":
            candidate = _rate_limit_candidate(ports, raw, number, reason, comments, now)
            if candidate is not None:
                resumes.append(candidate)
            continue
        since = _since_last_escalated(comments)
        if since is None:
            continue
        is_format = reason in rules.FORMAT_REASONS
        if is_format and rules.format_hold_due(raw):
            continue  # no retake left: `hold_format_failures` holds it, never a candidate (GH-1019)
        if _human_spoke_after_the_system(comments):
            # A person is talking (Human decision, issue #137): the pause is the
            # human's from here on, whatever the calendar says -- never retaken on
            # top of a comment `agentic resume`'s own `--yes` would otherwise run over.
            if is_format and labels is not None:
                _put_needs_human(ports, task_id, number, raw, labels, now)
            continue
        chase = _prior_auto_resumes(comments)
        resets_at = None
        if is_format:
            prior, ceiling_spent = sum(raw.get("format_retakes", {}).values()), False
            if format_rules is not None:
                format_rules[number] = (reason, rules.format_epoch_rules(raw))
        elif reason == "account_limit":
            prior, ceiling_spent = _account_limit_counts(raw, comments, chase)
            resets_at = rules.silent_limit_reset(raw)
        else:
            prior, ceiling_spent = chase, False
        limit = rules.auto_resume_limit(raw, reason)
        if is_format:
            limit += prior  # `auto_resume_limit` says the retakes left; the calendar wants slots
        resumes.append(
            rules.ResumeCandidate(
                number,
                reason,
                since,
                prior,
                limit,
                chase,
                ceiling_spent,
                resets_at,
                _retaken_since_escalated(comments),
            )
        )
    return resumes


def gather_closeness(ports: Ports, issues: Iterable[int]) -> dict[int, int]:
    """The `rules.closeness` rank of each issue's task document, read once, for the order
    `rules.poll_plan` starts retakes and resumes in (GH-362). An issue with no document is
    left out: `poll_plan` ranks a missing key 0."""
    ranks: dict[int, int] = {}
    for issue in set(issues):
        raw = ports.documents.load(ports.inbox.task_id(issue))
        if raw is not None:
            ranks[issue] = rules.closeness(raw)
    return ranks


def escalate_persisted_limits(
    cfg: Configuration, ports: Ports, resumes: Sequence[rules.ResumeCandidate]
) -> list[str]:
    """The week of hourly retakes is spent (`rules.account_limit_persisted`): the task
    escalates as a failure, once -- the patch leaves a failure entry that `rules.
    auto_resumable` no longer retakes, so the next round does not find it again. The one
    place the poller writes a task document for an account limit; `rate_limit_escalations` writes
    the GitHub limit's own (GH-989)."""
    lines: list[str] = []
    for r in resumes:
        if not rules.account_limit_persisted(r):
            continue
        task_id = ports.inbox.task_id(r.issue)
        raw = ports.documents.load(task_id)
        if raw is None:
            continue
        state = apply(raw, rules.account_limit_persisted_patch(at=ports.now()))
        ports.documents.save(state)
        if rules.needs_a_human(state):
            ports.tracker.label(task_id, escalate_module.NEEDS_HUMAN)
        ports.tracker.comment(task_id, escalate_module.comment(state, cfg, ports))
        lines.append(
            f"agentic: poll: #{r.issue} {rules.ACCOUNT_LIMIT_PERSISTED} -> left to the human"
        )
    return lines


def _record_tracker_failures(
    ports: Ports, task_id: str, failures: Sequence[TrackerFailure | None]
) -> bool:
    """Writes the failures that landed into the task's `tracker_failures`, from a fresh load, and
    says whether there was any."""
    landed = [failure.record() for failure in failures if failure is not None]
    if not landed:
        return False
    stored = (ports.documents.load(task_id) or {}).get("tracker_failures")
    rows = add_tracker_failures(stored if isinstance(stored, list) else [], landed)
    ports.documents.record_closure(task_id, {"tracker_failures": rows})
    return True


def _write_format_hold(ports: Ports, task_id: str, number: int, out: list[str]) -> TaskState | None:
    """Holds the task whose format retakes are spent (GH-1019): `format_retakes.hold_patch` on a
    fresh document, `issue_url` from `task.format_issue_for` and left out without a record, then
    the poller's line. The fresh document decides again, so a resume that got there first, or a
    hold that exists, writes nothing. Returns the document as it stands."""
    fresh = ports.documents.load(task_id)
    if fresh is None or not rules.format_epoch(fresh) or not rules.format_hold_due(fresh):
        return fresh
    entries = rules.format_epoch_entries(fresh)
    format_rules = rules.format_epoch_rules(fresh)
    counts = fresh.get("format_retakes", {})
    rule = format_retakes.held_rule(counts, format_rules, entries)
    record = format_issue_for(fresh.get("format_issue", []), rule) if rule else None
    patch = format_retakes.hold_patch(
        fresh, format_rules, record["url"] if record else None, ports.now(), entries
    )
    if not patch:
        return fresh
    state = apply(fresh, patch)
    ports.documents.save(state)
    out.append(f"agentic: poll: #{number} format hold ({patch['format_hold']['rule']})")
    return state


def _announce_format_hold(
    ports: Ports,
    task_id: str,
    number: int,
    state: TaskState,
    labels: Mapping[int, tuple[str, ...] | None] | None,
) -> None:
    """The noted step of a hold (GH-1019), run each round while `noted_at` is absent: read the
    comments once for the marker, post the Nota unless it is there, and only then drop
    `needs-human` (unless the labels the round read say it is gone), so a task is never left with
    neither the label nor the announcement. `noted_patch` is written only when both landed. A
    failure goes to `tracker_failures` and the next round tries again; a comment read that failed
    writes nothing."""
    hold = state.get("format_hold")
    if not hold or hold.get("noted_at"):
        return
    comments = read_comments(ports, task_id)
    if comments is None:
        return
    if not any(format_hold.marker(hold) in c.body for c in comments) and _record_tracker_failures(
        ports, task_id, [ports.tracker.note(task_id, format_hold.note(hold, number))]
    ):
        return  # the label stays until the Nota is there
    read = labels.get(number) if labels is not None else None
    if (read is None or escalate_module.NEEDS_HUMAN in read) and _record_tracker_failures(
        ports, task_id, [ports.tracker.drop_label(task_id, escalate_module.NEEDS_HUMAN)]
    ):
        return
    fresh = ports.documents.load(task_id)
    if fresh is None:
        return
    patch = format_retakes.noted_patch(fresh, ports.now())
    if patch:
        ports.documents.save(apply(fresh, patch))


def hold_format_failures(
    ports: Ports,
    lock: RunLock,
    busy: Collection[str],
    labels: Mapping[int, tuple[str, ...] | None] | None = None,
    *,
    snapshot: LiveSnapshot | None = None,
) -> list[str]:
    """The hold step of the format retakes (GH-1019), a sibling of `escalate_persisted_limits`:
    for every paused task whose format retakes are spent and has no hold, `_write_format_hold`;
    for every held task the human was not told about, `_announce_format_hold`. It writes only
    for a task with a free writer (`stack_hold.free_writer`: no live run, no live lock), and the
    caller never calls it in a dry round. A task with `noted_at` costs no call."""
    out: list[str] = []
    for task_id in _walked(ports, snapshot):
        number = ports.inbox.issue_of(task_id)
        if number is None:
            continue
        raw = ports.documents.load(task_id) or {}
        if raw.get("closed_at") or not raw.get("escalated"):
            continue
        owed_hold = not rules.format_held(raw) and rules.format_epoch(raw)
        if owed_hold and not rules.format_hold_due(raw):
            continue
        if not owed_hold and (not rules.format_held(raw) or raw["format_hold"].get("noted_at")):
            continue
        if not stack_hold.free_writer(task_id, busy, lock):
            continue
        state = _write_format_hold(ports, task_id, number, out) if owed_hold else raw
        if state is not None:
            _announce_format_hold(ports, task_id, number, state, labels)
    return out


def rate_limit_escalations(
    cfg: Configuration,
    ports: Ports,
    now: datetime,
    at_work: Callable[[str], bool],
    out: list[str],
    *,
    snapshot: LiveSnapshot | None = None,
) -> None:
    """GitHub's rate-limit pause after 12 h (GH-989), read from the documents alone: a round
    with nothing owed makes no tracker call. For each task not at work: when
    `rate_limit.persist_due` holds the document is loaded fresh and saved with
    `rate_limit_persisted_patch`; then, when `rate_limit.rate_limit_notice_owed` holds, the
    comments are read once, `needs-human` is put and the `Escalated:` comment noted (unless
    `rate_limit.notice_posted` finds it already there). Both writes go through the best-effort
    verbs: a failure is recorded in `tracker_failures` and the round goes on, and
    `rate_limit_noticed_at` is stamped only when both landed, so a failed one is retried by the
    next round and a comment that landed is never posted twice."""
    for task_id in _walked(ports, snapshot):
        if ports.inbox.issue_of(task_id) is None or at_work(task_id):
            continue
        raw = ports.documents.load(task_id) or {}
        if raw.get("closed_at") or not raw.get("escalated"):
            continue
        if rate_limit.persist_due(raw, now):
            fresh = ports.documents.load(task_id)
            if fresh is None:
                continue
            raw = apply(fresh, rate_limit.rate_limit_persisted_patch(at=ports.now()))
            ports.documents.save(raw)
            out.append(
                f"agentic: poll: #{ports.inbox.issue_of(task_id)} github rate limit persisted "
                "-> left to the human"
            )
        if rate_limit.rate_limit_notice_owed(raw):
            _send_rate_limit_notice(cfg, ports, task_id, raw, out)


def _send_rate_limit_notice(
    cfg: Configuration, ports: Ports, task_id: str, raw: TaskState, out: list[str]
) -> None:
    """The label and the comment of one owed notice, then the stamp (see
    `rate_limit_escalations`). A read of the comments that failed writes nothing: the next round
    tries again."""
    at = rate_limit.pause_at(raw)
    if at is None:
        return
    comments = read_comments(ports, task_id)
    if comments is None:
        out.append(f"agentic: poll: #{ports.inbox.issue_of(task_id)} rate limit notice unread")
        return
    stamped = [(c.body, _parse_timestamp(c.created_at)) for c in comments]
    text = escalate_module.comment(raw, cfg, ports)
    failures = [ports.tracker.put_label(task_id, escalate_module.NEEDS_HUMAN)]
    if not rate_limit.notice_posted(stamped, at, text):
        failures.append(ports.tracker.note(task_id, text))
    landed = [failure.record() for failure in failures if failure is not None]
    if landed:
        stored = (ports.documents.load(task_id) or {}).get("tracker_failures")
        rows = add_tracker_failures(stored if isinstance(stored, list) else [], landed)
        ports.documents.record_closure(task_id, {"tracker_failures": rows})
        return
    ports.documents.record_closure(task_id, {"rate_limit_noticed_at": ports.now()})


@dataclass(frozen=True)
class CrashRetake:
    """What `gather_retakes` read once about a run that raised under the graph, handed to
    `execute` so it never recounts: the retakes already made, the version the run recorded when
    it raised, and the key (the current version, without `+dirty`) this retake resumes under."""

    prior: int
    crashed_version: str
    key: str


@dataclass(frozen=True)
class Seen:
    """What `gather_retakes` decided about one task with a lock record (GH-616): the verdict of
    `rules.interrupted_run`, and whether the record carries the `agentic stop` mark. The round
    reads it to word the one line an owed task gets when nothing else names it."""

    verdict: rules.RetakeVerdict
    stopped: bool


@dataclass(frozen=True)
class RetakesSpent:
    """What `gather_retakes` or `gather_orphans` read once about a task whose retake budget is
    spent (or whose dead lock went stale) and that nobody was told about yet, handed to `execute`
    so it never rereads: the `shape` of what happened, the retakes `used`, the `createdAt` of the
    first and the last of them, and the dead run's lock (`pid`, `started_at`, `boot_id`; `None`
    for an orphan, which left none). `reap` says the run died in this boot, so its own scope is
    reaped when the notice is written (ADR-0052)."""

    issue: int
    shape: retake_rules.RetakeShape
    used: int
    first_at: datetime | None
    last_at: datetime | None
    pid: int | None = None
    started_at: str | None = None
    boot_id: str | None = None
    reap: bool = False


def _human_line(number: int, record: LockRecord, other_boot: bool | None) -> str:
    """The one line a run left to the human says when its document is one the poller cannot
    read (no `status`): what happened to its lock, whose it was, and the command that takes it
    up. A spent budget or a stale lock is not this: it is announced once, on the issue
    (`RetakesSpent`)."""
    if record.stopped_at_shutdown:
        what = "stopped at shutdown"
    elif other_boot is None:
        what = "died (boot unknown)"
    else:
        what = "died in this boot"
    return (
        f"agentic: poll: #{number} {what} (lock pid {record.pid} since {record.started_at}), "
        f"left to the human: agentic resume --issue {number}"
    )


def _notice_pending(comments: Sequence[IssueComment]) -> bool:
    """Whether the spent budget was not announced yet (`retakes.notice_posted` over the comments
    already fetched)."""
    from .resume import RESUMED, SYSTEM_COMMENTS

    return not retake_rules.notice_posted([c.body for c in comments], SYSTEM_COMMENTS, RESUMED)


def _lock_shape(
    decision: Literal["spent", "stale"], record: LockRecord, other_boot: bool | None
) -> retake_rules.RetakeShape:
    """What killed the run, as the notice names it."""
    if decision == "stale":
        return "stale"
    if record.crashed_version is not None:
        return "crash"
    return "reboot" if other_boot else "same_boot"


def gather_retakes(
    ports: Ports,
    lock: RunLock,
    current_boot: str | None,
    *,
    system_version: Callable[[], str | None] = lambda: None,
    crash: dict[int, CrashRetake] | None = None,
    now: datetime | None = None,
    spent: dict[int, RetakesSpent] | None = None,
    seen: dict[int, Seen] | None = None,
    reported: set[int] | None = None,
    skip: frozenset[int] = frozenset(),
    queue: Collection[int] | None = None,
) -> tuple[list[int], list[str]]:
    """Every open task in the tray whose run is gone (`rules.interrupted_run`, one budget for
    every shape, GH-466), and the lines for the ones left to the human. A task whose budget is
    spent, or whose dead lock went stale, is a `RetakesSpent` fact under its issue in `spent`
    (filled here like `crash`) unless its issue already carries the notice; this function writes
    nothing: the tracker, the lock and the documents are `execute`'s to change. A run that
    raised under the graph (its record carries `crashed_version`, GH-308) is retaken the same way,
    but is returned apart: its issue is a key of `crash` (the mapping the caller hands in, filled
    here, the same shape as `gather_merges`' `lands`) with the count `execute` needs, and is not in
    the list. `system_version` is read only when some record carries the mark, at most once per
    round, and names the version the crash retake resumes under; the count comes from the
    comments after the reset boundary. The tray (`Tracker.queue`) and the documents written
    inside `retakes.STALE_AFTER` are read at most once per round, when a record needs them;
    `queue` (GH-1279) is the round's own read of the tray when it made one, and the tray is
    then never read again. The lock is
    only ever *read* here
    (`RunLock.read`, and `RunLock.refusal` for liveness, which never writes): taking it
    over is the retaken `resume`'s own first act, never the poller's, and a decision made
    over a record the poller had just rewritten would read its own pid. Liveness is
    asked of the lock itself, the one place that knows the boot id (`liveness.is_alive`),
    so this decision and `acquire` cannot disagree; a lock of another host reads as
    alive, as `acquire` reads it. The comments are fetched only for a task the first,
    cheap verdict did not already rule out. `seen` (GH-616) is filled with the verdict of every
    task that has a lock record, and `reported` with the issues this function printed a line
    for, so the round can say why an owed task was left alone (`rules.owed_a_line`). An issue in
    `skip` (GH-899: a stacked child the round holds) is left out before anything is read for it:
    no lock read, no verdict in `seen`, no line, no comments, no budget spent."""
    retakes: list[int] = []
    lines: list[str] = []
    crashes = crash if crash is not None else {}
    notices = spent if spent is not None else {}
    verdicts = seen if seen is not None else {}
    said = reported if reported is not None else set()
    read_version = functools.cache(system_version)
    moment = now if now is not None else datetime.now(UTC)
    tray = functools.cache(lambda: frozenset(queue if queue is not None else ports.tracker.queue()))
    fresh = functools.cache(
        lambda: frozenset(ports.documents.ids_touched_since(moment - retake_rules.STALE_AFTER))
    )
    for task_id in ports.documents.ids():
        number = ports.inbox.issue_of(task_id)
        if number is None or number in skip:
            continue
        record = lock.read(task_id)
        if record is None:
            continue
        raw = ports.documents.load(task_id) or {}
        verdict = boot_verdict(record.boot_id, current_boot)
        other_boot = None if verdict == "unknown" else verdict == "other_boot"
        facts = rules.LockFacts(
            other_boot,
            alive=lock.refusal(task_id) is not None,
            crashed_version=record.crashed_version,
            stopped_deliberately=record.stopped_deliberately,
        )
        # The document's write time is only known as "inside the stale window or not".
        written_at = moment if task_id in fresh() else moment - retake_rules.STALE_AFTER
        in_tray = number in tray()
        first = rules.interrupted_run(
            raw,
            facts,
            retake_rules.Budget(0, None, None),
            moment,
            in_tray=in_tray,
            document_written_at=written_at,
        )
        verdicts[number] = Seen(first, record.stopped_deliberately)
        if first in ("none", "running"):
            continue
        comments = ports.tracker.timestamped_comments(task_id)
        used = _retake_budget(comments)
        decision = rules.interrupted_run(
            raw, facts, used, moment, in_tray=in_tray, document_written_at=written_at
        )
        verdicts[number] = Seen(decision, record.stopped_deliberately)
        match decision:
            case "retake":
                retakes.append(number)
            case "retake_crash":
                assert record.crashed_version is not None  # the rule's own
                key = rules.crash_version_key(read_version()) or "unknown"
                crashes[number] = CrashRetake(used.used, record.crashed_version, key)
            case "calendar":
                # A retake is made, and the next one is only waiting for its time: said, not silent.
                due = retake_rules.due(used, written_at, timedelta(0)).astimezone(UTC)
                lines.append(
                    rules.orphaned_line(number, "retake_calendar", due.strftime("%H:%M UTC"))
                )
                said.add(number)
            case "human":
                lines.append(_human_line(number, record, other_boot))
                said.add(number)
            case "spent" | "stale":
                # Told to the human on the issue (now or by an earlier round): accounted for.
                said.add(number)
                if _notice_pending(comments):
                    notices[number] = RetakesSpent(
                        number,
                        _lock_shape(decision, record, other_boot),
                        used.used,
                        used.first_at,
                        used.last_at,
                        record.pid,
                        record.started_at,
                        record.boot_id,
                        reap=other_boot is False,
                    )
            case "none" | "running":
                continue
            case _:
                assert_never(decision)
    return retakes, lines


def _blocker_numbers(
    ports: Ports, number: int, *, reads: RoundReads | None = None
) -> tuple[int, ...]:
    """The numbers blocking issue `number`, every read under `launch_blockers` (GH-1320): the
    payload's own parsed body when `issue_state` had a body with text, the live `Inbox.task`
    read only when it had none (`body_blocked_by is None`, never "no blockers")."""
    with ports.gh_calls.caller("launch_blockers"):
        state = reads.state(number) if reads is not None else ports.tracker.issue_state(number)
        body_numbers = state.body_blocked_by
        if body_numbers is not None:
            return rules.blocker_numbers_from(state.blocked_by, lambda: body_numbers)
        return rules.blocker_numbers(
            state.blocked_by, lambda: ports.inbox.task(number)["description"]
        )


def _merge_commit_for(ports: Ports, blocker: int, closing_merge_commit: str | None) -> str | None:
    """The document's own `merge_commit` wins over `gh`'s (Tech Lead plan): a document
    this product already wrote is the more trustworthy record of what actually landed."""
    task_id = ports.inbox.task_id(blocker)
    document = ports.documents.load(task_id)
    if document and document.get("merge_commit"):
        return str(document["merge_commit"])
    return closing_merge_commit


def _blocker_verdict(
    cfg: Configuration,
    ports: Ports,
    blocker: int,
    upstream: Callable[[], Upstream],
    open_view: OpenView | None = None,
    *,
    reads: RoundReads | None = None,
) -> rules.BlockerVerdict:
    """How one blocker stands. Every resolution path sits behind `state == "CLOSED"`: an
    open issue never resolves. A `COMPLETED` issue resolves on a merge commit in the
    upstream, or (GH-344, no merge commit of its own) on a status the system recorded:
    `closed_by_slices` with every unit's `reviewed_head` an ancestor of the upstream, or
    `tracker_only`, where there was no pull request and nothing to merge; or (GH-619) a
    split parent the split sweep recorded closed (`split_closed_at`), whose parts landed.
    The record only counts behind `CLOSED`: on an open issue it claims nothing. Never prose.
    `open_view` (GH-992) is the round's proof for the terminal memo: a closure the memo kept
    stands in for the `issue_state` read (`terminal_states.served`), and a live read that
    decides is kept (`terminal_states.record`). The document's merge commit, its status
    records and the ancestry are judged live either way; without it nothing is kept or served.
    `reads` (GH-1238) is the round's one read of each issue: the memo is asked first, then the
    reads, then the memo records; without it the read is live, as ever."""
    served_closure = (
        terminal_states.served(open_view.memo, blocker, open_view) if open_view else None
    )
    if served_closure is not None:
        state_reason = served_closure.state_reason
        closing_merge_commit = served_closure.closing_merge_commit
    else:
        with ports.gh_calls.caller("blocker_verdict"):
            state = (
                reads.state(blocker) if reads is not None else ports.tracker.issue_state(blocker)
            )
        if open_view is not None:
            terminal_states.record(open_view.memo, blocker, state)
        if state.state != "CLOSED":
            return "open"
        state_reason = state.state_reason
        closing_merge_commit = state.closing_merge_commit
    if state_reason not in ("COMPLETED", "NOT_PLANNED"):
        return "unknown"
    if state_reason == "NOT_PLANNED":
        return "resolved"
    # The fetched tip, never local `HEAD` (GH-180): a merge on the remote that nobody
    # pulled is merged. `upstream` is asked only here, when a merge commit is to be
    # judged, and is memoised per round by `run_once`: at most one fetch.
    merge_commit = _merge_commit_for(ports, blocker, closing_merge_commit)
    if merge_commit is not None:
        tip = upstream().sha
        merged = ports.workspace.is_ancestor(cfg.product_dir, merge_commit, ref=tip or "HEAD")
        if merged:
            return "resolved"
        # With no fetched tip the judgement fell back to local `HEAD`, and the round already
        # carries the upstream note: that is doubt, not a verdict on the merge.
        return "merge_not_in_upstream" if tip else "unknown"
    document = ports.documents.load(ports.inbox.task_id(blocker)) or {}
    if document.get("status") == "tracker_only":
        return "resolved"  # COMPLETED here: the stateReason triage above already ran
    if document.get("status") == "split" and document.get("split_closed_at"):
        return "resolved"  # the sweep recorded it only after every part had merged
    heads = rules.slices_landed_heads(document)
    if heads is None:
        return "no_merge_recorded"
    tip = upstream().sha
    if all(ports.workspace.is_ancestor(cfg.product_dir, h, ref=tip or "HEAD") for h in heads):
        return "resolved"
    return "slices_not_in_upstream" if tip else "unknown"


def _part_verdict(
    cfg: Configuration, ports: Ports, upstream: Callable[[], Upstream], number: int
) -> rules.BlockerVerdict:
    """How one part of a split parent stands, for `split_sweep.sweep` (GH-619): the blocker
    verdict, with any doubt (`ValueError`/`OSError`/`KeyError`, a real `GitError`) read as
    `unknown`, so the parent waits and the sweep never sees an exception from git."""
    try:
        return _blocker_verdict(cfg, ports, number, upstream)
    except (ValueError, OSError, KeyError, GitError):
        return "unknown"


def _blocked(
    cfg: Configuration,
    ports: Ports,
    number: int,
    upstream: Callable[[], Upstream],
    blockers_of: dict[int, tuple[int, ...]] | None = None,
    stacking: stacking_rules.ParentMemo | None = None,
    open_view: OpenView | None = None,
    *,
    reads: RoundReads | None = None,
) -> rules.BlockerReport:
    """What `number`'s blockers come to; the launch predicate is `bool(report)`. Any
    doubt -- an unknown git object, a `gh` failure, a blocker whose own `stateReason` this
    function does not recognize, or a real git failure (`GitError` out of
    `Workspace.is_ancestor`, `ValueError`/`OSError` out of a `gh` call that is not merely
    "unknown field") -- puts that blocker in `unknown`, which blocks (Tech Lead plan: "ante
    la duda, no lanza"). A `GitError` escaping here would otherwise end the whole `_poll`
    loop, which has no handler of its own (the blocking finding this closes): one
    candidate's git trouble must cost that candidate's own launch, never the round, and
    never the process. When the blockers themselves cannot be read the candidate is its
    own `unknown` entry, so the report still blocks. The numbers it read (GH-836) are set in
    `blockers_of` under `number` when given, before any verdict: an unreadable list sets none.
    `stacking` (GH-858, ADR-0103) is the round's `ParentMemo`; without it the report is the one
    above, byte for byte. With it, the one `open` blocker of a candidate that has no other
    unresolved one may be read as its stacked parent (`_stacked_parent`) and move to
    `stacked_on`; any doubt leaves it in `open`. `open_view` (GH-992) goes to `_blocker_verdict`.
    `reads` (GH-1238) is the round's reader for every `issue_state` here: a number is read once
    per round, a failure stays doubt."""
    try:
        blockers = _blocker_numbers(ports, number, reads=reads)
    except (ValueError, OSError, KeyError, GitError):
        return rules.BlockerReport(unknown=(number,))
    if blockers_of is not None:
        blockers_of[number] = blockers
    open_: list[int] = []
    closed: list[tuple[int, rules.BlockerReason]] = []
    unknown: list[int] = []
    for blocker in blockers:
        try:
            verdict = _blocker_verdict(cfg, ports, blocker, upstream, open_view, reads=reads)
        except (ValueError, OSError, KeyError, GitError):
            verdict = "unknown"
        match verdict:
            case "resolved":
                pass
            case "open":
                open_.append(blocker)
            case "unknown":
                unknown.append(blocker)
            case reason:
                closed.append((blocker, reason))
    if stacking is not None and len(open_) == 1 and not closed and not unknown:
        if _stacked_parent(cfg, ports, number, open_[0], stacking):
            return rules.BlockerReport(stacked_on=open_[0])
    return rules.BlockerReport(tuple(open_), tuple(closed), tuple(unknown))


def _judged(
    cfg: Configuration,
    ports: Ports,
    number: int,
    upstream: Callable[[], Upstream],
    blockers_of: dict[int, tuple[int, ...]] | None,
    open_view: OpenView | None,
    reads: RoundReads | None,
    served: ServedRound | None,
) -> rules.BlockerReport:
    """The first `_blocked` judgement of a candidate (GH-1279). Without `served` it is `_blocked`
    over `ports` and `reads`. With it the judgement reads through the issue-read cache's decorator,
    and when `ServedRound.rejudged` says an entry was served for a candidate that is not held it is
    made again from `ports` and `reads`, which are the live ones: the live report and its blocker
    numbers replace the cached ones, so no launch rests on a cached `blocked_by`. A held
    candidate keeps the cached report, which feeds only its weight and its hold line."""
    if served is None:
        return _blocked(cfg, ports, number, upstream, blockers_of, None, open_view, reads=reads)
    edges: dict[int, tuple[int, ...]] = {}
    report = _blocked(
        cfg, served.ports, number, upstream, edges, None, open_view, reads=served.reads
    )
    if served.rejudged(number, edges.get(number, ())):
        edges = {}
        report = _blocked(cfg, ports, number, upstream, edges, None, open_view, reads=reads)
    if blockers_of is not None and number in edges:
        blockers_of[number] = edges[number]
    return report


def _stacked_parent(
    cfg: Configuration, ports: Ports, child: int, parent: int, memo: stacking_rules.ParentMemo
) -> bool:
    """Whether `parent`, the child's only unresolved blocker, is the Ready same-split parent
    a stacked start would build on (GH-858, ADR-0103, ADR-0104). Positive only when every
    condition reads positive: the parent's document is `ready_for_review` with an approved
    head and no `stack_parent` of its own (depth 1: an unreadable record excludes too); both
    bodies carry exactly one `agentic-split` marker and the same id; and the parent's task
    branch on the remote carries that head (`remote_tip`, bounded and fetched once per
    `(parent, head)` and round, then `is_ancestor`; a tip that descends from the head counts).
    Any exception, a failed or rate-limited `gh`, a failed fetch, is doubt: not stacked, so
    the blocker stays `open`. After the first failed remote read of the round no other one
    is made. The marker is read per child; the memo holds what only the parent decides."""
    try:
        parent_id = ports.inbox.task_id(parent)
        parent_document = ports.documents.load(parent_id)
        if parent_document is None or parent_document.get("status") != "ready_for_review":
            return False
        if stacking.stacked(parent_document):
            return False
        head = rules.approved_head(parent_document)
        if head is None:
            return False
        ours = rules.split_marker_ids(ports.inbox.task(child)["description"])
        theirs = rules.split_marker_ids(ports.inbox.task(parent)["description"])
    except (ValueError, OSError, KeyError, GitError):
        return False
    if len(ours) != 1 or ours != theirs:
        return False
    known = memo.outcome(parent, head)
    if known is not None:
        return known == "stacked"
    if memo.origin_failed:
        return memo.record(parent, head, "doubt") == "stacked"
    try:
        tip = ports.workspace.remote_tip(
            cfg.product_dir, rules.task_branch(parent_id), bounded=True
        )
    except GitError:
        memo.fail_origin()
        return memo.record(parent, head, "doubt") == "stacked"
    except (ValueError, OSError, KeyError):
        return memo.record(parent, head, "doubt") == "stacked"
    if tip is None:
        return memo.record(parent, head, "not_stacked") == "stacked"
    try:
        carried = ports.workspace.is_ancestor(cfg.product_dir, head, ref=tip)
    except (ValueError, OSError, KeyError, GitError):
        return memo.record(parent, head, "doubt") == "stacked"
    return memo.record(parent, head, "stacked" if carried else "not_stacked") == "stacked"


# A budget with nothing used: what the cheap, fields-only verdicts are asked with.
_NO_RETAKES = retake_rules.Budget(0, None, None)


class QueueDocuments(dict[int, TaskState | None]):
    """`queue_snapshot`'s documents: the document of every queued issue, as a plain dict to every
    reader, plus `stamps`, the `updatedAt` each queued number had in the round's one queue read
    (GH-1212; `""` when GitHub gave none). The stamps are taken before any thread read."""

    stamps: dict[int, str]

    def __init__(self, documents: Mapping[int, TaskState | None], stamps: dict[int, str]) -> None:
        super().__init__(documents)
        self.stamps = stamps


def queue_snapshot(ports: Ports) -> tuple[QueueDocuments, QueueLabels]:
    """The round's one read of the bandeja (`Tracker.queue_entries`: open and labelled
    `agentic`, GH-1277): the document of every issue, in queue order, `None` for one with none
    yet (with the `updatedAt` stamps of that same read in `.stamps`, GH-1212), and the labels
    that same read carried (`QueueLabels`, `None` for an issue GitHub did not say them of).
    Loaded once per round and shared by the launch pass (an issue with no document) and the
    orphan pass (one with a pre-delivery document), so neither reads a file the other already
    did."""
    entries = ports.tracker.queue_entries()
    documents = QueueDocuments(
        {
            entry.number: ports.documents.load(ports.inbox.task_id(entry.number))
            for entry in entries
        },
        {entry.number: entry.updated_at for entry in entries},
    )
    return documents, QueueLabels(entries, ports.inbox.issue_of)


def queue_documents(ports: Ports) -> QueueDocuments:
    """The documents of `queue_snapshot`, for the callers that need no labels."""
    return queue_snapshot(ports)[0]


def gather_launches(
    cfg: Configuration,
    ports: Ports,
    registry: RunRegistry,
    upstream: Callable[[], Upstream] | None = None,
    reports: list[rules.BlockerReport] | None = None,
    by_issue: dict[int, rules.BlockerReport] | None = None,
    documents: Mapping[int, TaskState | None] | None = None,
    declaration: experiment.Experiment | None = None,
    blockers_of: dict[int, tuple[int, ...]] | None = None,
    memo: stacking_rules.ParentMemo | None = None,
    stack_hints: dict[int, StackHint] | None = None,
    open_view: OpenView | None = None,
    *,
    reads: RoundReads | None = None,
    served: ServedRound | None = None,
) -> list[rules.LaunchCandidate]:
    """Every open `agentic`-labelled issue with no document yet (no run, so nothing
    delivered and no pull request either): `rules.poll_plan`'s own launch candidates,
    with each one's own launch-attempt schedule (`registry.launch_attempts`) so a
    launch that never registered a run does not relaunch every round. An issue that
    now has a document clears its own stale attempt record (`registry.clear_launch`):
    it is no longer a candidate at all. Each candidate's `BlockerReport` is appended to
    `reports` when given (GH-344), for the queue-blocked line, and set in `by_issue` under
    its issue number when given (GH-375), for the board mirror. `documents` (GH-403) is
    `queue_documents`' answer, shared with the orphan pass so each queue document is loaded
    once per round; without it this function reads it itself. When the round has a valid
    experiment `declaration` (GH-470, `_declared_experiment`), a candidate that can launch keeps
    the arm its launch record already has while the declaration still names it; it never picks a
    new one: `_assign_arms` does that, after `rules.poll_plan`, for the launches that come out.
    Every other candidate arrives with no arm. Each candidate's blocker numbers, the ones
    `_blocked` already read (native or the body's), are set in `blockers_of` when given
    (GH-836), the queue's edges of the launch order: no call is added. The product's stacking
    switch (GH-858, ADR-0103) is read here and nowhere else, once per round, at the fetched
    upstream tip and only when a candidate has one open blocker and nothing else; any doubt reads
    it as off. With it on,
    `memo` (the round's `ParentMemo`) goes to `_blocked`, and a candidate whose only blocker
    is the Ready parent it judged launches, its hint `{parent, approved head}` set in
    `stack_hints` under its issue for the launch record; without the head the judgement saw,
    it stays blocked. `served` (GH-1279) is the issue-read cache's round: the first judgement of a
    candidate reads through it, and a candidate it served that is not held is judged again from
    `ports` and `reads` (`_judged`), the live report replacing the cached one everywhere. The
    judgement that follows (stacking) never reads through it."""
    upstream = upstream or functools.cache(ports.workspace.upstream)
    product = ports.stack.product()
    launches: list[rules.LaunchCandidate] = []
    queued = documents if documents is not None else queue_documents(ports)
    stacking_memo: stacking_rules.ParentMemo | None = None
    switch_read = False
    for number, loaded in queued.items():
        if loaded is not None:
            registry.clear_launch(product, number)
            continue
        report = _judged(cfg, ports, number, upstream, blockers_of, open_view, reads, served)
        if len(report.open) == 1 and not report.closed_unresolved and not report.unknown:
            # Only a candidate whose one unresolved blocker may be a stacked parent needs the
            # switch, so a round without one never fetches the upstream for it.
            if not switch_read:
                switch_read = True
                if _stacking_on(ports, upstream):
                    stacking_memo = memo if memo is not None else stacking_rules.ParentMemo()
            if stacking_memo is not None:
                report = _blocked(
                    cfg, ports, number, upstream, blockers_of, stacking_memo, open_view, reads=reads
                )
        hint = None
        if report.stacked_on is not None and stacking_memo is not None:
            hint = _stack_hint(stacking_memo, report.stacked_on)
            if hint is None:
                report = rules.BlockerReport(open=(report.stacked_on,))
            elif stack_hints is not None:
                stack_hints[number] = hint
        if reports is not None:
            reports.append(report)
        if by_issue is not None:
            by_issue[number] = report
        attempt = registry.launch_attempts(product, number)
        since = attempt.since if attempt is not None else None
        prior = attempt.prior if attempt is not None else 0
        arm = None
        if declaration is not None and not report:
            arm = _kept_arm(declaration, attempt)
        launches.append(
            rules.LaunchCandidate(
                number, bool(report), since, prior, len(rules.LAUNCH_SCHEDULE), arm
            )
        )
    return launches


def _stacking_on(ports: Ports, upstream: Callable[[], Upstream]) -> bool:
    """The product's stacking switch at the fetched upstream tip (GH-858); the one read of it.
    Off when the key is absent, and off on any doubt (no tip, a key that is not a boolean)."""
    try:
        return ports.stack.stacking(upstream().sha)
    except (ValueError, OSError, KeyError, GitError):
        return False


def _stack_hint(memo: stacking_rules.ParentMemo, parent: int) -> StackHint | None:
    """The approved head the round's judgement found stacked for `parent`: the one head it
    recorded as such, `None` when it recorded none or more than one."""
    heads = {head for (p, head), seen in memo.outcomes.items() if p == parent and seen == "stacked"}
    return StackHint(parent, next(iter(heads))) if len(heads) == 1 else None


def _labels_of(refs: Sequence[IssueRef]) -> dict[int, tuple[str, ...] | None]:
    """The labels each open issue carries, from the round's one read of them (`None`: the
    tracker did not say)."""
    return {n: ref.labels for ref in refs if (n := footprint.issue_number(ref.url)) is not None}


def _read_refs(ports: Ports) -> tuple[list[IssueRef], str | None, bool]:
    """`read_open_refs` and whether the read failed on the rate limit (GH-1134)."""
    try:
        return list(ports.inbox.open_issue_refs()), None, False
    except ListMayBeCut:
        failure = "ListMayBeCut"
    except TrackerRateLimited:
        return [], "agentic: poll: dependents from queue only (TrackerCallFailed)", True
    except TrackerCallFailed:
        failure = "TrackerCallFailed"
    except ValueError:
        failure = "ValueError"
    return [], f"agentic: poll: dependents from queue only ({failure})", False


def read_open_refs(ports: Ports) -> tuple[list[IssueRef], str | None]:
    """The round's one read of every open issue, for the launch order (GH-836), and the line
    that says when it failed: the closed name of the error (`ListMayBeCut`, `ValueError`,
    `TrackerCallFailed`), never the text `gh` printed. A failed read gives no refs."""
    refs, note, _ = _read_refs(ports)
    return refs, note


def launch_edges(
    refs: Sequence[IssueRef],
    queued: Mapping[int, TaskState | None],
    blockers_of: Mapping[int, tuple[int, ...]],
) -> dict[int, tuple[int, ...]]:
    """The blocker edges `launch_order.dependents` counts (GH-836): the open issues with no
    document, each with its own `Blocked by:` lines, except the candidates of the queue, whose
    `blockers_of` (native dependency first, the body as a fallback) replaces the body. A queue
    candidate the refs did not list is still an edge source."""
    edges: dict[int, tuple[int, ...]] = {}
    for ref in refs:
        number = footprint.issue_number(ref.url)
        if number is None or queued.get(number) is not None:
            continue
        edges[number] = rules.blockers_from_body(ref.body)
    edges.update(blockers_of)
    return edges


EXPERIMENT_FILE = ".agentic/experiment.yaml"


def _declared_experiment(
    cfg: Configuration, ports: Ports, notes: list[str] | None
) -> experiment.Experiment | None:
    """The product's valid experiment for this round, or `None` -- no declaration, an invalid one,
    or one the environment contradicts -- the last two adding their one line to `notes`."""
    if ports.experiment is None:
        return None
    try:
        data = ports.experiment.read()
        if data is None:
            return None
        declaration = experiment.parse_experiment(data, EXPERIMENT_FILE)
    except (ValueError, experiment.InvalidExperiment) as exc:
        _note(notes, f"agentic: poll: experiment ignored, launching unassigned: {exc}")
        return None
    if clash := experiment.conflicts(declaration, cfg):
        _note(
            notes,
            f"agentic: poll: experiment {declaration.id} ignored, launching unassigned: "
            f".env sets {', '.join(clash)}, which an arm also sets",
        )
        return None
    return declaration


def _note(notes: list[str] | None, line: str) -> None:
    if notes is not None:
        notes.append(line)


def _arm_counts(
    declaration: experiment.Experiment,
    ports: Ports,
    registry: RunRegistry,
    product: str,
    queued: Mapping[int, TaskState | None],
    *,
    snapshot: LiveSnapshot | None = None,
) -> dict[str, int]:
    """Tasks per arm name, each counted once: the documents under this experiment's id (the
    queue's own were loaded already) and the launch records with an arm whose issue has no
    document yet."""
    counts: dict[str, int] = {}
    loaded = {ports.inbox.task_id(n): doc for n, doc in queued.items() if doc is not None}
    if snapshot is None:
        found = (
            loaded[task_id] if task_id in loaded else ports.documents.load(task_id)
            for task_id in ports.documents.ids()
        )
        assignments = [(doc or {}).get("assignment") for doc in found]
    else:
        assignments = [doc.get("assignment") for doc in loaded.values()]
        assignments += [
            given
            for task_id, given in snapshot.assignments(declaration.id).items()
            if task_id not in loaded
        ]
    for given in assignments:
        if given is not None and given.get("experiment") == declaration.id:
            counts[given["arm"]] = counts.get(given["arm"], 0) + 1
    for number, doc in queued.items():
        attempt = registry.launch_attempts(product, number) if doc is None else None
        if attempt is not None and attempt.arm is not None:
            counts[attempt.arm] = counts.get(attempt.arm, 0) + 1
    return counts


def _kept_arm(declaration: experiment.Experiment, attempt: LaunchAttempt | None) -> str | None:
    """The arm a launch record already has (counted already), kept while the declaration still
    names it; `None` otherwise, for `_assign_arms` to give one if the candidate launches."""
    if attempt is not None and attempt.arm in {a.name for a in declaration.arms}:
        return attempt.arm
    return None


def _assign_arms(
    plan: rules.PollPlan,
    declaration: experiment.Experiment | None,
    counts: dict[str, int],
    skip: Collection[int] = (),
) -> rules.PollPlan:
    """`plan` with a new experiment arm on each `launch` action that has none, in the order the
    plan launches them, so an arm is counted only for a launch that happens and the next pick
    sees it. A launch that kept its record's arm, an issue in `skip` (a fresh rerun of a task that
    already has its assignment) and every other kind of action are left as they are. Without a
    valid `declaration` the plan comes back as it was."""
    if declaration is None:
        return plan
    actions: list[rules.PollAction] = []
    for action in plan.actions:
        if action.kind == "launch" and action.arm is None and action.issue not in skip:
            chosen = experiment.assign(declaration, action.issue, counts).name
            counts[chosen] = counts.get(chosen, 0) + 1
            action = replace(action, arm=chosen)
        actions.append(action)
    return replace(plan, actions=actions)


def orphaned_comment(counted: int) -> str:
    """The comment an orphan retake posts: `RETAKEN_ORPHANED` and which retake of the budget it
    is, `counted` being the ones already made. The one function that writes it."""
    return f"{RETAKEN_ORPHANED}retake {counted + 1} of {retake_rules.RETAKE_MAX}"


def gather_orphans(
    cfg: Configuration,
    ports: Ports,
    lock: RunLock,
    documents: Mapping[int, TaskState | None],
    busy: Collection[str],
    taken: Collection[int],
    now: datetime,
    upstream: Callable[[], Upstream],
    reports: list[rules.BlockerReport],
    by_issue: dict[int, rules.BlockerReport],
    spent: dict[int, RetakesSpent] | None = None,
    reported: set[int] | None = None,
    open_view: OpenView | None = None,
    *,
    reads: RoundReads | None = None,
    served: ServedRound | None = None,
) -> tuple[dict[int, int], list[str]]:
    """The orphan retakes of this round (GH-403, `rules.orphaned_run`) and the lines for the
    orphans it cannot retake now. `documents` is `queue_documents`' answer, so only an issue in
    the bandeja is ever judged; `taken` are the issues this round already acts on. Each task goes
    through the cheapest check first, and stops at the first that rules it out: its document's
    own fields (the rule itself, with nothing else known), a live run in `busy` or on its
    lock (`RunLock.refusal`), a lock record (`RunLock.read`, an unreadable one is a line, never
    the round's end), its blockers (`_blocked`, once per issue; the report goes to `reports`
    and `by_issue` whether it blocks or not, and one that blocks holds the orphan silently --
    no slot, no comment, no attempt, no line -- as it holds a fresh launch), whether the
    document was written inside `rules.ORPHANED_QUIET` (one `ids_touched_since` for the whole
    round) and, only for what is left, the issue's comments.
    Returns `{issue: counted}` in issue order, `counted` being the retakes of the shared budget
    already made (`retakes.budget`). A spent budget is a `RetakesSpent` fact of shape `orphan`
    in `spent` unless the notice is already on the issue; it adds no line here. `reported`
    (GH-616) gets the issue of every line this function returns. `served` (GH-1279)
    is the issue-read cache's round: the judgement of blockers goes through `_judged`, as a fresh
    launch's does."""
    orphans: dict[int, int] = {}
    notices = spent if spent is not None else {}
    lines: list[str] = []
    said = reported if reported is not None else set()
    touched: set[str] | None = None
    for number in sorted(documents):
        raw = documents[number]
        if raw is None or number in taken:
            continue
        task_id = ports.inbox.task_id(number)
        fields_only = rules.orphaned_run(
            raw, live=False, has_lock=False, quiet=True, used=_NO_RETAKES, now=now
        )
        if fields_only == "none":
            continue
        if task_id in busy or lock.refusal(task_id) is not None:
            continue
        try:
            record = lock.read(task_id)
        except (ValueError, OSError, KeyError) as exc:
            lines.append(
                rules.orphaned_line(number, "lock_unreadable", str(exc) or type(exc).__name__)
            )
            said.add(number)
            continue
        if record is not None:
            continue
        if stacking.stacked_on(raw) is not None:
            # A stacked child waits for its parent through `stacking.held` and `pause_cause`
            # (ADR-0103), not through its blockers (GH-858): no judgement, and no memo ever.
            report = rules.BlockerReport()
        else:
            report = _judged(cfg, ports, number, upstream, None, open_view, reads, served)
        reports.append(report)
        by_issue[number] = report
        if report:
            continue  # held by an open blocker, as a fresh launch is: no slot, comment or line
        if touched is None:
            touched = set(ports.documents.ids_touched_since(now - rules.ORPHANED_QUIET))
        if task_id in touched:
            minutes = int(rules.ORPHANED_QUIET.total_seconds() // 60)
            lines.append(rules.orphaned_line(number, "quiet", f"{minutes} min"))
            said.add(number)
            continue
        comments = ports.tracker.timestamped_comments(task_id)
        used = _retake_budget(comments)
        verdict = rules.orphaned_run(
            raw,
            live=False,
            has_lock=False,
            quiet=True,
            used=used,
            now=now,
        )
        match verdict:
            case "retake":
                orphans[number] = used.used
            case "calendar":
                due = retake_rules.due(used, now, rules.ORPHANED_QUIET).astimezone(UTC)
                lines.append(rules.orphaned_line(number, "calendar", due.strftime("%H:%M UTC")))
                said.add(number)
            case "cap_spent":
                if _notice_pending(comments):
                    notices[number] = RetakesSpent(
                        number, "orphan", used.used, used.first_at, used.last_at
                    )
            case "none" | "quiet":
                continue
            case _:
                assert_never(verdict)
    return orphans, lines


def unaccounted_lines(
    ports: Ports,
    lock: RunLock,
    documents: Mapping[int, TaskState | None],
    busy: Collection[str],
    taken: Collection[int],
    reported: Collection[int],
    seen: Mapping[int, Seen],
    by_issue: Mapping[int, rules.BlockerReport],
) -> list[str]:
    """The one line each task the round owes a run (`rules.owed_a_line`, GH-616, the owner's
    rule) gets when nothing else named it: `stopped` when its lock record carries the `agentic
    stop` mark, `unaccounted` otherwise, with the verdict `gather_retakes` reached (`no_lock` for
    a task with no lock record). `taken` are the issues the round starts something for,
    `reported` those another line already names; blockers are the ones the round read."""
    lines: list[str] = []
    for number in sorted(documents):
        raw = documents[number]
        if raw is None or not rules.owed_a_run(raw):  # cheapest first: no lock read for the rest
            continue
        task_id = ports.inbox.task_id(number)
        report = by_issue.get(number)
        if not rules.owed_a_line(
            raw,
            in_tray=True,  # `documents` is the bandeja
            blocked=bool(report),
            alive=task_id in busy or lock.refusal(task_id) is not None,
            taken=number in taken,
            already_reported=number in reported,
        ):
            continue
        fact = seen.get(number)
        if fact is not None and fact.stopped:
            lines.append(rules.orphaned_line(number, "stopped"))
        else:
            lines.append(
                rules.orphaned_line(number, "unaccounted", fact.verdict if fact else "no_lock")
            )
    return lines


def reflect_lines(cfg: Configuration, ports: Ports, launcher: Launcher, argv0: str) -> list[str]:
    """Launches `agentic reflect --all` (ADR-0043) -- a detached child, like every other
    action here -- when the product has closed tasks nobody reflected on yet, or when that
    cannot be read (a `gh` or git failure, an unreadable record): the child reads again and
    says why, and the line names only the error's class. It reads and spawns and nothing
    else: no task state, no document, no lock of a task. A failed spawn is a line, never the
    round's end. The child takes the `playbook` run lock itself, so a second spawn while one
    is working refuses and exits."""
    unread = ""
    try:
        due = reflect_run.pending(cfg, ports)
    except (ValueError, OSError, GitError, KeyError, TypeError) as error:
        # never fails the poll round (invariant 12); the message may carry text of a record
        unread = f" (pending tasks could not be read: {type(error).__name__})"
    else:
        if not due:
            return []
    argv = [argv0, "reflect", "--all", "--product-dir", str(cfg.product_dir)]
    try:
        pid = launcher.spawn(argv)
    except OSError as exc:
        return [f"agentic: poll: reflect{unread} -> not launched: {exc}"]
    what = unread or f" {len(due)} task(s)"
    return [f"agentic: poll: reflect{what} -> pid {pid}"]


def _argv(argv0: str, command: str, number: int, product_dir: str, *extra: str) -> list[str]:
    return [argv0, command, "--issue", str(number), *extra, "--product-dir", product_dir]


def _spawn_resume(
    action: rules.PollAction,
    ports: Ports,
    registry: RunRegistry,
    launcher: Launcher,
    argv0: str,
    product_dir: str,
    comment: str | None,
    register_timeout_s: float,
    sleep: Callable[[float], None],
    crash: CrashRetake | None = None,
    orphan_prior: int | None = None,
    format_carried: FormatCarried | None = None,
) -> list[str]:
    """What a `resume` and a `retake` share (GH-176): a detached `agentic resume --issue N
    --yes --detach` child (plus `--from-document` for an orphan retake, GH-403: `orphan_prior`
    is the retakes of it that ran nothing, counted by `gather_orphans`, and the one place
    that argv is built), the system comment (`comment`, `AUTO_RESUMED` or `RETAKEN`
    plus its reason) posted only once `spawn` returned a pid, and the wait for the child
    to register. A retake that never registered says so, with which of its tries it was:
    it is the only case where the wait ends with the registry flock held for nothing.
    Neither kind records a launch attempt: that calendar belongs to `launch` alone. A crash
    retake (`crash`, counted once by `gather_retakes`) names its own count and cap there. A
    `comment` of `None` posts nothing: a GitHub rate-limit pause spends no retake budget, so
    its only comment is the `Resumed by the poller:` the resume itself posts (GH-989). A format
    retake (`format_carried`, GH-1019: the rules `gather_resumes` carried) is counted by
    `_count_format_retake` before the spawn, or is stale and spawns nothing."""
    number = action.issue
    task_id = ports.inbox.task_id(number)
    previous: dict[RefusalRule, int] | None = None
    if format_carried is not None:
        counted = _count_format_retake(ports, task_id, number, format_carried)
        if isinstance(counted, str):
            return [counted]
        previous = counted
    if crash is not None:
        prior = crash.prior
    elif orphan_prior is not None:
        prior = orphan_prior
    else:
        prior = (
            _retake_budget(ports.tracker.timestamped_comments(task_id)).used
            if action.kind == "retake"
            else 0
        )
    cap = retake_rules.RETAKE_MAX
    document = ("--from-document",) if orphan_prior is not None else ()
    # Every resume the poller spawns says so: the resume it starts must not reset the budget.
    argv = _argv(
        argv0, "resume", number, product_dir, "--yes", "--detach", "--by-poller", *document
    )
    try:
        pid = launcher.spawn(argv)
    except OSError as exc:
        line = f"agentic: poll: {action.kind} #{number} -> not launched (not counted): {exc}"
        return [line, *_restore_format_count(ports, task_id, number, previous)]
    lines = [f"agentic: poll: {action.kind} #{number} -> pid {pid}"]
    try:
        if comment is not None:
            ports.tracker.comment(task_id, comment)
    except TrackerCallFailed as exc:  # the child runs on: only the comment is lost
        what = "timed out" if isinstance(exc, TrackerTimedOut) else f"failed: {exc}"
        lines.append(f"agentic: poll: {action.kind} #{number} -> comment {what}")
    registered = await_registration(registry, task_id, register_timeout_s, sleep)
    if action.kind == "retake" and not registered:
        lines.append(
            f"agentic: poll: retake #{number} -> not registered (retake {prior + 1} of {cap})"
        )
    return lines


def _count_format_retake(
    ports: Ports, task_id: str, number: int, carried: FormatCarried
) -> dict[RefusalRule, int] | str:
    """Counts one format retake before its child spawns (GH-1019), under the round's
    `registry.exclusive()`: the fresh document, its key and rules recomputed, and only when it is
    still the same format key and the very rules `gather_resumes` carried (`carried`, and not
    held) is `format_retakes.count_patch` saved. Returns the map as it was, for
    `_restore_format_count`, or the `stale (not counted)` line, with nothing written, when the
    owner got there first."""
    fresh = ports.documents.load(task_id)
    if (
        fresh is None
        or rules.format_held(fresh)
        or rules.auto_resumable(fresh) != carried[0]
        or rules.format_epoch_rules(fresh) != carried[1]
    ):
        return f"agentic: poll: format retake #{number} -> stale (not counted)"
    entries = rules.format_epoch_entries(fresh)
    previous = dict(fresh.get("format_retakes", {}))
    ports.documents.save(apply(fresh, format_retakes.count_patch(fresh, entries)))
    return previous


def _restore_format_count(
    ports: Ports, task_id: str, number: int, previous: dict[RefusalRule, int] | None
) -> list[str]:
    """Puts the `format_retakes` map back to what it was before a spawn that raised, so a retake
    that never started is not spent. A restore that fails says so; the retake stays counted."""
    if previous is None:
        return []
    try:
        fresh = ports.documents.load(task_id)
        if fresh is None:
            raise ValueError("no document")
        ports.documents.save(apply(fresh, {"format_retakes": previous}))
    except (ValueError, OSError) as exc:
        return [f"agentic: poll: format retake #{number} -> count not restored: {exc}"]
    return []


_SHAPE_TEXT: Mapping[retake_rules.RetakeShape, str] = {
    "same_boot": "crashed: the run died in this boot",
    "reboot": "crashed: the run died after a reboot",
    "crash": "crashed: the run raised under the graph",
    "orphan": "crashed: the run left no lock",
    "stale": "stale: untouched 24 h",
    "lane": "stalled: the conflict lane's resume never delivered",
}


def _span(notice: RetakesSpent) -> str:
    if notice.first_at is None or notice.last_at is None:
        return "none made"
    stamp = "%Y-%m-%d %H:%M UTC"
    first = notice.first_at.astimezone(UTC).strftime(stamp)
    last = notice.last_at.astimezone(UTC).strftime(stamp)
    return f"over {first}..{last}"


def spent_comment(notice: RetakesSpent) -> str:
    """The one comment a spent budget leaves on the issue: what crashed, the dead run's lock, how
    many retakes were made and over what span, and the command that takes the task up."""
    lock = (
        f" (lock pid {notice.pid} since {notice.started_at}, boot {notice.boot_id or 'unknown'})"
        if notice.pid is not None
        else ""
    )
    document = retake_rules.resume_flag(notice.shape)
    return (
        f"{retake_rules.RETAKES_SPENT}{_SHAPE_TEXT[notice.shape]}{lock}; "
        f"{notice.used} of {retake_rules.RETAKE_MAX} retakes, {_span(notice)}; "
        f"resume it with `agentic resume --issue {notice.issue}{document}`."
    )


def _announce_spent(ports: Ports, cfg: Configuration, notice: RetakesSpent) -> list[str]:
    """Tell the owner a task's retake budget is spent: the `needs-human` label first, then one
    comment. Both are best effort, a failure is a line and never the end of the round; a comment
    that did not land is retried next round, because the marker is still absent. The poll line
    is printed only in the round the comment landed."""
    number = notice.issue
    task_id = ports.inbox.task_id(number)
    lines: list[str] = []
    if notice.reap and notice.pid is not None:
        # A run dead in THIS boot may have left processes alive (GH-282, ADR-0052): its own
        # scope only, never the task's.
        reaped = release.summary(release.release_processes(ports, task_id, run=notice.pid))
        if reaped:
            lines.append(f"agentic: poll: #{number} {reaped}")
    try:
        ports.tracker.label(task_id, escalate_module.NEEDS_HUMAN)
    except ValueError as exc:  # a TrackerCallFailed is one
        lines.append(
            f"agentic: poll: #{number} -> label {escalate_module.NEEDS_HUMAN} failed: {exc}"
        )
    if ports.tracker.note(task_id, spent_comment(notice)) is not None:
        lines.append(
            f"agentic: poll: #{number} -> retakes-spent comment failed, retried next round"
        )
        return lines
    document = retake_rules.resume_flag(notice.shape)
    lines.append(
        f"agentic: poll: #{number} retake budget spent ({_SHAPE_TEXT[notice.shape]}; "
        f"{notice.used} of {retake_rules.RETAKE_MAX}), left to the human: "
        f"agentic resume --issue {number}{document}"
    )
    return lines


_STOPPED_BEFORE_EXECUTE = "agentic: poll: stopped before execute"


def _collect_batch(collector: landing_batch_facts.Collector, round_: LandingRound) -> None:
    """One merge pass's readings, order and queue, as a landing batch reads them."""
    for entry in round_.entries:
        assessed = entry.outcome
        reading = landing_batch_facts.MemberReading(
            entry.raw, abandoned=isinstance(assessed, Abandoned)
        )
        if isinstance(assessed, MergeAssessment):
            pull = assessed.pull_request
            reading = landing_batch_facts.MemberReading(
                entry.raw,
                member=entry.member,
                head=None if pull is None else pull.head_oid,
                facts=assessed.gated_facts,
                decision=assessed.decision,
            )
        collector.readings[entry.number] = reading
    collector.order = landing_order.Order(round_.head, round_.yielded)
    collector.queue = tuple(e.member for e in round_.entries if e.member is not None)


def _asked(stop: Callable[[], bool] | None) -> bool:
    """Whether the poller was asked to stop (GH-1500). Without `stop` nobody can ask."""
    return stop is not None and stop()


def execute(
    actions: Sequence[rules.PollAction],
    cfg: Configuration,
    ports: Ports,
    registry: RunRegistry,
    launcher: Launcher,
    now: datetime,
    argv0: str,
    register_timeout_s: float = REGISTER_WAIT_S,
    sleep: Callable[[float], None] = time.sleep,
    land_kinds: Mapping[int, rules.RunKind] | None = None,
    crash_retakes: Mapping[int, CrashRetake] | None = None,
    reruns: frozenset[int] = frozenset(),
    orphan_retakes: Mapping[int, int] | None = None,
    spent_notices: Mapping[int, RetakesSpent] | None = None,
    format_rules: Mapping[int, FormatCarried] | None = None,
    stack_hints: Mapping[int, StackHint] | None = None,
    stop: Callable[[], bool] | None = None,
) -> list[str]:
    """Carries out this round's actions, in the order `rules.poll_plan` already fixed:
    a detached `agentic close|resume|run` child each, through `launcher.spawn` alone --
    never a role in this process. `launcher.spawn` is the one call this function wraps
    in `except OSError` (GH-140): the first real poller died on a `FileNotFoundError`
    out of a bare `Popen`, and nothing here may let a launch failure end the round, let
    alone the process. A resume posts `AUTO_RESUMED` only once its own spawn has
    returned a pid -- never before, since a comment on an issue nothing actually
    launched would claim a retake that never happened and burn the one retake
    `auto_resume_limit` allows an interview failure. A launch records its own attempt
    *before* the spawn, so a child that never launches at all still counts against its
    own calendar next round, exactly as one that launched but never registered already
    does. A spawned `run`/`resume` (never `close`, which never registers at all, and
    never a failed spawn either) is awaited into `registry.live()` before this round
    returns (`await_registration`, Human decision): still under `run_once`'s own
    `registry.exclusive()`, so the next poller to decide -- this product's next round,
    or another product's on the same machine -- never reads a stale count. A `land` child is
    told the kind it registers under, `--run-kind`, from `land_kinds` (the classified
    candidates of this round; an issue not in it is `land_model`, the kind that counts).
    A `retake` whose `reason` is `crash` (GH-308) posts `RETAKEN_AFTER_CRASH` with the text
    `rules.crash_retake_comment` formats from `crash_retakes[issue]`, counted by
    `gather_retakes` and never here; a reboot retake is as it was. A `launch` of an issue in
    `reruns` (a task whose slices landed with work left, GH-334) is a fresh run, `run
    --fresh`: the same archive-and-start-over the landing's restart spawns, on the launch's
    own calendar. A `retake` whose `reason` is `orphaned` (GH-403) resumes `--from-document` and
    posts `RETAKEN_ORPHANED` with `orphaned_comment`, from the count `orphan_retakes[issue]`
    that `gather_orphans` made. A `retakes_spent` action announces the spent budget of
    `spent_notices[issue]` (`_announce_spent`), spawning nothing. A `resume` of an issue in
    `format_rules` (GH-1019) counts its format retake before the spawn (`_count_format_retake`),
    here and nowhere else.

    `stop` (GH-1500) is read before each action and nowhere else: never between a charge and its
    spawn, nor inside the wait for registration. The action in progress finishes and the next
    does not start. What one action can block for; a child is spawned detached and never waited
    to its end, and a `gh` call is bounded by `GH_TIMEOUT_S` (60 s) plus the drain of a killed
    `gh`, the poller having no retry policy. A write (label, comment) first waits its
    machine-wide write turn (`FilesystemWriteGate.take`), refused only past `GH_RATE_WAIT_MAX_S`
    (900 s), and the poller's `NullStopFlag` does not cut that wait:

    - `close`: the spawn alone.
    - `launch`, `merge`, `land`: the spawn and `await_registration` (`REGISTER_WAIT_S`, 60 s);
      a conflict lane retake posts one comment first, another `gh` call.
    - `resume`, `retake`: the spawn, one comment (a `gh` call) and `await_registration`; a
      retake also reads the issue's comments for its count, another `gh` call.
    - `retakes_spent`: no spawn; `release_processes` reaps three scopes, each
      `REAP_GRACE_S` + `REAP_KILL_WAIT_S` (7 s), then a label call and a comment call.

    The stop lets any of these finish, so it promises no exit time."""
    product = ports.stack.product()
    product_dir = str(cfg.product_dir)
    total_attempts = len(rules.LAUNCH_SCHEDULE)
    lines: list[str] = []
    for started, action in enumerate(actions):
        if _asked(stop):
            lines.append(
                f"agentic: poll: stopped after {started} of {len(actions)} actions"
                if started
                else _STOPPED_BEFORE_EXECUTE
            )
            break
        task_id = ports.inbox.task_id(action.issue)
        if action.kind == "close":
            argv = _argv(argv0, "close", action.issue, product_dir)
            try:
                pid = launcher.spawn(argv)
            except OSError as exc:
                lines.append(f"agentic: poll: close #{action.issue} -> not launched: {exc}")
                continue
            lines.append(f"agentic: poll: close #{action.issue} -> pid {pid}")
        elif action.kind == "retakes_spent":
            lines += _announce_spent(ports, cfg, (spent_notices or {})[action.issue])
        elif action.kind == "resume":
            raw = ports.documents.load(task_id) or {}
            reason = rules.auto_resumable(raw) or "other"
            lines += _spawn_resume(
                action,
                ports,
                registry,
                launcher,
                argv0,
                product_dir,
                None
                if reason == "github_rate_limit"
                else f"{AUTO_RESUMED}{reason.replace('_', ' ')}",
                register_timeout_s,
                sleep,
                format_carried=(format_rules or {}).get(action.issue),
            )
        elif action.kind == "retake" and action.reason == "crash":
            crash = (crash_retakes or {})[action.issue]
            text = rules.crash_retake_comment(
                crash.crashed_version,
                crash.key,
                crash.prior + 1,
                retake_rules.RETAKE_MAX,
            )
            lines += _spawn_resume(
                action,
                ports,
                registry,
                launcher,
                argv0,
                product_dir,
                f"{RETAKEN_AFTER_CRASH}{text}",
                register_timeout_s,
                sleep,
                crash,
            )
        elif action.kind == "retake" and action.reason == "orphaned":
            counted = (orphan_retakes or {})[action.issue]
            lines += _spawn_resume(
                action,
                ports,
                registry,
                launcher,
                argv0,
                product_dir,
                orphaned_comment(counted),
                register_timeout_s,
                sleep,
                orphan_prior=counted,
            )
        elif action.kind == "retake":
            lines += _spawn_resume(
                action,
                ports,
                registry,
                launcher,
                argv0,
                product_dir,
                f"{RETAKEN}previous boot",
                register_timeout_s,
                sleep,
            )
        elif action.kind == "merge":
            registry.record_exempt_attempt(product, action.issue, "merge", now)
            argv = _argv(argv0, "merge", action.issue, product_dir)
            try:
                pid = launcher.spawn(argv)
            except OSError as exc:
                lines.append(f"agentic: poll: merge #{action.issue} -> not launched: {exc}")
                continue
            await_registration(registry, task_id, register_timeout_s, sleep)
            lines.append(f"agentic: poll: merge #{action.issue} -> pid {pid}")
        elif action.kind == "land":
            kind = (land_kinds or {}).get(action.issue, "land_model")
            if not rules.counts_against_cap(kind):
                registry.record_exempt_attempt(product, action.issue, "land", now)
            reopened = rules.lane_open(ports.documents.load(task_id) or {})
            turn = conflict_lane_round.land_turn(action.lane, reopened)
            argv = _argv(
                argv0,
                "land",
                action.issue,
                product_dir,
                "--run-kind",
                kind,
                *(("--turn", turn) if turn is not None else ()),
            )
            if action.lane and reopened:
                # GH-1404: a lane retake spends the one retake budget (`_spend_lane_budget`), and
                # the charge lands before the spawn: one that did not land spawns nothing.
                try:
                    ports.tracker.comment(task_id, f"{RETAKEN_LANE}conflict lane resume")
                except ValueError as exc:  # a TrackerCallFailed is one
                    lines.append(
                        f"agentic: poll: land #{action.issue} -> retake not charged, "
                        f"retried next round: {exc}"
                    )
                    continue
            try:
                pid = launcher.spawn(argv)
            except OSError as exc:
                lines.append(f"agentic: poll: land #{action.issue} -> not launched: {exc}")
                continue
            await_registration(registry, task_id, register_timeout_s, sleep)
            lines.append(f"agentic: poll: land #{action.issue} -> pid {pid}")
        elif action.kind == "launch":
            registry.record_launch(
                product, action.issue, now, action.arm, (stack_hints or {}).get(action.issue)
            )
            fresh = ("--fresh",) if action.issue in reruns else ()
            arm = (experiment.ARM_FLAG, action.arm) if action.arm is not None else ()
            argv = _argv(argv0, "run", action.issue, product_dir, *fresh, *arm, "--detach")
            try:
                pid = launcher.spawn(argv)
            except OSError as exc:
                attempt = registry.launch_attempts(product, action.issue)
                k = attempt.prior if attempt is not None else 0
                spent = "; calendar spent, needs a human" if k >= total_attempts else ""
                lines.append(
                    f"agentic: poll: launch #{action.issue} -> not launched "
                    f"(attempt {k} of {total_attempts}){spent}: {exc}"
                )
                continue
            await_registration(registry, task_id, register_timeout_s, sleep)
            lines.append(f"agentic: poll: launch #{action.issue} -> pid {pid}")
        else:
            assert_never(action.kind)
    return lines


def _recent_spend(ports: Ports, now: datetime) -> tuple[list[rules.SpendRun], int]:
    """This product's own runs that may still be inside the trailing window, as
    `SpendRun`s, and how many it skipped for lack of usable timestamps (GH-177). Only the
    documents `ids_touched_since` names are loaded -- a `stat` per document, a parse only
    of what changed in the window -- and only this product's: never another's directory."""
    fresh: list[rules.SpendRun] = []
    skipped = 0
    for task_id in ports.documents.ids_touched_since(now - rules.TRAILING_SPEND_WINDOW):
        raw = ports.documents.load(task_id)
        if raw is None:
            continue
        found, count = rules.spend_runs(raw.get("runs", []))
        fresh.extend(found)
        skipped += count
    return fresh, skipped


def _stack_pauses(view: stack_hold.StackHold) -> dict[int, tuple[stacking.PauseCause, int | None]]:
    """The round's held children as the board mirror's issue-level fact: the cause and the chain
    link that caused it, from what `stack_hold.compute` already read. No read of its own."""
    return {number: (cause, view.culprits.get(number)) for number, cause in view.held.items()}


def eval_set_unread_of(
    upstream: Upstream, eval_set: frozenset[int] | None
) -> rules.EvalSetUnread | None:
    """Why `eval_set` is `None` for this round's `upstream` (GH-1142), `None` when it was
    read. The upstream's data decides, never its note's text: any note besides the left-out
    commits (no upstream, a failed fetch) is `failure`; a clean upstream with an unread set
    is a declaration that did not parse."""
    if eval_set is not None:
        return None
    only_left_out = bool(upstream.left_out) and not upstream.fetch_failed
    failure = bool(upstream.note) and not only_left_out
    return rules.eval_set_unread_cause(upstream.sha is not None, upstream.left_out, failure, False)


def _upstream_notes(asked: bool, upstream: Callable[[], Upstream]) -> list[str]:
    """The one line a round says about its upstream, when it asked for one at all and the
    answer was not the plain fetched tip (GH-180): the poller's output is where a human
    watching it learns the fetch failed or local commits were left out."""
    note = upstream().note if asked else None
    return [f"agentic: poll: upstream: {note}"] if note else []


def deferred_line(deferred: rules.Deferred) -> str:
    """The poll line for a merge or land `rules.poll_plan` held back: built from the plan's
    own `Deferred`, never from a second slot count (GH-263). The reason is printed as it is:
    `no_slot`, `exempt_busy`, `pause_waiting` for a land held by an account-limit pause
    (GH-270), `land_queued` for one yielding to an earlier wait of another product
    (GH-362) or `backoff` for a merge whose refusal still holds on its head and master
    (GH-500)."""
    return f"agentic: poll: {deferred.kind} #{deferred.issue} waits: {deferred.reason}"


def held_line(deferred: rules.Deferred) -> str:
    """The one poll line for a candidate the plan deferred as `held` (GH-839): the issue carries
    the hold label, so it waits whatever it was going to do. The only builder of it."""
    return f"agentic: poll: {deferred.kind} #{deferred.issue} waiting (held)"


def holds_unread_cause(exc: TrackerCallFailed | TrackerRefused) -> hold.HoldsUnreadCause:
    """The closed cause of a failed hold read, decided by the type of the exception and never by
    the text `gh` printed."""
    if isinstance(exc, TrackerRefused):
        return "refused"
    if isinstance(exc, HeldListMayBeCut):
        return "cut"
    if isinstance(exc, TrackerTimedOut):
        return "timed_out"
    if isinstance(exc, TrackerUnreachable):
        return "unreachable"
    if isinstance(exc, TrackerTransient):
        return "transient"
    if isinstance(exc, TrackerRateLimited):
        return "rate_limited"
    return "failed"


def _read_held(ports: Ports) -> tuple[frozenset[int], str | None, bool]:
    """`read_held_issues` and whether the read failed on the rate limit (GH-1134)."""
    try:
        return ports.tracker.held_issues(), None, False
    except (TrackerCallFailed, TrackerRefused) as exc:
        line = f"agentic: poll: holds unread ({holds_unread_cause(exc)})"
        return frozenset(), line, isinstance(exc, TrackerRateLimited)


def read_held_issues(ports: Ports) -> tuple[frozenset[int], str | None]:
    """The round's one read of the held issues (GH-839) and, when it failed, the line that says
    so. A failure never becomes an empty set: the caller starts nothing that round. Only
    `TrackerCallFailed` and `TrackerRefused` are absorbed; any other exception propagates."""
    held, line, _ = _read_held(ports)
    return held, line


_LIVE_ACTIONS: frozenset[rules.PollActionKind] = frozenset(
    {"launch", "resume", "retake", "merge", "land"}
)


def _live_issues(
    ports: Ports, registry: RunRegistry, actions: Sequence[rules.PollAction]
) -> frozenset[int]:
    """The issues with a live process for the board mirror (GH-375): this product's
    registered runs, read fresh after `execute`, and the issues a run, resume, retake, merge
    or land was just ordered for, whose child may not have registered yet. A `close` is not
    one. Nothing is read when no board is configured."""
    if ports.board is None:
        return frozenset()
    product = ports.stack.product()
    running = {
        issue
        for r in registry.live()
        if r.product == product and (issue := ports.inbox.issue_of(r.task_id)) is not None
    }
    return frozenset(running | {a.issue for a in actions if a.kind in _LIVE_ACTIONS})


def _record_conflicts(
    ports: Ports,
    conflict_round: ConflictRound,
    master: str | None,
    lock: OrderLock,
    live: frozenset[str],
    acting: frozenset[str],
    *,
    held: bool,
    dry_run: bool,
    now: datetime,
    out: list[str],
) -> ConflictMemo:
    """The round's one call of `conflict_record.record_conflicts` (GH-1229), with the master the
    round already asked for: a round that asked for none had no delivered pull request to read, so
    the memo is carried as the round left it. `live` is the product's registered runs and `acting`
    the task of every action of the round; a task with either, or with any lock record, is never
    written."""
    if master is None:
        return conflict_round.memo
    return record_conflicts(
        ports,
        conflict_round,
        master,
        at_work=lambda task_id: task_id in live or lock.read(task_id) is not None,
        busy=acting,
        held=held,
        dry_run=dry_run,
        now=now,
        out=out,
    )


def _exempt_candidates(
    product: str,
    key: str,
    merges: Sequence[int],
    lands: Sequence[rules.LandCandidate],
    attempts: Mapping[tuple[int, exempt_queue.ExemptKind], exempt_queue.ExemptAttempt],
) -> list[exempt_queue.ExemptCandidate]:
    """This product's merges and exempt (`land_checks`) lands as `exempt_queue` candidates,
    with the instants its attempt records hold (GH-500)."""
    wanted: list[tuple[int, exempt_queue.ExemptKind]] = [(n, "merge") for n in merges] + [
        (c.issue, "land") for c in lands if not rules.counts_against_cap(c.kind)
    ]
    found = []
    for issue, kind in wanted:
        known = attempts.get((issue, kind)) or exempt_queue.ExemptAttempt()
        found.append(
            exempt_queue.ExemptCandidate(
                kind, product, key, issue, known.first_seen, known.last_attempt
            )
        )
    return found


def _sweep_exempt_attempts(
    ports: Ports,
    registry: RunRegistry,
    product: str,
    attempts: dict[tuple[int, exempt_queue.ExemptKind], exempt_queue.ExemptAttempt],
) -> None:
    """Delete the attempt records a fact has made stale (`exempt_queue.stale_keys`): the facts
    are the task document's `closed_at` and `pull_request`, read once per record's issue, with
    no call to the tracker. A task absent from this round's candidates keeps its record."""
    facts: dict[tuple[str, int], exempt_queue.ExemptFacts] = {}
    for issue in {issue for issue, _ in attempts}:
        raw = ports.documents.load(ports.inbox.task_id(issue))
        if raw is not None:
            reference = raw.get("pull_request")
            facts[(product, issue)] = exempt_queue.ExemptFacts(
                bool(raw.get("closed_at")), str(reference) if reference else None, None
            )
    records = [(product, issue, kind) for issue, kind in attempts]
    for _, issue, kind in exempt_queue.stale_keys(records, facts):
        registry.clear_exempt_attempt(product, issue, kind)
        attempts.pop((issue, kind), None)


def _exempt_holder(
    mine: Sequence[exempt_queue.ExemptHolder],
    yielding: Sequence[exempt_queue.ExemptWait],
    holders: Sequence[exempt_queue.ExemptHolder],
    started: str | None,
) -> str:
    """Who holds this product's exempt slot, in closed fields (GH-500, GH-1226): this product's
    own live exempt child (`mine`, the first by product and task: `product P task T kind K`),
    else `yielding to product P` while it waits for another product's older wait, else, with
    the machine cap full, the first live exempt child of another product (`holders`, sorted by
    product and task), else the child this very round starts."""
    if mine:
        who, task_id, kind = mine[0]
        return f"product {who} task {task_id} kind {kind}"
    if yielding:
        first = min(yielding, key=lambda w: (w.since, w.root_key))
        return f"yielding to product {first.product}"
    if holders:
        who, task_id, kind = holders[0]
        return f"product {who} task {task_id} kind {kind}"
    return started or "the child started this round"


def _starvation_lines(
    plan: rules.PollPlan,
    registry: RunRegistry,
    product: str,
    records: Mapping[tuple[int, exempt_queue.ExemptKind], exempt_queue.ExemptAttempt],
    now: datetime,
    holder: Callable[[], str],
    backoff_ends: Mapping[int, datetime] | None = None,
) -> list[str]:
    """One line per candidate that waited `exempt_busy` (a live child, a yield, or the child
    started this round) for longer than `exempt_queue.EXEMPT_STARVED_AFTER` since its last
    attempt or first sighting and was not reported yet; the record is then marked, so it is said
    once. Backoff rounds are `backoff`, never `exempt_busy`, so they do not count: a merge whose
    refusal backoff ran out waits from that instant (`backoff_ends`), not from its last attempt.
    Closed fields only, never a metric (GH-500)."""
    found: list[str] = []
    for deferred in plan.deferred:
        if deferred.kind == "orphan" or deferred.reason != "exempt_busy":
            continue
        record = records.get((deferred.issue, deferred.kind))
        since = (record.last_attempt or record.first_seen) if record else None
        ended = (backoff_ends or {}).get(deferred.issue) if deferred.kind == "merge" else None
        if since is not None and ended is not None:
            since = max(since, ended)
        if record is None or since is None or record.starved_reported:
            continue
        if now - since < exempt_queue.EXEMPT_STARVED_AFTER:
            continue
        minutes = int((now - since).total_seconds() // 60)
        found.append(
            f"agentic: poll: {deferred.kind} #{deferred.issue} starved: "
            f"{minutes} min behind {holder()}"
        )
        registry.mark_exempt_starved(product, deferred.issue, deferred.kind)
    return found


STRANDED_FLAGS_PER_ROUND = 1
"""How many stranded `tracker_only` issues a round flags (GH-798): one, so a backlog of them
reaches the owner a round at a time."""

STRANDED_MARKER = "<!-- agentic-stranded-tracker-only -->"
"""The mark the flag comment ends with: its presence on the issue is the memory that it was said."""


def _stranded_comment(number: int) -> str:
    return (
        f"agentic: task #{number} ended `tracker_only` after an estimate resume, without a "
        "re-plan: its plan may still have code subtasks that were never built (Re-plan debido, "
        "ADR-0054 addendum). To plan it again run:\n\n"
        f"`agentic run --fresh --issue {number}`\n\n{STRANDED_MARKER}"
    )


def flag_stranded(ports: Ports, queued: Mapping[int, TaskState | None]) -> list[str]:
    """GH-798: for each open issue of the bandeja (`queued`) whose document
    `rules.stranded_tracker_only` calls stranded and whose comments do not carry
    `STRANDED_MARKER` yet, add `needs-human` and post one comment ending with the marker; at
    most `STRANDED_FLAGS_PER_ROUND` per round. The rule decides, this does the writes. A
    tracker that refuses a write costs that flag only: the next round tries again (the marker
    is the last thing posted), and nothing is raised. One output line per flag, no metric."""
    lines: list[str] = []
    flagged = 0
    for number, raw in queued.items():
        if flagged >= STRANDED_FLAGS_PER_ROUND:
            break
        if raw is None or not rules.stranded_tracker_only(raw):
            continue
        task_id = ports.inbox.task_id(number)
        try:
            if any(STRANDED_MARKER in c.body for c in ports.tracker.timestamped_comments(task_id)):
                continue
            flagged += 1
            ports.tracker.label(task_id, escalate_module.NEEDS_HUMAN)
            ports.tracker.comment(task_id, _stranded_comment(number))
        except (ValueError, OSError) as exc:
            lines.append(f"agentic: poll: #{number} stranded tracker_only -> flag failed: {exc}")
            continue
        lines.append(f"agentic: poll: #{number} stranded tracker_only -> needs-human")
    return lines


# The sweeps a dry round skips (GH-622), named as its `dry-run: skipped <name>` lines say them.
DRY_RUN_SKIPPED = (
    "close_issues",
    "split",
    "scratch",
    "ci_refs",
    "stranded",
    "board",
    "worktrees",
)

# Said once per process by a held round that has a sweep carry (GH-824).
WORKTREES_HELD_LINE = "agentic: poll: worktrees: not swept while held"


FOOTPRINT_OFF_CAUSES = (
    footprint_round.FootprintCause.STACK_UNREADABLE,
    footprint_round.FootprintCause.ADMISSION_REFUSED,
)


def _refs_failure(refs_note: str | None) -> tuple[bool, bool]:
    """`(cut, unread)` of the round's open-issue read, from the note `read_open_refs` wrote: the
    listing may be cut, or it failed some other way; neither when it was read in full."""
    if not refs_note:
        return False, False
    cut = f"({ListMayBeCut.__name__})" in refs_note
    return cut, not cut


def _footprint_matters(
    queued: Mapping[int, TaskState | None], open_refs: Sequence[IssueRef], refs_note: str | None
) -> bool:
    """Whether any candidate can have a footprint at all: its own document (a plan's
    `required_paths`) or a path in its issue body. With no candidate that has one, every launch is
    admitted whatever is in flight, so the round reads nothing (and fetches nothing). A body that
    could not be read counts as one that may name paths."""
    if refs_note:
        return bool(queued)
    if any(raw is not None for raw in queued.values()):
        return True
    return any(
        footprint.issue_number(ref.url) in queued and footprint.parse_body(ref.body) is not None
        for ref in open_refs
    )


def _read_footprints(
    ports: Ports,
    carry: footprint_round.FootprintCarry,
    upstream_sha: str,
    open_refs: Sequence[IssueRef],
    refs_note: str | None,
    candidates: Collection[int],
) -> footprint_round.RoundFootprints:
    """The round's footprint reads (`footprint_round.read_round`), made before the run lock. Any
    failure turns admission off for the round with the closed cause `stack_unreadable`; the
    exception's text is never kept."""
    cut, unread = _refs_failure(refs_note)
    try:
        return footprint_round.read_round(
            carry,
            ports.workspace,
            ports.stack,
            ports.documents,
            upstream_sha,
            open_refs,
            cut,
            unread,
            sorted(candidates),
        )
    except Exception:
        return footprint_round.RoundFootprints(
            admission_off=True,
            stack=None,
            in_flight={},
            candidates={},
            bodies={},
            notes=frozenset({footprint_round.FootprintCause.STACK_UNREADABLE}),
            seen_keys=None,
        )


def _pause_kinds(ports: Ports, issues: Collection[int]) -> dict[int, Literal["human", "external"]]:
    """The pause kind (`rules.pause_kind`) of each of `issues` whose document says it waits on
    someone; read before the lock. A document that cannot be read gives no kind."""
    kinds: dict[int, Literal["human", "external"]] = {}
    for issue in issues:
        try:
            raw = ports.documents.load(f"GH-{issue}")
            if raw is not None and raw.get("status") == "waiting_on_human":
                state: TaskState = raw
                kinds[issue] = rules.pause_kind(rules.current_epoch(state))
        except Exception:
            continue
    return kinds


def _holder_facts(
    ports: Ports,
    round_footprints: footprint_round.RoundFootprints,
    busy: Collection[str],
    judged: Mapping[int, bool],
    pauses: Mapping[int, Literal["human", "external"]],
    labels: Mapping[int, tuple[str, ...] | None] | None,
) -> dict[int, footprint_round.HolderFacts]:
    """What the round knows of each task in flight, as `HolderFacts`; `footprint_round.holder_of`
    alone decides the class. `labels` is `None` when they were not read this round."""
    running = {n for task_id in busy if (n := ports.inbox.issue_of(task_id)) is not None}
    facts: dict[int, footprint_round.HolderFacts] = {}
    for issue, held in round_footprints.in_flight.items():
        known = labels.get(issue) if labels is not None else None
        facts[issue] = footprint_round.HolderFacts(
            running=issue in running,
            forced_live=held.forced_live,
            delivered_judged=issue in judged,
            waits_on_human=judged.get(issue, False),
            pause_kind=pauses.get(issue),
            labels=frozenset(known) if known is not None else None,
        )
    return facts


def _stack_parents(
    queued: Mapping[int, TaskState | None], hints: Mapping[int, StackHint]
) -> dict[int, int]:
    """The parent each candidate stacks on: the hint the launch judgement made, else the one
    readable `stack_parent` of its document (`stacking.stacked_on`)."""
    parents: dict[int, int] = {}
    for issue, raw in queued.items():
        hint = hints.get(issue)
        parent = hint.parent if hint is not None else None
        if parent is None and raw is not None:
            parent = stacking_rules.stacked_on(raw)
        if parent is not None:
            parents[issue] = parent
    return parents


def _footprint_notes(round_footprints: footprint_round.RoundFootprints, refused: bool) -> list[str]:
    """The closed `agentic: poll:` lines of the round's footprint reads: what is unknown, and why
    admission is off (never when the switch is simply off). Words of `FootprintCause` only."""
    notes = round_footprints.notes
    lines: list[str] = []
    unknown = sorted(c.value for c in notes if c not in FOOTPRINT_OFF_CAUSES)
    if unknown:
        lines.append(f"agentic: poll: footprints unknown ({', '.join(unknown)})")
    if footprint_round.FootprintCause.STACK_UNREADABLE in notes:
        lines.append("agentic: poll: footprints off (stack_unreadable)")
    elif refused:
        lines.append("agentic: poll: footprints off (admission_refused)")
    return lines


def _launch_waiting_line(deferred: rules.Deferred) -> str:
    """`launch #N waiting (<reason>)`; a `footprint_overlap` names the issue that holds it, from
    the plan's own `Deferred` (no second overlap check here)."""
    reason = deferred.reason
    if reason == "footprint_overlap" and deferred.blocker is not None:
        reason = f"{reason} #{deferred.blocker}"
    return f"agentic: poll: launch #{deferred.issue} waiting ({reason})"


@dataclass
class HealCarry:
    """The poller loop's memory of the git object heal (GH-1296), in process only. `due` is true at
    process start and rises again only on the transition of the round's read from not failing to
    failing (`observe`), so one failure episode costs one heal; `failing` is whether the last round
    read a failure; `said` the causes already printed, once each per process."""

    due: bool = True
    failing: bool = False
    said: set[str] = field(default_factory=set)

    def observe(self, failed: bool) -> None:
        if failed and not self.failing:
            self.due = True
        self.failing = failed


def round_failed(upstream: Upstream | None, *, origin_failed: bool, memo: StackMemo) -> bool:
    """Whether the round read the remote and it failed (GH-1296): the OR of the three structured
    facts, never a note's text and never a `False` answer. `upstream` is the one the round read,
    `None` when it read none; `origin_failed` is the stacking judgement's `ParentMemo` fact and
    `memo.fetch_failed` the ADR probe's."""
    return (upstream is not None and upstream.fetch_failed) or origin_failed or memo.fetch_failed


def _heal_checkout(ports: Ports, carry: HealCarry) -> None:
    """Serve a due heal and never escalate (GH-1296): `heal_objects` is the only call. A
    `CheckoutCorrupt`, or an `unreachable` or `no_space` outcome, is one stderr line per process
    and cause, `agentic: poll: checkout objects unhealed (<cause>)`: the closed cause only, never
    a path or the fsck tail. The quiet outcomes say nothing. The landing and the checkouts are the
    ones that escalate."""
    carry.due = False
    try:
        report = ports.workspace.heal_objects()
    except CheckoutCorrupt as corrupt:
        cause: str = corrupt.cause
    else:
        if report.outcome not in ("unreachable", "no_space"):
            return
        cause = report.note or report.outcome
    if cause not in carry.said:
        carry.said.add(cause)
        print(f"agentic: poll: checkout objects unhealed ({cause})", file=sys.stderr, flush=True)


@dataclass(frozen=True)
class RoundResult:
    """What `_round` returns (GH-1134): the round's lines and whether one of its GitHub reads
    failed on the rate limit, so the budget line is read from the store and not from GitHub."""

    lines: list[str]
    limited: bool


@dataclass
class BudgetCarry:
    """The poller loop's memory of the last budget line it printed (GH-1134), in process only: a
    line prints only when its text differs, and a fresh carry prints on the first round."""

    last: str | None = None


def budget_line(budget: GithubBudget, now: datetime, *, stored: bool) -> str:
    """`agentic: poll: github budget core=N graphql=N search=N`, with `unknown` for a resource
    that is missing or whose budget is not fresh at `now`. `stored` reads what the store holds,
    never GitHub. A failed read is `... unread (<ExceptionClass>)`, never the exception's text."""
    try:
        read = budget.stored() if stored else budget.current()
    except Exception as failed:
        return f"agentic: poll: github budget unread ({type(failed).__name__})"
    fresh = is_fresh(read, now)
    parts: list[str] = []
    for name in RESOURCES:
        entry = read.resources.get(name) if fresh else None
        parts.append(f"{name}={'unknown' if entry is None else entry.remaining}")
    return f"agentic: poll: github budget {' '.join(parts)}"


def run_once(
    cfg: Configuration,
    ports: Ports,
    registry: RunRegistry,
    launcher: Launcher,
    now: datetime,
    argv0: str,
    register_timeout_s: float = REGISTER_WAIT_S,
    sleep: Callable[[float], None] = time.sleep,
    *,
    lock: RunLock,
    current_boot: str | None,
    eval_set: frozenset[int] | None = frozenset(),
    live_steps: frozenset[LandingStepKind] = landing_plan.LIVE_STEPS,
    system_version: Callable[[], str | None] = lambda: None,
    dry_run: bool = False,
    sweep_carry: worktree_sweep.SweepCarry | None = None,
    format_release_carry: FormatReleaseCarry | None = None,
    terminal_memo: TerminalMemo | None = None,
    notify_carry: notify.NotifyCarry | None = None,
    thread_memo: ThreadMemo[IssueComment] | None = None,
    conflict_carry: ConflictCarry | None = None,
    master_red_carry: MasterRedCarry | None = None,
    footprint_carry: footprint_round.FootprintCarry | None = None,
    pull_memo: PullMemo | None = None,
    heal_carry: HealCarry | None = None,
    drawing_carry: DrawingCarry | None = None,
    budget_carry: BudgetCarry | None = None,
    stop: Callable[[], bool] | None = None,
) -> list[str]:
    """One round: gather, decide (`rules.poll_plan`), carry out. The slot count and the
    launch candidates are read under `registry.exclusive()` together (Tech Lead plan):
    deciding how many launches fit is atomic across every poller on this machine, not
    only within one product's, since the account's own 429 is the machine's, not a
    product's. `execute`'s own wait for a spawned child to register also runs inside
    this same `exclusive()` block, for the same reason. The retakes (GH-176) are gathered
    here too, before anything spawns and from the lock records as the dead runs left
    them; the lines for the runs left to the human come first in the round's output.
    The merges (GH-178) are gathered inside the same exclusive section, from the same
    memoised upstream, and only when some delivered task awaits one: `eval_set` is the
    issues whose merge is the human's verdict, `None` when it could not be read, which
    refuses every merge (`rules.auto_merge_decision`). The slots are the effective run limit
    (`effective_limit.effective_limit`, read once a round from `ports.run_limits_store`; its
    notes join the round's output) minus the live children `rules.counts_against_cap` says
    count; the others (`merge`, `land_checks`) are passed to `poll_plan` as `live_exempt`,
    from the same `live()` read, and the tasks that have any live child of this product are
    `busy`: no merge or land candidate is gathered for them (GH-263). A `land_model` land may
    use one slot above the limit (`rules.LAND_HEADROOM`, GH-270): `land_slots` is computed
    here from the same limit and `live`. One line per `PollPlan.deferred` item ends the
    round's output, and `nothing to do this round` is printed only when there is nothing
    at all to say. The GH-375 board mirror (`board_sync.mirror`) runs last, outside the
    exclusive section, and its notes join the others; with no board in `ports` it makes no
    call and says nothing. `system_version` (GH-308) is the non-memoising read of the stage0 version
    that keys the count of crash retakes, injected by `cli` and called only when some lock
    record carries a crash mark. The GH-344 issue sweep (`close_issues.sweep`) runs first,
    right after the closes are gathered and outside `registry.exclusive()`: its `issue
    closed` lines open the round's output, and a failed close or unreadable queue says
    nothing (the next round retries). `dry_run` (GH-622) is a round over read-only ports
    (`dry_run.read_only_ports`): the seven sweeps, `execute` and `reflect_lines` do not run, each
    sweep says `dry-run: skipped <name>` at the head of the output, and each action in the plan
    says `would <kind> issue <N>` where `execute`'s lines would stand. The GH-824 worktree sweep
    (`worktree_sweep.sweep`) runs at the tail, after `execute` and before the board mirror,
    outside the exclusive section, when the round is not held or `rules.sweeps_when_held` says its
    holds include the product volume (GH-865), not dry and `sweep_carry` is
    given: it keeps its memory in the carry, its lines join the notes and it never ends the
    round. A held round that did not sweep, with a carry, says once per process that it did not.
    `terminal_memo`
    (GH-992) is the poller's memo of determinate blocker closures: with it, and only when this
    round's open listing was read in full (no `refs_note`) and the round starts something, the
    three blocker checks of the round (`gather_launches`, `gather_orphans`) get an `OpenView`
    over it; the split sweep never does. `conflict_carry` (GH-1229) is the poller's memo of the
    merge-tree probes: with it, the round's reads of a pair's conflict are served from it
    (`read_conflicts`) and `conflict_record.record_conflicts` writes the conflicts found, inside
    the exclusive section after the decision and before `execute`; a held or dry round only
    prunes it. Without it the round probes and writes as it always did.
    `thread_memo` (GH-1212) is the poller's memo of issue threads: with it, the merge-decision
    thread read and the refusal-note read of a ready task are served while the issue's
    `updatedAt` from the round's queue read is unchanged (and was at least 60 s old when read);
    every other thread reader stays live, and without it the round reads exactly as before.
    `footprint_carry` (GH-1291) is the poller's memo of the footprint diffs (`footprint_round`);
    without it the round reads for itself. Footprint admission reads before the lock, decides
    inside it (`footprint_round.assemble`) and says its failures in closed words, never the
    exception's. `pull_memo` (GH-1322) is the poller's memo of pull request reads: with it the round
    reads the open-PR listing once, under `pr_list`, at its first need (a round with no delivered
    pull request makes no call), and `gather_closes` and the merge assessment read through it;
    land, merge, resume and restore never receive it. Without it every read is live.
    `heal_carry` (GH-1296) is the poller's memory of the git object heal: with it, and
    never in a dry round, `heal_objects` runs at the end of the round (outside the exclusive
    section) when it is due, the first round of the process and the round after the failing of one
    of the round's three remote reads (`round_failed`); it never escalates (`_heal_checkout`).
    `budget_carry` (GH-1134) is the poller's memory of the last budget line: with it and
    `ports.github_budget`, a round that returned normally ends with `agentic: poll: github budget
    core=N graphql=N search=N` (`unknown` for a resource missing or stale; `unread (<Class>)` when
    the read failed), read from `stored()` in a dry or rate-limited round and from `current()`
    otherwise, and only when it differs from the last one. Output only, never a metric.
    `stop` (GH-1500) is the poller's cooperative stop, read between the steps of the round: once
    it answers True before `execute`, no action runs and the output is the lines of the writes
    already made plus `stopped before execute`; `execute` reads it before each action; after
    it, each remaining step is skipped and the budget line is not read."""
    result = _round(
        cfg,
        ports,
        registry,
        launcher,
        now,
        argv0,
        register_timeout_s,
        sleep,
        lock=lock,
        current_boot=current_boot,
        eval_set=eval_set,
        live_steps=live_steps,
        system_version=system_version,
        dry_run=dry_run,
        sweep_carry=sweep_carry,
        format_release_carry=format_release_carry,
        terminal_memo=terminal_memo,
        notify_carry=notify_carry,
        thread_memo=thread_memo,
        conflict_carry=conflict_carry,
        master_red_carry=master_red_carry,
        footprint_carry=footprint_carry,
        pull_memo=pull_memo,
        heal_carry=heal_carry,
        drawing_carry=drawing_carry,
        stop=stop,
    )
    if ports.github_budget is None or budget_carry is None or _asked(stop):
        return result.lines
    line = budget_line(ports.github_budget, now, stored=dry_run or result.limited)
    if line == budget_carry.last:
        return result.lines
    budget_carry.last = line
    return [*result.lines, line]


def _past_batch_holds(
    holds: tuple[int, ...],
    merges: list[int],
    lands: list[rules.LandCandidate],
    lane_round: ConflictLanes,
) -> tuple[list[int], list[rules.LandCandidate], list[str]]:
    """The merges and lands a landing batch leaves of the round's. A held lane candidate leaves
    `lane_round`, and its waiting line comes back to be printed."""
    kept, lines = [], []
    for lane in lane_round.candidates:
        if poller_may_launch(holds, lane.number, "conflict_lane"):
            kept.append(lane)
        elif lane.waiting_line:
            lines.append(lane.waiting_line)
    lane_round.candidates = kept
    return (
        [n for n in merges if poller_may_launch(holds, n, "merge")],
        [c for c in lands if poller_may_launch(holds, c.issue, "land")],
        lines,
    )


def _round(
    cfg: Configuration,
    ports: Ports,
    registry: RunRegistry,
    launcher: Launcher,
    now: datetime,
    argv0: str,
    register_timeout_s: float = REGISTER_WAIT_S,
    sleep: Callable[[float], None] = time.sleep,
    *,
    lock: RunLock,
    current_boot: str | None,
    eval_set: frozenset[int] | None = frozenset(),
    live_steps: frozenset[LandingStepKind] = landing_plan.LIVE_STEPS,
    system_version: Callable[[], str | None] = lambda: None,
    dry_run: bool = False,
    sweep_carry: worktree_sweep.SweepCarry | None = None,
    format_release_carry: FormatReleaseCarry | None = None,
    terminal_memo: TerminalMemo | None = None,
    notify_carry: notify.NotifyCarry | None = None,
    thread_memo: ThreadMemo[IssueComment] | None = None,
    conflict_carry: ConflictCarry | None = None,
    master_red_carry: MasterRedCarry | None = None,
    footprint_carry: footprint_round.FootprintCarry | None = None,
    pull_memo: PullMemo | None = None,
    heal_carry: HealCarry | None = None,
    drawing_carry: DrawingCarry | None = None,
    stop: Callable[[], bool] | None = None,
) -> RoundResult:
    """The body of `run_once`: one round, its lines and whether a GitHub read of it was cut by the
    rate limit (`RoundResult.limited`)."""
    pulls = PullRound(pull_memo, ports) if pull_memo is not None else None
    if pull_memo is not None:
        pull_memos.advanced(pull_memo)
    swept: list[str] = []
    hold_lines: list[str] = []
    human_lines: list[str] = []
    release_lines: list[str] = []
    merge_lines: list[str] = []
    limited = False  # GH-1134: a GitHub read of this round was cut by the rate limit

    def cut() -> RoundResult:
        """A round stopped before `execute`: every line of a write already made, and no more."""
        said = [*swept, *hold_lines, *human_lines, *release_lines, *merge_lines]
        return RoundResult([*said, _STOPPED_BEFORE_EXECUTE], limited)

    if _asked(stop):
        return cut()
    # GH-1499: the round's one snapshot; it narrows which documents the gatherers load.
    snapshot = ports.live.snapshot() if ports.live is not None else None
    closes = gather_closes(ports, pulls, snapshot=snapshot)
    if _asked(stop):
        return cut()
    dry_skipped = [f"dry-run: skipped {name}" for name in DRY_RUN_SKIPPED] if dry_run else []
    if not dry_run:
        # GH-348: before the launches, so a dependent sees its blocker CLOSED this same round;
        # outside the exclusive section, since it takes no slot. Only the closes are said.
        swept = close_issues.sweep(ports, report_failures=False)
    # GH-627: the queue is read once per round, here and outside the lock, because the split
    # sweep needs it before the launches; the same dict feeds `gather_launches` and the orphan
    # pass inside the lock (launch dedup rests on `registry.launch_attempts`, read there). A
    # read, so a dry round makes it too. GH-899: `queued_all` is the whole queue, for every consumer
    # but the two that start a child (`gather_launches`, `gather_orphans`), which get `queued`,
    # the same without the stacked children the round holds.
    queued_all, queue_labels = queue_snapshot(ports)
    # GH-1277: from here on the round's tracker raises the generation of an issue before each
    # label write it makes, so no read of the round serves a label the round may have changed;
    # nothing built after this line receives the raw tracker.
    ports = replace(ports, tracker=LabelWrites(ports.tracker, queue_labels))
    # GH-1212: the stamps of that same queue read, taken before any thread read; with no
    # `thread_memo` the merge and refusal-note reads stay live.
    threads = ThreadReads(thread_memo, queued_all.stamps, now) if thread_memo is not None else None
    # GH-1279: with the issue-read cache wired, the queue read above is also the only one the round
    # needs for the numbers, the stamps (`queued_all.stamps`) and the tray; the sweep above keeps
    # its own, as it closes issues before this read. A dry round neither wires nor reads the cache.
    cache_wired = ports.issue_cache is not None and not dry_run
    # GH-899: the round's one upstream read and one stacking memo, made here so the hold below
    # and the sections under the registry's lock share them; nothing is asked until one is called.
    read_upstreams: list[Upstream] = []  # GH-1296: what the round read, never `cache_info`

    def read_upstream() -> Upstream:
        read_upstreams.append(ports.workspace.upstream())
        return read_upstreams[-1]

    upstream = functools.cache(read_upstream)
    stack_memo = StackMemo()  # GH-860: this round's stacking reads, dropped with it
    parent_memo = stacking_rules.ParentMemo()  # GH-858: the launch judgement's reads, same life
    if not dry_run:
        # The sweep's own memoised upstream (at most one fetch, and only when it has a merge
        # commit to judge); the one `registry.exclusive()` builds below is not shared with it.
        sweep_upstream = functools.cache(read_upstream)  # GH-1296: its failure is the round's too
        part_verdict = functools.partial(_part_verdict, cfg, ports, sweep_upstream)
        if _asked(stop):
            return cut()
        swept = [
            *split_sweep.sweep(ports, queued_all, verdict=part_verdict, report_failures=False),
            *swept,
        ]
        if _asked(stop):
            return cut()
        # GH-391: first the scratch of closed tasks and dead owners goes, then both volumes are
        # read, so a round that frees room starts its children in the same round.
        swept = [*scratch_sweep.sweep(ports, now), *swept]
        if _asked(stop):
            return cut()
        # GH-798: a task that ended tracker_only without the re-plan it was owed is said once.
        swept = [*flag_stranded(ports, queued_all), *swept]
        if _asked(stop):
            return cut()
        # GH-376: the CI refs of ended tasks with no live run, the only place they are deleted.
        kept = {r.task_id for r in registry.live()} | batch_owners(snapshot)
        swept = [*ci_ref_sweep.sweep(ports, kept), *swept]
    held, hold_lines = scratch_sweep.read_holds(cfg, ports)
    # GH-839: the round's one read of the issues labelled agentic-hold, only when the volumes
    # leave the round free to start anything; a read that failed starts nothing.
    held_issues: frozenset[int] = frozenset()
    holds_unread = False
    if not held:
        held_issues, unread_line, limited = _read_held(ports)
        if unread_line is not None:
            holds_unread = True
            hold_lines.append(unread_line)
    starts_nothing = bool(held) or holds_unread
    if _asked(stop):
        return cut()
    # GH-899: before any gatherer, so a stacked child whose parent says wait is evaluated by none
    # of them; the episodes (the note, the row, the seal of `resumed_at`) are written here too, so
    # the time a child was held never counts as quiet. A dry or space-held round writes nothing.
    stack_view = stack_hold.compute(
        ports, cfg, lock, queued_all, upstream, stack_memo, registry.live()
    )
    stack_held = frozenset(stack_view.held)
    hold_lines += stack_view.lines
    hold_lines += stack_hold.write_episodes(
        ports, lock, stack_view, queued_all, now, dry_run=dry_run, space_held=bool(held)
    )
    queued = {n: raw for n, raw in queued_all.items() if n not in stack_held}
    # GH-836: the one read of every open issue, for the Orden de lanzamiento; a held round
    # starts nothing, so it has no order to rank and makes no call. Read before the resumes:
    # their `needs-human` safety net (GH-1019) asks the labels it carries, never a read per task.
    open_refs: list[IssueRef] = []
    refs_note: str | None = None
    if not starts_nothing:
        open_refs, refs_note, refs_limited = _read_refs(ports)
        limited = limited or refs_limited
    open_view: OpenView | None = None
    if terminal_memo is not None and not starts_nothing and refs_note is None:
        open_numbers = frozenset(
            n for ref in open_refs if (n := footprint.issue_number(ref.url)) is not None
        )
        open_view = OpenView(terminal_memo, open_numbers)
    format_rules: dict[int, FormatCarried] = {}
    # A task a child of this product still works on is nobody's candidate: counting a retake for
    # it (GH-1019) would spend one on a run that is not paused.
    mine = ports.stack.product()
    at_work = frozenset(
        number
        for r in registry.live()
        if r.product == mine and (number := ports.inbox.issue_of(r.task_id)) is not None
    )
    if _asked(stop):
        return cut()
    if not dry_run and not starts_nothing:
        # GH-1020: a noted hold whose refusal issue is fixed is released before the resumes, so
        # the task is retaken in this same round; outside `registry.exclusive()`, and the reads
        # of the step all happen before it takes a task's lock.
        live_tasks = {r.task_id for r in registry.live() if r.product == mine}
        released: list[str] = []
        release_lines = release_fixed_holds(
            ports,
            lock,
            lambda task_id: stack_hold.free_writer(task_id, live_tasks, lock),
            format_release_carry if format_release_carry is not None else FormatReleaseCarry(),
            skip=stack_held | at_work,
            snapshot=snapshot,
            released=released,
        )
        if snapshot is not None:
            snapshot = _reopened(snapshot, released)
    if _asked(stop):
        return cut()
    resumes = gather_resumes(
        ports,
        now,
        skip=stack_held | at_work,
        format_rules=format_rules,
        labels=None if starts_nothing or dry_run or refs_note else _labels_of(open_refs),
        snapshot=snapshot,
    )
    crash_retakes: dict[int, CrashRetake] = {}
    spent_notices: dict[int, RetakesSpent] = {}
    seen: dict[int, Seen] = {}
    reported: set[int] = set()
    if _asked(stop):
        return cut()
    retakes, human_lines = gather_retakes(
        ports,
        lock,
        current_boot,
        system_version=system_version,
        crash=crash_retakes,
        now=now,
        spent=spent_notices,
        seen=seen,
        reported=reported,
        skip=stack_held,
        queue=list(queued_all) if cache_wired else None,
    )
    human_lines += release_lines
    release_lines = []  # said through `human_lines` from here on
    human_lines += escalate_persisted_limits(cfg, ports, resumes)
    if not dry_run:
        # GH-1019: the task whose format retakes are spent is held, and its Nota announced; only
        # a task with a free writer, and `needs-human` is dropped only from the round's own read.
        human_lines += hold_format_failures(
            ports,
            lock,
            {r.task_id for r in registry.live() if r.product == mine},
            None if starts_nothing or refs_note else _labels_of(open_refs),
            snapshot=snapshot,
        )
    if not starts_nothing and not dry_run:
        # GH-989: the GitHub limit's 12 h persist and notice, from the documents alone; a task
        # with a live run or a lock is not written.
        working = {r.task_id for r in registry.live()}
        rate_limit_escalations(
            cfg,
            ports,
            now,
            lambda task_id: task_id in working or lock.refusal(task_id) is not None,
            human_lines,
            snapshot=snapshot,
        )
    ranks = gather_closeness(ports, [*retakes, *crash_retakes, *(r.issue for r in resumes)])
    # Outside the lock, and only with pacing on: pacing off reads and writes nothing.
    fresh, skipped = _recent_spend(ports, now) if cfg.spend_pacing else ([], 0)
    if _asked(stop):
        return cut()
    # GH-1291: the footprint reads, all before the lock; only a round that can start a launch.
    carry = footprint_carry if footprint_carry is not None else footprint_round.FootprintCarry()
    round_footprints: footprint_round.RoundFootprints | None = None
    pauses: dict[int, Literal["human", "external"]] = {}
    if not starts_nothing and _footprint_matters(queued, open_refs, refs_note):
        tip = upstream().sha
        if tip is not None:  # without a tip the round's own upstream note says why
            round_footprints = _read_footprints(
                ports, carry, tip, open_refs, refs_note, list(queued)
            )
            pauses = _pause_kinds(ports, round_footprints.in_flight)
    if _asked(stop):
        return cut()
    batch = BatchStep(cfg, ports, lock, merge_lines, now, dry_run, stop, sleep)
    if master_red_carry is not None:
        merge_batch = batch.read(upstream().sha, snapshot)
        # GH-1244: the master-health step; it never raises, and it makes no call in a dry or
        # volume-held round (`held` is the volume hold, not `starts_nothing`).
        hold_lines += observe_master_health(
            ports=ports,
            upstream=upstream(),
            product=mine,
            now=now,
            carry=master_red_carry,
            dry_run=dry_run,
            held=bool(held),
            documents=lambda: ledger_documents(ports.documents, ports.inbox),
            merge_batch=merge_batch,
        )
    with batch, registry.exclusive():
        if _asked(stop):
            return cut()
        running = registry.live()
        # `rules.counts_against_cap` decides what takes a slot; the children that run no
        # model (`merge`, `land_checks`) are counted apart, for the planning to bound.
        live = sum(1 for r in running if rules.counts_against_cap(r.kind))
        product = ports.stack.product()
        own_exempt, machine_exempt, exempt_holders, own_holders = exempt_queue.live_exempt(
            [(r.product, r.task_id, r.kind) for r in running], product
        )
        busy = frozenset(r.task_id for r in running if r.product == product)
        integrating = {
            r.task_id: r.kind
            for r in running
            if r.product == product and landing_order.integrates(r.kind)
        }
        run_limit = effective_limit(ports.run_limits_store, cfg, now)
        available = max(run_limit.limit - live, 0)
        pace: rules.SpendPace | None = None
        spend_notes: list[str] = []
        if cfg.spend_pacing:
            root = cfg.product_dir / document.TASKS_SUBDIR
            spend_notes = registry.publish_spend(root, ports.stack.product(), fresh, now)
            window = now - rules.TRAILING_SPEND_WINDOW
            machine, read_notes = registry.spend(window)
            spend_notes += read_notes
            if skipped:
                spend_notes.append(f"agentic: poll: {skipped} runs without timestamps not counted")
            spent, covered = rules.trailing_spend(machine, now)
            pace = rules.SpendPace(spent, covered, live, cfg.spend_pace_usd_per_h)
        blocker_reports: list[rules.BlockerReport] = []
        blockers_by_issue: dict[int, rules.BlockerReport] = {}
        stack_hints: dict[int, StackHint] = {}
        queue_blockers: dict[int, tuple[int, ...]] = {}
        experiment_notes: list[str] = []
        declaration = _declared_experiment(cfg, ports, experiment_notes)
        arm_counts = (
            _arm_counts(declaration, ports, registry, product, queued_all, snapshot=snapshot)
            if declaration
            else {}
        )
        # GH-1238: built here, after every tracker write of the round, and used by the three
        # gatherers below; it ends with the round.
        reads = RoundReads(ports.tracker, queue_labels)
        served: ServedRound | None = None
        loaded_entries: dict[int, issue_cache.IssueCacheEntry] = {}
        if ports.issue_cache is not None and cache_wired and not starts_nothing:
            loaded_entries = ports.issue_cache.load()
            served = serve_round(
                ports, loaded_entries, queued_all.stamps, now, held_issues, queue_labels
            )
        launches = gather_launches(
            cfg,
            ports,
            registry,
            upstream,
            blocker_reports,
            blockers_by_issue,
            queued,
            declaration,
            queue_blockers,
            parent_memo,
            stack_hints,
            open_view,
            reads=reads,
            served=served,
        )
        if _asked(stop):
            return cut()
        dependents = launch_order.dependents(launch_edges(open_refs, queued_all, queue_blockers))
        conflict_round = begin_round(conflict_carry, None) if conflict_carry is not None else None
        merges: list[int] = []
        conflicting: set[int] = set()
        judged: dict[int, bool] = {}
        backed_off_merges: list[int] = []
        backoff_ends: dict[int, datetime] = {}
        lands: list[rules.LandCandidate] = []
        reruns: list[int] = []
        lane_round = ConflictLanes(0 if starts_nothing else available)
        if drawing_carry is not None:
            # GH-1400: one round older, and only the pairs of this master are kept.
            drawing_carry.memo = drawing_memo.prune(
                drawing_memo.next_round(drawing_carry.memo), upstream().sha
            )
        if awaiting_merge(ports, snapshot=snapshot):
            merges = gather_merges(
                ports,
                eval_set,
                upstream().sha,
                lock,
                merge_lines,
                lands,
                live_steps,
                now,
                busy,
                cfg,
                reruns,
                backed_off_merges,
                backoff_ends,
                starts_nothing,
                resumes,
                integrating=integrating,
                memo=stack_memo,
                dry_run=dry_run,
                skip=stack_held,
                eval_set_unread=eval_set_unread_of(upstream(), eval_set),
                threads=threads,
                reads=reads,
                conflicts_memo=None if starts_nothing or dry_run else conflict_round,
                conflicting=conflicting,
                judged=judged,
                pulls=pulls,
                drawing=drawing_carry,
                conflict_lanes=lane_round,
                snapshot=snapshot,
                collector=batch.collector,
            )
            _spend_lane_budget(ports, lane_round, spent_notices, now)
        if _asked(stop):
            return cut()
        # Outside the `if` above: a stored batch is judged though no task awaits a merge.
        batch.decide(running, product, upstream, starts_nothing)
        for number in reruns:
            blocker_reports.append(rules.BlockerReport())
            # A fresh run is a launch of an issue that already has a document: the launch
            # calendar is what keeps a child that never registered from restarting every round.
            attempt = registry.launch_attempts(product, number)
            launches.append(
                rules.LaunchCandidate(
                    number,
                    False,
                    attempt.since if attempt is not None else None,
                    attempt.prior if attempt is not None else 0,
                    len(rules.LAUNCH_SCHEDULE),
                )
            )
        # GH-403: after every other gatherer, so an issue they already act on is left out; a held
        # round starts nothing, and asking the tracker for its comments would be for nothing.
        orphans: dict[int, int] = {}
        orphan_lines: list[str] = []
        if not starts_nothing:
            acting = {
                *retakes,
                *crash_retakes,
                *(r.issue for r in resumes),
                *merges,
                *backed_off_merges,
                *(c.issue for c in lands),
                *reruns,
            }
            orphans, orphan_lines = gather_orphans(
                cfg,
                ports,
                lock,
                queued,
                busy,
                acting,
                now,
                upstream,
                blocker_reports,
                blockers_by_issue,
                spent_notices,
                reported,
                open_view,
                reads=reads,
                served=served,
            )
            ranks.update({n: rules.closeness(raw) for n in orphans if (raw := queued[n])})
        if _asked(stop):
            return cut()
        cache_notes = _save_issue_cache(ports, served, loaded_entries, queued_all)
        # After `acting`, so a held issue is no orphan.
        merges, lands, held_lines = _past_batch_holds(batch.holds, merges, lands, lane_round)
        merge_lines += held_lines
        tasks_root = (cfg.product_dir / document.TASKS_SUBDIR).resolve()
        own_key = rules.root_key(str(tasks_root))
        # GH-500: the exempt queue. The records of tasks a fact closed go first; every candidate
        # is noted the first time it is seen; this product yields to an older wait of another root.
        exempt_records = registry.exempt_attempts(product)
        _sweep_exempt_attempts(ports, registry, product, exempt_records)
        for candidate in _exempt_candidates(product, own_key, merges, lands, exempt_records):
            if candidate.first_seen is None:
                registry.record_exempt_seen(product, candidate.issue, candidate.kind, now)
                exempt_records[(candidate.issue, candidate.kind)] = exempt_queue.ExemptAttempt(
                    now, candidate.last_attempt
                )
        exempt_head = next(
            iter(
                exempt_queue.ordered(
                    _exempt_candidates(product, own_key, merges, lands, exempt_records)
                )
            ),
            None,
        )
        exempt_waits, exempt_wait_notes = registry.exempt_waits(now)
        exempt_others = [w for w in exempt_waits if w.root_key != own_key]
        waits, wait_notes = registry.land_waits(now)
        # A product never holds itself: only another root's fresh record holds this round.
        others = [w for w in waits if w.root_key != own_key]
        others_landing = bool(others)
        previous = next((w.since for w in waits if w.root_key == own_key), None)
        notes = [
            *dry_skipped,
            *experiment_notes,
            *cache_notes,
            *([refs_note] if refs_note else []),
            *spend_notes,
            *wait_notes,
            *exempt_wait_notes,
            *(f"agentic: poll: {note}" for note in run_limit.notes),
            *_upstream_notes(upstream.cache_info().currsize > 0, upstream),
        ]
        plan_yielded = exempt_queue.behind(
            exempt_queue.rank(exempt_head) if exempt_head else None,
            exempt_others,
            exempt_queue.EXEMPT_SLOTS_MAX - machine_exempt,
        )
        footprints: footprint.Admission | None = None
        if round_footprints is not None:
            footprints, cause = footprint_round.assemble(
                round_footprints,
                busy,
                _holder_facts(
                    ports,
                    round_footprints,
                    busy,
                    judged,
                    pauses,
                    None if starts_nothing or dry_run or refs_note else _labels_of(open_refs),
                ),
                _stack_parents(queued, stack_hints),
                round_footprints.stack.docs_globs if round_footprints.stack is not None else (),
            )
            notes += _footprint_notes(
                round_footprints, cause is footprint_round.FootprintCause.ADMISSION_REFUSED
            )
        plan = rules.poll_plan(
            closes=closes,
            resumes=resumes,
            launches=launches,
            available_slots=available,
            now=now,
            retakes=retakes,
            crash_retakes=sorted(crash_retakes),
            merges=merges,
            backed_off_merges=backed_off_merges,
            lands=lands,
            live_exempt=own_exempt,
            pace=pace,
            land_slots=max(run_limit.limit + rules.LAND_HEADROOM - live, 0),
            closeness=ranks,
            others_landing=others_landing,
            earlier_land_wait=rules.land_queued_behind(previous, own_key, others),
            held=held,
            orphan_retakes=sorted(orphans),
            spent_retakes=sorted(spent_notices),
            exempt_attempts=exempt_records,
            exempt_yield=plan_yielded,
            dependents=dependents,
            held_issues=held_issues,
            holds_unread=holds_unread,
            footprints=footprints,
            conflict_lanes=conflict_lane_round.issues(
                [c for c in lane_round.candidates if c.retake],
                [c for c in lane_round.candidates if not c.retake],
            ),
        )
        # GH-899: the last word on a held child, whatever a gatherer said: no action on its issue.
        plan = replace(plan, actions=[a for a in plan.actions if a.issue not in stack_held])
        plan = _assign_arms(plan, declaration, arm_counts, frozenset(reruns))
        # GH-500: the head of this product's queue is published only while it could start. A
        # round that starts it, or that has no such head, removes the record: the child that
        # runs is the claim, and a record of the old `since` would hold the others for nothing.
        started = {(a.issue, a.kind) for a in plan.actions}
        could_start = exempt_head is not None and exempt_queue.startable(
            exempt_head,
            backed_off=exempt_head.kind == "merge" and exempt_head.issue in backed_off_merges,
            held=starts_nothing,
            own_live_exempt=own_exempt > 0,
        )
        if _asked(stop):
            return cut()
        registry.publish_exempt_wait(
            tasks_root,
            product,
            exempt_head
            if could_start and exempt_head and (exempt_head.issue, exempt_head.kind) not in started
            else None,
            now,
        )
        starting = next((a for a in plan.actions if a.kind in ("merge", "land")), None)
        starvation = _starvation_lines(
            plan,
            registry,
            product,
            exempt_records,
            now,
            lambda: _exempt_holder(
                own_holders,
                exempt_queue.ahead(exempt_queue.rank(exempt_head), exempt_others)
                if exempt_head and plan_yielded
                else [],
                exempt_holders if plan_yielded else (),
                f"product {product} task {ports.inbox.task_id(starting.issue)} kind {starting.kind}"
                if starting
                else None,
            ),
            backoff_ends,
        )
        # Right after the decision and before `execute`, so no exit path leaves the previous
        # round's record in place: a round with no waiting land removes it.
        waiting_lands = sorted(d.issue for d in plan.deferred if rules.holds_launches(d))
        registry.publish_land_wait(
            tasks_root,
            product,
            waiting_lands,
            rules.land_wait_since(previous, bool(waiting_lands), now),
            now,
        )
        if conflict_carry is not None and conflict_round is not None:
            conflict_carry.memo = _record_conflicts(
                ports,
                conflict_round,
                upstream().sha if upstream.cache_info().currsize > 0 else None,
                lock,
                busy,
                frozenset(ports.inbox.task_id(a.issue) for a in plan.actions),
                held=starts_nothing,
                dry_run=dry_run,
                now=now,
                out=notes,
            )
        lines = (
            [f"would {a.kind} issue {a.issue}" for a in plan.actions]
            if dry_run
            else execute(
                plan.actions,
                cfg,
                ports,
                registry,
                launcher,
                now,
                argv0,
                register_timeout_s,
                sleep,
                {
                    **{c.issue: c.kind for c in lands},
                    **{c.number: c.kind for c in lane_round.candidates},
                },
                crash_retakes,
                frozenset(reruns),
                orphans,
                spent_notices,
                format_rules,
                stack_hints,
                stop=stop,
            )
        )
        # A deferred launch says why it waits in a line of its own (GH-836), after the others.
        # GH-839: a held one first, by its reason and before its kind: the one `held_line`.
        held_deferred = [d for d in plan.deferred if d.reason == "held"]
        other_deferred = [d for d in plan.deferred if d.reason != "held"]
        deferral_lines = [
            deferred_line(d) for d in other_deferred if d.kind not in ("orphan", "launch")
        ]
        deferral_lines += [_launch_waiting_line(d) for d in other_deferred if d.kind == "launch"]
        # GH-1335: after the plan, the lanes it slotted say so and the rest their waiting line.
        deferral_lines += conflict_lane_round.lines(
            lane_round.candidates,
            {a.issue for a in plan.actions if a.kind == "land" and a.lane},
            plan.conflict_lane_slots,
            lane_round.head if lane_round.head is not None else 0,
        )
        deferral_lines += [held_line(d) for d in held_deferred]
        deferral_lines += starvation
        orphan_lines += [
            rules.orphaned_line(d.issue, "no_slot") for d in other_deferred if d.kind == "orphan"
        ]
        reported |= {d.issue for d in plan.deferred if d.kind == "orphan"}
        reported |= {d.issue for d in held_deferred}
        # such a round starts nothing and its hold lines say why
        if not starts_nothing and not _asked(stop):
            orphan_lines += unaccounted_lines(
                ports,
                lock,
                queued_all,
                busy,
                {a.issue for a in plan.actions},
                reported,
                seen,
                blockers_by_issue,
            )
    # GH-824: after `execute`, so one slow removal never delays this round's launches or merges;
    # outside the exclusive section, since it takes no slot and starts no child. GH-865: a round
    # held with the product volume sweeps too, since closed worktrees are what fills that volume.
    if sweep_carry is not None and not dry_run and not _asked(stop):
        if not held or rules.sweeps_when_held(held):
            sweep_lines, sweep_carry.memory = worktree_sweep.sweep(
                ports,
                lock,
                sweep_carry.memory,
                time.monotonic,
                busy=worktree_sweep.busy_tasks(ports, registry, [a.issue for a in plan.actions]),
            )
            notes += sweep_lines
        elif not sweep_carry.held_said:
            sweep_carry.held_said = True
            notes.append(WORKTREES_HELD_LINE)
    # GH-1296: the heal of the product checkout's git objects, after `execute`, outside the
    # exclusive section and never in a dry round; the failure it observes is this round's reads.
    if heal_carry is not None and not dry_run and not _asked(stop):
        if heal_carry.due:
            _heal_checkout(ports, heal_carry)
        heal_carry.observe(
            round_failed(
                next((read for read in read_upstreams if read.fetch_failed), None),
                origin_failed=parent_memo.origin_failed,
                memo=stack_memo,
            )
        )
    # GH-375: the board mirror, outside the exclusive section (it takes no slot and a Project
    # call may be slow). Its notes go with the others, so `nothing to do` is unaffected.
    if not dry_run and not _asked(stop):
        notes += board_sync.mirror(
            ports,
            now,
            live_issues=_live_issues(ports, registry, plan.actions),
            blockers=blockers_by_issue,
            stack_pauses=_stack_pauses(stack_view),
            conflicting=frozenset(conflicting),
        )
        if notify_carry is not None and not _asked(stop):
            notes += notify.poll_round(ports, now, notify_carry)
    # Outside the registry's exclusive section: reflecting takes no slot of the cap and
    # touches no task.
    # A held round starts no child at all, and the reflect child is one.
    if not held and not dry_run and not _asked(stop):
        lines += reflect_lines(cfg, ports, launcher, argv0)
    if round_footprints is not None and round_footprints.seen_keys is not None:
        carry.prune(round_footprints.seen_keys)
    lines = [*swept, *hold_lines, *human_lines, *merge_lines, *lines, *deferral_lines]
    blocked = rules.queue_blocked_line(blocker_reports)
    if lines:
        return RoundResult([*notes, *lines, *orphan_lines], limited)
    if orphan_lines:  # GH-403: never `nothing to do` beside an orphan; the blocked queue stays
        return RoundResult([*notes, *orphan_lines, *([blocked] if blocked else [])], limited)
    return RoundResult([*notes, blocked or "agentic: poll: nothing to do this round"], limited)


def _save_issue_cache(
    ports: Ports,
    served: ServedRound | None,
    loaded: Mapping[int, issue_cache.IssueCacheEntry],
    queued: Collection[int],
) -> list[str]:
    """The round's end for the issue-read cache (GH-1279): the entries the round left, pruned to
    the issues still in the queue (the only ones that carry a stamp, so the queued blockers read
    are among them), saved only when they differ from what was loaded. A failed save is one line
    and never the round's end; a round that built no decorator (dry, held, no cache) saves
    nothing."""
    if ports.issue_cache is None or served is None:
        return []
    kept = issue_cache.pruned(served.states.entries, set(queued))
    if kept == dict(loaded):
        return []
    try:
        ports.issue_cache.save(kept)
    except OSError as failed:
        return [f"agentic: poll: issue cache not saved ({type(failed).__name__})"]
    return []
