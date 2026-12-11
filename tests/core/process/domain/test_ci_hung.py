"""GH-1416: a CI job cancelled at its `timeout-minutes`, or still running past it, is a red the
domain decides once (`ci.hung`), through `ci_state`, `full_tier_verdict` and `dispatch_verdict`."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from agentic.core.process.domain import ci
from agentic.core.process.domain.ci import (
    CiCheck,
    CiReport,
    DispatchedRun,
    FullTierVerdict,
    ci_state,
    dispatch_verdict,
    full_tier_verdict,
    hung,
    hung_deadline_ahead,
    limit_of,
)

HEAD = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
T0 = datetime(2026, 12, 10, 10, 0, 0, tzinfo=UTC)
LIMIT = 1800
LIMITS: dict[str, int | None] = {"e2e": LIMIT, "unit": 600, "ci-ok": None}
GRACE = 180.0
TIMEOUT = 3600.0


def _at(seconds: float) -> str:
    return (T0 + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def _chk(
    name: str,
    conclusion: str | None = "SUCCESS",
    *,
    run: int | None = 1,
    started: float | None = 0,
    done: float | None = None,
    status: str | None = None,
    failed_step: str | None = None,
) -> CiCheck:
    link = "" if run is None else f"https://github.com/o/r/actions/runs/{run}/job/{name}"
    state = status or ("COMPLETED" if conclusion else "IN_PROGRESS")
    return CiCheck(
        name,
        state,
        conclusion,
        link,
        failed_step,
        None if started is None else _at(started),
        None if done is None else _at(done),
    )


def _cancelled(name: str, done: float, *, started: float = 0, run: int | None = 1) -> CiCheck:
    return _chk(name, "CANCELLED", run=run, started=started, done=done)


def _running(name: str, *, started: float = 0, run: int | None = 1) -> CiCheck:
    return _chk(name, None, run=run, started=started, status="IN_PROGRESS")


def _report(
    *checks: CiCheck,
    cancelled: tuple[str, ...] = (),
    completed: bool | None = True,
    running: tuple[str, ...] = (),
) -> CiReport:
    return CiReport(
        HEAD,
        None,
        None,
        None,
        checks,
        completed,
        cancelled_runs=frozenset(cancelled),
        running_runs=frozenset(running),
    )


def _now(after_start: float) -> datetime:
    return T0 + timedelta(seconds=after_start)


def _full(
    read: CiReport, names: tuple[str, ...], now: datetime | None, elapsed: float = 100.0
) -> FullTierVerdict:
    return full_tier_verdict(read, HEAD, names, elapsed, TIMEOUT, GRACE, limits=LIMITS, now=now)


def _run(jobs: tuple[CiCheck, ...], status: str = "completed") -> DispatchedRun:
    return DispatchedRun(1, "workflow_dispatch", f"CI {HEAD}", status, _at(0), "x", jobs)


def _dispatch(
    jobs: tuple[CiCheck, ...],
    names: tuple[str, ...],
    now: datetime | None,
    *,
    status: str = "completed",
    elapsed: float = 100.0,
) -> FullTierVerdict:
    return dispatch_verdict(
        [_run(jobs, status)], HEAD, names, elapsed, GRACE, TIMEOUT, limits=LIMITS, now=now
    )


# ---- a job cancelled at its limit --------------------------------------------------------


def test_a_declared_job_cancelled_at_its_timeout_is_red_not_cancelled() -> None:
    job = _cancelled("unit", 600)
    read = _report(job, cancelled=("1",))
    plain = full_tier_verdict(read, HEAD, ("unit",), 100.0, TIMEOUT, GRACE)
    assert plain.state == "cancelled"
    verdict = _full(read, ("unit",), None)
    assert (verdict.state, verdict.cause) == ("red", None)
    assert verdict.failing == (job,) and verdict.hung == (job,)
    assert verdict.red_names == ("unit",) and verdict.cancelled == ()


def test_a_lone_hung_cancelled_job_is_red_not_not_started_on_both_builders() -> None:
    job = _cancelled("unit", 600)
    plain = dispatch_verdict([_run((job,))], HEAD, ("unit",), 100.0, GRACE, TIMEOUT)
    assert (plain.state, plain.cause) == ("unreachable", "not_started")
    verdict = _dispatch((job,), ("unit",), None)
    assert (verdict.state, verdict.cause, verdict.hung) == ("red", None, (job,))
    lone = _full(_report(job), ("unit",), None)
    assert (lone.state, lone.cause) == ("red", None)


def test_a_hung_job_that_failed_at_set_up_job_is_red_not_checkout_failed() -> None:
    job = _chk("unit", "CANCELLED", started=0, done=600, failed_step="Set up job")
    plain = dispatch_verdict([_run((job,))], HEAD, ("unit",), 100.0, GRACE, TIMEOUT)
    assert plain.cause == "not_started"
    assert _dispatch((job,), ("unit",), None).state == "red"


def test_a_job_in_progress_past_its_limit_plus_the_margin_is_red_naming_it() -> None:
    job = _running("unit")
    read = _report(job, completed=False, running=("1",))
    past = _now(600 + ci.HUNG_MARGIN_S)
    verdict = _full(read, ("unit",), past)
    assert (verdict.state, verdict.red_names, verdict.hung) == ("red", ("unit",), (job,))
    assert _full(read, ("unit",), _now(600 + ci.HUNG_MARGIN_S - 1)).state == "waiting"
    dispatched = _dispatch((job,), ("unit",), past, status="in_progress")
    assert (dispatched.state, dispatched.red_names) == ("red", ("unit",))
    assert _dispatch((job,), ("unit",), _now(100), status="in_progress").state == "waiting"


def test_hung_wins_over_the_timeout_on_both_builders() -> None:
    job = _running("unit")
    read = _report(job, completed=False, running=("1",))
    past = _now(5000)
    assert _full(read, ("unit",), past, elapsed=TIMEOUT + 1).state == "red"
    late = _dispatch((job,), ("unit",), past, status="in_progress", elapsed=TIMEOUT + 1)
    assert late.state == "red"
    no_clock = _dispatch((job,), ("unit",), None, status="in_progress", elapsed=TIMEOUT + 1)
    assert no_clock.state == "timed_out"


def test_a_run_that_never_started_any_job_is_still_unreachable_no_run() -> None:
    verdict = _full(_report(completed=True), ("unit",), _now(9999), elapsed=GRACE)
    assert (verdict.state, verdict.cause, verdict.hung) == ("unreachable", "no_run", ())


# ---- the sibling rule ---------------------------------------------------------------------


def test_three_shards_cancelled_one_second_apart_only_the_first_is_hung() -> None:
    one = _cancelled("e2e (1)", LIMIT)
    two = _cancelled("e2e (2)", LIMIT + 1)
    three = _cancelled("e2e (3)", LIMIT + 1)
    verdict = ci_state(_report(one, two, three, cancelled=("1",)), ("e2e",), limits=LIMITS)
    assert verdict.hung == (one,) and verdict.state == "red"


def test_shards_green_early_and_one_cancelled_at_its_limit_is_hung() -> None:
    one = _cancelled("e2e (1)", LIMIT)
    others = tuple(_chk(f"e2e ({n})", done=300) for n in (2, 3, 4))
    verdict = ci_state(_report(one, *others, cancelled=("1",)), ("e2e",), limits=LIMITS)
    assert verdict.hung == (one,) and verdict.red == (("e2e", (one,)),)


def test_cancellations_at_one_instant_are_all_hung() -> None:
    shards = tuple(_cancelled(f"e2e ({n})", LIMIT) for n in (1, 2, 3))
    verdict = ci_state(_report(*shards, cancelled=("1",)), ("e2e",), limits=LIMITS)
    assert verdict.hung == shards and verdict.failing == shards


def test_a_failure_with_siblings_cancelled_five_seconds_later_hangs_none() -> None:
    failed = _chk("e2e (1)", "FAILURE", done=1740)
    siblings = (_cancelled("e2e (2)", 1745), _cancelled("e2e (3)", 1745))
    verdict = ci_state(_report(failed, *siblings, cancelled=("1",)), ("e2e",), limits=LIMITS)
    assert verdict.hung == () and verdict.state == "pending"
    assert verdict.cancelled == (failed, *siblings)


def test_an_earlier_failure_and_a_shard_cancelled_at_its_limit_are_both_red() -> None:
    failed = _chk("e2e (3)", "FAILURE", done=1200)
    one = _cancelled("e2e (1)", LIMIT)
    verdict = ci_state(_report(one, failed, cancelled=("1",)), ("e2e",), limits=LIMITS)
    assert verdict.hung == (one,)
    assert verdict.red == (("e2e", (one, failed)),)
    assert verdict.failing == (one, failed)


def test_the_sibling_window_is_120_seconds_closed_at_its_start() -> None:
    cancelled = _cancelled("e2e (1)", LIMIT)
    at_edge = _chk("e2e (2)", "FAILURE", done=LIMIT - ci.SIBLING_CANCEL_S)
    before = _chk("e2e (3)", "FAILURE", done=LIMIT - ci.SIBLING_CANCEL_S - 1)
    assert hung(cancelled, LIMIT, None, [cancelled, at_edge]) is False
    assert hung(cancelled, LIMIT, None, [cancelled, before]) is True


def test_a_short_cancellation_stays_cancelled() -> None:
    job = _cancelled("unit", 100)
    read = _report(job, cancelled=("1",))
    verdict = ci_state(read, ("unit",), limits=LIMITS)
    assert verdict.hung == () and verdict.state == "pending" and verdict.cancelled == (job,)
    assert _full(read, ("unit",), None).state == "cancelled"
    assert hung(job, 600, None, [job]) is False
    assert hung(_cancelled("unit", 600 - ci.HUNG_SLACK_S), 600, None, []) is True
    assert hung(_cancelled("unit", 600 - ci.HUNG_SLACK_S - 1), 600, None, []) is False


@pytest.mark.parametrize("limits", [{}, {"other": 60}, {"unit": None}, None])
def test_an_unknown_limit_is_never_hung(limits: dict[str, int | None] | None) -> None:
    job = _cancelled("unit", 99999)
    running = _running("unit")
    assert hung(job, None, _now(99999), [job]) is False
    assert hung(running, None, _now(99999), [running]) is False
    assert hung(running, 0, _now(99999), [running]) is False
    read = _report(job, cancelled=("1",))
    assert ci_state(read, ("unit",), limits=limits, now=_now(99999)).hung == ()


def test_an_ambiguous_expansion_limit_is_unknown() -> None:
    limits: dict[str, int | None] = {"e2e": 600, "e2e (a)": 1200}
    assert limit_of("e2e (a)", limits) == 1200
    assert limit_of("e2e (a) (b)", limits) is None
    job = _cancelled("e2e (a) (b)", 99999)
    assert ci_state(_report(job, cancelled=("1",)), ("e2e",), limits=limits).hung == ()


def test_limit_of_reads_an_exact_name_then_a_unique_expansion() -> None:
    limits: dict[str, int | None] = {"e2e": 600, "lint": None, "lint (fast)": 5}
    assert limit_of("e2e", limits) == 600
    assert limit_of("e2e (3)", limits) == 600
    assert limit_of("lint", limits) is None
    assert limit_of("lint (fast)", limits) == 5
    assert limit_of("lint (slow)", limits) is None
    assert limit_of("other", limits) is None


# ---- instants and statuses that never make a check hung -----------------------------------


def test_unreadable_instants_never_make_a_check_hung() -> None:
    no_start = _chk("unit", "CANCELLED", started=None, done=600)
    no_end = _chk("unit", "CANCELLED", started=0, done=None)
    naive = CiCheck("unit", "COMPLETED", "CANCELLED", "", None, "2026-12-10T10:00:00", _at(600))
    for job in (no_start, no_end, naive):
        assert hung(job, 600, None, [job]) is False
    no_start_running = CiCheck("unit", "IN_PROGRESS", None, "", None, None, None)
    assert hung(no_start_running, 60, _now(9999), []) is False
    assert hung(_running("unit", started=0), 600, _now(9999), []) is True


@pytest.mark.parametrize("status", ["QUEUED", "PENDING", "WAITING"])
def test_a_job_that_is_not_in_progress_is_never_hung(status: str) -> None:
    job = _chk("unit", None, status=status, started=0)
    assert hung(job, 600, _now(99999), [job]) is False
    pending = _chk("unit", "PENDING", status="COMPLETED", started=0)
    assert hung(pending, 600, _now(99999), [pending]) is False


def test_a_naive_or_missing_now_never_makes_a_job_hung() -> None:
    job = _running("unit")
    naive = datetime(2026, 12, 10, 12, 0, 0)
    assert hung(job, 600, naive, [job]) is False
    assert hung(job, 600, None, [job]) is False
    read = _report(job, completed=False)
    assert ci_state(read, ("unit",), limits=LIMITS, now=naive).hung == ()
    assert ci_state(read, ("unit",), limits=LIMITS).hung == ()


# ---- the aggregate and the tie rule --------------------------------------------------------


def _suite_with_a_hung_shard() -> tuple[CiCheck, ...]:
    return (
        _chk("lint", done=60),
        _chk("unit", done=120),
        _cancelled("e2e (1)", LIMIT),
        _chk("ci-ok", "SKIPPED", started=LIMIT, done=LIMIT),
    )


def test_a_skipped_aggregate_in_a_cancelled_suite_with_a_hung_shard_is_red_on_both_builders() -> (
    None
):
    jobs = _suite_with_a_hung_shard()
    shard = jobs[2]
    verdict = _full(_report(*jobs, cancelled=("1",)), ("ci-ok",), None)
    assert (verdict.state, verdict.red_names, verdict.hung) == ("red", ("ci-ok",), (shard,))
    dispatched = _dispatch(jobs, ("ci-ok",), None)
    assert (dispatched.state, dispatched.red_names, dispatched.hung) == (
        "red",
        ("ci-ok",),
        (shard,),
    )


def test_only_the_names_with_a_check_that_is_not_green_in_that_run_turn_red() -> None:
    jobs = _suite_with_a_hung_shard()
    names = ("lint", "unit", "ci-ok")
    verdict = ci_state(_report(*jobs, cancelled=("1",)), names, limits=LIMITS)
    assert verdict.red_names == ("ci-ok",) and verdict.state == "red"
    assert _full(_report(*jobs, cancelled=("1",)), names, None).red_names == ("ci-ok",)
    assert _dispatch(jobs, names, None).red_names == ("ci-ok",)


def test_a_name_whose_claimed_checks_in_that_run_are_green_is_never_red_for_it() -> None:
    jobs = (_chk("lint", done=60), _running("e2e (1)"))
    read = _report(*jobs, completed=False)
    verdict = ci_state(read, ("lint",), limits=LIMITS, now=_now(LIMIT + 400))
    assert (verdict.state, verdict.hung, verdict.red) == ("green", (), ())


@pytest.mark.parametrize("run", [2, None])
def test_an_undeclared_hung_job_of_another_or_unreadable_run_changes_nothing(
    run: int | None,
) -> None:
    jobs = (_chk("lint", "SKIPPED", done=60), _running("e2e (1)", run=run))
    read = _report(*jobs, completed=False)
    verdict = ci_state(read, ("lint",), limits=LIMITS, now=_now(9999))
    assert (verdict.hung, verdict.state) == ((), "red")
    assert verdict.failing == (jobs[0],)
    green = _report(_chk("lint", done=60), _running("e2e (1)", run=run), completed=False)
    clean = ci_state(green, ("lint",), limits=LIMITS, now=_now(9999))
    assert (clean.state, clean.hung, clean.failing) == ("green", (), ())


def test_a_name_pending_only_because_of_a_hung_expansion_is_red() -> None:
    job = _running("e2e (1)")
    read = _report(job, completed=False)
    assert ci_state(read, ("e2e",)).state == "pending"
    verdict = ci_state(read, ("e2e",), limits=LIMITS, now=_now(LIMIT + 300))
    assert (verdict.state, verdict.hung, verdict.red_names) == ("red", (job,), ("e2e",))
    assert ci.pending_names(read, ("e2e",)) == ("e2e",)


def test_a_name_with_one_hung_and_one_green_expansion_is_red() -> None:
    job = _cancelled("e2e (1)", LIMIT)
    green = _chk("e2e (2)", done=100)
    verdict = ci_state(_report(job, green, cancelled=("1",)), ("e2e",), limits=LIMITS)
    assert verdict.state == "red" and verdict.hung == (job,) and verdict.cancelled == ()


# ---- the sibling rule of cancelled_run ----------------------------------------------------


def test_a_red_check_of_a_run_with_a_hung_job_is_no_longer_discarded() -> None:
    read = _report(cancelled=("1", "2"))
    red_1 = _chk("a", "FAILURE", run=1)
    red_2 = _chk("b", "FAILURE", run=2)
    hung_1 = _cancelled("c", LIMIT, run=1)
    assert ci.cancelled_run(read, red_1) is True
    assert ci.cancelled_run(read, red_1, [hung_1]) is False
    assert ci.cancelled_run(read, red_2, [hung_1]) is True


def test_a_hung_check_with_an_unreadable_run_id_does_not_undiscard_anything() -> None:
    read = _report(cancelled=("1",))
    red = _chk("a", "FAILURE", run=1)
    unreadable = _cancelled("c", LIMIT, run=None)
    assert ci.cancelled_run(read, red, [unreadable]) is True
    assert ci.cancelled_run(_report(), red, [_cancelled("c", LIMIT, run=1)]) is False


def test_a_hung_check_of_a_superseded_run_is_ignored() -> None:
    old = _cancelled("e2e (1)", LIMIT, run=1)
    new = _chk("e2e (1)", done=100, run=2)
    verdict = ci_state(_report(old, new), ("e2e",), limits=LIMITS)
    assert (verdict.state, verdict.hung) == ("green", ())


# ---- hung_deadline_ahead ------------------------------------------------------------------


def test_hung_deadline_ahead_is_true_while_a_declared_job_can_still_become_hung() -> None:
    job = _running("unit", started=0)
    limits: dict[str, int | None] = {"unit": 3600}
    read = _report(job, completed=False)
    assert hung_deadline_ahead(read, limits, _now(600), ("unit",)) is True
    assert hung_deadline_ahead(read, limits, _now(3600 + 300), ("unit",)) is False
    assert hung_deadline_ahead(read, limits, _now(3600 + 299), ("unit",)) is True
    assert hung_deadline_ahead(read, limits, None, ("unit",)) is False
    assert hung_deadline_ahead(read, limits, datetime(2026, 12, 10, 10, 10), ("unit",)) is False


def test_hung_deadline_ahead_needs_a_start_a_limit_and_a_declared_or_tied_job() -> None:
    limits: dict[str, int | None] = {"unit": 3600}
    no_start = _chk("unit", None, started=None, status="IN_PROGRESS")
    blind = _report(no_start, completed=False)
    assert hung_deadline_ahead(blind, limits, _now(5), ("unit",)) is False
    assert hung_deadline_ahead(_report(_running("unit")), {}, _now(5), ("unit",)) is False
    assert hung_deadline_ahead(_report(_running("unit")), limits, _now(5), ("other",)) is False
    assert hung_deadline_ahead(_report(_chk("unit", done=10)), limits, _now(5), ("unit",)) is False
    tied = _report(_chk("lint", "SKIPPED", done=1), _running("unit", run=1))
    assert hung_deadline_ahead(tied, limits, _now(5), ("lint",)) is True
    apart = _report(_chk("lint", "SKIPPED", done=1), _running("unit", run=2))
    assert hung_deadline_ahead(apart, limits, _now(5), ("lint",)) is False


# ---- the defaults are today's behaviour ----------------------------------------------------


def _reports() -> list[CiReport]:
    return [
        # GH-539: a cancelled suite, and a rerun in flight.
        _report(_cancelled("unit", 600), _chk("lint", done=5), cancelled=("1",)),
        _report(
            _chk("unit", "FAILURE", done=50), cancelled=("1",), completed=False, running=("2",)
        ),
        # GH-564: a live run with no check of the declared names yet.
        _report(completed=False, running=("3",)),
        # GH-601: queued and empty suites.
        CiReport(HEAD, None, None, None, (), None, queued_empty_runs=frozenset({"4"})),
        # GH-606: a newer run of the same name supersedes the older one.
        _report(_chk("unit", "FAILURE", run=1, done=40), _chk("unit", done=80, run=2)),
        _report(_running("unit"), _cancelled("e2e (1)", 1800), _chk("e2e (2)", done=9)),
    ]


@pytest.mark.parametrize("read", _reports())
def test_the_defaults_equal_empty_limits_and_a_clock_on_every_builder(read: CiReport) -> None:
    names = ("unit", "lint", "e2e")
    expected = ci_state(read, names)
    got = ci_state(read, names, limits={}, now=_now(99999))
    assert (got, got.hung, got.red) == (expected, expected.hung, expected.red)
    plain = full_tier_verdict(read, HEAD, names, 100.0, TIMEOUT, GRACE)
    empty = full_tier_verdict(read, HEAD, names, 100.0, TIMEOUT, GRACE, limits={}, now=_now(99999))
    assert (empty, empty.hung, empty.red) == (plain, plain.hung, plain.red)
    run = _run(read.checks)
    before = dispatch_verdict([run], HEAD, names, 100.0, GRACE, TIMEOUT)
    after = dispatch_verdict([run], HEAD, names, 100.0, GRACE, TIMEOUT, limits={}, now=_now(99999))
    assert (after, after.hung, after.red) == (before, before.hung, before.red)
