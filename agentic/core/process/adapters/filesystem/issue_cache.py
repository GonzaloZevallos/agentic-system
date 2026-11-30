"""`FilesystemIssueReadCache`: the poller's issue-read cache, one JSON file at a path the
caller built (GH-1239). It never derives a name: a later part builds the path.

Single writer: only the poller, holding `poll.LOCK_KEY`, writes it, with one path per product;
there is no merge on save, so two writers on one path would silently lose entries. A file that
is unreadable, corrupt or of another version loads as empty and the next save replaces it. The
file is written whole and atomically (a temp file beside it, then `os.replace`), and only when
the set differs from what the last `load` returned or the last `save` wrote.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path

from ...domain.issue_cache import IssueCacheEntry, decode, encode


class FilesystemIssueReadCache:
    def __init__(self, path: Path):
        self.path = path
        self._known: dict[int, IssueCacheEntry] | None = None

    def load(self) -> dict[int, IssueCacheEntry]:
        """The saved entries; empty when the file is missing, unreadable, corrupt or of another
        version."""
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self._known = {}
            return {}
        except (OSError, UnicodeError, ValueError, RecursionError):
            self._known = None  # unreadable or corrupt: the next save replaces it
            return {}
        entries = decode(raw)
        # A file that does not decode whole (another version, a dropped entry) is replaced by
        # the next save even if the set it holds is the same.
        self._known = dict(entries) if raw == encode(entries) else None
        return entries

    def save(self, entries: Mapping[int, IssueCacheEntry]) -> None:
        """Writes `entries` whole, atomically, unless they equal what was last loaded or saved."""
        wanted = dict(entries)
        if wanted == self._known:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle, temp = tempfile.mkstemp(dir=self.path.parent, prefix=".tmp-", suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                out.write(json.dumps(encode(wanted)))
                out.flush()
                os.fsync(out.fileno())
            os.replace(temp, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                Path(temp).unlink(missing_ok=True)
            raise
        self._known = wanted
