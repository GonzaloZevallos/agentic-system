"""The mark of a conflict-lane `landing` entry (GH-1304).

A conflict lane is a landing-order member that is not the head and resolves its own conflict
with master in parallel; its `landing` entries sit in the same list as the head's and carry one
private mark. This module is the only place that writes the mark (`conflict_lane_entry`) and the
only place that reads it (`is_conflict_lane`).

It imports nothing from the `agentic` package, only the standard library, because it is a leaf:
`landing` imports `rules` and `landing_order`, and `task` imports `landing_order`, so a definition
in `landing` would close an import cycle.

The rule: before a lane entry exists, every reader of the last `landing` entry reads through
`rules.live_landing` or `landing._last_index`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final, overload

_KEY: Final = "conflict_lane"

CONFLICT_LANE_SESSIONS_PER_SHA: Final = 1
"""Lane `sync_master` sessions per upstream sha; declared, not measured."""

CONFLICT_LANE_SESSIONS_MAX: Final = 2
"""Lane `sync_master` sessions over the whole life of a task; declared, not measured."""


@overload
def conflict_lane_entry(entry: dict[str, object]) -> dict[str, object]: ...
@overload
def conflict_lane_entry[Entry: Mapping[str, object]](entry: Entry) -> Entry: ...
def conflict_lane_entry(entry: Mapping[str, object]) -> Mapping[str, object]:
    """A copy of the `landing` entry `entry` marked as a lane entry. The only writer of the
    mark; the input is never changed. A `LandingEntry` (a `TypedDict`, a plain dict at run time)
    comes back as the same type, so no caller narrows the copy."""
    return {**entry, _KEY: True}


def is_conflict_lane(entry: Mapping[str, object]) -> bool:
    """Whether `entry` is a lane entry: its mark is the boolean `True` itself, so a missing mark
    or any other value reads as a head entry. The only reader of the mark."""
    return entry.get(_KEY) is True
