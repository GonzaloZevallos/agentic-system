"""The in-process `GhCallLog` (GH-990): counts under one lock. No process starts here."""

from __future__ import annotations

import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from types import MappingProxyType

from ...domain.gh_calls import GH_CALL_KINDS, DrainedCalls, GhCaller, GhCallKind

_CALLER: ContextVar[GhCaller] = ContextVar("gh_call_caller", default="other")


class InProcessGhCallLog:
    """Counts `gh` launches by kind and by caller for this process. `record` and the drains
    share one lock, so a count recorded while a drain runs lands in this drain or the next,
    never in neither."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts: dict[tuple[GhCallKind, GhCaller], int] = {}

    @contextmanager
    def caller(self, c: GhCaller) -> Iterator[None]:
        """Charge the `record` calls made inside this `with` to `c`, then restore the caller
        that was current. For synchronous `with` blocks only: the caller follows the context
        of the code inside the block (`asyncio.to_thread` and `copy_context().run` carry it),
        not a thread a bare executor starts, which charges `other`."""
        token = _CALLER.set(c)
        try:
            yield
        finally:
            _CALLER.reset(token)

    def record(self, kind: GhCallKind) -> None:
        key = (kind, _CALLER.get())
        with self._lock:
            self._counts[key] = self._counts.get(key, 0) + 1

    def drain_all(self) -> DrainedCalls:
        """The counts since the last drain: every kind in `totals`, the non-zero (kind,
        caller) counts in `by_caller`; read-only; taken and reset under one lock hold."""
        with self._lock:
            taken = self._counts
            self._counts = {}
        totals = dict.fromkeys(GH_CALL_KINDS, 0)
        for (kind, _), n in taken.items():
            totals[kind] += n
        return DrainedCalls(totals=MappingProxyType(totals), by_caller=MappingProxyType(taken))

    def drain(self) -> Mapping[GhCallKind, int]:
        """The totals since the last drain, every kind present, read-only; resets them."""
        return self.drain_all().totals


__all__ = ["InProcessGhCallLog"]
