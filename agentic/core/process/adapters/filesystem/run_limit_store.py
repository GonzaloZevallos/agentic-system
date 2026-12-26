"""`FilesystemRunLimitStore`: `manual.json` and `automatic.json` in the directory the caller
built. A write is whole and atomic (a temp file beside it, fsynced, then `os.replace`).
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from ...application.ports import StoredLimits
from ...domain.instant import parse_instant
from ...domain.run_limit import AutomaticLimit, ManualLimit

_MANUAL = "manual.json"
_AUTOMATIC = "automatic.json"


class FilesystemRunLimitStore:
    def __init__(self, directory: Path):
        self.directory = directory

    def read(self) -> StoredLimits:
        notes: list[str] = []
        manual = _read(self.directory / _MANUAL, _manual, notes)
        automatic = _read(self.directory / _AUTOMATIC, _automatic, notes)
        return StoredLimits(manual, automatic, tuple(notes))

    def set_manual(self, limit: ManualLimit) -> None:
        until = None if limit.until is None else limit.until.isoformat()
        body = json.dumps(
            {"value": limit.value, "set_at": limit.set_at.isoformat(), "until": until}
        )
        self.directory.mkdir(parents=True, exist_ok=True)
        handle, temp = tempfile.mkstemp(dir=self.directory, prefix=".tmp-", suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                out.write(body)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temp, self.directory / _MANUAL)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temp)
            raise

    def clear_manual(self) -> None:
        (self.directory / _MANUAL).unlink(missing_ok=True)


def _read[Value](
    path: Path, build: Callable[[dict[str, Any]], Value], notes: list[str]
) -> Value | None:
    """The value of `path`; `None` with no note when it is missing, and `None` with one note
    when it is damaged."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("the top level is not an object")
        return build(raw)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as error:
        notes.append(f"run limit file {path} is damaged: {error}")
        return None


def _require(raw: dict[str, Any], *keys: str) -> None:
    missing = [key for key in keys if key not in raw]
    if missing:
        raise ValueError(f"missing {', '.join(missing)}")


def _manual(raw: dict[str, Any]) -> ManualLimit:
    _require(raw, "value", "set_at", "until")
    until = raw["until"]
    # Only a literal `null` means no end: `parse_instant` also answers `None` for bad input.
    return ManualLimit(
        raw["value"], _instant(raw["set_at"]), None if until is None else _instant(until)
    )


def _automatic(raw: dict[str, Any]) -> AutomaticLimit:
    _require(raw, "limit", "reason", "written_at")
    return AutomaticLimit(raw["limit"], raw["reason"], _instant(raw["written_at"]))


def _instant(value: object) -> datetime:
    instant = parse_instant(value)
    if instant is None:
        raise ValueError("an instant is invalid or has no timezone")
    return instant
