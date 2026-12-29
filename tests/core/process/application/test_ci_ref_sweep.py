"""GH-376: the poller's sweep of `agentic-ci/<id>` refs, against `MemoryWorkspace` and
`MemoryDocuments`. The only deleter of those refs: it removes a ref only when the task
ended and has no live run, and nothing it meets ends the round."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from agentic.core.process.application import ci_ref_sweep, poll
from agentic.core.process.application.ports import GitError, Ports, RunRegistration
from agentic.core.process.domain import rules
from agentic.shared.configuration import Configuration
from tests.core.process.application.test_poll import _Locks
from tests.fakes import (
    FakeLauncher,
    MemoryDocuments,
    MemoryRunRegistry,
    MemoryStack,
    MemoryWorkspace,
    memory_ports,
)

ENDED = {"closed_at": "2026-10-20T00:00:00Z"}


def _ports(
    refs: dict[str, dict[str, object] | None],
    workspace: MemoryWorkspace | None = None,
    stack: MemoryStack | None = None,
) -> tuple[Ports, MemoryWorkspace]:
    workspace = workspace or MemoryWorkspace()
    ports = memory_ports(workspace=workspace, stack=stack or MemoryStack(ci=("test",)))
    for task_id, extra in refs.items():
        workspace.ci_refs[f"agentic-ci/{task_id}"] = "a" * 40
        if extra is not None:
            ports.documents.save({"id": task_id, **extra})
    return ports, workspace


def test_an_ended_task_with_no_live_run_loses_its_ref_and_the_rest_are_kept():
    ports, workspace = _ports(
        {
            "GH-1": ENDED,  # ended and dead: deleted
            "GH-2": ENDED,  # ended but a run is alive: kept
            "GH-3": {"status": "escalated"},  # not ended: kept
            "GH-4": {"status": "discarded", "finished_at": "2026-10-20T00:00:00Z"},
        }
    )
    workspace.ci_refs["agentic/GH-1"] = "b" * 40  # never touched: not under the prefix
    lines = ci_ref_sweep.sweep(ports, {"GH-2"})
    assert lines == ["agentic: poll: swept 2 CI ref(s)"]
    assert set(workspace.ci_refs) == {"agentic-ci/GH-2", "agentic-ci/GH-3", "agentic/GH-1"}


def test_a_ref_with_no_document_is_kept_and_nothing_to_do_says_nothing():
    ports, workspace = _ports({"GH-9": None, "GH-3": {"status": "escalated"}})
    assert ci_ref_sweep.sweep(ports, set()) == []
    assert set(workspace.ci_refs) == {"agentic-ci/GH-9", "agentic-ci/GH-3"}


class _UnreadableDocuments(MemoryDocuments):
    def load(self, task_id: str) -> dict[str, object] | None:
        if task_id == "GH-5":
            raise ValueError("front matter is not YAML")
        return super().load(task_id)


def test_a_ref_whose_document_cannot_be_read_is_kept_with_one_line_and_the_others_go():
    workspace = MemoryWorkspace()
    ports = memory_ports(
        workspace=workspace, documents=_UnreadableDocuments(), stack=MemoryStack(ci=("test",))
    )
    for task_id in ("GH-5", "GH-6"):
        workspace.ci_refs[f"agentic-ci/{task_id}"] = "a" * 40
    ports.documents.save({"id": "GH-6", **ENDED})
    lines = ci_ref_sweep.sweep(ports, set())
    assert len(lines) == 2
    assert lines[0] == "agentic: poll: swept 1 CI ref(s)"
    assert "kept agentic-ci/GH-5" in lines[1] and "front matter is not YAML" in lines[1]
    assert set(workspace.ci_refs) == {"agentic-ci/GH-5"}


def test_a_listing_that_fails_is_one_line_and_deletes_nothing():
    ports, workspace = _ports({"GH-1": ENDED})
    workspace.ci_ref_error = "git ls-remote failed: could not resolve host"
    lines = ci_ref_sweep.sweep(ports, set())
    # One line per namespace: the branch refs and the dispatch refs are listed apart.
    assert len(lines) == 2 and all("could not resolve host" in line for line in lines)
    assert ("delete", "agentic-ci/GH-1") not in workspace.ci_ref_calls


class _FailsOnOne(MemoryWorkspace):
    def delete_remote_ref(self, ref: str) -> None:
        if ref == "agentic-ci/GH-1":
            self.ci_ref_calls.append(("delete", ref))
            raise GitError("push rejected")
        super().delete_remote_ref(ref)


def test_a_delete_that_fails_is_one_line_and_the_sweep_goes_on_to_the_next_ref():
    ports, workspace = _ports({"GH-1": ENDED, "GH-2": ENDED}, workspace=_FailsOnOne())
    lines = ci_ref_sweep.sweep(ports, set())
    assert lines[0] == "agentic: poll: swept 1 CI ref(s)"
    assert len(lines) == 2 and "agentic-ci/GH-1" in lines[1] and "push rejected" in lines[1]
    assert set(workspace.ci_refs) == {"agentic-ci/GH-1"}


def _round(tmp_path, ports, registry):
    return poll.run_once(
        Configuration(product_dir=tmp_path),
        ports,
        registry,
        FakeLauncher(),
        datetime(2026, 10, 27, tzinfo=UTC),
        argv0="agentic",
        sleep=lambda _: None,
        lock=_Locks(),
        current_boot="boot-now",
    )


def test_a_poller_round_sweeps_with_the_ids_the_registry_says_are_alive(tmp_path):
    ports, workspace = _ports({"GH-1": ENDED, "GH-2": ENDED})
    registry = MemoryRunRegistry([RunRegistration(1, "h", "p", "GH-2")])
    lines = _round(tmp_path, ports, registry)
    assert "agentic: poll: swept 1 CI ref(s)" in lines
    assert set(workspace.ci_refs) == {"agentic-ci/GH-2"}


def test_a_product_without_ci_makes_no_call_to_the_remote_and_keeps_its_refs(tmp_path):
    ports, workspace = _ports({"GH-1": ENDED}, stack=MemoryStack())  # no `ci:` declared
    assert ci_ref_sweep.sweep(ports, set()) == []
    assert _round(tmp_path, ports, MemoryRunRegistry()) is not None
    assert workspace.ci_ref_calls == []
    assert set(workspace.ci_refs) == {"agentic-ci/GH-1"}


def test_a_ci_key_that_cannot_be_read_is_one_line_and_no_call_to_the_remote():
    ports, workspace = _ports({"GH-1": ENDED})
    assert isinstance(ports.stack, MemoryStack)
    ports.stack.ci_error = "ci: must be a list of names"
    lines = ci_ref_sweep.sweep(ports, set())
    assert len(lines) == 1 and "ci: must be a list" in lines[0]
    assert workspace.ci_ref_calls == []


# -- the dispatch namespace (GH-463) -------------------------------------------------------


def _with_dispatch(refs: dict[str, dict[str, object] | None]) -> tuple[Ports, MemoryWorkspace]:
    ports, workspace = _ports({})
    for task_id, extra in refs.items():
        workspace.dispatch_refs[task_id] = "a" * 40
        if extra is not None:
            ports.documents.save({"id": task_id, **extra})
    return ports, workspace


def test_an_ended_task_with_no_live_run_loses_its_dispatch_ref_by_the_same_rule():
    ports, workspace = _with_dispatch(
        {
            "GH-1": ENDED,  # ended and dead: deleted
            "GH-2": ENDED,  # ended but a run is alive: kept
            "GH-3": {"status": "escalated"},  # not ended: kept
            "GH-9": None,  # no document: kept
        }
    )
    lines = ci_ref_sweep.sweep(ports, {"GH-2"})
    assert lines == ["agentic: poll: swept 1 CI dispatch ref(s)"]
    assert set(workspace.dispatch_refs) == {"GH-2", "GH-3", "GH-9"}


def test_both_namespaces_are_swept_in_one_round_and_each_counted():
    ports, workspace = _ports({"GH-1": ENDED})
    workspace.dispatch_refs["GH-1"] = "b" * 40
    lines = ci_ref_sweep.sweep(ports, set())
    assert lines == [
        "agentic: poll: swept 1 CI ref(s)",
        "agentic: poll: swept 1 CI dispatch ref(s)",
    ]
    assert not workspace.ci_refs and not workspace.dispatch_refs


def test_a_dispatch_listing_that_fails_is_one_line_and_the_branch_refs_are_still_swept():
    class _NoDispatchListing(MemoryWorkspace):
        def remote_dispatch_refs(self) -> tuple[str, ...]:
            raise GitError("git ls-remote failed: could not resolve host")

    ports, workspace = _ports({"GH-1": ENDED}, workspace=_NoDispatchListing())
    lines = ci_ref_sweep.sweep(ports, set())
    assert lines[0] == "agentic: poll: swept 1 CI ref(s)"
    assert len(lines) == 2 and "dispatch" in lines[1] and "could not resolve host" in lines[1]


def test_a_dispatch_delete_that_fails_is_one_line_and_the_sweep_goes_on():
    class _FailsOnOneDispatch(MemoryWorkspace):
        def delete_dispatch_ref(self, ref: str) -> None:
            if ref == "GH-1":
                raise GitError("push rejected")
            super().delete_dispatch_ref(ref)

    ports, workspace = _ports({}, workspace=_FailsOnOneDispatch())
    for task_id in ("GH-1", "GH-2"):
        workspace.dispatch_refs[task_id] = "a" * 40
        ports.documents.save({"id": task_id, **ENDED})
    lines = ci_ref_sweep.sweep(ports, set())
    assert lines[0] == "agentic: poll: swept 1 CI dispatch ref(s)"
    assert len(lines) == 2 and "GH-1" in lines[1] and "push rejected" in lines[1]
    assert set(workspace.dispatch_refs) == {"GH-1"}


def test_a_product_without_ci_makes_no_dispatch_call_either():
    ports, workspace = _with_dispatch({"GH-1": ENDED})
    ports = memory_ports(workspace=workspace, documents=ports.documents, stack=MemoryStack())
    assert ci_ref_sweep.sweep(ports, set()) == []
    assert set(workspace.dispatch_refs) == {"GH-1"}
    assert workspace.ci_ref_calls == []


# -- batch refs: judged by the document of the task that owns them -------------------------

BATCH_1 = rules.batch_dispatch_id("GH-1")


def _with_batch(
    owner: dict[str, object] | None, workspace: MemoryWorkspace | None = None
) -> tuple[Ports, MemoryWorkspace]:
    ports, workspace = _ports({}, workspace=workspace)
    workspace.dispatch_refs[BATCH_1] = "a" * 40
    if owner is not None:
        ports.documents.save({"id": "GH-1", **owner})
    return ports, workspace


def test_the_batch_ref_of_an_ended_owner_with_no_live_run_is_deleted_by_its_name():
    ports, workspace = _with_batch(ENDED)
    assert ci_ref_sweep.sweep(ports, set()) == ["agentic: poll: swept 1 CI dispatch ref(s)"]
    assert ("delete_dispatch", BATCH_1) in workspace.ci_ref_calls
    assert workspace.dispatch_refs == {}


@pytest.mark.parametrize(
    ("owner", "live"),
    [
        (ENDED, {"GH-1"}),  # the owner has a live run
        (ENDED, {BATCH_1}),  # the batch itself has a live run
        ({"status": "escalated"}, set()),  # the owner has not ended
        (None, set()),  # the owner has no document
    ],
)
def test_the_batch_ref_is_kept_while_its_owner_or_itself_may_still_need_it(
    owner: dict[str, object] | None, live: set[str]
):
    ports, workspace = _with_batch(owner)
    assert ci_ref_sweep.sweep(ports, live) == []
    assert set(workspace.dispatch_refs) == {BATCH_1}


def test_a_batch_ref_whose_owner_cannot_be_read_is_kept_with_one_line_naming_it():
    workspace = MemoryWorkspace()
    ports = memory_ports(
        workspace=workspace, documents=_UnreadableDocuments(), stack=MemoryStack(ci=("test",))
    )
    name = rules.batch_dispatch_id("GH-5")
    workspace.dispatch_refs[name] = "a" * 40
    assert ci_ref_sweep.sweep(ports, set()) == [
        "agentic: poll: CI ref sweep kept refs/agentic-ci-dispatch/batch-GH-5: "
        "document unreadable: front matter is not YAML"
    ]
    assert set(workspace.dispatch_refs) == {name}


def test_a_name_with_a_batch_shape_but_no_task_id_is_judged_by_its_own_document():
    ports, workspace = _with_dispatch({"batch-x": ENDED, "batch-y": None})
    assert ci_ref_sweep.sweep(ports, set()) == ["agentic: poll: swept 1 CI dispatch ref(s)"]
    assert set(workspace.dispatch_refs) == {"batch-y"}


def test_the_task_ref_and_the_batch_ref_of_one_ended_task_are_both_deleted():
    ports, workspace = _with_batch(ENDED)
    workspace.dispatch_refs["GH-1"] = "b" * 40
    assert ci_ref_sweep.sweep(ports, set()) == ["agentic: poll: swept 2 CI dispatch ref(s)"]
    assert workspace.dispatch_refs == {}
