"""`TaskDocuments` over `.agentic/tasks/` of the product repo."""

from __future__ import annotations

import copy
import fcntl
import os
import stat
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path
from typing import Any, get_args

import yaml

from ...application.ports import LiveDocument, LiveSnapshot
from ...domain import document
from ...domain.presubmit import FlakeGate
from ...domain.task import FlakeRecord, TaskState
from .. import plugins

# The parse cache's byte budget, in bytes of *file* (`st_size`) admitted: a document is
# cached only while `admitted + size` fits, and nothing is ever evicted (ADR-0063).
BUDGET = 64 * 1024 * 1024

# A file whose ctime is younger than this is "racy": a write in the same filesystem
# timestamp tick as our read would leave the key unchanged, so it is never cached.
RACY_WINDOW_NS = 2_000_000_000

# What reading and parsing one document on disk can raise. The reads that must survive a bad
# document swallow these here: the application may not import `yaml`.
_UNREADABLE = (OSError, ValueError, TypeError, KeyError, AttributeError, yaml.YAMLError)
# A snapshot never raises: PyYAML also gives `IndexError`, on `!!int ''`, and
# `RecursionError`, on very deep nesting.
_UNSUMMARIZABLE = (*_UNREADABLE, IndexError, RecursionError)

_Key = tuple[int, int, int, int]


@dataclass(frozen=True)
class _Entry:
    key: _Key
    size: int
    data: dict[str, Any]


@dataclass(frozen=True)
class _Memo:
    key: _Key
    summary: document.Summary


# What a document that cannot be summarized reads as: live, and with every key.
_FAILED = document.summarize("")

_ATOMS = frozenset({str, int, float, bool, type(None), datetime, date})


def _clone(value: Any) -> Any:
    """`copy.deepcopy` for what `document.parse` returns: dicts and lists are rebuilt,
    immutable scalars are shared, and anything else (a set from a YAML tag, say) falls
    back to `deepcopy`. The profile in ADR-0063 showed `deepcopy`'s memo bookkeeping was
    the whole cost of a cache hit; exact-type dispatch keeps this loop cheap."""
    kind = type(value)
    if kind is dict:
        return {key: item if type(item) in _ATOMS else _clone(item) for key, item in value.items()}
    if kind is list:
        return [item if type(item) in _ATOMS else _clone(item) for item in value]
    if kind in _ATOMS:
        return value
    return copy.deepcopy(value)


def _key(info: os.stat_result) -> _Key:
    return (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _read(fd: int) -> tuple[str, os.stat_result | None]:
    """The text of the open file and its `fstat` after reading it, `None` when that fails."""
    with open(fd, encoding="utf-8", closefd=False) as handle:
        text = handle.read()
    try:
        return text, os.fstat(fd)
    except OSError:
        return text, None


class FilesystemTaskDocuments:
    def __init__(
        self,
        product_dir: Path,
        system_version: Callable[[], str] | None = None,
        system_baseline: Callable[[], str] | None = None,
        *,
        subdir: Path = document.TASKS_SUBDIR,
        clock: Callable[[], int] = time.time_ns,
    ):
        self.product_dir = product_dir
        # The parse cache (ADR-0063): validated on every `load` by `fstat` of the open
        # file. `clock` (ns) only decides whether a file is old enough to trust; tests
        # age their files through it, `composition` never passes it.
        self.clock = clock
        self._lock = threading.Lock()
        self._entries: dict[str, _Entry] = {}
        self._admitted = 0
        # The summaries `snapshot` memoizes by the same stat tuple; small, so outside `BUDGET`.
        self._summaries: dict[str, _Memo] = {}
        # `.agentic/tasks/` by default, so every existing construction site is
        # byte-identical; the stack review's own corpus is the one caller that passes
        # `.agentic/stack-reviews/` (ADR-0034). `close --all`, `eval score` and
        # `_bucket_documents` reach the corpus through `ids()`, never through this
        # field, so none of them can see a document under another `subdir`.
        self.subdir = subdir
        # The joinable version label's producer (`telemetry.system_version`, wired by
        # `composition.default_ports`): injected rather than computed here, which is
        # what keeps one `git rev-parse` in the system. `None` -- a bare-constructed
        # adapter, the graph regression's own included -- writes today's document plus
        # nothing (`document.render`'s own docstring).
        self.system_version = system_version
        # `telemetry.system_baseline`'s own producer, the same injection for the same
        # reason (ADR-0030): `None` writes today's document plus nothing, same as an
        # absent `system_version`.
        self.system_baseline = system_baseline

    def path_for(self, task_id: str) -> Path:
        return self.product_dir / document.relative_path(task_id, subdir=self.subdir)

    def ids(self) -> list[str]:
        tasks_dir = self.product_dir / self.subdir
        listed = sorted(path.stem for path in tasks_dir.glob("*.md")) if tasks_dir.is_dir() else []
        self._prune(set(listed))
        return listed

    def ids_touched_since(self, since: datetime) -> list[str]:
        """Ids of the documents whose file `mtime` is at or after `since`, sorted. Only
        `stat` runs here -- nothing is parsed -- and only inside the documents subdir."""
        tasks_dir = self.product_dir / self.subdir
        if not tasks_dir.is_dir():
            return []
        cutoff = since.timestamp()
        touched = []
        for path in tasks_dir.glob("*.md"):
            try:
                if path.stat().st_mtime >= cutoff:
                    touched.append(path.stem)
            except OSError:
                continue
        return sorted(touched)

    def flakes_since(self, cutoff: datetime) -> dict[str, list[FlakeRecord]]:
        """The `flakes` of every document whose file `mtime` is at or after `cutoff`, by task
        id. An older file is skipped on its `stat`, before anything is parsed (the linear cost
        is the `stat`s); a document that cannot be read or parsed, or whose `flakes` is not a
        list of records, contributes nothing. Only what is on disk now: an archived run's
        flakes are gone with its document (ADR-0078)."""
        found: dict[str, list[FlakeRecord]] = {}
        for task_id in self.ids_touched_since(cutoff):
            try:
                loaded = self.load(task_id)
            except _UNREADABLE:
                continue
            records = _flake_records((loaded or {}).get("flakes"))
            if records:
                found[task_id] = records
        return found

    def status(self, task_id: str) -> str | None:
        try:
            loaded = self.load(task_id)
        except _UNREADABLE:
            return None
        status = None if loaded is None else loaded.get("status")
        return status if isinstance(status, str) else None

    def save(self, state: TaskState) -> Path:
        path = self.path_for(state["id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        version = self.system_version() if self.system_version is not None else None
        baseline = self.system_baseline() if self.system_baseline is not None else None
        text = document.render(
            state,
            system_commit=system_commit(),
            plugins=plugins.version(),
            system_version=version,
            system_baseline=baseline,
        )
        path.write_text(text, encoding="utf-8")
        return path

    def load(self, task_id: str) -> dict | None:
        path = self.path_for(task_id)
        try:
            fd = os.open(path, os.O_RDONLY)
        except (FileNotFoundError, NotADirectoryError):
            self._drop(task_id)
            return None
        try:
            first = os.fstat(fd)
            if not stat.S_ISREG(first.st_mode):
                self._drop(task_id)
                return None
            key = _key(first)
            with self._lock:
                seen = self._entries.get(task_id)
            if seen is not None and seen.key == key:
                return _clone(seen.data)
            text, second = _read(fd)
        finally:
            os.close(fd)
        parsed = document.parse(text, path)
        if second is not None and _key(second) == key and self._settled(first):
            if self._fits(task_id, first.st_size):
                self._store(task_id, seen, _Entry(key, first.st_size, _clone(parsed)))
        return parsed

    def snapshot(self) -> LiveSnapshot:
        """`LiveTasks`: one `stat` per document, and a read only of those that changed."""
        found = (self._live_document(task_id) for task_id in self.ids())
        return LiveSnapshot(tuple(each for each in found if each is not None))

    def _live_document(self, task_id: str) -> LiveDocument | None:
        """The document of one snapshot, `None` when it vanished or is not a regular file."""
        path = self.path_for(task_id)
        try:
            info = os.stat(path)
            if not stat.S_ISREG(info.st_mode):
                self._drop(task_id)
                return None
            with self._lock:
                memo = self._summaries.get(task_id)
            if memo is not None and memo.key == _key(info):
                summary: document.Summary | None = _copied(memo.summary)
            else:
                summary = self._summarize(task_id, path)
        except (FileNotFoundError, NotADirectoryError):
            self._drop(task_id)
            return None
        except _UNSUMMARIZABLE as error:
            return LiveDocument(task_id, _FAILED, error)
        if summary is None:
            return None
        return LiveDocument(task_id, summary)

    def _summarize(self, task_id: str, path: Path) -> document.Summary | None:
        """The caller's copy of the summary on disk, memoized under `load`'s rule. Raises what
        `_UNSUMMARIZABLE` names; `None` when the file is no longer a regular one."""
        fd = os.open(path, os.O_RDONLY)
        try:
            first = os.fstat(fd)
            if not stat.S_ISREG(first.st_mode):
                self._drop(task_id)
                return None
            text, second = _read(fd)
        finally:
            os.close(fd)
        summary = document.summarize(text)
        if summary.needs_parse:
            summary = _from_parse(summary, text, path)
        given = _copied(summary)  # one that cannot be copied fails here, unmemoized
        if second is not None and _key(second) == _key(first) and self._settled(first):
            with self._lock:
                self._summaries[task_id] = _Memo(_key(first), summary)
        return given

    def _settled(self, info: os.stat_result) -> bool:
        """Old enough to trust the key: a ctime in the future or inside the racy window
        is never cached."""
        return self.clock() - info.st_ctime_ns >= RACY_WINDOW_NS

    def _fits(self, task_id: str, size: int) -> bool:
        """Whether `size` bytes would be admitted now: asked before the copy is made, so a
        document that does not fit costs no copy. `_store` asks again under its own lock."""
        with self._lock:
            current = self._entries.get(task_id)
            return self._admitted - (current.size if current else 0) + size <= BUDGET

    def _store(self, task_id: str, seen: _Entry | None, entry: _Entry) -> None:
        with self._lock:
            current = self._entries.get(task_id)
            if current is not None and current.key not in (entry.key, seen.key if seen else None):
                return  # another thread stored a different, fresher key meanwhile
            freed = current.size if current is not None else 0
            if self._admitted - freed + entry.size > BUDGET:
                if current is not None:
                    del self._entries[task_id]
                    self._admitted -= freed
                return
            self._entries[task_id] = entry
            self._admitted += entry.size - freed

    def _drop(self, task_id: str) -> None:
        with self._lock:
            self._summaries.pop(task_id, None)
            gone = self._entries.pop(task_id, None)
            if gone is not None:
                self._admitted -= gone.size

    def _prune(self, listed: set[str]) -> None:
        """Forget the entries of ids `ids()` no longer lists. The drops are worked out
        outside the lock from a snapshot, and an entry whose key moved since is kept. A
        summary needs no such care, being checked by `stat` on every use."""
        with self._lock:
            for task_id in self._summaries.keys() - listed:
                del self._summaries[task_id]
            snapshot = {task_id: entry.key for task_id, entry in self._entries.items()}
        stale = {task_id: key for task_id, key in snapshot.items() if task_id not in listed}
        if not stale:
            return
        with self._lock:
            for task_id, key in stale.items():
                entry = self._entries.get(task_id)
                if entry is not None and entry.key == key:
                    del self._entries[task_id]
                    self._admitted -= entry.size

    def record_closure(self, task_id: str, values: Mapping[str, object]) -> Path:
        """Line-level edit of the closure keys into the document already on disk
        (`document.record_closure`'s own docstring): never through `save`, which would
        re-render `system_commit` from today's sha and `plugins` from today's submodule
        and falsify the provenance of a finished Corrida (ADR-0001).

        An exclusive `flock` on the sidecar `<document>.lock` is held around the read and
        the write, so two callers do not lose each other's key; `save` does not take it.
        It blocks with no timeout, and the sidecar is never unlinked: two callers would
        then lock different files. A missing document raises `FileNotFoundError` and
        leaves no sidecar."""
        path = self.path_for(task_id)
        path.stat()  # before the sidecar is created
        with open(path.with_name(f"{path.name}.lock"), "a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            raw = path.read_text(encoding="utf-8")
            path.write_text(document.record_closure(raw, values), encoding="utf-8")
        return path

    def text(self, task_id: str) -> str | None:
        source = self.path_for(task_id)
        return source.read_text(encoding="utf-8") if source.is_file() else None

    def write_into(self, task_id: str, root: Path) -> Path | None:
        source = self.path_for(task_id)
        if not source.is_file():
            return None
        destination = root / document.relative_path(task_id, subdir=self.subdir)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        return destination


def _copied(summary: document.Summary) -> document.Summary:
    """`summary` with an assignment of its own. Raises `RecursionError` on one holding itself."""
    if summary.assignment is None:
        return summary
    return replace(summary, assignment=_clone(summary.assignment))


def _from_parse(summary: document.Summary, text: str, path: Path) -> document.Summary:
    """`summary` with the assignment `document.parse` reads, for a document whose block alone
    cannot tell it. Raises on a document that does not parse or an assignment of no mapping."""
    given = document.parse(text, path).get("assignment")
    if given is not None and not isinstance(given, dict):
        raise ValueError(f"{path}: assignment is not a mapping")
    return replace(summary, assignment=given, needs_parse=False)


_GATES: dict[Any, FlakeGate] = {gate: gate for gate in get_args(FlakeGate)}


def _flake_records(raw: object) -> list[FlakeRecord]:
    """The well-formed records of a document's `flakes`: a dict naming its check, head, a known gate
    and a list of string ids, `at` kept only when it is a string. Anything else is dropped, so
    the threshold never meets one."""
    if not isinstance(raw, list):
        return []
    records: list[FlakeRecord] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        check, head, gate, tests = (item.get(n) for n in ("check", "head", "gate", "tests"))
        if not (isinstance(check, str) and isinstance(head, str)):
            continue
        if gate not in _GATES:
            continue
        if not (isinstance(tests, list) and all(isinstance(test, str) for test in tests)):
            continue
        record = FlakeRecord(check=check, head=head, gate=_GATES[gate], tests=list(tests))
        at = item.get("at")
        if isinstance(at, str):
            record["at"] = at
        records.append(record)
    return records


def system_commit() -> str | None:
    """Short commit of this repo, for the prompt version record (ADR-0005). Best effort."""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=Path(__file__).resolve().parent,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None
