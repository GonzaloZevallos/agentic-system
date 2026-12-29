"""The notice around a reflection run (ADR-0043): after three failed runs in a row one issue
opens in the product's tracker, later failures update it, and the first run that works closes
it. The run's outcome or exception always comes out as it went in.

The debt (`pending`) is saved before the tracker is touched and cleared only after a
confirmed result, so a crash or a failed call leaves it for a later run. The issue, the
record and the stderr line hold only system-owned words, class names and counts."""

from __future__ import annotations

import sys
from collections.abc import Awaitable
from dataclasses import replace

from ..domain.footprint import issue_number
from ..domain.reflection_health import (
    FAILURE_THRESHOLD,
    NOTICE_MARKER,
    NOTICE_TITLE,
    ReflectionHealth,
    Verdict,
    classify_finished,
    classify_raised,
    transition,
)
from .ports import Inbox, ReflectionRecord, Tracker
from .reflect_run import Outcome

_CLOSING = "The playbook reflection worked again, so this closes."


async def with_failure_notice(
    run: Awaitable[Outcome],
    record: ReflectionRecord,
    inbox: Inbox,
    tracker: Tracker,
    product: str,
    now: str,
) -> Outcome:
    """Await `run`, keep the product's failure streak and bring the tracker in line with it.
    A `BaseException` passes through with the record neither read nor written."""
    try:
        outcome = await run
    except Exception as error:
        _notice(error, record, inbox, tracker, product, now)
        raise
    _notice(outcome, record, inbox, tracker, product, now)
    return outcome


def _notice(
    ended: Outcome | Exception,
    record: ReflectionRecord,
    inbox: Inbox,
    tracker: Tracker,
    product: str,
    now: str,
) -> None:
    """The notice's own work. Its failures never reach the caller: one stderr line with the
    class name, and the debt stays for a later run."""
    try:
        verdict = _verdict(ended)
        prior = record.load(product)
        current = transition(prior, verdict, now)
        if current is None:
            return
        if current != prior:
            record.save(product, current)
        # Below the threshold the tracker is left alone, even with a debt.
        if not current.pending or 0 < current.streak < FAILURE_THRESHOLD:
            return
        issue = _settle(current, inbox, tracker)
        record.save(product, replace(current, issue=issue, pending=False))
    except Exception as error:
        print(
            f"agentic: reflect: the failure notice was not completed: {type(error).__name__}",
            file=sys.stderr,
        )


def _verdict(ended: Outcome | Exception) -> Verdict:
    if isinstance(ended, Exception):
        return classify_raised(type(ended).__name__)
    return classify_finished(
        reflected=ended.reflected,
        failed=ended.failed,
        stopped=ended.stopped,
        read_playbooks=ended.read_playbooks,
    )


def _settle(current: ReflectionHealth, inbox: Inbox, tracker: Tracker) -> int | None:
    """Make the open issues agree with the streak; returns the number of the one left open.
    The lookup is by title and marker, never by the stored number."""
    matches = sorted(
        number
        for ref in inbox.open_issue_refs()
        if ref.title == NOTICE_TITLE
        and NOTICE_MARKER in ref.body
        and (number := issue_number(ref.url)) is not None
    )
    if not current.streak:
        for number in matches:
            # An id the tracker cannot parse is ignored silently: it must be `GH-<number>`.
            tracker.close_issue(f"GH-{number}", comment=_CLOSING)
        return None
    if matches:
        tracker.update_issue_body(matches[0], _body(current))
        return matches[0]
    return issue_number(tracker.open_issue(NOTICE_TITLE, _body(current)))


def _body(current: ReflectionHealth) -> str:
    return (
        f"{NOTICE_MARKER}\n\n"
        f"`agentic reflect` has failed {current.streak} runs in a row.\n\n"
        f"- Last failure: {current.failed_at}\n"
        f"- Cause: {current.cause}\n\n"
        "The stderr of the run has the detail.\n\n"
        "This issue closes by itself on the next reflection that has work and reads the "
        "playbooks. Running `agentic reflect` when it has nothing to do does not close it.\n"
    )
