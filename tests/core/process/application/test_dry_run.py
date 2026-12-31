"""The dry-run proxy (GH-622, part 1b): its tables against the Protocols, its neutral values
against their annotations, and the real filesystem adapters' reads against the disk."""

import collections.abc
import contextlib
import dataclasses
import types
import typing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agentic.core.process.adapters.filesystem.documents import FilesystemTaskDocuments
from agentic.core.process.adapters.filesystem.lock import FilesystemRunLock
from agentic.core.process.adapters.filesystem.run_limit_store import FilesystemRunLimitStore
from agentic.core.process.adapters.filesystem.run_registry import FilesystemRunRegistry
from agentic.core.process.adapters.filesystem.scratch import FilesystemScratch
from agentic.core.process.application import dry_run, poll, ports
from agentic.core.process.application.dry_run import (
    NONE_WRITES,
    READS,
    UNREACHED,
    WRITES_VALUED,
    DryRunLog,
    DryRunRefused,
    ReadOnly,
    read_only_ports,
)
from agentic.core.process.domain.notify import NotifiedRecord
from agentic.core.process.domain.run_limit import ManualLimit
from tests.conformance import tracker_queue_entries_agree_with_queue
from tests.fakes import MemoryTracker, memory_ports

PORTS = sorted(READS)
NOW = datetime(2026, 11, 13, tzinfo=UTC)


def _members(port: str) -> tuple[frozenset[str], ...]:
    empty: frozenset[str] = frozenset()
    return (
        READS[port],
        NONE_WRITES.get(port, empty),
        frozenset(WRITES_VALUED.get(port, {})),
        UNREACHED.get(port, empty),
    )


def _hint(port: str, name: str) -> object:
    return typing.get_type_hints(getattr(getattr(ports, port), name)).get("return")


def _accepts(hint: object, value: object) -> bool:
    """`value` is of the annotated type; a shape this does not know fails the test."""
    if hint is None or hint is type(None):
        return value is None
    origin = typing.get_origin(hint)
    if origin in (types.UnionType, typing.Union):
        return any(_accepts(arm, value) for arm in typing.get_args(hint))
    if origin is typing.Literal:
        return value in typing.get_args(hint)
    if origin is contextlib.AbstractContextManager:
        return hasattr(value, "__enter__") and hasattr(value, "__exit__")
    if origin is collections.abc.Iterator:
        return hasattr(value, "__iter__")
    if isinstance(origin, type):
        return isinstance(value, origin)
    if isinstance(hint, type):
        return isinstance(value, hint)
    raise AssertionError(f"unhandled annotation {hint!r}")


class Raises:
    """An adapter double that fails on any touch: a write must never get here."""

    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"reached the adapter: {name}")


class Paths:
    """What the document factories ask of their adapter."""

    task_id = "T"

    def path_for(self, task_id: object) -> Path:
        return Path("tasks/T.md")


def _wrapped(inner: object, port: str) -> tuple[ReadOnly, DryRunLog]:
    log = DryRunLog()
    return dry_run._wrap(inner, port, log), log


@pytest.mark.parametrize("port", PORTS)
def test_tables_classify_every_protocol_member_once(port):
    protocol = getattr(ports, port)
    assert typing.is_protocol(protocol)
    tables = _members(port)
    union = frozenset().union(*tables)
    assert union == typing.get_protocol_members(protocol)
    assert sum(len(table) for table in tables) == len(union)


@pytest.mark.parametrize("port", PORTS)
def test_neutral_values_fit_the_annotations(port):
    for name in NONE_WRITES.get(port, frozenset()):
        assert _accepts(_hint(port, name), None), f"{port}.{name} cannot return None"
    for name, make in WRITES_VALUED.get(port, {}).items():
        if name == "merge_base":  # answers a sha or raises `GitError`: see the test below
            continue
        value = make(Paths(), (Paths(), {}))
        assert _accepts(_hint(port, name), value), f"{port}.{name} -> {value!r}"


def test_a_criteria_probe_reads_as_unreadable_in_a_dry_round_and_is_not_refused():
    """`read_criteria` asks `merge_base` (poll.py:619): nothing is fetched, so the base is
    unreadable (`None`, which the merge decision refuses), and the round goes on."""
    world, registry, lock, _, log = read_only_ports(memory_ports(), Raises(), Raises(), None)

    assert poll.read_criteria(world, "a" * 40, "b" * 40) is None
    assert len(log.writes) == 1
    assert log.writes[0].startswith("would workspace.merge_base 'aaaa")
    assert log.refused == []
    with pytest.raises(ports.GitError):
        dry_run.WRITES_VALUED["Workspace"]["merge_base"](Paths(), ())


def test_a_valued_write_hands_back_a_fresh_value_each_call():
    wrapped, log = _wrapped(Raises(), "RunRegistry")
    first, second = wrapped.publish_spend("root", "p", [], NOW), wrapped.publish_spend()
    assert first == [] and first is not second
    assert log.writes[0].startswith("would runregistry.publish_spend 'root', 'p', []")


@pytest.mark.parametrize(
    ("port", "name"),
    [(p, n) for p in PORTS for n in sorted(NONE_WRITES.get(p, frozenset()))],
)
def test_a_write_never_reaches_the_adapter(port, name):
    wrapped, log = _wrapped(Raises(), port)
    assert getattr(wrapped, name)("arg") is None
    assert log.writes == [f"would {port.lower()}.{name} 'arg'"] and log.refused == []


def test_a_document_save_says_the_path_it_would_write():
    wrapped, log = _wrapped(Paths(), "TaskDocuments")
    assert wrapped.save(Paths()) == Path("tasks/T.md")
    assert wrapped.record_closure("T", {"a": 1}) == Path("tasks/T.md")
    assert len(log.writes) == 2


def test_a_read_delegates():
    inner = types.SimpleNamespace(queue=lambda: [1, 2])
    wrapped, log = _wrapped(inner, "Tracker")
    assert wrapped.queue() == [1, 2]
    assert log.writes == [] and log.refused == []


def test_the_read_only_tracker_keeps_the_queue_entries_contract():
    inner = MemoryTracker()
    inner._queue = [20, 4, 9]
    inner.queue_updated = {9: "2026-11-28T10:00:00Z"}
    wrapped, log = _wrapped(inner, "Tracker")
    tracker_queue_entries_agree_with_queue(wrapped)
    assert wrapped.queue_entries() == inner.queue_entries()
    assert log.writes == [] and log.refused == []


def test_an_unclassified_name_is_recorded_before_it_raises():
    wrapped, log = _wrapped(Raises(), "Tracker")
    with pytest.raises(DryRunRefused, match=r"dry-run: unclassified Tracker\.merge"):
        wrapped.merge("url", "sha")  # an unreached write: no neutral value
    with pytest.raises(DryRunRefused):
        getattr(wrapped, "x", None)  # not swallowed as if it were an AttributeError
    assert log.refused == ["Tracker.merge", "Tracker.x"] and log.writes == []


def test_a_dunder_or_private_name_is_an_attribute_error_and_is_not_recorded():
    wrapped, log = _wrapped(Raises(), "Tracker")
    assert getattr(wrapped, "__deepcopy__", None) is None
    assert getattr(wrapped, "_missing", None) is None
    assert log.refused == []


def test_the_refusal_is_no_error_a_gatherer_handles():
    banned = {
        ValueError,
        OSError,
        KeyError,
        LookupError,
        AttributeError,
        RuntimeError,
        ports.GitError,
        ports.TrackerCallFailed,
    }
    assert DryRunRefused.__bases__ == (Exception,)
    assert not banned & set(DryRunRefused.__mro__)


def test_a_dry_round_reads_trees_and_health_and_publishes_or_fetches_nothing():
    class Inner:
        def tree_of(self, commit: str) -> str:
            return "tree"

        def load(self) -> None:
            return None

    wrapped, *_, log = read_only_ports(
        memory_ports(batch_git=Inner(), master_health=Inner()), Raises(), Raises(), None
    )
    git, health = wrapped.batch_git, wrapped.master_health
    assert git is not None and health is not None
    assert git.tree_of("c") == "tree" and health.load() is None
    assert git.merge_step("a", "b") == ports.MergeStepUnread()
    assert git.fetch_commit("a") is False
    assert git.publish_batch("GH-1", "a") is None
    assert [line.split()[1] for line in log.writes] == [
        "batchgit.merge_step",
        "batchgit.fetch_commit",
        "batchgit.publish_batch",
    ]
    assert log.refused == []


def test_every_port_comes_back_wrapped_and_the_untabled_ones_refuse():
    base = memory_ports(experiment=Raises(), scratch=Raises(), free_space=Raises())
    wrapped, reg, lck, launcher, log = read_only_ports(base, Raises(), Raises(), None)
    for field in dataclasses.fields(wrapped):
        value = getattr(wrapped, field.name)
        if field.name in ("limits", "now", "gh_calls"):
            assert not isinstance(value, ReadOnly)
        elif getattr(base, field.name) is None:
            assert value is None
        else:
            assert isinstance(value, ReadOnly), field.name
    assert wrapped.gh_calls is base.gh_calls  # the counter the adapters count into, unwrapped
    assert all(isinstance(each, ReadOnly) for each in (reg, lck, launcher))
    with pytest.raises(DryRunRefused):
        wrapped.runner.run
    with pytest.raises(DryRunRefused):
        wrapped.commands.anything
    assert launcher.spawn(["x"]) == 0
    assert log.refused == ["runner.run", "commands.anything"]
    assert log.writes == ["would launcher.spawn ['x']"]


def _tree(root: Path) -> dict[str, int]:
    return {str(p): p.stat().st_mtime_ns for p in [root, *sorted(root.rglob("*"))]}


def test_the_reads_of_the_real_filesystem_adapters_leave_the_disk_alone(tmp_path):
    root = tmp_path / "not-yet"
    root.mkdir()
    before = _tree(tmp_path)
    audited = {
        "RunLock": (FilesystemRunLock(root / "runs"), {"read": ("T",), "refusal": ("T",)}),
        "RunLimitStore": (FilesystemRunLimitStore(root / "limit"), {"read": ()}),
        "RunRegistry": (
            FilesystemRunRegistry(root / "registry"),
            {
                "exempt_attempts": ("p",),
                "exempt_waits": (NOW,),
                "land_waits": (NOW,),
                "launch_attempts": ("p", 1),
                "live": (),
                "spend": (NOW,),
            },
        ),
        "Scratch": (
            FilesystemScratch(root / "scratch", "p", root / "product"),
            {"kept_folders": (), "listing": (), "partitions": ()},
        ),
        "TaskDocuments": (
            FilesystemTaskDocuments(root / "product"),
            {
                "flakes_since": (NOW,),
                "ids": (),
                "ids_touched_since": (NOW,),
                "load": ("T",),
                "path_for": ("T",),
                "status": ("T",),
                "text": ("T",),
            },
        ),
    }
    for port, (adapter, calls) in audited.items():
        assert READS[port] - {"product_key"} == set(calls), f"{port}: audit every read"
        for name, args in calls.items():
            getattr(adapter, name)(*args)
    assert _tree(tmp_path) == before


def test_a_dry_round_reads_the_run_limits_and_writes_none(tmp_path):
    store = FilesystemRunLimitStore(tmp_path / "limit")
    stored = ManualLimit(3, NOW, None)
    store.set_manual(stored)
    ports_in = memory_ports(run_limits_store=store)
    world, *_, log = read_only_ports(ports_in, Raises(), Raises(), None)
    before = _tree(tmp_path)

    assert world.run_limits_store.read() == ports.StoredLimits(manual=stored)
    world.run_limits_store.set_manual(ManualLimit(1, NOW, None))
    world.run_limits_store.clear_manual()

    assert _tree(tmp_path) == before and len(log.writes) == 2


def test_the_audits_reject_what_they_should(tmp_path):
    # A neutral value of the wrong type, and a write the tree audit would catch.
    assert not _accepts(list[str], 5) and not _accepts(Path | None, "x")
    verdict = typing.Literal["yes", "no", "unknown"]
    assert _accepts(verdict, "unknown") and not _accepts(verdict, "maybe")
    with pytest.raises(AssertionError, match="unhandled"):
        _accepts(typing.Annotated[int, "a"], 1)
    registry = FilesystemRunRegistry(tmp_path / "registry")
    before = _tree(tmp_path)
    with registry.exclusive():
        pass
    assert _tree(tmp_path) != before


def test_a_dry_round_never_carries_a_filing_of_format_refusals():
    # GH-1030: the filing writes to the system's repo; a dry round must file nothing.
    class Filing:
        def file(self, **_: object) -> tuple[None, list]:
            raise AssertionError("a dry round must not file")

    world, *_ = read_only_ports(memory_ports(format_filing=Filing()), Raises(), Raises(), None)
    assert world.format_filing is None


def test_a_dry_round_never_carries_the_reads_that_release_a_format_hold():
    # GH-1067: those reads call `gh` and `git` in the stage0 checkout; a dry round makes none.
    class Fixes:
        def closing(self, issue_url: str) -> None:
            raise AssertionError("a dry round must not read")

        def contains(self, sha: str) -> None:
            raise AssertionError("a dry round must not read")

    world, *_ = read_only_ports(memory_ports(format_fixes=Fixes()), Raises(), Raises(), None)
    assert world.format_fixes is None


def test_a_dry_round_never_carries_the_notifier_its_record_or_its_activity_read():
    # GH-1056: a dry round sends no mail, writes no record and reads no activity.
    class Stub:
        def send(self, mail: ports.Mail) -> None:
            raise AssertionError("a dry round must not send")

        def load(self) -> NotifiedRecord:
            raise AssertionError("a dry round must not load")

        def save(self, record: NotifiedRecord) -> None:
            raise AssertionError("a dry round must not save")

        def merged_prs(self, since: datetime, limit: int) -> ports.ActivityPage:
            raise AssertionError("a dry round must not read")

        def closed_issues(self, since: datetime, limit: int) -> ports.ActivityPage:
            raise AssertionError("a dry round must not read")

    class Origin:
        def url(self) -> str | None:
            raise AssertionError("a dry round must not read the origin")

    filled = dataclasses.replace(
        memory_ports(), notifier=Stub(), notified=Stub(), activity=Stub(), origin=Origin()
    )
    assert filled.notifier is not None and filled.notified is not None
    assert filled.activity is not None and filled.origin is not None

    world, *_ = read_only_ports(filled, Raises(), Raises(), None)
    assert (world.notifier, world.notified, world.activity) == (None, None, None)
    assert world.origin is None
