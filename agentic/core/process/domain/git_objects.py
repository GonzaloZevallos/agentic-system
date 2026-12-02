"""The pure decisions for healing empty git loose objects (GH-1295).

After a hard poweroff a product checkout can hold a zero-byte loose object under
`.git/objects`, and while it is there every `git fetch` fails. The adapter that heals it
moves such objects aside and refetches; this module holds only what that adapter decides
from plain values: which names are loose objects, the marker that records a heal in
progress or failed, when a heal is due, and whether a refetch fits the disk. Pure: it
imports only the standard library and the process domain; the filesystem, git and the
clock are the adapter's.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, TypeIs, get_args

from agentic.core.process.domain.instant import parse_instant
from agentic.core.process.domain.scratch import INODE_FLOOR, SpaceReading

# Declared, not measured: how long a failed (or abandoned) heal waits before the next try.
HEAL_RETRY_S = 300
# How long a checkout fsck still finds broken after a `--refetch` is left alone before the
# next one (and before the person's `CheckoutCorrupt` repeats): a refetch downloads the whole
# pack, so six hours caps a checkout that cannot heal at four downloads a day, not 288.
HEAL_CORRUPT_RETRY_S = 6 * 3600

HealState = Literal["moving", "unreachable", "no_space", "corrupt"]
HealDecision = Literal["none", "heal", "wait"]
HealOutcome = Literal["none", "wait", "healed", "unreachable", "no_space", "unhealable"]
HealNote = Literal[
    "",
    "fsck_timed_out",
    "refetch_timed_out",
    "refetch_failed",
    "fetch_failed",
    "refetch_unavailable",
    "refetch_incomplete",
    "refetch_deferred",
    "refetch_contended",
    "move_failed",
]
_STATES = get_args(HealState)
_OUTCOMES = get_args(HealOutcome)
_NOTES = get_args(HealNote)
_FAILURE_STATES: tuple[HealState, ...] = ("unreachable", "no_space")

_HEX_DIR = re.compile(r"[0-9a-f]{2}")
_HEX_FILE = re.compile(r"[0-9a-f]{38}")
_GIT_VERSION = re.compile(r"git version (\d+)\.(\d+)")
_REFETCH_SINCE = (2, 36)


def _is_state(value: object) -> TypeIs[HealState]:
    return value in _STATES


def loose_object(dir_name: str, file_name: str) -> bool:
    """Whether `<dir_name>/<file_name>` under `.git/objects` names a loose object: the
    directory exactly 2 lowercase hex characters and the file exactly 38. A `tmp_obj_*`
    file, `pack` and `info` are not."""
    return _HEX_DIR.fullmatch(dir_name) is not None and _HEX_FILE.fullmatch(file_name) is not None


@dataclass(frozen=True)
class HealMarker:
    """What a heal left behind: `moving` while objects are being moved aside, `unreachable`
    or `no_space` when the refetch failed for that reason, `corrupt` when fsck stayed red
    and a person was asked to look, and when (aware UTC)."""

    state: HealState
    at: datetime

    def __post_init__(self) -> None:
        if self.state not in _STATES:
            raise ValueError(f"state is not one of {_STATES}: {self.state!r}")
        if self.at.utcoffset() != timedelta(0):
            raise ValueError(f"at is not an aware UTC datetime: {self.at!r}")


# What an unreadable marker reads as: a heal that began at the dawn of time and never ended.
_STALE_MOVING = HealMarker("moving", datetime.min.replace(tzinfo=UTC))


def parse_marker(text: str) -> HealMarker:
    """The marker `text` spells (JSON with `state` and `at`, `at` an ISO-8601 instant with an
    offset). Anything unreadable, whatever the reason, reads as a stale `moving` marker
    (`at` = `datetime.min` in UTC) and never raises: a heal that cannot be told apart from
    a dead one is retried."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return _STALE_MOVING
    if not isinstance(data, dict):
        return _STALE_MOVING
    state = data.get("state")
    at = parse_instant(data.get("at"))
    if not _is_state(state) or at is None:
        return _STALE_MOVING
    try:
        return HealMarker(state, at.astimezone(UTC))
    except OverflowError:
        return _STALE_MOVING


def render_marker(marker: HealMarker) -> str:
    """The text `parse_marker` reads back to an equal marker."""
    return json.dumps({"at": marker.at.isoformat(), "state": marker.state}, sort_keys=True)


def heal_due(
    marker: HealMarker | None, now: datetime, found: bool, window_s: float
) -> HealDecision:
    """Whether to heal now, wait, or do nothing, from the marker (if any), the clock, whether
    empty loose objects were `found`, and `window_s`, how long a `moving` heal is trusted to
    still be running. `age` is `now - marker.at`, never below zero (a marker from the future
    is age 0). In this order:

    1. A failure marker (`unreachable`, `no_space`): `heal` when the retry is due
       (`age >= HEAL_RETRY_S`), otherwise `wait`. `found` is ignored: a failed refetch must
       not rerun on every round.
    2. A `moving` marker that is young (`age < window_s`): `heal`, whatever `found` says.
    3. A `moving` marker that is not young (`age >= window_s`): `heal` when `found`;
       otherwise `heal` when the retry is due (`age >= HEAL_RETRY_S`), else `wait`.
    4. No marker: `heal` when `found`, otherwise `none`.

    A `corrupt` marker comes before 1: young (`age < HEAL_CORRUPT_RETRY_S`) it is `heal`
    when `found` (a new empty object is worth moving and checking) and `wait` otherwise;
    from `HEAL_CORRUPT_RETRY_S` on it is `heal`.

    Raises `ValueError` for a `now` that is not aware UTC or a `window_s` that is not
    positive."""
    if now.utcoffset() != timedelta(0):
        raise ValueError(f"now is not an aware UTC datetime: {now!r}")
    if window_s <= 0:
        raise ValueError(f"window_s is not positive: {window_s!r}")
    if marker is None:
        return "heal" if found else "none"
    age_s = max(now - marker.at, timedelta(0)).total_seconds()
    if marker.state == "corrupt":
        return "heal" if found or age_s >= HEAL_CORRUPT_RETRY_S else "wait"
    retry_due = age_s >= HEAL_RETRY_S
    if marker.state in _FAILURE_STATES:
        return "heal" if retry_due else "wait"
    if age_s < window_s:
        return "heal"
    if found or retry_due:
        return "heal"
    return "wait"


def refetch_fits(reading: SpaceReading, floor_bytes: int, pack_bytes: int) -> bool:
    """Whether a refetch of `pack_bytes` leaves `floor_bytes` free
    (`free_bytes >= floor_bytes + pack_bytes`) and the volume at or above `INODE_FLOOR`
    free inodes. Raises `ValueError` for a negative size."""
    if floor_bytes < 0 or pack_bytes < 0:
        raise ValueError(f"sizes in bytes cannot be negative: {floor_bytes!r}, {pack_bytes!r}")
    return reading.free_bytes >= floor_bytes + pack_bytes and reading.free_inodes >= INODE_FLOOR


def refetch_supported(version_text: str) -> bool:
    """Whether the output of `git --version` names git 2.36 or later, the first with
    `fetch --refetch`. Text that names no version is False: no refetch on a guess."""
    found = _GIT_VERSION.match(version_text.strip())
    if found is None:
        return False
    return (int(found.group(1)), int(found.group(2))) >= _REFETCH_SINCE


def refetch_due(last_refetch_at: datetime | None, now: datetime) -> bool:
    """Whether a `--refetch` may launch: no earlier one (`None`), or the last one began at
    least `HEAL_CORRUPT_RETRY_S` ago. The only decision that lets a refetch run. Raises
    `ValueError` for a `now` or a stamp that is not aware UTC."""
    if now.utcoffset() != timedelta(0):
        raise ValueError(f"now is not an aware UTC datetime: {now!r}")
    if last_refetch_at is None:
        return True
    if last_refetch_at.utcoffset() != timedelta(0):
        raise ValueError(f"last_refetch_at is not an aware UTC datetime: {last_refetch_at!r}")
    return now - last_refetch_at >= timedelta(seconds=HEAL_CORRUPT_RETRY_S)


@dataclass(frozen=True)
class HealReport:
    """What one heal round did: its `outcome`, how many empty objects it `moved` aside and a
    `note` on why it stopped early (`''` when it did not).

    `healed` means connectivity was verified by `git fsck --connectivity-only`, not that
    the content of every object was verified."""

    outcome: HealOutcome
    moved: int
    note: HealNote

    def __post_init__(self) -> None:
        if self.outcome not in _OUTCOMES:
            raise ValueError(f"outcome is not one of {_OUTCOMES}: {self.outcome!r}")
        if self.note not in _NOTES:
            raise ValueError(f"note is not one of {_NOTES}: {self.note!r}")
        if self.moved < 0:
            raise ValueError(f"moved is negative: {self.moved!r}")
