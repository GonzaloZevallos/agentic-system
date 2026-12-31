"""What a reflection run says about the health of the reflection, and what its durable record
becomes after it.

Seam: `classify_finished / classify_raised / transition / ReflectionHealth.to_data / from_data`."""

from __future__ import annotations

import pytest

from agentic.core.process.domain import reflection_health as rh


def finished(*, reflected=0, failed=0, stopped="", read_playbooks=False):
    return rh.classify_finished(
        reflected=reflected, failed=failed, stopped=stopped, read_playbooks=read_playbooks
    )


def test_a_run_that_raised_is_a_failure_named_by_the_exception_class():
    assert rh.classify_raised("RuntimeError") == rh.Verdict(
        "failure", "the run raised RuntimeError"
    )


def test_a_stopped_batch_is_a_failure_even_after_a_task_succeeded():
    assert finished(reflected=1, stopped="OSError", read_playbooks=True) == rh.Verdict(
        "failure", "the environment stopped the batch: OSError"
    )


def test_a_stopped_batch_wins_over_every_task_failing():
    assert finished(reflected=2, failed=2, stopped="OSError").cause == (
        "the environment stopped the batch: OSError"
    )


def test_a_batch_where_every_task_failed_is_a_failure_with_the_two_counts():
    assert finished(reflected=2, failed=2, read_playbooks=True) == rh.Verdict(
        "failure", "every task of the batch failed: 2 of 2"
    )


@pytest.mark.parametrize(("reflected", "failed"), [(0, 0), (3, 2)])
def test_a_run_that_read_the_playbooks_is_a_success(reflected, failed):
    assert finished(reflected=reflected, failed=failed, read_playbooks=True) == rh.Verdict(
        "success"
    )


@pytest.mark.parametrize(("reflected", "failed"), [(0, 0), (3, 2)])
def test_anything_else_says_neither(reflected, failed):
    assert finished(reflected=reflected, failed=failed) == rh.Verdict("neither")


def test_the_cause_is_scrubbed_before_it_is_kept():
    assert rh.classify_raised("Odd`Name").cause == "the run raised OddName"


FAILURE = rh.Verdict("failure", "the run raised RuntimeError")
SUCCESS = rh.Verdict("success")
NEITHER = rh.Verdict("neither")


def health(streak=0, issue=None, cause="old", failed_at="then", pending=False):
    return rh.ReflectionHealth(streak, issue, cause, failed_at, pending)


@pytest.mark.parametrize(
    ("streak", "pending_after"),
    [(0, False), (1, False), (2, True), (3, True)],
    ids=["first", "second", "third", "fourth"],
)
def test_a_failure_grows_the_streak_and_owes_a_notice_from_the_third_on(streak, pending_after):
    assert rh.transition(health(streak), FAILURE, "now") == health(
        streak + 1, cause=FAILURE.cause, failed_at="now", pending=pending_after
    )


def test_a_failure_after_a_success_starts_the_streak_again():
    recovered = rh.transition(health(1, issue=7), SUCCESS, "then")
    assert rh.transition(recovered, FAILURE, "now") == health(
        1, issue=7, cause=FAILURE.cause, failed_at="now"
    )


def test_a_failure_below_the_threshold_keeps_an_existing_debt_and_the_issue():
    after = rh.transition(health(0, issue=7, pending=True), FAILURE, "now")
    assert after == health(1, issue=7, cause=FAILURE.cause, failed_at="now", pending=True)


@pytest.mark.parametrize(
    ("streak", "pending", "pending_after"),
    [(2, False, False), (3, False, True), (4, False, True), (1, True, True), (0, False, False)],
    ids=["below", "at-threshold", "above", "while-pending", "second-success"],
)
def test_a_success_resets_the_streak_and_keeps_the_rest(streak, pending, pending_after):
    after = rh.transition(health(streak, issue=7, pending=pending), SUCCESS, "now")
    assert after == health(0, issue=7, pending=pending_after)


def test_a_run_that_says_neither_leaves_the_record_as_it_was():
    prior = health(2, issue=7, pending=True)
    assert rh.transition(prior, NEITHER, "now") == prior


def test_a_run_that_says_neither_with_no_record_leaves_nothing_to_save():
    assert rh.transition(None, NEITHER, "now") is None


def test_a_first_failure_with_no_record_already_owes_a_lookup():
    assert rh.transition(None, FAILURE, "now") == health(
        1, cause=FAILURE.cause, failed_at="now", pending=True
    )


def test_a_success_with_no_record_already_owes_a_lookup():
    assert rh.transition(None, SUCCESS, "now") == health(0, cause="", failed_at="", pending=True)


def data(**changed):
    return {
        "version": 1,
        "streak": 3,
        "issue": 7,
        "cause": "c",
        "failed_at": "t",
        "pending": True,
        **changed,
    }


def test_a_record_is_written_as_the_six_keys_and_read_back():
    record = health(3, issue=7, cause="c", failed_at="t", pending=True)
    assert record.to_data() == data()
    assert rh.ReflectionHealth.from_data(data()) == record


def test_a_record_with_no_issue_still_writes_the_key():
    record = health(0, cause="", failed_at="")
    assert record.to_data() == data(streak=0, issue=None, cause="", failed_at="", pending=False)
    assert rh.ReflectionHealth.from_data(record.to_data()) == record


@pytest.mark.parametrize(
    "raw",
    [
        None,
        [],
        "text",
        *({k: v for k, v in data().items() if k != gone} for gone in data()),
        data(extra=1),
        data(version=2),
        data(version=True),
        data(version=1.0),
        data(streak=True),
        data(streak=-1),
        data(streak="3"),
        data(streak=1.5),
        data(issue=True),
        data(issue=0),
        data(issue=-4),
        data(issue="7"),
        data(cause=None),
        data(failed_at=5),
        data(pending=1),
        data(pending=None),
    ],
)
def test_malformed_data_reads_as_no_record(raw):
    assert rh.ReflectionHealth.from_data(raw) is None
