"""`InProcessGhCallLog` (GH-990): record, drain, and no count lost under threads."""

import asyncio
import contextvars
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from agentic.core.process.adapters.github.gh_call_log import InProcessGhCallLog
from agentic.core.process.domain.gh_calls import GH_CALL_KINDS


def test_drain_returns_every_kind_zeros_included():
    log = InProcessGhCallLog()
    log.record("api")
    drained = log.drain()
    assert set(drained) == set(GH_CALL_KINDS)
    assert drained["api"] == 1
    assert [drained[kind] for kind in GH_CALL_KINDS if kind != "api"] == [0] * (
        len(GH_CALL_KINDS) - 1
    )


def test_an_untouched_log_drains_all_zeros():
    assert dict(InProcessGhCallLog().drain()) == dict.fromkeys(GH_CALL_KINDS, 0)


def test_drain_resets():
    log = InProcessGhCallLog()
    log.record("pr_view")
    log.record("pr_view")
    assert log.drain()["pr_view"] == 2
    log.record("issue_list")
    second = log.drain()
    assert second["pr_view"] == 0
    assert second["issue_list"] == 1


def test_the_result_is_read_only():
    drained = InProcessGhCallLog().drain()
    with pytest.raises(TypeError):
        drained["api"] = 5


def test_a_drained_result_is_not_changed_by_later_records():
    log = InProcessGhCallLog()
    drained = log.drain()
    log.record("api")
    assert drained["api"] == 0


def test_no_count_is_lost_under_threads():
    log = InProcessGhCallLog()
    threads, per_thread = 8, 2000
    done = threading.Event()
    seen = 0

    def drainer():
        nonlocal seen
        while not done.is_set():
            seen += sum(log.drain().values())

    def recorder():
        for _ in range(per_thread):
            log.record("other")

    drain_thread = threading.Thread(target=drainer)
    workers = [threading.Thread(target=recorder) for _ in range(threads)]
    drain_thread.start()
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    done.set()
    drain_thread.join()
    assert seen + sum(log.drain().values()) == threads * per_thread


def test_an_unscoped_record_charges_other():
    log = InProcessGhCallLog()
    log.record("pr_view")
    assert log.drain_all().by_caller == {("pr_view", "other"): 1}


def test_a_scope_charges_its_caller_and_two_records_count_two():
    log = InProcessGhCallLog()
    with log.caller("landing"):
        log.record("pr_view")
        log.record("pr_view")
    log.record("pr_view")
    drained = log.drain_all()
    assert drained.by_caller == {("pr_view", "landing"): 2, ("pr_view", "other"): 1}
    assert drained.totals["pr_view"] == 3


def test_the_inner_scope_wins_and_the_outer_is_restored():
    log = InProcessGhCallLog()
    with log.caller("landing"):
        with log.caller("stack_facts"):
            log.record("api_rest")
        log.record("api_graphql")
    log.record("api")
    assert log.drain_all().by_caller == {
        ("api_rest", "stack_facts"): 1,
        ("api_graphql", "landing"): 1,
        ("api", "other"): 1,
    }


def test_an_exception_in_a_scope_restores_the_outer_scope():
    log = InProcessGhCallLog()
    with log.caller("landing"):
        with pytest.raises(RuntimeError):
            with log.caller("needs_human"):
                raise RuntimeError("boom")
        log.record("issue_view")
    log.record("issue_view")
    assert log.drain_all().by_caller == {
        ("issue_view", "landing"): 1,
        ("issue_view", "other"): 1,
    }


def test_drain_all_resets_both_maps_and_totals_are_the_sum_of_the_callers():
    log = InProcessGhCallLog()
    with log.caller("launch_blockers"):
        log.record("api_graphql")
        log.record("issue_view")
    with log.caller("split_sweep"):
        log.record("api_graphql")
    log.record("api_graphql")
    first = log.drain_all()
    assert set(first.totals) == set(GH_CALL_KINDS)
    for kind in GH_CALL_KINDS:
        assert first.totals[kind] == sum(n for (k, _), n in first.by_caller.items() if k == kind)
    assert first.totals["api_graphql"] == 3
    assert first.by_caller == {
        ("api_graphql", "launch_blockers"): 1,
        ("issue_view", "launch_blockers"): 1,
        ("api_graphql", "split_sweep"): 1,
        ("api_graphql", "other"): 1,
    }
    second = log.drain_all()
    assert dict(second.totals) == dict.fromkeys(GH_CALL_KINDS, 0)
    assert second.by_caller == {}


def test_drain_returns_the_totals_and_resets_the_callers_too():
    log = InProcessGhCallLog()
    with log.caller("landing"):
        log.record("pr_list")
    expected = dict.fromkeys(GH_CALL_KINDS, 0) | {"pr_list": 1}
    assert dict(log.drain()) == expected
    assert dict(log.drain()) == dict.fromkeys(GH_CALL_KINDS, 0)
    assert log.drain_all().by_caller == {}


def test_a_thread_started_with_to_thread_keeps_the_caller():
    log = InProcessGhCallLog()

    async def scenario() -> None:
        with log.caller("worktree_sweep"):
            await asyncio.to_thread(log.record, "issue_list")

    asyncio.run(scenario())
    assert log.drain_all().by_caller == {("issue_list", "worktree_sweep"): 1}


def test_a_copied_context_keeps_the_caller_even_after_the_scope_closes():
    log = InProcessGhCallLog()
    with log.caller("format_release"):
        context = contextvars.copy_context()
    context.run(log.record, "pr_view")
    log.record("pr_view")
    assert log.drain_all().by_caller == {
        ("pr_view", "format_release"): 1,
        ("pr_view", "other"): 1,
    }


def test_a_bare_executor_thread_charges_other_the_documented_limit():
    log = InProcessGhCallLog()
    with log.caller("landing"), ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(log.record, "pr_view").result()
    assert log.drain_all().by_caller == {("pr_view", "other"): 1}
