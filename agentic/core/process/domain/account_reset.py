"""The reset time an account-limit error states, as a bounded datetime (ADR-0039, addendum
GH-381 and addendum GH-1455).

The provider's 429 text carries one of two clauses, and `reset_at` reads only those:

- the session form, `resets 5:40am (America/Argentina/Buenos_Aires)`: the next occurrence of
  that local wall time, only when it lies inside the session window (`rules.SESSION_WINDOW`);
- the weekly form, `resets Dec 21, 12pm (America/Argentina/Buenos_Aires)`: a three-letter
  English month, a day and a comma, minutes optional; the year is the one the declared zone
  is in at `observed_at` (the next one when that instant is already past), only when it lies
  inside the weekly window (`rules.WEEK_WINDOW`).

Everything else -- no clause, an unknown zone or month, an impossible date, an hour that is not
a clock hour, a time too far away to be this limit's reset, any other wording -- is `None`, and
`None` always means today's calendar (`rules.ACCOUNT_LIMIT_SCHEDULE`). A parsed time is only a
wait hint: the failure's reason is decided by the HTTP status alone (`rules.failure_reason`),
never here.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .rules import SESSION_WINDOW, SESSION_WINDOW_MARGIN, WEEK_WINDOW

_TIME = (
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<half>[ap]m)\s*\((?P<zone>[A-Za-z0-9_+\-/]+)\)"
)
_CLAUSE = re.compile(rf"resets\s+{_TIME}", re.IGNORECASE)
_DATED_CLAUSE = re.compile(
    rf"resets\s+(?P<month>[A-Za-z]{{3}})\s+(?P<day>\d{{1,2}}),\s*{_TIME}", re.IGNORECASE
)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def reset_at(error: str, observed_at: datetime) -> datetime | None:
    """The stated reset in `error`, in its own zone, strictly after `observed_at` and no
    later than `observed_at` plus its window (session form: `SESSION_WINDOW`, weekly form:
    `WEEK_WINDOW`) and the margin; `None` otherwise.

    `observed_at` must be timezone-aware: a naive one has no instant to compare against,
    so it raises `ValueError` instead of guessing a zone."""
    if observed_at.tzinfo is None:
        raise ValueError("observed_at must be timezone-aware")
    if (match := _CLAUSE.search(error)) is not None:
        return _session_reset(match, observed_at)
    if (match := _DATED_CLAUSE.search(error)) is not None:
        return _dated_reset(match, observed_at)
    return None


def _clock(match: re.Match[str]) -> tuple[int, int, ZoneInfo] | None:
    """The hour (0-23), minute and zone of a clause, `None` when any is not valid."""
    hour, minute = int(match["hour"]), int(match["minute"] or 0)
    if not 1 <= hour <= 12 or minute > 59:
        return None
    hour = hour % 12 + (12 if match["half"].lower() == "pm" else 0)
    try:
        return hour, minute, ZoneInfo(match["zone"])
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


def _session_reset(match: re.Match[str], observed_at: datetime) -> datetime | None:
    clock = _clock(match)
    if clock is None:
        return None
    hour, minute, zone = clock
    today = observed_at.astimezone(zone).date()
    reset = datetime(today.year, today.month, today.day, hour, minute, tzinfo=zone)
    if reset <= observed_at:
        tomorrow = today + timedelta(days=1)
        reset = datetime(tomorrow.year, tomorrow.month, tomorrow.day, hour, minute, tzinfo=zone)
    if reset > observed_at + SESSION_WINDOW + SESSION_WINDOW_MARGIN:
        return None
    return reset


def _dated_reset(match: re.Match[str], observed_at: datetime) -> datetime | None:
    clock = _clock(match)
    month = match["month"].lower()
    if clock is None or month not in _MONTHS:
        return None
    hour, minute, zone = clock
    year = observed_at.astimezone(zone).year
    for candidate_year in (year, year + 1):
        try:
            reset = datetime(
                candidate_year,
                _MONTHS.index(month) + 1,
                int(match["day"]),
                hour,
                minute,
                tzinfo=zone,
            )
        except ValueError:
            return None  # an impossible day (Feb 29 in a common year, Nov 31): no reset
        if reset > observed_at:
            break
    else:
        return None
    if reset > observed_at + WEEK_WINDOW + SESSION_WINDOW_MARGIN:
        return None
    return reset
