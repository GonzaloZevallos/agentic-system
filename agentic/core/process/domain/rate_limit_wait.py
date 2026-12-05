"""What `gh api rate_limit` said, as a value (GH-1157), and the poller's wait through a GitHub
rate limit decided from it (GH-988, ADR-0050 addendum).

Pure: no I/O, no clock, no environment. The instant `now` (epoch seconds) and the raw value of
`AGENTIC_RATE_WAIT` come in as arguments."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType

from .rate_limit import reset_offset


@dataclass(frozen=True)
class RateLimitReading:
    """The resources of one `gh api rate_limit` document: resource name -> (`remaining`,
    `reset` in epoch seconds). Immutable: the mapping is a read-only copy of what it was built
    from, so a reading that crossed threads cannot change under its reader."""

    resources: Mapping[str, tuple[int, float]]

    def __post_init__(self) -> None:
        object.__setattr__(self, "resources", MappingProxyType(dict(self.resources)))


POLLER_RESOURCES = ("core", "graphql")
RATE_WAIT_ENV = "AGENTIC_RATE_WAIT"
RATE_WAIT_CAP_S = 3600.0
_BACKOFF_BASE_S = 60.0
_BACKOFF_CAP_S = 900.0
_BACKOFF_MAX_DOUBLINGS = 10  # 60 * 2**10 is far over the cap; no count may overflow the float


@dataclass(frozen=True)
class RateWait:
    """The poller's wait through a GitHub rate limit: no round runs before `until` (epoch
    seconds). `consecutive` counts the limited rounds in a row that fell to the backoff: it
    outlives the wait, so the next backoff doubles, and the first clean round drops the whole
    value (`advance` gives `None`)."""

    until: float
    consecutive: int


def _stated_instant(stated: datetime | None) -> float | None:
    """`stated` as epoch seconds; `None` without one or when it is naive (no instant to trust)."""
    if stated is None or stated.tzinfo is None:
        return None
    return stated.timestamp()


def _decide(
    reading: RateLimitReading | None,
    now: float,
    product_key: str,
    consecutive: int,
    stated: datetime | None,
) -> tuple[float, bool]:
    """The seconds of the wait and whether it is the backoff branch. The first branch that
    applies: a poller resource at zero (its latest reset), the stated reset, the backoff.
    Each reset gets the product's offset; the whole is capped at `RATE_WAIT_CAP_S`."""
    offset = reset_offset(product_key).total_seconds()
    resets = [
        reset
        for name in POLLER_RESOURCES
        if reading is not None and name in reading.resources
        for remaining, reset in [reading.resources[name]]
        if remaining == 0 and math.isfinite(reset)
    ]
    if resets:
        return min(max(max(resets) - now, 0.0) + offset, RATE_WAIT_CAP_S), False
    instant_at = _stated_instant(stated)
    if instant_at is not None:
        return min(max(instant_at - now, 0.0) + offset, RATE_WAIT_CAP_S), False
    backoff = min(_BACKOFF_BASE_S * 2 ** min(consecutive, _BACKOFF_MAX_DOUBLINGS), _BACKOFF_CAP_S)
    return min(backoff, RATE_WAIT_CAP_S), True


def rate_limit_wait(
    reading: RateLimitReading | None,
    now: float,
    product_key: str,
    consecutive: int,
    stated: datetime | None = None,
) -> float:
    """Seconds to wait after a limited round, from `now` (epoch seconds). A `reading` with a
    `POLLER_RESOURCES` entry at `remaining == 0`: until the latest such reset, plus the offset
    of `rate_limit.reset_offset(product_key)`. Otherwise the `stated` reset (the
    `TrackerRateLimited` one), same offset. Otherwise (a secondary limit, an unreadable
    reading, no stated reset) `min(60 * 2**consecutive, 900)`. A reset in the past counts as
    zero. Every branch is capped at 3600 s. Pure."""
    return _decide(reading, now, product_key, consecutive, stated)[0]


def advance(
    state: RateWait | None,
    limited: bool,
    reading: RateLimitReading | None,
    now: float,
    key: str,
    stated: datetime | None = None,
) -> RateWait | None:
    """The wait after a round: `None` when the round was not limited (a clean round, so the
    count is gone). When limited, a wait ending `rate_limit_wait(...)` seconds after `now`,
    from the `consecutive` of `state` (which may be a wait already over); the count rises by
    one only on the backoff branch and is kept on the two reset branches. Pure."""
    if not limited:
        return None
    before = state.consecutive if state is not None else 0
    seconds, backoff = _decide(reading, now, key, before, stated)
    return RateWait(until=now + seconds, consecutive=before + 1 if backoff else before)


def waiting(state: RateWait | None, now: float) -> bool:
    """Whether `now` is before the end of the wait."""
    return state is not None and now < state.until


def encode(wait: RateWait) -> str:
    """`wait` as the value of `AGENTIC_RATE_WAIT`: `<until>:<consecutive>`."""
    return f"{wait.until!r}:{wait.consecutive}"


def decode(raw: str | None, now: float) -> RateWait | None:
    """The wait `raw` (the value of `AGENTIC_RATE_WAIT`) stands for; never raises. `None` for
    an absent or empty value, one that does not parse, a non-finite or negative number, an
    `until` that is not after `now` or lies beyond `now + 3600` (a value this process could
    not have written)."""
    if not raw:
        return None
    until_text, sep, count_text = raw.partition(":")
    try:
        until = float(until_text)
        consecutive = int(count_text) if sep else 0
    except ValueError:
        return None
    if not math.isfinite(until) or until < 0 or consecutive < 0:
        return None
    if until <= now or until > now + RATE_WAIT_CAP_S:
        return None
    return RateWait(until=until, consecutive=consecutive)
