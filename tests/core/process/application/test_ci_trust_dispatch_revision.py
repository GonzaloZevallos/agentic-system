"""`TrustRead.dispatch_revision` is the revision `dispatch` was read at (GH-1418): the task base
for the task base's own read, the master for every ranged read, whichever fallback a read ends
on."""

from __future__ import annotations

from agentic.core.process.application import ci_trust
from agentic.core.process.application.ports import Upstream
from tests.fakes import MemoryWorkspace, memory_ports

HEAD = "a" * 40
BASE = "b" * 40
MASTER = "c" * 40
RANGE_BASE = "d" * 40
OWN = ("src/a.py",)
CI = (".github/workflows/ci.yml",)


class Ranges(MemoryWorkspace):
    """`task_base...head` is `base_paths`; `merge-base...head` is `range_paths`."""

    def __init__(self, base_paths: tuple[str, ...], range_paths: tuple[str, ...] = OWN):
        super().__init__()
        self.base_paths = base_paths
        self.range_paths = range_paths
        self.merge_bases[(HEAD, MASTER)] = RANGE_BASE

    def changed_paths(self, base: str, head: str) -> tuple[str, ...]:
        return self.range_paths if base == RANGE_BASE else self.base_paths


def read(workspace: Ranges, upstream: Upstream) -> ci_trust.TrustRead:
    return ci_trust.read(
        memory_ports(workspace=workspace),
        HEAD,
        task_base=BASE,
        resolve_master=lambda: upstream,
    )


def test_a_trusted_own_read_dispatches_at_the_task_base():
    result = read(Ranges(OWN), Upstream("origin/master", MASTER, None))

    assert (result.fallback, result.dispatch_revision) == ("none", BASE)


def test_no_master_keeps_the_task_base():
    result = read(Ranges(CI), Upstream("HEAD", None, None))

    assert (result.fallback, result.dispatch_revision) == ("no_master", BASE)


def test_an_unreadable_merge_base_keeps_the_task_base():
    workspace = Ranges(CI)
    workspace.merge_base_error = "git merge-base failed"

    result = read(workspace, Upstream("origin/master", MASTER, None))

    assert (result.fallback, result.dispatch_revision) == ("merge_base_unreadable", BASE)


def test_a_range_that_cannot_be_read_dispatches_at_the_master():
    workspace = Ranges(CI)
    workspace.merge_base_error = "git merge-base failed"

    result = ci_trust.read_range(memory_ports(workspace=workspace), HEAD, MASTER)

    assert result.merge_base_error is not None and result.dispatch_revision == MASTER


def test_an_unfetched_read_dispatches_at_the_master():
    result = read(Ranges(CI, CI), Upstream("origin/master", MASTER, "fetch failed"))

    assert (result.fallback, result.dispatch_revision) == ("unfetched", MASTER)


def test_a_successful_ranged_read_dispatches_at_the_master():
    result = read(Ranges(CI, OWN), Upstream("origin/master", MASTER, None))

    assert (result.fallback, result.dispatch_revision) == ("none", MASTER)
    assert result.range_base == RANGE_BASE
