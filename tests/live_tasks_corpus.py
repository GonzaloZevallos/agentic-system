"""A synthetic task corpus for the poller's cost (GH-1498), a counter of the reads it takes,
and a benchmark: `uv run python -m tests.live_tasks_corpus`. Not collected by pytest.

Before the `LiveTasks` port, on untouched code: 30 live + 390 closed documents, 73 099 452
bytes (over the 64 MiB parse-cache budget), one idle `poll.run_once` round under `cProfile`:

- first round 129.20 s (595 parses, 2520 opens); steady round 45.59 s (210 parses, 2520 opens).
- first, cumulative seconds (calls): run_once 129.20 (1), FilesystemTaskDocuments.load 129.04
  (2520), document.parse 127.95 (595), yaml.safe_load 126.39 (595).
- steady: run_once 45.59 (1), load 45.43 (2520), document.parse 44.46 (210), yaml.safe_load
  43.95 (210). The 35 documents that do not fit the budget are parsed on each of the 6 walks.

After it, the same corpus, wall seconds without a profiler (`--compare`, which skips the
rounds): `ids()` + `load` walk 25.07 s cold (420 parses), 2.17 s steady (35 parses);
`snapshot()` 0.68 s cold (0 parses), 0.013 s steady (0 opens, 420 stats).
"""

from __future__ import annotations

import builtins
import cProfile
import io
import os
import pstats
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agentic.core.process.adapters.filesystem import FilesystemTaskDocuments
from agentic.core.process.application.ports import Upstream
from agentic.core.process.domain import document

# About the size and the frontmatter share of a real closed task of this repo.
REALISTIC_SIZE = 180_000
_FRONTMATTER_SHARE = 0.3
_WORDS = 'the review found that: a "quoted" value, the plan\'s brief and its seams '
HOUR_NS = 3_600 * 1_000_000_000


def aged() -> int:
    """A clock an hour ahead, so files just written are outside the racy window."""
    return time.time_ns() + HOUR_NS


def _text(size: int) -> str:
    return (_WORDS * (size // len(_WORDS) + 1))[:size]


def task_state(task_id: str, size: int) -> dict[str, Any]:
    """A done task of about `size` bytes once rendered."""
    row = 600
    rows = max(1, int(size * _FRONTMATTER_SHARE) // (2 * row))
    body = max(100, int(size * (1 - _FRONTMATTER_SHARE)) // 3)
    return {
        "id": task_id,
        "title": "a task",
        "description": _text(body),
        "status": "done",
        "runs": [
            {"role": "Developer", "section": _text(row - 200), "cost_usd": 1.5, "session_id": "s"}
            for _ in range(rows)
        ],
        "findings": [
            {"id": f"F{n}", "status": "open", "text": _text(row - 100)} for n in range(rows)
        ],
        "sections": {"Developer": _text(body), "Tech Lead": _text(body)},
    }


def build(product_dir: Path, *, live: int, closed: int, size: int = REALISTIC_SIZE) -> None:
    """`closed` closed tasks (GH-1 on) and then `live` live ones under `product_dir`."""
    tasks = product_dir / document.TASKS_SUBDIR
    tasks.mkdir(parents=True, exist_ok=True)
    for number in range(1, closed + live + 1):
        task_id = f"GH-{number}"
        text = document.render(task_state(task_id, size))
        if number <= closed:
            text = document.record_closure(text, {"closed_at": "2026-10-01T00:00:00Z"})
        (tasks / f"{task_id}.md").write_text(text, encoding="utf-8")


@dataclass
class Counts:
    """Calls on `*.md` paths only (`ids()` also stats the directory), by task id."""

    opens: Counter[str] = field(default_factory=Counter)
    stats: Counter[str] = field(default_factory=Counter)
    parses: Counter[str] = field(default_factory=Counter)


@contextmanager
def counting() -> Iterator[Counts]:
    """Counts `os.open`/`open`, `os.stat` and `document.parse` while the block runs."""
    counts = Counts()

    def spy(real: Any, seen: Counter[str], at: int = 0) -> Any:
        def call(*args: Any, **kwargs: Any) -> Any:
            if len(args) > at and isinstance(args[at], str | os.PathLike):
                path = Path(os.fsdecode(args[at]))
                if path.suffix == ".md":
                    seen[path.stem] += 1
            return real(*args, **kwargs)

        return call

    targets: list[tuple[Any, str, Counter[str], int]] = [
        (os, "open", counts.opens, 0),
        (builtins, "open", counts.opens, 0),
        (io, "open", counts.opens, 0),
        (os, "stat", counts.stats, 0),
        (document, "parse", counts.parses, 1),  # `parse(raw, source)`: the path is the source
    ]
    originals = [getattr(owner, name) for owner, name, _, _ in targets]
    try:
        for (owner, name, seen, at), real in zip(targets, originals, strict=True):
            setattr(owner, name, spy(real, seen, at))
        yield counts
    finally:
        for (owner, name, _, _), real in zip(targets, originals, strict=True):
            setattr(owner, name, real)


def _timed(label: str, action: Any) -> None:
    profile = cProfile.Profile()
    with counting() as counts:
        started = time.perf_counter()
        profile.enable()
        result = action()
        profile.disable()
        seconds = time.perf_counter() - started
    print(
        f"== {label}: {seconds:.2f} s, opens {counts.opens.total()}, "
        f"stats {counts.stats.total()}, parses {counts.parses.total()}; {result!r}"[:300]
    )
    pstats.Stats(profile).sort_stats("cumulative").print_stats(15)


def _compare(root: Path) -> None:
    """Wall seconds, unprofiled, of `snapshot()` next to an `ids()` + `load` walk."""
    walker = FilesystemTaskDocuments(root, clock=aged)
    live = FilesystemTaskDocuments(root, clock=aged)
    actions = {
        "ids + load walk": lambda: [walker.load(task_id) for task_id in walker.ids()],
        "snapshot": live.snapshot,
    }
    for name, action in actions.items():
        for label in ("cold", "steady"):
            with counting() as counts:
                started = time.perf_counter()
                action()
                seconds = time.perf_counter() - started
            print(
                f"== {label} {name}: {seconds:.3f} s, opens {counts.opens.total()}, "
                f"stats {counts.stats.total()}, parses {counts.parses.total()}"
            )


def main(live: int = 30, closed: int = 390, *, rounds: bool = True) -> None:
    from tests.core.process.application.test_poll import ESCALATED_AT, _cfg, _round
    from tests.fakes import FakeLauncher, MemoryRunRegistry, MemoryTracker, memory_ports

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        build(root, live=live, closed=closed)
        size = sum(p.stat().st_size for p in (root / document.TASKS_SUBDIR).glob("*.md"))
        print(f"corpus: {live} live + {closed} closed, {size} bytes")
        _compare(root)
        if not rounds:
            return
        documents = FilesystemTaskDocuments(root, clock=aged)
        ports = memory_ports(tracker=MemoryTracker(), documents=documents, live=documents)
        ports.workspace.upstream_answer = Upstream("HEAD", None, None)
        registry, launcher = MemoryRunRegistry(), FakeLauncher()
        for label in ("first idle round", "steady idle round"):
            _timed(label, lambda: _round(_cfg(root), ports, registry, launcher, ESCALATED_AT))


if __name__ == "__main__":
    main(rounds="--compare" not in sys.argv)
