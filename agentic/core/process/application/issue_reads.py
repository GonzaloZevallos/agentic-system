"""The poller's `issue_state` read, served from the issue-read cache (GH-1239).

`CachedIssueStates` is a Decorator over a `Tracker`: it changes one method, `issue_state`, and
delegates every other. It is built once per round and handed only to the first `_blocked` call of
`gather_launches` and `gather_orphans` (through the served ports and reader of `poll.run_once`);
no other reader of the round ever sees it. A queued issue is served only when the stamp of the
round's queue read equals the entry's and the entry is inside its TTL (`issue_cache.served`); any
other read goes live and is stored, an issue that is not OPEN dropping its entry."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime

from ..domain import hold, issue_cache
from ..domain.issue_cache import IssueCacheEntry
from .issue_cache import state_of
from .ports import IssueState, Ports, Tracker
from .round_reads import RoundReads


class CachedIssueStates:
    def __init__(
        self,
        tracker: Tracker,
        entries: Mapping[int, IssueCacheEntry],
        stamps: Mapping[int, str],
        now: datetime,
    ) -> None:
        self._tracker = tracker
        self._entries = dict(entries)
        self._stamps = stamps
        self._now = now
        self._memo: dict[int, IssueState] = {}
        self._served: set[int] = set()

    @property
    def served_numbers(self) -> frozenset[int]:
        """The numbers this round answered from an entry."""
        return frozenset(self._served)

    @property
    def entries(self) -> dict[int, IssueCacheEntry]:
        """The entries as the round leaves them: the loaded ones, with what it stored or dropped."""
        return dict(self._entries)

    def issue_state(self, number: int) -> IssueState:
        known = self._memo.get(number)
        if known is not None:
            return known
        stamp = self._stamps.get(number, "")  # known before the read: a later change is a miss
        entry = self._entries.get(number)
        if entry is not None and issue_cache.served(entry, stamp, self._now):
            self._served.add(number)
            state = state_of(entry)
        else:
            state = self._tracker.issue_state(number)
            kept = issue_cache.entry_of(number, stamp, state, self._now)
            if kept is None:
                self._entries.pop(number, None)
            else:
                self._entries[number] = kept
        self._memo[number] = state
        return state

    def __getattr__(self, name: str) -> Callable[..., object]:
        """Every other `Tracker` method is the wrapped tracker's own (a method, never data); a
        test over the `Tracker` protocol's members keeps the list of them honest."""
        return getattr(self._tracker, name)


@dataclass(frozen=True)
class ServedRound:
    """What the round's first `_blocked` judgement reads through: the `ports` whose tracker is the
    decorator, the `reads` over them, the `states` that know what was served and the round's
    `held` issues. `rejudged` says whether a judgement must be made again from the live ports."""

    ports: Ports
    reads: RoundReads
    states: CachedIssueStates
    held: frozenset[int]

    def rejudged(self, number: int, blockers: Iterable[int]) -> bool:
        """True when `number` or one of its blockers was served from an entry and `number` is not
        held: a held issue cannot launch, so only its weight and its hold line use the entry."""
        served = self.states.served_numbers
        return issue_cache.rejudge_due(
            number in served or any(b in served for b in blockers), hold.held(number, self.held)
        )


def serve_round(
    ports: Ports,
    entries: Mapping[int, IssueCacheEntry],
    stamps: Mapping[int, str],
    now: datetime,
    held: frozenset[int],
) -> ServedRound:
    """The decorator over `ports.tracker`, with the ports and the reader that carry it."""
    states = CachedIssueStates(ports.tracker, entries, stamps, now)
    served_ports = replace(ports, tracker=states)
    return ServedRound(served_ports, RoundReads(served_ports.tracker), states, held)
