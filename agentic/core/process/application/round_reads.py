"""The round's one read of each issue (GH-1238).

`RoundReads` is the poller's per-round reader of `Tracker.issue_state`: the first read of a
number in the round is the snapshot every later caller of that round sees, a failed one
included. It is built once per `run_once`, under `registry.exclusive()`, after every tracker
write of the round, and dropped with it: single-threaded by construction (the gatherers under
the lock run one after another), one round, one thread, never shared or kept past the round.

It is not a cache across rounds and takes the tracker as given: whatever the tracker's own
composition does to serve a read is not its business.
"""

from __future__ import annotations

from .ports import IssueState, Tracker

_CACHED_FAILURES = (ValueError, OSError, KeyError)
"""The failures that stand for the round: `gh`'s own failure shape (`TrackerCallFailed` is a
`ValueError`), an `OSError` and a `KeyError`. Anything else propagates and is read again."""


class RoundReads:
    """`state(number)` asks the tracker at most once per number; later callers get the same
    `IssueState`, or the stored exception raised again with its traceback reset."""

    def __init__(self, tracker: Tracker) -> None:
        self._tracker = tracker
        self._states: dict[int, IssueState] = {}
        self._failures: dict[int, ValueError | OSError | KeyError] = {}

    def state(self, number: int) -> IssueState:
        known = self._states.get(number)
        if known is not None:
            return known
        failure = self._failures.get(number)
        if failure is not None:
            raise failure.with_traceback(None)
        try:
            state = self._tracker.issue_state(number)
        except _CACHED_FAILURES as exc:
            self._failures[number] = exc
            raise
        self._states[number] = state
        return state

    def failed(self, number: int) -> bool:
        """Whether the round's read of `number` failed and that failure stands."""
        return number in self._failures
