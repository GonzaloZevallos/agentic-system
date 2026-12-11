"""The product's GitHub CI as the merge gate (GH-216, ADR-0045 amendment): the one place
the CI verdict lives. Pure: it reads the structured enum fields `gh` reports and never a
stderr or a prose; the adapters fetch, the application decides what to do with the answer."""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

# The module, not the name: `rules` imports this one too, and reads it at call time.
from . import rules
from .instant import parse_instant
from .presubmit import FAILED_IDS_MAX, ID_FORBIDDEN

# Defined in `task` (the record that holds it is there); re-exported as the full tier's cause.
from .task import CiCause as CiCause
from .task import CiGhostDispatch, CiJobTiming, FlakeGate, FlakeRecord
from .task import CiTiming as CiTiming
from .task import FallbackCause as FallbackCause
from .task import JobLogCause as JobLogCause

# How long a pending, missing or unreadable CI is waited for before the merge gate refuses.
# A declared value, not a measured one: nobody has measured a product's CI duration yet.
CI_WAIT_MAX_S = 3600

Containment = Literal["yes", "no", "unknown"]

_GREEN = frozenset({"SUCCESS", "NEUTRAL"})
# A conclusion that says the check has not decided yet: the `StatusContext` states that
# are not final, whatever `status` says.
_UNDECIDED = frozenset({"PENDING", "EXPECTED"})


# Where a dispatched job failed (GH-504): before the suite (`setup`, `checkout`) CI is not usable
# and the Developer's code was never run; `suite` is a real red.
FailedStage = Literal["setup", "checkout", "suite"]

_SETUP_STEP = "Set up job"
_CHECKOUT_STEP_PREFIX = "Run actions/checkout@"


def failed_stage(step_name: str) -> FailedStage:
    """The stage a failed step belongs to (GH-504): exactly `Set up job` is `setup`; a name that
    starts with `Run actions/checkout@` (any version) is `checkout`; every other name is `suite`,
    a `Post Run actions/checkout@...` or a step that merely mentions checkout included."""
    if step_name == _SETUP_STEP:
        return "setup"
    if step_name.startswith(_CHECKOUT_STEP_PREFIX):
        return "checkout"
    return "suite"


@dataclass(frozen=True)
class CiCheck:
    """One check run, or one commit status, as GraphQL reports it. `status` and
    `conclusion` hold the raw enum values. A `StatusContext` maps `context` to `name`,
    `state` to `conclusion` and `targetUrl` to `link`, with `status` `COMPLETED` or
    `PENDING`. `failed_step` is the raw name of a dispatched job's first failing step (GH-504,
    GH-610); its `None` default keeps the GraphQL path and every existing constructor
    unchanged, and `None` is also what a job with no readable failing step carries: it reads
    red. `failed_stage` is where that step sits, derived from it by `failed_stage()`."""

    name: str
    status: str
    conclusion: str | None
    link: str
    failed_step: str | None = None
    # GitHub's own instants (ISO-8601 UTC) of a check run or a dispatched job; `None` for a
    # commit status, which carries none, and for a value GitHub did not give (GH-467).
    started_at: str | None = None
    completed_at: str | None = None

    @property
    def failed_stage(self) -> FailedStage | None:
        """Where `failed_step` sits (GH-504); `None` without a failing step."""
        return None if self.failed_step is None else failed_stage(self.failed_step)


_RUN_SEGMENT = re.compile(r"/actions/runs/(\d+)(?=[/?#]|$)")


def run_id_of_link(link: str) -> str | None:
    """The workflow run id in a check run's `detailsUrl` (the `/actions/runs/<id>` segment), or
    `None` when the link has none or it is not all digits: a commit status of another system,
    an empty link, a malformed url (GH-463). The merge gate stores it to rerun that run."""
    found = _RUN_SEGMENT.search(link)
    return found.group(1) if found else None


@dataclass(frozen=True)
class CiReport:
    """What one read of a commit's CI says. `head_sha` is the commit the checks belong
    to, read in the same query as `checks`. `base_ref`, `base_sha` and `opened_at` (an ISO
    UTC string) are None for a branch's report, which has no pull request. `runs_completed` is
    True only when the source says every workflow run of the commit is completed (the tracker
    adapter's check-suite read, the dispatched-run builder from `run.status`); None is "not
    known", and is always a wait (GH-485). `cancelled_runs` holds the run ids whose check suite
    concluded `CANCELLED` and `running_runs` those whose suite is not `COMPLETED` (GH-539); both
    empty when the source does not say, which keeps every verdict as it was. `queued_empty_runs`
    holds the Actions run ids whose check suite is `QUEUED` with zero check runs (GH-601); only
    `Tracker.watched_branch_ci` fills it, every other read leaves it empty."""

    head_sha: str
    base_ref: str | None
    base_sha: str | None
    opened_at: str | None
    checks: tuple[CiCheck, ...]
    runs_completed: bool | None = None
    cancelled_runs: frozenset[str] = frozenset()
    running_runs: frozenset[str] = frozenset()
    queued_empty_runs: frozenset[str] = frozenset()


@dataclass(frozen=True)
class CiUnreadable:
    """The CI could not be read, which is not the same as a report that lacks a check:
    `gh` is missing or failed (`gh_unavailable`), or answered something this code cannot
    read (`gh_unreadable`). A workflow dispatch `gh` refused is `dispatch_refused` (GH-462).

    `detail` is what `gh` said, for the escalation and refusal text only (GH-1151): never a span
    attribute, a metric label or part of `cause`, and out of equality, so no verdict, rule or route
    may read it. It is filled only by `of`, through `_quotable`, because the text goes to a comment
    in a public repository."""

    cause: Literal["gh_unavailable", "gh_unreadable", "dispatch_refused"]
    detail: str = field(default="", compare=False)

    @classmethod
    def of(
        cls, cause: Literal["gh_unavailable", "gh_unreadable", "dispatch_refused"], raw: str
    ) -> CiUnreadable:
        """An unreadable CI quoting `raw` through `_quotable`: the one way to fill `detail`."""
        return cls(cause, _quotable(raw))


_DETAIL_MAX = 200
_REDACTED = "[redacted]"
# A GitHub token in any of its forms, then the credentials of a URL (`://user:pass@`).
_TOKENS = re.compile(r"gh[pousr]_[A-Za-z0-9]+|github_pat_[A-Za-z0-9_]+")
_URL_CREDENTIALS = re.compile(r"(?<=://)[^/\s@:]*:[^/\s@]*(?=@)")
_COMMENT_MARKERS = ("`", "<!--", "-->", "{{")


def _quotable(raw: str) -> str:
    """`raw` made safe to quote in a comment: control characters (newlines included), backticks
    and the `<!--`, `-->`, `{{` markers dropped (repeated until none is left, so one cannot be
    rebuilt from what surrounds another), tokens and URL credentials replaced by `[redacted]`
    before the cut to 200 characters, so a token the cut would split is never left in part."""
    text = "".join(char for char in raw if unicodedata.category(char) != "Cc")
    previous = None
    while previous != text:
        previous = text
        for marker in _COMMENT_MARKERS:
            text = text.replace(marker, "")
    text = _URL_CREDENTIALS.sub(_REDACTED, _TOKENS.sub(_REDACTED, text))
    return text.strip()[:_DETAIL_MAX]


@dataclass(frozen=True)
class JobLog:
    """What one read of a red job's log gave (GH-449). `cause` is the closed answer: `read`
    (`text` holds the log, at most the byte cap), `unreadable` (the tool or its answer
    failed), `empty`, `other_head` (the job belongs to another commit than the one being
    judged: nothing was downloaded) or `timed_out`. `bytes` is what `text` holds in bytes;
    `truncated_bytes` what was left unread past the cap and not retained. Never persisted: the
    text goes to one prompt and nowhere else (invariant 4 of the plan)."""

    job: str
    link: str
    text: str
    bytes: int
    cause: JobLogCause
    truncated_bytes: int


# `<job>\t<step>\t<timestamp> <text>` is how `gh run view --log-failed` prints a line, with a
# byte order mark before the first timestamp (GH-449). Moved here unchanged from `landing`: the
# one copy, shared by the excerpt and the header reader.
LOG_PREFIX = re.compile(
    r"^(?:(?P<job>[^\t]*)\t(?P<step>[^\t]*)\t)?\ufeff?"
    r"(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z ?)?"
)


@dataclass(frozen=True)
class CiVerdict:
    """`failing` is the red runs of the declared checks, in declared order; `missing` the
    declared names the report never mentions; `cancelled` the red runs of a cancelled
    workflow run (`cancelled_run`) of the declared names that have nothing
    else to say: those names are pending, never failing (GH-539). `red` maps each declared name
    that has a red run to those runs (declared order, report order inside): what a finding or
    record that names a check by its identity uses (GH-535), `red_names` its names. Derived from
    `failing`, so it is left out of equality and its `()` default keeps every constructor that
    predates it. `hung` (GH-1416) holds the hung checks (`hung`) that made a declared name red,
    each already in `failing`; derived too, so out of equality."""

    state: Literal["green", "red", "pending"]
    failing: tuple[CiCheck, ...]
    missing: tuple[str, ...]
    cancelled: tuple[CiCheck, ...] = ()
    red: tuple[tuple[str, tuple[CiCheck, ...]], ...] = field(default=(), compare=False)
    hung: tuple[CiCheck, ...] = field(default=(), compare=False)

    @property
    def red_names(self) -> tuple[str, ...]:
        """The declared names that are red, in declared order."""
        return tuple(name for name, _ in self.red)


def _pending(check: CiCheck) -> bool:
    return check.status != "COMPLETED" or check.conclusion in _UNDECIDED


def _green(check: CiCheck) -> bool:
    return check.conclusion in _GREEN


def _is_exact(name: str, check_name: str) -> bool:
    return check_name == name


def _is_expansion(name: str, check_name: str) -> bool:
    if re.fullmatch(re.escape(name) + r" \(.+\)", check_name) is not None:
        return True
    opening = name + " ("
    if not check_name.startswith(opening):
        return False
    tail = check_name[len(opening) :]
    return tail.endswith(("...", "…")) and ")" not in tail


def matches(name: str, check_name: str) -> bool:
    """Whether a check run called `check_name` can belong to the declared `name` (GH-535): the
    one comparison of a declared CI name with a run's name. True for the exact name, or for a
    matrix expansion `<name> (<values>)` (a space, a parenthesis, at least one character, the
    closing parenthesis, nothing after it), or (GH-556) for the one GitHub truncated:
    `<name> (<values>...` (or ending in `…`), no closing parenthesis anywhere after the opening
    one. Known limit: a truncated value list that itself holds a `)` (`pytest (a (b), c...`) is
    rejected on purpose. Never a bare prefix (`e2e` is not `e2e-shard (1)` nor
    `e2e-shard (1...`), never case-folded, the name never a pattern. A pairwise answer: when
    several declared names compete for the same runs, `runs_of` decides."""
    return _is_exact(name, check_name) or _is_expansion(name, check_name)


def _claims(checks: Sequence[CiCheck], declared: Iterable[str]) -> dict[str, list[int]]:
    names = tuple(dict.fromkeys(declared))
    claimed: dict[str, list[int]] = {name: [] for name in names}
    taken: set[int] = set()
    for name in names:
        for index, check in enumerate(checks):
            if _is_exact(name, check.name):
                claimed[name].append(index)
                taken.add(index)
    for name in names:
        if claimed[name]:
            continue
        for index, check in enumerate(checks):
            if index not in taken and _is_expansion(name, check.name):
                claimed[name].append(index)
                taken.add(index)
    return claimed


def runs_of(checks: Iterable[CiCheck], declared: Iterable[str]) -> dict[str, tuple[CiCheck, ...]]:
    """The runs each declared name claims, a key per name (deduplicated, declared order), the
    runs in report order (GH-535). The whole declared set is resolved at once, by these rules:

    - an exact claim (`check.name == name`) comes first and leaves the pool before any
      expansion is looked at; a name with an exact run counts only its exact runs, so a red
      `check (3.12)` beside a green `check` does not touch `check`;
    - over what is left, a name with no exact run claims `<name> (<values>)` (see `matches`),
      also when GitHub truncated it to `<name> (<values>...` with no closing parenthesis
      (GH-556; a truncated list holding a `)` is rejected on purpose); never a bare prefix;
    - a run belongs to at most one name: where two names could claim it the earlier declared
      one does. A non-matrix job named `checks (fast)` is therefore `checks`' expansion when
      no exact `checks` run exists and `checks (fast)` is not itself declared; declared beside
      `checks`, it is that name's own exact run and `checks` is left with nothing;
    - a matrix with an `if:` per expansion would read as skipped as soon as one shard is
      skipped (`dispatch_verdict`); no product has one today (apostrophe's
      `.github/workflows/ci.yml` has only a job-level `if: needs.changes.outputs.pytest ==
      'true'` at l.108 and `... e2e == 'true'` at l.199, and `matrix.*` appears only in steps
      and artifacts, l.124-129 and 224-229), and changing that rule is a separate decision."""
    pool = tuple(checks)
    return {
        name: tuple(pool[index] for index in indexes)
        for name, indexes in _claims(pool, declared).items()
    }


def _expanded_only(name: str, runs: Sequence[CiCheck]) -> bool:
    """Whether `runs` reached `name` only through matrix expansion: none of them is exact."""
    return bool(runs) and not any(_is_exact(name, check.name) for check in runs)


def _incomplete(report: CiReport, name: str, runs: Sequence[CiCheck]) -> bool:
    """A name resolved only through expansion is never decided while the report cannot say
    every workflow run is done (`runs_completed` not `True`): a matrix still being expanded
    shows only the shards created so far (GH-535)."""
    return report.runs_completed is not True and _expanded_only(name, runs)


def _is_red(check: CiCheck) -> bool:
    return not _pending(check) and not _green(check)


def _order_key(check: CiCheck) -> datetime | None:
    """When a check run began (`started_at`), else when it ended (`completed_at`); `None` when
    GitHub gave neither or it cannot be read (an instant with no offset is unreadable, ADR-0111)."""
    return parse_instant(check.started_at) or parse_instant(check.completed_at)


def _latest_of(name_runs: Sequence[CiCheck]) -> list[CiCheck]:
    """The runs of one full name that nothing newer replaces (GH-606). A run whose id cannot be
    read cannot be ordered and is kept; of the readable ones only those with the greatest run id
    (an integer) stay, and among several with that same id (a rerun) only those with the latest
    instant; a run with no instant to compare is kept."""
    readable = [(int(found), check) for check in name_runs if (found := run_id_of_link(check.link))]
    newest = max((found for found, _ in readable), default=None)
    same_run = [check for found, check in readable if found == newest]
    instants = [instant for check in same_run if (instant := _order_key(check)) is not None]
    latest = max(instants, default=None)
    kept = {
        id(check)
        for check in same_run
        if latest is None or (instant := _order_key(check)) is None or instant == latest
    }
    kept.update(id(check) for check in name_runs if run_id_of_link(check.link) is None)
    return [check for check in name_runs if id(check) in kept]


def current_runs(report: CiReport) -> tuple[CiCheck, ...]:
    """The latest run of each full check name on the head (GH-606, the owner's rule): the one
    place that decides which check runs are still current, in report order. The key is
    `check.name` as GitHub reported it, a matrix expansion or the truncated form included, never
    the declared name. A run of `report.cancelled_runs` is never a candidate, so it never
    displaces an earlier decided one; a name that has nothing but such runs keeps them. Of the
    candidates the greatest run id wins (compared as an integer, which GitHub assigns in growing
    order); with the same run id, the later `started_at`, else `completed_at`. What cannot be
    ordered (an unreadable run id, equal or missing instants) is all kept: it is the verdict
    without the rule, never a guess. Whatever the older run's conclusion, a superseded run
    decides nothing."""
    by_name: dict[str, list[CiCheck]] = {}
    for check in report.checks:
        by_name.setdefault(check.name, []).append(check)
    kept: set[int] = set()
    for name_runs in by_name.values():
        candidates = [
            check for check in name_runs if run_id_of_link(check.link) not in report.cancelled_runs
        ]
        kept.update(id(check) for check in (_latest_of(candidates) if candidates else name_runs))
    return tuple(check for check in report.checks if id(check) in kept)


# GitHub cancels a job at its `timeout-minutes` to the second; a minute of slack covers rounding.
HUNG_SLACK_S = 60
# A fail-fast cancel lands seconds after the red that caused it, while a hang lasts minutes.
SIBLING_CANCEL_S = 120
# Above any clock skew between this machine and GitHub, so a job still running is not read early.
HUNG_MARGIN_S = 300


def limit_of(name: str, limits: Mapping[str, int | None]) -> int | None:
    """The `timeout-minutes` limit, in seconds, of the check run called `name` (GH-1416): the
    only limit lookup. An exact key wins, even when its value is `None` (no fallback then);
    otherwise the single key `matches` finds for a matrix expansion; two or more matches, or
    none, give `None`: an ambiguous limit is an unknown one."""
    if name in limits:
        return limits[name]
    found = [limit for key, limit in limits.items() if matches(key, name)]
    return found[0] if len(found) == 1 else None


def hung(
    check: CiCheck, limit_s: int | None, now: datetime | None, siblings: Iterable[CiCheck]
) -> bool:
    """Whether `check` is a hung job (GH-1416): the only decision of what counts as hung; nothing
    else recomputes it. `limit_s` is its `timeout-minutes` in seconds, counted from the start of
    the job. True in one of two cases:

    - (a) it is `CANCELLED`, it ran for at least `limit_s - HUNG_SLACK_S` (GitHub cancelled it at
      its limit) and no other red check of the same run (`run_id_of_link`) in `siblings` completed
      in `[completed_at - SIBLING_CANCEL_S, completed_at)`: that would be a fail-fast cancel. Ties
      at the same instant do not exclude each other;
    - (b) it is `IN_PROGRESS` and `now - started_at >= limit_s + HUNG_MARGIN_S`.

    False for an unknown or non-positive limit, an instant that cannot be read, and, in case (b),
    a `now` that is missing or naive: nothing is guessed."""
    if limit_s is None or limit_s <= 0:
        return False
    started = parse_instant(check.started_at)
    if started is None:
        return False
    if check.conclusion == "CANCELLED":
        completed = parse_instant(check.completed_at)
        if completed is None or (completed - started).total_seconds() < limit_s - HUNG_SLACK_S:
            return False
        run_id = run_id_of_link(check.link)
        if run_id is None:
            return True
        window = completed - timedelta(seconds=SIBLING_CANCEL_S)
        return not any(
            other is not check
            and _is_red(other)
            and run_id_of_link(other.link) == run_id
            and (done := parse_instant(other.completed_at)) is not None
            and window <= done < completed
            for other in siblings
        )
    if check.status == "IN_PROGRESS":
        if now is None or now.tzinfo is None:
            return False
        return (now - started).total_seconds() >= limit_s + HUNG_MARGIN_S
    return False


def _hung_checks(
    current: Sequence[CiCheck], limits: Mapping[str, int | None] | None, now: datetime | None
) -> tuple[CiCheck, ...]:
    """The checks of `current` that `hung` holds for: the one place it is asked over a report."""
    if not limits:
        return ()
    return tuple(
        check for check in current if hung(check, limit_of(check.name, limits), now, current)
    )


def _tied_names(claimed: Mapping[str, tuple[CiCheck, ...]], check: CiCheck) -> tuple[str, ...]:
    """The declared names a hung `check` that none of them claims can make red (GH-1416): those
    that claim, in the same readable run, a check that is not green. A name whose claimed checks
    in that run are all green is never reddened by it."""
    run_id = run_id_of_link(check.link)
    if run_id is None:
        return ()
    return tuple(
        name
        for name, runs in claimed.items()
        if any(run_id_of_link(run.link) == run_id and run.conclusion not in _GREEN for run in runs)
    )


def hung_deadline_ahead(
    report: CiReport,
    limits: Mapping[str, int | None],
    now: datetime | None,
    declared: Iterable[str],
) -> bool:
    """Whether a check that `declared` makes count can still become hung (GH-1416, case (b)): a
    current `IN_PROGRESS` check, one a declared name claims or one tied to a declared name (see
    `ci_state`), with a readable `started_at` and a known limit (`limit_of`), whose
    `started_at + limit + HUNG_MARGIN_S` is after `now`. False for a `now` that is missing or
    naive. Part 2 must not let `timeout_s` cut the wait short while this is True: the hang is
    only decided once that deadline passes. `declared` is a fourth argument the brief's
    three-argument form could not do without: only it says which checks count."""
    if now is None or now.tzinfo is None:
        return False
    current = current_runs(report)
    claimed = runs_of(current, declared)
    claimed_ids = {id(check) for runs in claimed.values() for check in runs}
    for check in current:
        if check.status != "IN_PROGRESS":
            continue
        if id(check) not in claimed_ids and not _tied_names(claimed, check):
            continue
        limit = limit_of(check.name, limits)
        started = parse_instant(check.started_at)
        if limit is None or limit <= 0 or started is None:
            continue
        if started + timedelta(seconds=limit + HUNG_MARGIN_S) > now:
            return True
    return False


def cancelled_run(report: CiReport, check: CiCheck, hung_checks: Iterable[CiCheck] = ()) -> bool:
    """Whether `check`, a red one, belongs to a workflow run that was cancelled and so says
    nothing about the code (GH-539): its run id (`run_id_of_link`) is in `report.cancelled_runs`.
    A check that is green or pending, or whose run id cannot be read, is never discarded. That a
    newer run supersedes an older one is `current_runs`'s, not this function's (GH-606).
    Given the `hung_checks` of the report (GH-1416), a red check stops being discarded when one
    of them has a readable run id that is the same one: that run was not cancelled for weather,
    one of its jobs hung."""
    if not _is_red(check):
        return False
    run_id = run_id_of_link(check.link)
    if run_id is None or run_id not in report.cancelled_runs:
        return False
    return not any(run_id_of_link(found.link) == run_id for found in hung_checks)


def rerun_restarted(read: CiReport | CiUnreadable, run_id: str) -> bool:
    """Whether `read` shows the run `run_id`, the one rerun for a cancelled head (GH-539), outside
    `COMPLETED`: the rerun took hold. Only a `CiReport` can show it, from `running_runs`."""
    return isinstance(read, CiReport) and run_id in read.running_runs


NameState = Literal["green", "red", "pending", "cancelled"]


@dataclass(frozen=True)
class _Judged:
    """What the CI says about one declared name: its `state`, the current `runs` it claims, the
    `red` ones that count, the `dropped` ones `cancelled_run` discards and the `hung` ones among
    `red` (GH-1416)."""

    state: NameState
    runs: tuple[CiCheck, ...]
    red: tuple[CiCheck, ...]
    dropped: tuple[CiCheck, ...]
    hung: tuple[CiCheck, ...] = ()


def _judge(
    report: CiReport,
    name: str,
    runs: tuple[CiCheck, ...],
    hung_checks: tuple[CiCheck, ...] = (),
    tied: tuple[CiCheck, ...] = (),
    current: tuple[CiCheck, ...] = (),
) -> _Judged:
    """`hung_checks` are all the hung checks of the report, `tied` those that are not claimed by
    any declared name but redden this one (see `_tied_names`), `current` the report's current
    runs, whose order the red runs keep."""
    if not runs:
        return _Judged("pending", runs, (), ())
    hung_ids = {id(check) for check in hung_checks}
    dropped = tuple(
        check
        for check in runs
        if id(check) not in hung_ids and cancelled_run(report, check, hung_checks)
    )
    red = tuple(
        check
        for check in runs
        if id(check) in hung_ids or (_is_red(check) and check not in dropped)
    )
    if tied:
        wanted = {id(check) for check in (*red, *tied)}
        red = tuple(check for check in current if id(check) in wanted)
    state: NameState
    if red:
        state = "red"
    elif any(_pending(check) for check in runs) or _incomplete(report, name, runs):
        state = "pending"
    elif dropped and not any(_green(check) for check in runs):
        state = "cancelled"
    else:
        state = "green"
    return _Judged(
        state, runs, red, dropped, tuple(check for check in red if id(check) in hung_ids)
    )


def _judged(
    report: CiReport,
    declared: Iterable[str],
    limits: Mapping[str, int | None] | None = None,
    now: datetime | None = None,
) -> dict[str, _Judged]:
    """The one joint pass: every declared name resolved against `current_runs` at once by
    `runs_of`, never one name at a time, then judged. With `limits` (GH-1416) the hung checks are
    found once, by `hung`, and handed to every name: the ones a name claims make it red, and one
    that no name claims (undeclared) makes red the names it is tied to (`_tied_names`); an
    undeclared one tied to none changes nothing."""
    current = current_runs(report)
    claimed = runs_of(current, declared)
    hung_checks = _hung_checks(current, limits, now)
    claimed_ids = {id(check) for runs in claimed.values() for check in runs}
    unclaimed = tuple(check for check in hung_checks if id(check) not in claimed_ids)
    return {
        name: _judge(
            report,
            name,
            runs,
            hung_checks,
            tuple(check for check in unclaimed if name in _tied_names(claimed, check)),
            current,
        )
        for name, runs in claimed.items()
    }


def name_states(report: CiReport, declared: Iterable[str]) -> dict[str, NameState]:
    """The state of each declared name, a key per name (deduplicated, declared order), from the
    one pass `ci_state` is built on (GH-694): `red` for a red run `cancelled_run` does not
    discard; `pending` for a name with no run, a pending run, or one resolved only through
    expansion while `runs_completed` is not `True`; `cancelled` for a name whose only red runs
    were discarded and that has no green one; `green` otherwise. `SKIPPED` is red, as in
    `ci_state`. Limit-blind in this part (GH-1416): a hung check is not looked for; part 2 must
    thread `limits` and `now` through it."""
    return {name: found.state for name, found in _judged(report, declared).items()}


def ci_state(
    report: CiReport,
    declared: tuple[str, ...],
    *,
    limits: Mapping[str, int | None] | None = None,
    now: datetime | None = None,
) -> CiVerdict:
    """The verdict of `report` over the `declared` check names, resolved by `runs_of` over
    `current_runs` (a run a newer one of the same full name replaced never counts, GH-606): a name
    claims its exact runs, or, with none, its matrix expansions `<name> (<values>)`; a check
    nobody declared is ignored, but for the hung one tied to a declared name (GH-1416). Every
    current run of a declared name counts: any red makes the name red, else any pending makes it
    pending, else it is green. A name resolved only through
    expansion is pending, never green, while `report.runs_completed` is not `True` (a red expansion
    still makes it red). Red is every conclusion that is not green and not pending, an unknown
    one included, so a value GitHub adds later is never read as green. A declared name with no
    run is pending and listed in `missing`. The aggregate is red if any name is red, else
    pending if any is, else green. `CiVerdict.red` holds each red name's red runs. A red run that
    `cancelled_run` discards is not red: a name left with nothing else is pending and its
    discarded runs are in `cancelled` (GH-539).

    `limits` (check-run name -> `timeout-minutes` in seconds, `job_limits`) and `now` (GH-1416)
    let `hung` speak: a current check of a declared name that is hung is red, `cancelled_run` or
    pending notwithstanding, and listed in `CiVerdict.hung`. An undeclared hung check whose
    readable run id is the one of a check some declared name claims is tied: it makes red every
    declared name that claims, in that run, a check that is not green, and only those; a name
    whose claimed checks in that run are all green never is. An undeclared hung check tied to no
    name changes nothing. A hung check is never in `cancelled`, and a red check of the same
    cancelled run stops being discarded. Without `limits`, or with `{}`, the verdict is the one
    without them. `name_states`, `pending_names`, `red_checks`, `log_candidates`, `ci_findings`,
    `_first_red` and `red_names_on_base` stay limit-blind in this part: part 2 must thread
    `limits` and `now` through them."""
    failing: list[CiCheck] = []
    red_by_name: list[tuple[str, tuple[CiCheck, ...]]] = []
    missing: list[str] = []
    cancelled: list[CiCheck] = []
    hung_found: list[CiCheck] = []
    seen: set[int] = set()
    judged = _judged(report, declared, limits, now)
    for name, found in judged.items():
        if not found.runs:
            missing.append(name)
        elif found.state == "red":
            failing.extend(check for check in found.red if id(check) not in seen)
            seen.update(id(check) for check in found.red)
            hung_found.extend(check for check in found.hung if check not in hung_found)
            red_by_name.append((name, found.red))
        elif found.state == "cancelled":
            cancelled.extend(found.dropped)
    states = {found.state for found in judged.values()}
    if failing:
        state: Literal["green", "red", "pending"] = "red"
    elif states & {"pending", "cancelled"}:
        state = "pending"
    else:
        state = "green"
    return CiVerdict(
        state,
        tuple(failing),
        tuple(missing),
        tuple(cancelled),
        tuple(red_by_name),
        tuple(hung_found),
    )


CoveringState = Literal["covered", "red", "pending", "uncovered"]


def covering_state(read: CiReport | CiUnreadable | None, job: str, head: str) -> CoveringState:
    """What the CI says about the `job` that covers a deferred check at `head` (GH-453):
    `covered` when every run of `job` on `head` (by `same_commit`) is green; `red` when one is
    decided and red, `SKIPPED` aside; `pending` when one is not decided yet and none is red;
    `uncovered` when the job did not really run on this head: skipped, missing, a report of
    another commit, or one that is unreadable or absent. Only `uncovered` and `covered` end
    the wait. A separate reading from `ci_state`, which keeps `SKIPPED` red."""
    if not isinstance(read, CiReport) or not rules.same_commit(read.head_sha, head):
        return "uncovered"
    runs = runs_of(current_runs(read), (job,))[job]
    if not runs:
        return "uncovered"
    if any(check.conclusion == "SKIPPED" for check in runs):
        return "uncovered"
    if any(_is_red(check) for check in runs):
        return "red"
    if any(_pending(check) for check in runs) or _incomplete(read, job, runs):
        return "pending"
    return "covered"


def red_checks(report: CiReport) -> tuple[CiCheck, ...]:
    """Every run of `report` that is red whatever its name, in report order: decided and not
    green, with the reading of red `ci_state` has: a run `current_runs` replaced (GH-606) or
    `cancelled_run` discards (GH-539) left out. What a log is fetched for (GH-449). Limit-blind in
    this part (GH-1416): part 2 must thread `limits` and `now` through it."""
    return tuple(
        check
        for check in current_runs(report)
        if _is_red(check) and not cancelled_run(report, check)
    )


def log_candidates(report: CiReport, declared: tuple[str, ...]) -> tuple[CiCheck, ...]:
    """The runs a log is worth fetching for: `red_checks(report)` with the runs whose name is
    exactly a declared `ci:` name after all the others (the aggregate says less than the
    shards it waits on), report order inside each group. Limit-blind in this part (GH-1416), as
    `red_checks`: part 2 must thread `limits` and `now` through it."""
    red = red_checks(report)
    return (*(c for c in red if c.name not in declared), *(c for c in red if c.name in declared))


def pending_names(report: CiReport, declared: tuple[str, ...]) -> tuple[str, ...]:
    """The declared names that have a run and are still waiting on it (a name the report
    never mentions is in `CiVerdict.missing`, not here), in declared order. A name resolved only
    through matrix expansion on a report whose `runs_completed` is not `True` is waiting too. A hung
    in-progress job is still listed: it is limit-blind in this part (GH-1416), and part 2 must
    thread `limits` and `now` through it."""
    return tuple(
        name
        for name, runs in runs_of(current_runs(report), declared).items()
        if any(_pending(check) for check in runs) or _incomplete(report, name, runs)
    )


def reported_names(report: CiReport) -> tuple[str, ...]:
    """The distinct check names `report` carries, in report order: what a refusal for a
    required name that never reported shows next to the names that were missing (GH-371)."""
    return tuple(dict.fromkeys(check.name for check in report.checks))


def unreported(report: CiReport, names: tuple[str, ...], confirmed: bool) -> tuple[str, ...]:
    """The `names`, in declared order and deduplicated, that no check run of `report` carries
    (GH-485): a wrong name (a matrix job id, a job whose `name:` differs from its id), not a
    slow CI. The one place that decision is made. Only when `confirmed` (the caller saw the same
    complete answer twice) and `report.runs_completed is True`; otherwise `()`, because a
    name can still appear while a run is going. A matrix job id with expansions is carried, not
    unknown; matching is `runs_of`'s, as in `ci_state` (GH-535)."""
    if not confirmed or report.runs_completed is not True:
        return ()
    return tuple(name for name, runs in runs_of(current_runs(report), names).items() if not runs)


def unreported_text(
    unknown: tuple[str, ...], reported: tuple[str, ...], head: str, plan_only: tuple[str, ...]
) -> str:
    """The planning-defect text for `unknown` names (GH-485), the one wording the full tier, the
    merge gate and the landing share: which names, on which head, what did report, and where each
    is fixed. A plan-only name lives in the task document's `ci_required`, a stack `ci:` name in
    `.agentic/stack.yaml` on master."""
    shown = ", ".join(f"`{r}`" for r in reported) or "none"
    lines = [
        f"no check run named `{name}` on this head `{head}` "
        f"(workflow runs completed); reported: {shown}; either the name is wrong or its "
        "workflow does not run for this event."
        for name in unknown
    ]
    fixes: list[str] = []
    if owned := [name for name in unknown if name in plan_only]:
        fixes.append(
            f"Edit `ci_required` in the task document's frontmatter ({', '.join(owned)}), "
            "then `agentic resume`."
        )
    if stack := [name for name in unknown if name not in plan_only]:
        fixes.append(
            f"Change `ci:` in `.agentic/stack.yaml` on master ({', '.join(stack)}), then "
            "`agentic resume`."
        )
    return " ".join(lines) + " " + " ".join(fixes) + " Resume re-enters on the same head."


def red_on_base(head: CiReport, base: CiReport | None, names: tuple[str, ...]) -> tuple[str, ...]:
    """The `names` that fail on `head` and also fail on `base`, the base branch's latest
    report, in `names` order (GH-371). `()` without a base report: a base that was not read
    proves nothing. Red on both says only that both are red, not that it is the same failure."""
    if base is None:
        return ()
    on_head = set(ci_state(head, names).red_names)
    on_base = set(ci_state(base, names).red_names)
    return tuple(name for name in dict.fromkeys(names) if name in on_head and name in on_base)


def red_names_on_base(
    base: CiReport | CiUnreadable | None, names: tuple[str, ...], head: CiReport | None = None
) -> tuple[str, ...]:
    """The `names` that are red on the `base` branch's report, in `names` order (GH-442): the
    one comparison of its kind, over `red_on_base`. With a `head` report only the names that
    also fail there are kept (GH-371's question); without one, the names red on the base alone.
    `()` for a base that was not read or could not be: it proves nothing, red or green (see
    `base_green`). Limit-blind in this part (GH-1416): part 2 must thread `limits` and `now`
    through it."""
    if not isinstance(base, CiReport):
        return ()
    return red_on_base(head or base, base, names)


def base_green(base: CiReport | CiUnreadable | None, names: tuple[str, ...]) -> bool:
    """Whether the `base` report says every one of `names` is green (GH-442): readable, every
    name reported and decided, none red. A running or incomplete report, an unreadable one and
    no names at all are not green, so a base that cannot be judged is a wait, never a release."""
    if not isinstance(base, CiReport) or not names:
        return False
    return not red_names_on_base(base, names) and ci_state(base, names).state == "green"


def run_link(report: CiReport, name: str) -> str | None:
    """The link of the first red run claimed by the declared `name` in `report` (its status line
    when GitHub gave no link), `None` when no run of it is red."""
    red = _first_red(report, name)
    return None if red is None else _reference(red)


def ci_fresh(
    base_sha: str | None, current_master: str | None, contains: Containment | None
) -> bool | None:
    """Whether the CI ran on a base that is still master's: True when both shas are known
    and name the same commit, or when `contains` says the head already has master. False
    when `contains` is `no` or `unknown`: a containment that cannot be read counts as
    stale, never fresh. None when nothing is known yet, the poller's case."""
    if rules.same_commit(base_sha, current_master) or contains == "yes":
        return True
    if contains in ("no", "unknown"):
        return False
    return None


def ci_wait_anchor(
    pushed_head: str | None,
    pushed_at: str | None,
    pr_head: str | None,
    opened_at: str | None,
) -> str | None:
    """The instant the CI wait bound is counted from: the push time when the head pushed
    is the pull request's head, else the pull request's creation. Never a commit
    timestamp, which says when the code was written and not when CI could have started."""
    if pushed_at is not None and rules.same_commit(pushed_head, pr_head):
        return pushed_at
    return opened_at


CI_CATEGORY = "process-suite-red"

# How often the full tier reads the CI of the integrated head while it waits (GH-376).
CI_POLL_S = 30

# A conclusion of a job that never ran any code: GitHub could not start it or it was
# cancelled. Every red run of this kind reads as "CI not usable", not as a failing suite.
_NOT_STARTED = frozenset({"STARTUP_FAILURE", "CANCELLED"})
# The stages before the suite: a job that failed in one of them never ran the code under test.
_BEFORE_SUITE: frozenset[FailedStage | None] = frozenset({"setup", "checkout"})


@dataclass(frozen=True)
class FullTierVerdict:
    """What the full tier concludes from the CI of the integrated head. `failing` is the
    red runs of the declared jobs in declared order, `pending` the declared names with no
    decided run, `cause` is set only for `unreachable`. `red` is `CiVerdict.red` on the verdicts
    that carry `failing` (`red`, `not_started`, `checkout_failed`) and `()` on every other one
    (GH-535); like there, derived and out of equality, and so is `hung` (GH-1416), the hung
    checks behind a `red` that `ci.hung` decided. `cancelled` is the state of a head whose
    every declared name is decided or left only by cancelled runs, with the runs
    completed (GH-539): never red, and `cancelled` holds those runs' checks (also carried by the
    verdicts that still wait or time out on a cancellation)."""

    state: Literal["green", "red", "waiting", "timed_out", "unreachable", "cancelled"]
    failing: tuple[CiCheck, ...]
    pending: tuple[str, ...]
    cause: CiCause | None
    unknown: tuple[str, ...] = ()
    cancelled: tuple[CiCheck, ...] = ()
    red: tuple[tuple[str, tuple[CiCheck, ...]], ...] = field(default=(), compare=False)
    hung: tuple[CiCheck, ...] = field(default=(), compare=False)

    @property
    def red_names(self) -> tuple[str, ...]:
        """The declared names that are red, in declared order."""
        return tuple(name for name, _ in self.red)


def _failed(
    state: Literal["red", "unreachable"],
    verdict: CiVerdict,
    pending: tuple[str, ...],
    cause: CiCause | None,
) -> FullTierVerdict:
    """The one builder of a verdict that carries `failing`: the declared-name mapping comes
    from `verdict`, nobody recomputes it from the runs (GH-535)."""
    return FullTierVerdict(
        state, verdict.failing, pending, cause, (), (), verdict.red, verdict.hung
    )


def push_got_no_run(verdict: FullTierVerdict) -> bool:
    """Whether the push path ended with no run at all on the head (`no_run`, GH-531): the only
    end a dispatch could mend, and so the only one worth reading the upstream's declaration for."""
    return verdict.state == "unreachable" and verdict.cause == "no_run"


def dispatch_after_no_run(verdict: FullTierVerdict, dispatch_available: bool) -> bool:
    """Whether the head whose push ended in `verdict` is judged by the dispatched workflow
    instead of escalating (GH-531): only a push that got no run at all (`no_run`, after the
    republish) and only when the product's upstream declares what a dispatch needs. Any other
    end of the push path is a verdict, or a failure a dispatch does not mend."""
    return dispatch_available and push_got_no_run(verdict)


def full_tier_verdict(
    read: CiReport | CiUnreadable,
    head: str,
    names: tuple[str, ...],
    elapsed_s: float,
    timeout_s: float,
    grace_s: float,
    confirmed: bool = False,
    *,
    maturing: frozenset[str] = frozenset(),
    watched: frozenset[str] = frozenset(),
    ceiling_elapsed_s: float | None = None,
    limits: Mapping[str, int | None] | None = None,
    now: datetime | None = None,
) -> FullTierVerdict:
    """The verdict of one read of the CI over the declared job `names`, `elapsed_s` into
    a wait bounded by `timeout_s`. A report of another commit than `head` counts as no run
    on `head` (the only place that comparison lives for the full tier). With no run on `head`
    at all (that, or a report with none of the declared jobs) the wait is bounded by the
    shorter `grace_s` (GH-462): a CI that never starts is told in minutes; once any declared
    job has a run on `head`, queued included, only `timeout_s` bounds it, and an unreadable
    CI keeps `timeout_s` too. Red wins over the bound; a job that never started, alone, says
    the CI is unusable, not that the suite failed; nothing is inferred from a skip (`SKIPPED`
    is red, as in `ci_state`). Red still wins; then a declared name that `unreported` finds (with
    `confirmed` by the caller) is `unreachable/unknown_names` at once, before either bound: a
    planning defect, not a slow CI (GH-485). The classification of `cancelled_run`
    runs comes before `_NOT_STARTED` (GH-539): a declared name left only by such runs, with
    nothing pending and `runs_completed is True`, is `cancelled`; before that, `waiting`.
    `_NOT_STARTED` stays for `STARTUP_FAILURE` and a `CANCELLED` of a run that is neither.
    A report of `head` with a live run (`running_runs` not empty) is never `no_run` (GH-564), at
    any elapsed time: no declared name yet only means the run has not reported, so it is
    `waiting` until `timeout_s` and `timed_out` from there.
    A ghost still maturing (GH-601) extends that bound: at `timeout_s`, when `maturing` is not
    empty, every id of `read.running_runs` is in `watched` (the ghost map's ids) and the node's
    own age (`ceiling_elapsed_s`, `elapsed_s` when not given) is under `2 * timeout_s`, the
    verdict stays `waiting`. Any other input gives exactly the result without these arguments.
    With `limits` and `now` (GH-1416, `ci_state`) a hung check is `red` (`verdict.hung`), before
    `_NOT_STARTED` and every other branch: it is never `not_started`."""
    at_bound = elapsed_s >= timeout_s
    if isinstance(read, CiUnreadable):
        if at_bound:
            return FullTierVerdict("unreachable", (), (), read.cause)
        return FullTierVerdict("waiting", (), tuple(dict.fromkeys(names)), None)
    if not rules.same_commit(read.head_sha, head):
        if elapsed_s >= grace_s or at_bound:
            return FullTierVerdict("unreachable", (), (), "no_run")
        return FullTierVerdict("waiting", (), tuple(dict.fromkeys(names)), None)
    verdict = ci_state(read, names, limits=limits, now=now)
    waiting_on = set(verdict.missing) | set(pending_names(read, names))
    pending = tuple(name for name in dict.fromkeys(names) if name in waiting_on)
    cancelled = verdict.cancelled
    if verdict.failing:
        if verdict.hung:
            return _failed("red", verdict, pending, None)
        if all(check.conclusion in _NOT_STARTED for check in verdict.failing):
            return _failed("unreachable", verdict, pending, "not_started")
        return _failed("red", verdict, pending, None)
    if verdict.state == "green":
        return FullTierVerdict("green", (), (), None)
    if cancelled and not waiting_on and read.runs_completed is True:
        return FullTierVerdict("cancelled", (), (), None, (), cancelled)
    unknown = unreported(read, names, confirmed)
    if unknown:
        return FullTierVerdict("unreachable", (), pending, "unknown_names", unknown, cancelled)
    # A live run on `head` is never `no_run` (GH-564): the aggregating job reports only when the
    # run ends, so its names are all missing while it runs. It waits, then `timed_out`.
    no_run = len(verdict.missing) == len(set(names)) and not read.running_runs
    if no_run and (elapsed_s >= grace_s or at_bound):
        return FullTierVerdict("unreachable", (), pending, "no_run", (), cancelled)
    ceiling_s = elapsed_s if ceiling_elapsed_s is None else ceiling_elapsed_s
    extended = bool(maturing) and read.running_runs <= watched and ceiling_s < 2 * timeout_s
    if not at_bound or extended:
        return FullTierVerdict("waiting", (), pending, None, (), cancelled)
    return FullTierVerdict("timed_out", (), pending, None, (), cancelled)


def ghost_dispatch_due(
    verdict: FullTierVerdict, read: CiReport | CiUnreadable, ghosts: frozenset[str]
) -> bool:
    """Whether a push path that ended `timed_out` is a candidate for a fresh dispatch (GH-601):
    the read is a report with live runs, none of them anything but a ghost. The ghosts come from
    `GhostWatch.ghosts`, never from an age compared here. A partial green beside the ghost
    dispatches too: the dispatched run judges every name."""
    return (
        verdict.state == "timed_out"
        and isinstance(read, CiReport)
        and bool(read.running_runs)
        and bool(ghosts)
        and read.running_runs <= ghosts
    )


def ghost_fact_in_force(
    fact: CiGhostDispatch | None, head: str, now_iso: str, bound_s: float
) -> bool:
    """Whether a recorded ghost dispatch (GH-601) is still being waited on: it is for this very
    commit, not escalated, and its `dispatched_at` is readable and younger than `bound_s` as of
    `now_iso`, both instants of this machine. An unreadable instant, one with no offset included
    (ADR-0111), is not in force. It never reads an instant GitHub gave; it is the only rule that
    decides to wait on a recorded dispatch."""
    if fact is None or fact["escalated"] or not rules.same_commit(fact["head"], head):
        return False
    dispatched_at, now = parse_instant(fact["dispatched_at"]), parse_instant(now_iso)
    return (
        dispatched_at is not None
        and now is not None
        and (now - dispatched_at).total_seconds() < bound_s
    )


# The margin subtracted from the local instant a workflow was dispatched to form the loose
# lower bound (`since`) of the run listing (GH-462). Hygiene only: it narrows what `gh` lists
# and never decides whether a run exists, which the event, the workflow and the sha do.
CI_DISPATCH_SKEW_S = 120


def waited_seconds(timing: CiTiming, until: str | None = None) -> tuple[float | None, bool]:
    """The CI wait of `timing` (GH-467), the only place it is derived: `max(0, end - max(
    pushed_at, node_started_at))`, where `end` is `run_ended_at` or, when that is `None`, `until`.
    The flag `clamped` is true when the raw difference was negative. `(None, False)` when a bound
    is missing or unreadable (no offset included, ADR-0111): unknown, never 0.

    Two caveats. The machine's instants (`pushed_at`, `node_started_at`) and GitHub's
    (`run_ended_at`) are subtracted across two clocks, so a skew between them can show as a
    clamp. For a `no_verdict` timing, which has no `run_ended_at`, the only sanctioned `until` is
    the `at` of the `ci` escalation entry that ended the wait."""
    end = parse_instant(timing["run_ended_at"] if timing["run_ended_at"] is not None else until)
    pushed = parse_instant(timing["pushed_at"])
    began = parse_instant(timing["node_started_at"])
    if end is None or pushed is None or began is None:
        return None, False
    raw = (end - max(pushed, began)).total_seconds()
    return max(0.0, raw), raw < 0


def timing(
    pushed_at: str,
    node_started_at: str,
    verdict: Literal["green", "red", "no_verdict"],
    checks: Iterable[CiCheck],
    names: Iterable[str],
) -> CiTiming:
    """The `CiTiming` of one decided wait (GH-467), pure: built after the verdict is made and
    read by no verdict. A check enters it only when a declared name of `names` claims it
    (`runs_of`, so the expansions of a matrix id too) and its `started_at` is no earlier than
    `pushed_at - CI_DISPATCH_SKEW_S`, so a run of an older push never counts. `run_started_at`
    is the earliest start, `run_ended_at` the latest end among the checks that finished, both
    `None` when none gave one, always for a `no_verdict`. `jobs` lists each finished check's
    duration, and is omitted when empty. An unreadable
    `pushed_at` (no offset included, ADR-0111) admits no check, and a check whose `started_at`
    is unreadable is left out whole."""
    result = CiTiming(
        pushed_at=pushed_at,
        node_started_at=node_started_at,
        run_started_at=None,
        run_ended_at=None,
        verdict=verdict,
    )
    floor = parse_instant(pushed_at)
    if verdict == "no_verdict" or floor is None:
        return result
    pool = tuple(checks)
    claimed = {index for indexes in _claims(pool, names).values() for index in indexes}
    cutoff = floor - timedelta(seconds=CI_DISPATCH_SKEW_S)
    starts: list[tuple[datetime, str]] = []
    ends: list[tuple[datetime, str]] = []
    jobs: list[CiJobTiming] = []
    for index, check in enumerate(pool):
        started = parse_instant(check.started_at)
        if index not in claimed or started is None or started < cutoff:
            continue
        starts.append((started, check.started_at or ""))
        ended = parse_instant(check.completed_at)
        if ended is not None:
            ends.append((ended, check.completed_at or ""))
            jobs.append({"name": check.name, "duration_s": (ended - started).total_seconds()})
    if starts:
        result["run_started_at"] = min(starts)[1]
    if ends:
        result["run_ended_at"] = max(ends)[1]
    if jobs:
        result["jobs"] = jobs
    return result


# How many times a workflow is dispatched for one head when no run of it ever shows up: the
# first dispatch and one more after a grace period without a run (GH-462).
CI_DISPATCH_ATTEMPTS = 2


# How many pairs (a head merged with a master) of the merge gate's fresh GitHub run may end
# `stale` per head -- master overtook a decided run with a gain that is not inert -- before the
# gate refuses `ci_stale_exhausted` and the landing syncs master instead (GH-463).
CI_STALE_PAIRS_MAX = 3

# How many pairs may end `no_verdict` per head (counted since the last release) before the gate
# refuses `ci_no_verdict`: a pair counts once its one republish or second dispatch was spent
# and GitHub still gave no verdict (GH-463).
CI_NO_VERDICT_PAIRS_MAX = 1


@dataclass(frozen=True)
class DispatchedRun:
    """One workflow run as the port reports it (GH-462): `event` and `display_title` are what
    identify a dispatched run of a head, `status` is the run's own (`completed` or not),
    `created_at` the ISO UTC instant GitHub gave, and `jobs` its jobs as checks."""

    run_id: int
    event: str
    display_title: str
    status: str
    created_at: str
    link: str
    jobs: tuple[CiCheck, ...]


def chosen_run(
    runs: list[DispatchedRun] | tuple[DispatchedRun, ...], head: str
) -> DispatchedRun | None:
    """The dispatched run that judges `head` (GH-462): the newest by `created_at` among those
    whose event is `workflow_dispatch` and whose title holds the full 40-character `head`."""
    matching = [
        run
        for run in runs
        if run.event == "workflow_dispatch" and len(head) == 40 and head in run.display_title
    ]
    return max(matching, key=lambda candidate: candidate.created_at) if matching else None


@dataclass(frozen=True)
class GhostWatch:
    """Which Actions runs are ghosts (GH-601): queued with no job, and for longer than a bound.
    `seen` maps a run id (always a `str`) to the local instant of the first read that saw it
    queued with zero jobs. Every `at_s` and `now_s` given to one watch comes from one local clock
    of the caller and is never compared with an instant GitHub gave (`createdAt`). Each method
    returns a new watch and never mutates `seen`. The rule is only here: no other module compares
    a run's age with a bound."""

    seen: Mapping[str, float] = field(default_factory=dict)

    def observe_report(self, read: CiReport | CiUnreadable, at_s: float) -> GhostWatch:
        """The watch after `read`, taken at `at_s`. The ids of `queued_empty_runs` not yet seen
        are added at `at_s`; one already seen keeps its first instant. An id that `running_runs`
        holds but `queued_empty_runs` does not (it has jobs now) and one `running_runs` no
        longer holds leave the map. An unreadable read changes nothing.

        A cut page (`checkSuites(first: 50)` with `hasNextPage` true) yields an empty
        `queued_empty_runs` at the adapter, so the map empties: no ghost is born or extended from
        it. A read with `hasNextPage` absent or false is read as before."""
        if isinstance(read, CiUnreadable):
            return self
        return GhostWatch(
            {run_id: self.seen.get(run_id, at_s) for run_id in read.queued_empty_runs}
        )

    def observe_dispatched(
        self, runs: list[DispatchedRun] | tuple[DispatchedRun, ...], head: str, at_s: float
    ) -> GhostWatch:
        """The watch after a listing of dispatched runs, over the one run `chosen_run(runs, head)`
        picks: queued with no jobs it is added at `at_s` (an id already seen keeps its instant),
        in any other state it leaves the map. No chosen run, or any other id, changes nothing."""
        run = chosen_run(runs, head)
        if run is None:
            return self
        key = str(run.run_id)
        seen = {run_id: instant for run_id, instant in self.seen.items() if run_id != key}
        if run.status == "queued" and run.jobs == ():
            seen[key] = self.seen.get(key, at_s)
        return GhostWatch(seen)

    def ghosts(self, now_s: float, bound_s: float) -> frozenset[str]:
        """The ids seen queued and empty for at least `bound_s` as of `now_s`."""
        return frozenset(
            run_id for run_id, instant in self.seen.items() if now_s - instant >= bound_s
        )

    def maturing(self, now_s: float, bound_s: float) -> frozenset[str]:
        """The ids seen queued and empty for less than `bound_s` as of `now_s`; a clock that went
        back makes the age negative and the id maturing, never an error."""
        return frozenset(self.seen) - self.ghosts(now_s, bound_s)


# The most run ids a `ghost_run` record keeps (GH-652): the first one seen and the newest seven.
GHOST_IDS_MAX = 8


def ghost_run_ids(seen: Sequence[str]) -> list[str]:
    """The only builder of a ghost run id list (GH-652): `seen` in order with a repeated id kept at
    its first position, and, when more than `GHOST_IDS_MAX` remain, the first id and the newest
    `GHOST_IDS_MAX - 1`."""
    ids = list(dict.fromkeys(seen))
    if len(ids) > GHOST_IDS_MAX:
        return ids[:1] + ids[-(GHOST_IDS_MAX - 1) :]
    return ids


def ghost_end(cause: CiCause, ghost_ids: Sequence[str]) -> CiCause:
    """The cause a `full_checks` wait that ended `cause` is recorded under (GH-652): `no_run` after
    ghosts were seen is `ghost_run`; with none it stays `no_run`. Every other cause passes."""
    if cause == "no_run" and ghost_ids:
        return "ghost_run"
    return cause


def ghost_ids_text(ids: Sequence[str]) -> str:
    """The one rendering of ghost run ids in prose (GH-652). It states a total only as the count
    of ids it was given, never as the number of ghosts there were."""
    if not ids:
        return "no run id recorded"
    if len(ids) == 1:
        return f"run {ids[0]}"
    return f"runs {ids[0]} … {ids[-1]} ({len(ids)} recorded)"


def dispatch_verdict(
    runs: list[DispatchedRun] | tuple[DispatchedRun, ...],
    head: str,
    names: tuple[str, ...],
    elapsed_s: float,
    grace_s: float,
    timeout_s: float,
    ghosts: frozenset[str] = frozenset(),
    maturing: frozenset[str] = frozenset(),
    *,
    limits: Mapping[str, int | None] | None = None,
    now: datetime | None = None,
) -> FullTierVerdict:
    """The verdict of the dispatched runs listed for the base's workflow, over the declared job
    `names`, `elapsed_s` into the wait (GH-462). A run counts only when its event is
    `workflow_dispatch` and its title holds the full 40-character `head`; of those the newest by
    `created_at` (both GitHub's own, an ISO UTC string) is judged, whatever the list order. No
    run is `waiting` until `grace_s` and `unreachable/no_run` from then on; a run that is not
    completed is `waiting` until `timeout_s`, then `timed_out`. A completed run that lacks a
    declared job or skipped it is `unreachable/jobs_missing`, before red or the bound; a
    declared job that never started alone is `unreachable/not_started`, and one whose every
    failing declared job failed at `setup` or `checkout` is `unreachable/checkout_failed`
    (GH-504; a `suite` or unknown stage anywhere among them is red). A declared name that is a
    matrix id is skipped when any of its expansions is (`runs_of`, GH-535). Then `ci_state`
    decides: undeclared jobs are ignored. No clock of this machine is compared with a GitHub one.

    `ghosts` and `maturing` (GH-652) are run ids the node's watch holds, judged on the chosen run
    only and only while it is not completed. A chosen run in `ghosts` at `timeout_s` is
    `unreachable/ghost_run` (a ghost wins over maturing; under the bound it is `waiting`); one in
    `maturing` is `waiting` until `2 * timeout_s` and `timed_out` from then. Any other id, a
    completed run and the empty defaults give the result above.

    With `limits` and `now` (GH-1416, `ci_state`) a hung job is `red` (`verdict.hung`) as soon as
    `pending` is known: before a run that is not completed waits, times out or is a ghost, and
    before `jobs_missing`, `not_started` and `checkout_failed`."""
    declared = tuple(dict.fromkeys(names))
    run = chosen_run(runs, head)
    if run is None:
        if elapsed_s >= grace_s:
            return FullTierVerdict("unreachable", (), (), "no_run")
        return FullTierVerdict("waiting", (), declared, None)
    report = CiReport(head, None, None, None, run.jobs, run.status == "completed")
    verdict = ci_state(report, declared, limits=limits, now=now)
    waiting_on = set(verdict.missing) | set(pending_names(report, declared))
    pending = tuple(name for name in declared if name in waiting_on)
    if verdict.hung:
        return _failed("red", verdict, pending, None)
    if run.status != "completed":
        run_key = str(run.run_id)
        if run_key in ghosts and elapsed_s >= timeout_s:
            return FullTierVerdict("unreachable", (), pending, "ghost_run")
        if run_key in maturing:
            if elapsed_s >= 2 * timeout_s:
                return FullTierVerdict("timed_out", (), pending, None)
            return FullTierVerdict("waiting", (), pending, None)
        if elapsed_s >= timeout_s:
            return FullTierVerdict("timed_out", (), pending, None)
        return FullTierVerdict("waiting", (), pending, None)
    skipped = any(
        job.conclusion == "SKIPPED"
        for runs in runs_of(current_runs(report), declared).values()
        for job in runs
    )
    if verdict.missing or skipped:
        return FullTierVerdict("unreachable", (), pending, "jobs_missing")
    if verdict.failing:
        if all(check.conclusion in _NOT_STARTED for check in verdict.failing):
            return _failed("unreachable", verdict, pending, "not_started")
        if all(check.failed_stage in _BEFORE_SUITE for check in verdict.failing):
            return _failed("unreachable", verdict, pending, "checkout_failed")
        return _failed("red", verdict, pending, None)
    if verdict.state == "green":
        return FullTierVerdict("green", (), (), None)
    if elapsed_s >= timeout_s:
        return FullTierVerdict("timed_out", (), pending, None)
    return FullTierVerdict("waiting", (), pending, None)


def _red_runs(report: CiReport, name: str) -> tuple[CiCheck, ...]:
    """The red runs the declared `name` claims in `report`, report order."""
    return tuple(check for check in runs_of(current_runs(report), (name,))[name] if _is_red(check))


def _first_red(report: CiReport, name: str) -> CiCheck | None:
    """The first red run of `name` that `cancelled_run` does not discard. Limit-blind in this part
    (GH-1416): part 2 must thread `limits` and `now` through it."""
    red = tuple(check for check in _red_runs(report, name) if not cancelled_run(report, check))
    return red[0] if red else None


def _reference(check: CiCheck) -> str:
    """What backs a finding about `check`: its run link, or, when GitHub gave none, what
    it reported, so a blocking finding never lacks evidence."""
    return check.link or f"{check.name}: {check.status}/{check.conclusion}"


def _quoted(link: str | None, findings: list[dict[str, Any]]) -> bool:
    """Whether a finding's evidence already holds `link` as a whole link: `.../job/100`
    does not quote `.../job/10`."""
    if not link:
        return False
    pattern = re.compile(re.escape(link) + r"(?![\w/-])")
    return any(pattern.search(item.get("evidence", "")) for item in findings)


def ci_findings(
    head: CiReport,
    master: CiReport | CiUnreadable | None,
    declared: tuple[str, ...],
    findings: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """`findings` plus one finding per declared check that is red on the head under
    review, written by the system so an approval cannot sit over red CI. Blocking, unless
    the same name is red on the base branch's latest commit: then it is pre-existing, an
    observation with both links. A check whose run link a finding already quotes in its
    evidence adds nothing. The finding names the declared check (`CI: pytest`), never an
    expansion: one per declared name, its evidence the first red run's link, and for a matrix
    id the claim says how many of its expansions are red (GH-535). Limit-blind in this part
    (GH-1416): part 2 must thread `limits` and `now` through it."""
    on_master = master if isinstance(master, CiReport) else None
    extended = list(findings)
    claimed = runs_of(current_runs(head), declared)
    for name, reds in ci_state(head, declared).red:
        red = reds[0]
        evidence = _reference(red)
        if _quoted(red.link, extended):
            continue
        red_on_master = None if on_master is None else _first_red(on_master, name)
        expansions = ""
        if _expanded_only(name, claimed[name]):
            expansions = f" ({len(reds)} of {len(claimed[name])} expansions red)"
        if red_on_master is not None:
            claim = (
                f"the declared CI check `{name}` is also red on the base branch's latest "
                f"commit, so it is pre-existing{expansions}"
            )
            # Never a second finding that quotes a run link another one already holds.
            if not _quoted(red_on_master.link, extended):
                evidence = f"{evidence} (head), {_reference(red_on_master)} (base branch)"
            severity = "observation"
        else:
            claim = f"the declared CI check `{name}` is red on the head under review{expansions}"
            severity = "blocking"
        extended.append(
            {
                "location": f"CI: {name}",
                "claim": claim,
                "evidence": evidence,
                "severity": severity,
                "scope": "subtask",
                "category": CI_CATEGORY,
            }
        )
    return extended


# The line a CI job prints for the flakes its own reruns found (GH-464): `agentic-flakes: ` and a
# JSON object `{"v":1,"check":"<name>","tests":["<id>",...]}`. The adapter that reads the log
# strips gh's job and step columns and the timestamp and hands over only lines that start with
# this prefix; the parser below does not strip anything and ignores a line that does not.
FLAKE_BLOCK_PREFIX = "agentic-flakes: "
FLAKE_BLOCK_VERSION = 1
FLAKE_ID_MAX_CHARS = 200


@dataclass(frozen=True)
class CiFlakeBlock:
    """What one read of the CI log of a head's jobs gave (GH-464): per job name, in log order,
    the lines that start with `FLAKE_BLOCK_PREFIX` (gh's columns and timestamp already
    stripped). Evidence from the head under test, not a verdict: `parse_flake_blocks` is the
    one reader."""

    job_lines: Mapping[str, tuple[str, ...]]


def clean_flake_ids(ids: Iterable[str]) -> list[str]:
    """The ids that may go in a flake block: at most `FLAKE_ID_MAX_CHARS` characters and none of
    `ID_FORBIDDEN` (shared with `presubmit.expandable`: an id lands in a tracker comment and a
    marker), without duplicates (in order), at most `FAILED_IDS_MAX`. The one
    copy of the rule: the parser reads blocks with it and `scripts/ci_flakes.py` writes them."""
    clean = [
        item
        for item in ids
        if len(item) <= FLAKE_ID_MAX_CHARS and not any(bad in item for bad in ID_FORBIDDEN)
    ]
    return list(dict.fromkeys(clean))[:FAILED_IDS_MAX]


# `https://github.com/<owner>/<repo>/actions/runs/<run>/job/<job>`: what a check run of Actions
# links to. Anything else (a commit status of another service) has no log to read.
JOB_LINK = re.compile(r"/actions/runs/(\d+)/job/(\d+)(?:[/?#]|$)")
# The one link a task record may keep: anchored, ASCII, https, `github.com`, an Actions job.
JOB_LINK_STORED = re.compile(
    r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/actions/runs/[0-9]+/job/[0-9]+"
    r"(?:\?pr=[0-9]+)?$"
)


def job_ids(link: str) -> tuple[str, str] | None:
    """`(run, job)` of an Actions job link, `None` for any other link (a commit status of
    another service, a run link with no job). The one user of `JOB_LINK`."""
    found = JOB_LINK.search(link)
    return None if found is None else (found.group(1), found.group(2))


RECORD_JOB_MAX_CHARS = 120
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def record_link(url: str) -> str:
    """`url` when it is an Actions job link of `github.com` that a task record may keep (anchored,
    ASCII, `https`, an optional `?pr=<n>`), else the empty string. A GitHub Enterprise host is out
    of scope: its link is stored as `""`, which loses information, not safety."""
    return url if JOB_LINK_STORED.fullmatch(url) else ""


def record_job(name: str) -> str:
    """The job name a task record may keep: without control characters (newlines included) and
    without any `ID_FORBIDDEN` sequence, cut to `RECORD_JOB_MAX_CHARS`. Two long names may come
    out equal, so a reader never keys by it; matching a job to its log uses the raw name."""
    clean = _CONTROL.sub("", name)
    while any(bad in clean for bad in ID_FORBIDDEN):
        for bad in ID_FORBIDDEN:
            clean = clean.replace(bad, "")
    return clean[:RECORD_JOB_MAX_CHARS]


def _flake_ids(value: object) -> list[str] | None:
    """The clean, bounded ids of a block's `tests`, `None` when it is not a list of strings."""
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        return None
    return clean_flake_ids(value)


def _flake_block(line: str) -> tuple[str, list[str]] | None:
    """`(check, ids)` of one block line, `None` for anything malformed: not the prefix, bad
    JSON, another version, a non-string check or ids that are not a list of strings."""
    if not line.startswith(FLAKE_BLOCK_PREFIX):
        return None
    try:
        data = json.loads(line[len(FLAKE_BLOCK_PREFIX) :])
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("v") != FLAKE_BLOCK_VERSION:
        return None
    check, ids = data.get("check"), _flake_ids(data.get("tests"))
    if not isinstance(check, str) or ids is None:
        return None
    return check, ids


def parse_flake_blocks(
    job_lines: Mapping[str, Sequence[str]], declared: frozenset[str], head: str, gate: FlakeGate
) -> list[FlakeRecord]:
    """The flake records of the `agentic-flakes:` blocks in `job_lines` (job name to its lines,
    already reduced to the prefixed ones by the adapter), for `head` seen by `gate`. Per
    `(job, check)` the last block wins; different checks of one job add up; a check not in
    `declared` (the stack's names at the task's base) is dropped, and so is every malformed line,
    whole. Ids are cleaned and bounded in `_flake_ids`. Records carry no `at`: the application
    stamps it. Only records, never a verdict (invariant 4 of GH-464)."""
    records: list[FlakeRecord] = []
    for lines in job_lines.values():
        last: dict[str, list[str]] = {}
        for line in lines:
            block = _flake_block(line)
            if block is not None and block[0] in declared:
                last[block[0]] = block[1]
        records += [
            {"check": check, "head": head, "gate": gate, "tests": ids}
            for check, ids in last.items()
        ]
    return records


# What the failing tests of a red job's log are called, read from the two formats the product's
# CI prints (GH-740): pytest's short summary and Playwright's list reporter. Fixed formats, not
# the `test_id` pattern a product declares: `presubmit.failed_ids` stays the one reader of that.
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_PYTEST_SESSION = re.compile(r"^=+ test session starts\b")
_PYTEST_SUMMARY = re.compile(r"^=+ short test summary info\b")
_BANNER = re.compile(r"^=+ .* =+\s*$")
_PLAYWRIGHT_HEADER = re.compile(r"^\s*\d+\) (\[[^\]]*\] › .*)$")
_PLAYWRIGHT_RULE = re.compile(r"\s*─+\s*$")
_PLAYWRIGHT_RETRY = re.compile(r"\s*\(retry #\d+\)\s*$")
_PLAYWRIGHT_POSITION = re.compile(r":\d+:\d+$")
# The list reporter's line for one finished test: `✘  N [project] › file:line:col › title (Xs)`,
# `✓` when it passed (GH-1151). A job cancelled at its time limit never prints the numbered
# summary, so these lines are all a log has to name the failing specs.
_LIST_LINE = re.compile(r"^\s*(?P<mark>[✘✓])\s+\d+\s+(?P<key>\[[^\]]*\] › .*)$")
_LIST_TIMING = re.compile(r"\s*\(\d+(?:\.\d+)?(?:ms|s|m)\)\s*$")
# Anchored at the start of a line already stripped of gh's prefix and ANSI: the first line of a
# test's error under a header, in pytest (`E   `) and Playwright (`TimeoutError:`).
ERROR_LINE = re.compile(r"^\s*(?:E   |\w*Error:)")


def strip_ansi(text: str) -> str:
    """`text` without ANSI CSI escape sequences (colours, cursor moves)."""
    return _ANSI.sub("", text)


@dataclass(frozen=True)
class FailingHeader:
    """One failing test's header in a log: the index of its line in `text.splitlines()` and
    its id."""

    line: int
    id: str


@dataclass(frozen=True)
class HeaderScan:
    """The headers of a log in log order, each id once, and how many ids were `dropped` for
    being unfit to travel (too long, or holding a forbidden token or a control character)."""

    headers: tuple[FailingHeader, ...]
    dropped: int


def _clean_lines(text: str) -> list[str]:
    """Each line of `text` without gh's prefix and without ANSI escapes."""
    lines: list[str] = []
    for raw in text.splitlines():
        found = LOG_PREFIX.match(raw)
        assert found is not None  # every group of the pattern is optional
        lines.append(strip_ansi(raw[found.end() :]))
    return lines


def log_text(text: str) -> str:
    """`text` without gh's job, step and timestamp columns and without ANSI escapes, one line
    per line: what a product's `test_id` pattern is written against."""
    return "\n".join(_clean_lines(text))


# The step a line stands for when it has no step column (or an empty one): no real step has it,
# so a log with such a line never names exactly one step.
UNKNOWN_STEP = "\x00unknown step"
_PYTEST_ERROR_ID = re.compile(r"^ERROR (\S.*?)(?: - |$)")


def failed_steps(text: str) -> frozenset[str]:
    """The names of the steps a `--log-failed` text prints lines of, from the step column of
    `LOG_PREFIX`. A non-empty line with no step column adds `UNKNOWN_STEP`. The one reader of
    that column (a fact, not a verdict)."""
    steps: set[str] = set()
    for raw in text.splitlines():
        if not raw.strip():
            continue
        found = LOG_PREFIX.match(raw)
        assert found is not None  # every group of the pattern is optional
        steps.add(found.group("step") or UNKNOWN_STEP)
    return frozenset(steps)


def error_ids(text: str) -> frozenset[str]:
    """The ids of the `ERROR <id>` lines of every pytest short test summary in `text` (gh's
    prefix and ANSI escapes stripped), up to its closing banner. A fixture or collection error
    names a test that did not run to its end: a fact a verdict that the failures are all there
    is must not overlook. The one reader of those lines."""
    found: set[str] = set()
    inside = False
    for line in _clean_lines(text):
        if _PYTEST_SUMMARY.match(line):
            inside = True
        elif _BANNER.match(line):
            inside = False
        elif inside and (error := _PYTEST_ERROR_ID.match(line)) is not None:
            found.add(error.group(1).strip())
    return frozenset(found)


def _pytest_ids(lines: Sequence[str]) -> list[tuple[int, str]]:
    """`(line, id)` of the `FAILED` lines of the last session's short summary, none when that
    session printed no summary."""
    start = max((i for i, text in enumerate(lines) if _PYTEST_SESSION.match(text)), default=-1)
    summary = next(
        (i for i in range(start + 1, len(lines)) if _PYTEST_SUMMARY.match(lines[i])), None
    )
    if start < 0 or summary is None:
        return []
    found: list[tuple[int, str]] = []
    for i in range(summary + 1, len(lines)):
        if _BANNER.match(lines[i]):
            break
        if lines[i].startswith("FAILED "):
            found.append((i, lines[i][len("FAILED ") :].partition(" - ")[0].strip()))
    return found


def _playwright_id(text: str) -> str | None:
    """The id of a Playwright header line, without the trailing rule, the `(retry #N)` suffix
    and the `:line:col` of its path; `None` for a line that is not a numbered header."""
    found = _PLAYWRIGHT_HEADER.match(text)
    if found is None:
        return None
    title = _PLAYWRIGHT_RETRY.sub("", _PLAYWRIGHT_RULE.sub("", found.group(1)))
    project, _, rest = title.partition(" › ")
    path, sep, tail = rest.partition(" › ")
    path = _PLAYWRIGHT_POSITION.sub("", path)
    return f"{project} › {path}{sep}{tail}".rstrip()


def _list_reporter_ids(lines: Sequence[str]) -> list[tuple[int, str]]:
    """`(line, key)` of the `✘` lines of Playwright's list reporter, the key being
    `[project] › file:line:col › title`: the index, the marker, a `(retry #n)` and the timing
    only at the end of the line are left out, so parentheses inside a title stay. A key a later
    `✓` line repeats is a retry that passed and is not listed; a key that failed more than once
    is listed once, at its first line."""
    marks: list[tuple[int, str, str]] = []
    for i, text in enumerate(lines):
        found = _LIST_LINE.match(text)
        if found is not None:
            key = _PLAYWRIGHT_RETRY.sub("", _LIST_TIMING.sub("", found.group("key"), count=1))
            marks.append((i, found.group("mark"), key.rstrip()))
    passed_at = {key: i for i, mark, key in marks if mark == "✓"}
    firsts: dict[str, int] = {}
    for i, mark, key in marks:
        if mark == "✘" and passed_at.get(key, -1) < i:
            firsts.setdefault(key, i)
    return [(i, key) for key, i in firsts.items()]


def _fit_to_travel(item: str) -> bool:
    return (
        0 < len(item) <= FLAKE_ID_MAX_CHARS
        and not any(bad in item for bad in ID_FORBIDDEN)
        and not any(ord(c) < 32 or ord(c) == 127 for c in item)
    )


def last_reported_test(text: str) -> str | None:
    """The key of the last test a log reports, in the list reporter's own form: the highest
    line among the `✓`/`✘` list lines and the numbered Playwright headers. `None` when the log
    reports none or when the key cannot travel (`_fit_to_travel`): never truncated. Pure."""
    last: str | None = None
    for text_line in _clean_lines(text):
        found = _LIST_LINE.match(text_line)
        if found is not None:
            key = _PLAYWRIGHT_RETRY.sub("", _LIST_TIMING.sub("", found.group("key"), count=1))
            last = key.rstrip()
        elif (header := _playwright_id(text_line)) is not None:
            last = header
    return last if last is not None and _fit_to_travel(last) else None


def scan_headers(text: str) -> HeaderScan:
    """The failing tests a log names, pytest's and Playwright's, in log order and each id once.
    An id that is too long or holds a forbidden token or a control character is dropped, never
    truncated (a cut id could be another test's), and counted in `dropped`. Pure."""
    lines = _clean_lines(text)
    found = _pytest_ids(lines)
    summary = [(i, pid) for i, clean in enumerate(lines) if (pid := _playwright_id(clean))]
    # The numbered summary is the complete word on a run that finished; the `✘` lines name the
    # same tests with another key, so they are read only when the run was cut before it.
    found += summary or _list_reporter_ids(lines)
    headers: list[FailingHeader] = []
    seen: set[str] = set()
    dropped = 0
    for i, item in sorted(found):
        if item in seen:
            continue
        seen.add(item)
        if _fit_to_travel(item):
            headers.append(FailingHeader(i, item))
        else:
            dropped += 1
    return HeaderScan(tuple(headers), dropped)


def failing_headers(text: str) -> tuple[FailingHeader, ...]:
    """The headers `scan_headers` recognises, in log order."""
    return scan_headers(text).headers


def failed_tests(text: str) -> frozenset[str]:
    """The ids of `failing_headers(text)`; the empty set for a format not recognised."""
    return frozenset(header.id for header in failing_headers(text))


def failing_set(log: JobLog) -> frozenset[str] | None:
    """The failing test ids of one job's log, or `None` when the log cannot say: it was not
    read, was cut short, is empty, shows no header, or showed an id that was dropped."""
    if log.cause != "read" or log.truncated_bytes > 0 or not log.text:
        return None
    scan = scan_headers(log.text)
    if not scan.headers or scan.dropped:
        return None
    return frozenset(header.id for header in scan.headers)
