"""The empty-object heal of a product checkout (GH-1295): what `GitWorkspace.heal_objects`
delegates to. The only module that reads or writes the heal marker, `heal.lock` and the
quarantine directory. It reads no environment variable: git's arrives through `env`."""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path

from ...application.ports import FreeSpace
from ...domain.git_objects import HealReport


def heal(
    product_dir: Path,
    *,
    quarantine: Path,
    free_space: FreeSpace,
    floor_bytes: int,
    window_s: float,
    env: Callable[[], Mapping[str, str]],
    remote: Callable[[], str | None],
    fetch: Callable[[str], str | None],
    git: Callable[..., subprocess.CompletedProcess[str]],
    clock: Callable[[], datetime],
) -> HealReport:
    raise NotImplementedError
