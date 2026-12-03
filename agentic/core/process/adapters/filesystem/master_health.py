"""`FilesystemMasterHealth`: a product's master health (landing trust), one JSON file at a path
the composition built. It reads only through `merge_trust.parse_master_health` and writes only
through `merge_trust.health_mapping`.

Writers may be concurrent (the poller and, later, the merge child, which does not hold
`LOCK_KEY`). Each write is whole and atomic (a temp file beside it, fsynced, then `os.replace`),
so a reader never sees half of one; the last writer wins by design. Keeping an older green from
replacing a newer one is the caller's rule, not this store's.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from pathlib import Path

from ...domain import merge_trust
from ...domain.merge_trust import MasterHealth


class FilesystemMasterHealth:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> MasterHealth | None:
        """The stored health; `None` when the file is missing, unreadable, not JSON, or the
        parser rejects it."""
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            return None
        return merge_trust.parse_master_health(raw)

    def save(self, health: MasterHealth) -> None:
        """Writes `health` whole: a temp file beside the target, fsynced, then `os.replace`.
        On any failure the temp file is removed and the error propagates; the previous file,
        if any, is left intact."""
        body = json.dumps(merge_trust.health_mapping(health))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle, temp = tempfile.mkstemp(dir=self.path.parent, prefix=".tmp-", suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                out.write(body)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temp, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temp)
            raise
