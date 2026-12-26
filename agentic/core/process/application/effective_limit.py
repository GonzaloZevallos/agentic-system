"""The run limit in force now and who says so (GH-1636), read from the store."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from ..domain.run_limit import LimitSource, limit_in_force
from .ports import RunLimitStore


@dataclass(frozen=True)
class EffectiveLimit:
    limit: int
    source: LimitSource
    until: datetime | None
    notes: tuple[str, ...]


def effective_limit(
    store: RunLimitStore, max_concurrent_runs: int, now: datetime
) -> EffectiveLimit:
    """One read of `store`: the limit, its source and end, and a note per damaged file."""
    stored = store.read()
    chosen = limit_in_force(stored.manual, stored.automatic, max_concurrent_runs, now)
    return EffectiveLimit(chosen.limit, chosen.source, chosen.until, stored.notes)
