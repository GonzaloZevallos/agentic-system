"""The landing order of a product (GH-588, GH-621): which delivered pull request is integrated and
landed now. Pure: members in, the head's issue out. The only place pull requests of a product are
put in order; the caller builds the members (a pull request recorded, no `closed_at`, open) and
asks `head`, or `order` / `advance` when it has `now`.

A slow head never holds the order (GH-621). Each member carries the time it has been head
(`charged_s`, plus the stretch since it was last seen as head, capped by `GAP_MAX` so a stopped
poller is not charged) and the unproductive landing steps it took on its sha. A head that reaches
`HEAD_BUDGET` of time, or `HEAD_STEPS_MAX` unproductive steps, yields: it goes behind every member
that has not yielded and its charge starts again. A busy head (a live child) and a `merge_due` one
(its backoff is over, only the merge is left) never yield: the stall watcher (ADR-0057) and the
per-attempt cap bound a busy head, and yielding it would run two merges against master. A lone
eligible member never yields either.

Tiers, first match wins: (1) a member that holds its turn (busy, seen as head within `GAP_MAX`);
(2) a live pass among the members that have not yielded; (3) the oldest `queued_at` among them;
(4) the members that yielded, fewest yields first, then the oldest `yielded_at`, then issue.

Pure and clockless: `now` is always a parameter, every instant is tz-aware and every elapsed
time is clamped to `>= 0`. `observed`, `left_head` and `yielded` are the only writers of the
charge fields of a `Member`. Without `now`, `head` is the order of GH-588, unchanged.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import MISSING, dataclass, fields, replace
from datetime import datetime, timedelta
from typing import Literal, get_args

from .conflict_lane import (
    CONFLICT_LANE_SESSIONS_MAX,
    CONFLICT_LANE_SESSIONS_PER_SHA,
    is_conflict_lane,
)

Turn = Literal["head", "waiting", "conflict_lane"]
"""Whether a pull request is the head of its product's order (`head`: it is integrated, checked
and landed), waits for its turn (`waiting`: it is left as it is) or resolves its own conflict with
master beside the head (`conflict_lane`, GH-1304). Precedence: head, conflict_lane, waiting."""

YieldReason = Literal["budget_time", "budget_steps"]
"""Why a head gave up its turn: it spent `HEAD_BUDGET` of time or `HEAD_STEPS_MAX` steps."""

HEAD_BUDGET = timedelta(minutes=45)
"""How long a member may be head, in observed time, before it yields."""

HEAD_SEEN_EVERY = timedelta(minutes=5)
"""How often the caller records that the head was seen (`observed`)."""

GAP_MAX = timedelta(minutes=15)
"""The longest stretch since `seen_at` that counts as time as head, and that still holds a turn."""

HEAD_STEPS_MAX = 2
"""How many unproductive landing steps on its sha make a head yield."""

LANE_SYNCS_MIN = 2
"""The fewest syncs a head must have left for a lane to open: one the lane forces on the head
(it syncs master over the member's merge), and one left for the head's own next move."""

LANE_MERGES_MAX = 20
"""How many `lane_merges` entries a head's document keeps: the newest."""

LANE_RECORD_WINDOW = timedelta(days=7)
"""How long after its last write a member's document is still looked at for a merge to record."""

INTEGRATING_KINDS = frozenset({"land_model", "role"})
"""The kinds of child that integrate: `role` and `land_model` children run on the head's branch,
and the head's landing then syncs master, paid from its sync budget. `merge` and `land_checks`
judge a fixed (head, master) pair and change neither."""

LaneDecision = Literal["merge", "ci_run", "run_checks"]
"""The merge decisions a member may hold when it merges beside the head: `merge` (the merge verb
lands it), `ci_run` and `run_checks` (the verb's own child produces the evidence on the pair
(head, current master) first, ADR-0045 addendum GH-463)."""

LANE_DECISIONS = frozenset({("merge", None), ("ci_run", None), ("run_checks", None)})
"""The `(kind, reason)` pairs of `rules.auto_merge_decision` that may merge beside the head: the
only place that says which. No `refuse` and no `wait` is in it."""

LANES_MAX = 3
"""The most lanes that open beside the head in one round: the only place the cap is written."""

LaneReason = Literal[
    "no_head",
    "head_merging",
    "lane_overlap",
    "lanes_full",
    "head_not_integrating",
    "head_paths_unknown",
    "head_sync_budget",
    "holds_master_unknown",
    "lacks_master",
    "paths_overlap",
    "member_paths_unknown",
    "stack_parent_unmerged",
    "not_merge_ready",
    "backed_off",
]
"""Why a member that is clean has no lane beside the head. `lane_overlap`: its paths overlap a lane
already chosen; `lanes_full`: `LANES_MAX` lanes are chosen. `head_not_integrating`,
`holds_master_unknown` and `lacks_master` are no longer obstacles of a member (the merge verb
brings the evidence on the pair itself) and stay here so a value already written still reads."""


@dataclass(frozen=True)
class Member:
    """One delivered pull request in the order. `queued_at` is its parsed `landing_queued_at`
    (`None`: unstamped), `live_pass` that a landing pass is in flight on it, `waits_on_human` that
    the task belongs to a person (`landing.waits_on_human`).

    The rest are the head-budget facts (GH-621), all defaulted: `turn_at` the start of the current
    turn (the caller reads it as `since` for `unproductive_steps`), `charged_s` the seconds already
    spent as head, `seen_at` when it was last seen as head, `yielded_at` and `yields` when and how
    many times it gave up its turn, `steps_on_head` the unproductive steps on its current sha,
    `busy` a live child, `merge_due` that only the merge is left, `head_merging` that its merge
    decision is one of `LANE_DECISIONS` (the verb is about to act on it), `waits_on_ci` and
    `account_paused` that it cannot advance now. A member with `yielded_at=None` has not yielded,
    whatever `yields` says.

    Scope: time is per member, so a new push does not reset it; steps are per sha.

    Precedence: `waits_on_human` always drops a member; `waits_on_ci` and `account_paused` drop
    only a member that is not busy (a busy one is working and must not lose its turn);
    `not_ready` drops only a member that is neither busy, nor has a `live_pass`, nor a `lane_open`.

    Accepted starvation: a yielded member waits behind every member that has not yielded, later
    arrivals included. The wait is bounded by one `HEAD_BUDGET` for each member ahead of it.

    Only `observed`, `left_head` and `yielded` write `charged_s`, `seen_at`, `turn_at`,
    `yielded_at`, `yields` and `steps_on_head`; no other code builds such a state by hand.

    The fast-lane facts (GH-681), all defaulted and all read by the caller: `lane_decision` the
    merge decision the member holds when it is a candidate (`LANE_DECISIONS`, through
    `lane_decision_of`) and `None` when it is not admitted, `not_candidate` why a clean member that
    is not a candidate is not (`not_merge_ready`: its decision is outside `LANE_DECISIONS`;
    `backed_off`: its merge is in backoff), `clean` that the pull request is clean,
    `holds_master` that its branch already holds master (informative: the lane no longer asks
    for it), `integrating` that a live child of an
    integrating kind (`integrates`) runs on it, `paths` the files its diff touches and
    `head_syncs_left` the syncs its head budget still allows. `paths`, `clean` and `holds_master`
    are `None` when the read failed or was not attempted, never `frozenset()` or `False` as a
    stand-in: `None` is never clean, never holding master and never disjoint, while an empty
    `frozenset()` is a read, an empty diff. `paths` is a snapshot taken when the caller read it.
    The lane's safety rests on the head's own `sync_master` seeing any overlap, which is why
    `head_syncs_left` is a required fact. A semantic interaction between files that do not
    overlap is not detected.

    `stack_held` (GH-838) is that the task is a stacked child whose parent has not reached the
    upstream (`stacking.held`, which the caller applies: this module never reads a stack record).
    Like `waits_on_human` it drops the member from the Cabeza choice, and it never gets the lane.
    It is not a state of the head budget: `advance` neither charges nor yields a held member.

    The conflict-lane facts (GH-1304), all defaulted and read by the caller: `conflicts` the
    merge-tree probe of the member against master (`None`: unread, never eligible),
    `conflict_refusal` that its refusal is `merge_conflict`, `ci_blocked_by_conflict` or
    `checks_failed` with failed step `conflict` (the poller owns this mapping),
    `lane_sessions_on_sha` and `lane_sessions` the lane `sync_master` sessions spent on the
    upstream sha and over the task's life, `backed_off` that its conflict work is in backoff and
    `lane_open` that an open lane entry exists from any sha. `clean` is written only as `True`,
    and only by `landing_lane.py`, for fast-lane candidates; `clean=False` is never written today
    and reads like `None`.

    `not_ready` (GH-1404) is that the task's own merge refusal is `not_ready` (its document is not
    `ready_for_review`; the caller reads it from the decision, this module derives nothing). Like
    `waits_on_human` it drops the member from the Cabeza choice and from every lane, so it never
    holds a ready member behind it, unless it is `busy`, has a `live_pass` or has a `lane_open`:
    those are working, or `conflict_lane_round.retakes` owes them a relaunch."""

    issue: int
    queued_at: datetime | None
    live_pass: bool
    waits_on_human: bool
    turn_at: datetime | None = None
    charged_s: float = 0.0
    seen_at: datetime | None = None
    yielded_at: datetime | None = None
    yields: int = 0
    steps_on_head: int = 0
    busy: bool = False
    merge_due: bool = False
    head_merging: bool = False
    waits_on_ci: bool = False
    account_paused: bool = False
    lane_decision: LaneDecision | None = None
    not_candidate: Literal["not_merge_ready", "backed_off"] | None = None
    clean: bool | None = None
    holds_master: bool | None = None
    integrating: bool = False
    paths: frozenset[str] | None = None
    head_syncs_left: int | None = None
    stack_held: bool = False
    conflicts: bool | None = None
    conflict_refusal: bool = False
    lane_sessions_on_sha: int = 0
    lane_sessions: int = 0
    backed_off: bool = False
    lane_open: bool = False
    not_ready: bool = False


@dataclass(frozen=True)
class Yield:
    """A head that gave up its turn in a call to `order`: `member` is its state after the yield,
    `reason` why."""

    member: Member
    reason: YieldReason


@dataclass(frozen=True)
class Order:
    """The result of `order`: the issue at the head (`None`: nobody eligible) and the members that
    yielded to reach it, in the order they did. `lanes` are the members that may be integrated
    beside the head (GH-681, GH-1213), in the order `lanes()` chose them, `()` when there is none.
    A busy head never yields and a head that yielded in this call fails `holds_turn`, so the head
    as passed in and the head after yields agree whenever a lane exists. `conflict_lanes` are the
    members that resolve their own conflict beside the head (GH-1304), `()` when there is none."""

    head: int | None
    yielded: tuple[Yield, ...]
    lanes: tuple[int, ...] = ()
    conflict_lanes: tuple[int, ...] = ()


def instant(value: object) -> datetime | None:
    """An ISO-8601 string with an offset as an aware datetime; aware or nothing: a naive string,
    an unparsable one or a value that is not a string gives `None`."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.utcoffset() is not None else None


def _elapsed(since: datetime, now: datetime) -> timedelta:
    """`now - since`, never negative (a clock that went back is not negative time)."""
    return max(now - since, timedelta(0))


def head_time(m: Member, now: datetime) -> timedelta:
    """The time `m` has been head: what it was charged, plus the stretch since it was last seen as
    head, capped at `GAP_MAX`."""
    spent = timedelta(seconds=m.charged_s)
    if m.seen_at is not None:
        spent += min(_elapsed(m.seen_at, now), GAP_MAX)
    return spent


def holds_turn(m: Member, now: datetime) -> bool:
    """A busy member seen as head within `GAP_MAX` keeps the turn. Never derived from `turn_at`."""
    return m.busy and m.seen_at is not None and _elapsed(m.seen_at, now) <= GAP_MAX


def unproductive_steps(
    entries: Iterable[Mapping[str, object]], head: object, since: datetime | None
) -> int:
    """How many landing steps on sha `head`, at or after `since`, led nowhere: a step closed
    without being resolved, or one a later entry of the same step on the same sha repeats. 0 when
    `since` is `None`. Conflict-lane entries and entries whose `at` is missing, unreadable or
    naive are skipped.

    It under-counts on purpose: the time budget is the brake. The step limit does not catch a loop
    that changes the sha (#611)."""
    if since is None:
        return 0
    count = 0
    later: set[object] = set()
    for entry in reversed(list(entries)):
        if is_conflict_lane(entry) or entry.get("head") != head:
            continue
        step = entry.get("step")
        at = instant(entry.get("at"))
        if step and at is not None and at >= since:
            unresolved = bool(entry.get("closed_at")) and not entry.get("resolved_at")
            if unresolved or step in later:
                count += 1
        if step:
            later.add(step)
    return count


def over_budget(m: Member, now: datetime) -> YieldReason | None:
    """Why `m` must give up the head, `None` when it need not. A busy head is bounded by the stall
    watcher (ADR-0057) and the per-attempt cap, not by this module (yielding it would run two
    merges against master); a `merge_due` one has only the merge left."""
    if m.busy or m.merge_due:
        return None
    if head_time(m, now) >= HEAD_BUDGET:
        return "budget_time"
    if m.steps_on_head >= HEAD_STEPS_MAX:
        return "budget_steps"
    return None


def observed(m: Member, now: datetime) -> Member:
    """`m`, seen as head at `now`: the time since it was last seen is charged and the turn is
    anchored if it had none. Applied only to the head of this round; part 2 never calls it on a
    member that was not head and never writes these fields itself."""
    return replace(
        m,
        charged_s=head_time(m, now).total_seconds(),
        seen_at=now,
        turn_at=m.turn_at if m.turn_at is not None else now,
    )


def left_head(m: Member, now: datetime) -> Member:
    """`m`, no longer head (or skipped) at `now`: what it spent is charged, it is not seen any
    more, and it keeps its turn. Applied only to a member that was head (`seen_at` set); part 2
    never calls it on a member that was not head and never writes these fields itself."""
    return replace(m, charged_s=head_time(m, now).total_seconds(), seen_at=None)


def yielded(m: Member, reason: YieldReason, now: datetime) -> Member:
    """`m` after giving up the head: the only definition of what a yield does to a member. The
    charge and the turn start again, and it goes behind every member that has not yielded."""
    del reason
    return replace(
        m,
        charged_s=0.0,
        turn_at=None,
        seen_at=None,
        steps_on_head=0,
        yielded_at=now,
        yields=m.yields + 1,
    )


def _queue_key(m: Member) -> tuple[bool, datetime, int]:
    """`(queued_at, issue)`, an unstamped member after every stamped one."""
    return (m.queued_at is None, m.queued_at or datetime.min, m.issue)


def in_queue_order(members: Iterable[Member]) -> tuple[Member, ...]:
    """`members` by `(queued_at, issue)`; an unstamped member goes after every stamped one."""
    return tuple(sorted(members, key=_queue_key))


def _first(members: Iterable[Member]) -> Member | None:
    """The first of `in_queue_order`, `None` when there is nobody."""
    return next(iter(in_queue_order(members)), None)


def queues_before(m: Member, other: Member | None) -> bool:
    """Whether `m` is ahead of `other` by `(queued_at, issue)`; ahead of nobody (`None`)."""
    return other is None or _queue_key(m) < _queue_key(other)


def integrates(kind: str) -> bool:
    """Whether a child of `kind` integrates on the head's branch (`INTEGRATING_KINDS`)."""
    return kind in INTEGRATING_KINDS


def lane_decision_of(kind: str, reason: str | None) -> LaneDecision | None:
    """The decision of `rules.auto_merge_decision` (`kind`, `reason`) when it is in
    `LANE_DECISIONS`, `None` for any other: the one place that admits a decision."""
    if (kind, reason) not in LANE_DECISIONS:
        return None
    return next((d for d in get_args(LaneDecision) if d == kind), None)


def admitted_decision(value: object) -> LaneDecision | None:
    """`value`, as stored in a `lane_admitted` or `lane_merges` entry, as the `LaneDecision` it is,
    `None` for an entry written before the decision was kept or for anything else: it reads as
    unknown and is never guessed. Informative: no decision of the system reads it."""
    return next((d for d in get_args(LaneDecision) if d == value), None)


def lane_ready(m: Member) -> bool:
    """Whether `m` has every fact of its own for the lane: an admitted `lane_decision`, clean
    against the current master, its paths read, and nothing that keeps it from advancing. Holding
    master is not asked: the merge verb runs its evidence on the pair (head, current master). It
    does not check that `m` is eligible in `order`, nor `yielded_at`; the head conditions are
    `lanes`' own."""
    return (
        m.lane_decision is not None
        and m.clean is True
        and m.paths is not None
        and not m.stack_held
        and not (m.waits_on_human or m.busy or m.live_pass or m.waits_on_ci or m.account_paused)
    )


def _head_paths(head_: Member | None) -> LaneReason | frozenset[str]:
    """Why `head_` opens no lane of any kind, or its paths when it can: a head, not `head_merging`,
    paths read. A `str` is the reason; a `frozenset` is the head's paths, read and known."""
    if head_ is None:
        return "no_head"
    if head_.head_merging:
        return "head_merging"
    if head_.paths is None:
        return "head_paths_unknown"
    return head_.paths


def _head_obstacle(head_: Member | None) -> LaneReason | frozenset[str]:
    """Why `head_` opens no fast lane, or its paths when it does: the only place the head
    conditions are written (`_head_paths`, then `LANE_SYNCS_MIN` syncs). Whether the head is busy,
    integrating or holds its turn no longer matters (GH-1213): only what it can still do to master
    does. A `str` is the reason; a `frozenset` is the head's paths, read and known."""
    taken = _head_paths(head_)
    if isinstance(taken, str):
        return taken
    if head_ is not None and (
        head_.head_syncs_left is None or head_.head_syncs_left < LANE_SYNCS_MIN
    ):
        return "head_sync_budget"
    return taken


def lanes(
    eligible: Iterable[Member], chosen: Member | None, now: datetime
) -> tuple[tuple[int, ...], dict[int, LaneReason]]:
    """The lanes beside the final head `chosen` and why each clean member without one has none:
    the only place the selection and the reasons are written, so they cannot contradict.

    Lanes: greedy by `(queued_at, issue)` over the members other than the head that are
    `lane_ready`, whose paths are disjoint from the head's and from the union of the lanes already
    picked (a `None` path set is never disjoint), up to `LANES_MAX`.

    Reasons, for a clean member that has no lane, the first that applies: `stack_parent_unmerged`;
    its `not_candidate` when it has no `lane_decision` (no reason if it has none either); the
    head's reason (`_head_obstacle`); `member_paths_unknown`; `paths_overlap` (with the head);
    then, only for a member that is `lane_ready` and would otherwise have opened, `lane_overlap`
    (with the union of the lanes picked) and `lanes_full`. A member that is not clean gets no
    reason, and neither does one that has the lane or that no lane condition of its own stops."""
    taken = _head_obstacle(chosen)
    members = [m for m in eligible if chosen is None or m.issue != chosen.issue]
    reasons: dict[int, LaneReason] = {}
    picked: list[int] = []
    union: frozenset[str] = frozenset()
    ordered = sorted(
        members,
        key=lambda m: (m.queued_at is None, m.queued_at or datetime.min, m.issue),
    )
    for m in ordered:
        if m.clean is not True:
            continue
        if m.stack_held:
            reasons[m.issue] = "stack_parent_unmerged"
            continue
        if m.lane_decision is None:
            if m.not_candidate is not None:
                reasons[m.issue] = m.not_candidate
            continue
        if isinstance(taken, str):
            reasons[m.issue] = taken
            continue
        if m.paths is None:
            reasons[m.issue] = "member_paths_unknown"
        elif m.paths & taken:
            reasons[m.issue] = "paths_overlap"
        elif not lane_ready(m):
            continue
        elif m.paths & union:
            reasons[m.issue] = "lane_overlap"
        elif len(picked) >= LANES_MAX:
            reasons[m.issue] = "lanes_full"
        else:
            picked.append(m.issue)
            union |= m.paths
    return tuple(picked), reasons


def lanes_open(lane_issues: Iterable[int], head_exempt: bool) -> tuple[int, ...]:
    """The lanes that open this round: none when the head is exempt (its own merge is the one
    exempt child of the round), else `lane_issues` as `lanes` chose them."""
    return () if head_exempt else tuple(lane_issues)


def conflict_lanes(
    members: Iterable[Member],
    head_: Member | None,
    free_slots: int,
    cap: int | None = None,
    fast: Iterable[int] = (),
) -> tuple[int, ...]:
    """The members that resolve their own conflict with master beside `head_` (GH-1304), oldest
    first by `(queued_at, issue)` as in `lanes`, cut to the slots. No `now`, on purpose.

    Free slots: `free_slots` is the caller's count of concurrency-cap slots left after the live
    runs that count; the slots here are `min(free_slots, cap)` (`cap` `None`: `free_slots`), and
    none when that is `<= 0`. A conflict lane is a model run (a `sync_master`) and spends one slot;
    a fast lane is an exempt merge child, never spends these slots, and `fast` is only an
    exclusion. `order` filters `waits_on_ci` and `account_paused`, so this does not; a member that
    yielded the head stays eligible. The head's sync budget does not block, and no lane opens
    without a head, while it is merging or while its paths are unknown (`_head_paths`).

    Eligible: not the head; `conflicts is True` with `conflict_refusal`; `clean` not `True`; not
    `waits_on_human`, `stack_held`, `backed_off` (either source), `busy`, `lane_open`, `live_pass`
    (a lane never opens over a live head pass) or in `fast`; its paths known and disjoint from the
    head's; below both session caps. An ineligible member never consumes a slot."""
    slots = free_slots if cap is None else min(free_slots, cap)
    taken = _head_paths(head_)
    if slots <= 0 or isinstance(taken, str):
        return ()
    exempt = frozenset(fast)
    eligible = [
        m
        for m in members
        if (head_ is None or m.issue != head_.issue)
        and m.conflicts is True
        and m.conflict_refusal
        and m.clean is not True
        and not (m.waits_on_human or m.stack_held or m.busy or m.lane_open or m.live_pass)
        and not (m.backed_off or m.not_candidate == "backed_off")
        and m.issue not in exempt
        and m.paths is not None
        and not m.paths & taken
        and m.lane_sessions_on_sha < CONFLICT_LANE_SESSIONS_PER_SHA
        and m.lane_sessions < CONFLICT_LANE_SESSIONS_MAX
    ]
    eligible.sort(key=lambda m: (m.queued_at is None, m.queued_at or datetime.min, m.issue))
    return tuple(m.issue for m in eligible[:slots])


def lane_reason(member: Member, head_: Member | None, now: datetime) -> LaneReason | None:
    """Why `member`, clean, has no lane beside `head_` on its own: a view of `lanes` over the head
    and `member` alone, so it never answers differently from it. `None` for a member that is not
    clean, one with no `not_candidate`, and one with no obstacle of its own: it never means "has
    the lane", which is `Order.lanes`."""
    pair = [member] if head_ is None else [head_, member]
    return lanes(pair, head_, now)[1].get(member.issue)


def _choose(eligible: list[Member], candidates: list[Member], now: datetime) -> Member | None:
    """The member the tiers put first: tier 1 over `eligible`, the rest over `candidates`."""
    chosen = _first(m for m in eligible if holds_turn(m, now))
    if chosen is not None:
        return chosen
    fresh = [m for m in candidates if m.yielded_at is None]
    chosen = _first(m for m in fresh if m.live_pass) or _first(fresh)
    if chosen is not None:
        return chosen
    gave_up = [((m.yields, at, m.issue), m) for m in candidates if (at := m.yielded_at) is not None]
    return min(gave_up, key=lambda pair: pair[0])[1] if gave_up else None


def order(
    members: Iterable[Member], now: datetime, free_slots: int = 0, cap: int | None = None
) -> Order:
    """The order of `members` at `now`. Eligible: not `waits_on_human` or `stack_held`, not
    `waits_on_ci` or `account_paused` unless busy, and not `not_ready` unless busy, with a live pass
    or with an open lane. The head is the first by the tiers in the
    module docstring; if it is over budget and another member is eligible it yields (`Yield`, at
    most once per member per call, so several over-budget members in front may yield in one
    call) and the head is chosen again. A lone eligible member never yields.

    A member with a running conflict lane (`lane_open` and `busy`) is working beside the head, so
    tiers 2, 3 and the yielded ones choose among the candidates: `eligible` without those members,
    or `eligible` when that leaves nobody; tier 1 (a held turn) still looks at all of `eligible`,
    and the yield loop runs while there is more than one candidate. A busy member with a stale lane
    entry that was never seen as head is ambiguous on purpose: the poller must close stale entries
    before a lane can start. `free_slots` and `cap` go to `conflict_lanes`, which reads `eligible`
    (a member that yielded stays eligible for a lane) and the fast lanes chosen here.

    It chooses a head; it does not prevent a second live child (the poller's job). `Order.yielded`
    is the report: the state to persist is what `advance` returns. A yielded member with
    `live_pass` that is not busy waits its turn; its pass resumes later via `rules.landing_pass`."""
    eligible = [
        m
        for m in members
        if not (m.waits_on_human or m.stack_held)
        and (m.busy or not (m.waits_on_ci or m.account_paused))
        and not (m.not_ready and not (m.busy or m.live_pass or m.lane_open))
    ]
    candidates = [m for m in eligible if not (m.lane_open and m.busy)] or eligible
    done: list[Yield] = []
    chosen = _choose(eligible, candidates, now)
    while chosen is not None and len(candidates) > 1:
        reason = over_budget(chosen, now)
        if reason is None or any(y.member.issue == chosen.issue for y in done):
            break
        gave_up = Yield(yielded(chosen, reason, now), reason)
        done.append(gave_up)
        eligible = [gave_up.member if m is chosen else m for m in eligible]
        candidates = [gave_up.member if m is chosen else m for m in candidates]
        chosen = _choose(eligible, candidates, now)
    fast = lanes(eligible, chosen, now)[0]
    return Order(
        chosen.issue if chosen is not None else None,
        tuple(done),
        fast,
        conflict_lanes(eligible, chosen, free_slots, cap, fast),
    )


def advance(
    members: Iterable[Member], now: datetime, free_slots: int = 0, cap: int | None = None
) -> tuple[Order, tuple[Member, ...]]:
    """`order` at `now` and the members to persist, in input order. `free_slots` and `cap` go to
    `order` as they are (the defaults give no conflict lane). Each starts from its yielded
    state if it yielded in this call, else as given; then the final head gets `observed` (so a
    yielded member that ends as head is anchored in the same call), a member that was not yielded
    and was seen as head gets `left_head`, any other is unchanged. A head that vanished is not in
    `members` and is not folded. `Order.lanes` passes through as `order` gave it."""
    given = tuple(members)
    result = order(given, now, free_slots, cap)
    gave_up = {y.member.issue: y.member for y in result.yielded}
    folded: list[Member] = []
    for m in given:
        state = gave_up.get(m.issue, m)
        if m.issue == result.head:
            state = observed(state, now)
        elif m.issue not in gave_up and m.seen_at is not None:
            state = left_head(state, now)
        folded.append(state)
    return result, tuple(folded)


def resumed(members: Iterable[Member], now: datetime) -> tuple[Member, ...]:
    """`members` as the round should read them at `now`: a busy head left unobserved for longer
    than `GAP_MAX` (a held round, or a poller that stopped, skipped the rounds that would have
    recorded it) keeps its turn without paying the gap. Only the member with the most recent
    `seen_at` can be it, and only if it is busy and nobody else was seen within `GAP_MAX`; it
    comes back with `seen_at=now` and `charged_s` unchanged. Every other member is unchanged.
    Applied once per call of the evaluation, before `advance`; never by the writer."""
    given = tuple(members)
    seen = [m for m in given if m.seen_at is not None]
    if not seen:
        return given
    latest = max(seen, key=lambda m: (m.seen_at or datetime.min, -m.issue))
    gap = _elapsed(latest.seen_at, now) if latest.seen_at is not None else timedelta(0)
    if not latest.busy or gap <= GAP_MAX:
        return given
    if any(
        m is not latest and m.seen_at is not None and _elapsed(m.seen_at, now) <= GAP_MAX
        for m in seen
    ):
        return given
    return tuple(replace(m, seen_at=now) if m is latest else m for m in given)


YIELD_MARK = "head_yields"
"""The key `turn_patch` sets, to the member's new count of yields, when the patch records a yield:
the caller replaces it with the list of `{at, head, reason}` it appends to."""


def turn_patch(before: Member, after: Member, now: datetime) -> dict[str, object]:
    """The head-budget keys to write for one member of a round: `before` as the document read it
    and `after` what `advance` made of it, `{}` when nothing is to be written. The only decision
    of whether and what to write: part 2 callers never build these states by hand.

    - a head with no `seen_at`: `head_seen_at` (and `head_turn_at` if it had none);
    - a head seen `HEAD_SEEN_EVERY` ago or more (a busy head `resumed` refreshed included):
      `head_charged_s` and `head_seen_at`; seen less ago: `{}` (the write is throttled);
    - a member that was head (`seen_at` set) and no longer is, or was skipped: `head_charged_s`
      folded and `head_seen_at` cleared, the turn and the charge kept;
    - a yield (`after.yielded_at` newer than `before.yielded_at`): the turn, the charge and the
      sighting cleared (or set, if it ends the call as head again), `head_yielded_at`, and
      `YIELD_MARK` for the caller to append the record.

    Instants are ISO strings, `None` clears a key."""
    if after.yielded_at is not None and (
        before.yielded_at is None or after.yielded_at > before.yielded_at
    ):
        return {
            "head_turn_at": _iso(after.turn_at),
            "head_charged_s": _charge(after) or None,
            "head_seen_at": _iso(after.seen_at),
            "head_yielded_at": _iso(after.yielded_at),
            YIELD_MARK: after.yields,
        }
    if after.seen_at is None:
        if before.seen_at is None:
            return {}
        return {"head_charged_s": _charge(after), "head_seen_at": None}
    if before.seen_at is None:
        patch: dict[str, object] = {"head_seen_at": _iso(after.seen_at)}
        if before.turn_at is None:
            patch["head_turn_at"] = _iso(after.turn_at)
        return patch
    if _elapsed(before.seen_at, now) < HEAD_SEEN_EVERY:
        return {}
    return {"head_charged_s": _charge(after), "head_seen_at": _iso(after.seen_at)}


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _charge(m: Member) -> float:
    """The charge as the document keeps it: whole seconds."""
    return float(round(m.charged_s))


def _reject_new_facts(members: Iterable[Member]) -> None:
    """Raises `ValueError` naming the issue and the field when a member carries a head-budget fact
    off its default: without `now` nothing could read it."""
    for m in members:
        for f in fields(Member):
            if f.default is MISSING:
                continue
            if getattr(m, f.name) != f.default:
                raise ValueError(
                    f"issue {m.issue}: member field {f.name!r} is set but head() has no `now`"
                )


def head(members: Iterable[Member], now: datetime | None = None) -> int | None:
    """The issue at the head of the order, `None` when nobody is eligible. With `now`, the head of
    `order(members, now)`. Without it, the order of GH-588: a member that waits on a human is never
    the head, even with a live pass or the oldest stamp; among the rest a member with a live pass
    wins (the earliest by the order below if several); else the oldest `queued_at`, ties by issue,
    unstamped members last (by issue). Without `now` a member with a head-budget fact off its
    default raises `ValueError`."""
    if now is not None:
        return order(members, now).head
    listed = list(members)
    _reject_new_facts(listed)
    eligible = [m for m in listed if not m.waits_on_human]
    chosen = _first(m for m in eligible if m.live_pass) or _first(eligible)
    return chosen.issue if chosen is not None else None


def turn_of(issue: int, head_issue: int | None, conflict_lanes: Iterable[int] = ()) -> Turn:
    """`head` when `issue` leads the order, else `conflict_lane` when it is one of
    `conflict_lanes`, else `waiting`: the one decider, precedence head > conflict_lane > waiting."""
    if head_issue is not None and issue == head_issue:
        return "head"
    return "conflict_lane" if issue in tuple(conflict_lanes) else "waiting"


def lane_merge_verdict(raw: Mapping[str, object]) -> Literal["record", "not_lane"] | None:
    """What a member's document says of its fast-lane merge (GH-681, informative; no decision
    reads it): `record` when `auto_merged_at` is later than `lane_admitted.at` (instants, never
    strings) and the merge verb kept the admitted pull request head and master (`same_commit`),
    `not_lane` when it merged after the admission on another sha or master (not provably a lane
    merge), `None` for anything else: no admission, already marked, a merge not later than the
    admission, or an instant that is missing or does not parse. It is not the lane predicate
    (`lane_ready`, `lanes`)."""
    from .rules import same_commit  # rules imports this module through `document`

    admitted = raw.get("lane_admitted")
    if not isinstance(admitted, Mapping) or raw.get("lane_recorded") is not None:
        return None
    admitted_at, merged_at = instant(admitted.get("at")), instant(raw.get("auto_merged_at"))
    if admitted_at is None or merged_at is None or merged_at <= admitted_at:
        return None
    same = same_commit(
        _text(raw.get("auto_merge_head")), _text(admitted.get("pr_head"))
    ) and same_commit(_text(raw.get("auto_merge_master")), _text(admitted.get("master")))
    return "record" if same else "not_lane"


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None
