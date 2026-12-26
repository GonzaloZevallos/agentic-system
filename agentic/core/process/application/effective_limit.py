"""The machine's run limit, over the store: reading the one in force now and who says so
(GH-1636), and setting, clearing and showing it for `agentic runs-limit` (GH-1637). The
instants compared here are aware, and `now` is the caller's."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from ..domain.run_limit import LimitSource, ManualLimit, limit_in_force
from .ports import RunLimitStore


class LimitSetting(Protocol):
    """The part of the shared `Configuration` the accessor reads."""

    max_concurrent_runs: int


@dataclass(frozen=True)
class EffectiveLimit:
    limit: int
    source: LimitSource
    until: datetime | None
    notes: tuple[str, ...]


def effective_limit(store: RunLimitStore, cfg: LimitSetting, now: datetime) -> EffectiveLimit:
    """One read of `store`: the limit, its source and end, and a note per damaged file. The
    setting is the last fallback, and this is where it is read (GH-1637)."""
    stored = store.read()
    chosen = limit_in_force(stored.manual, stored.automatic, cfg.max_concurrent_runs, now)
    return EffectiveLimit(chosen.limit, chosen.source, chosen.until, stored.notes)


def set_limit(store: RunLimitStore, value: int, until: datetime | None, now: datetime) -> list[str]:
    """Stores the manual limit `value`, with no end when `until` is `None`, and returns the
    lines to print. `ValueError`, with nothing written, for a `value` under 1 or an `until`
    that is not after `now`; a failed write raises."""
    if until is not None and until <= now:
        raise ValueError("--until is not after now")
    store.set_manual(ManualLimit(value, now, until))
    end = "with no end" if until is None else f"until {until.isoformat()}"
    return [
        f"run limit set to {value}, {end}",
        "the evaluation launcher does not obey this limit yet (#1641)",
    ]


def clear_limit(store: RunLimitStore) -> list[str]:
    """Removes the manual value, set or not, and returns the lines to print; a failed
    removal raises."""
    store.clear_manual()
    return ["no manual run limit is set now"]


def show_limit(
    store: RunLimitStore, cfg: LimitSetting, directory: Path, now: datetime
) -> list[str]:
    """The lines of the limit in force at `now`: the number, who says so, its end, the
    `directory` the values live in and a note per damaged file."""
    shown = effective_limit(store, cfg, now)
    source = f"source: {shown.source}"
    if shown.source == "setting":
        source += " (AGENTIC_MAX_CONCURRENT_RUNS of this invocation)"
    return [
        f"limit: {shown.limit}",
        source,
        "no end" if shown.until is None else f"until {shown.until.isoformat()}",
        f"directory: {directory}",
        *(f"note: {note}" for note in shown.notes),
    ]
