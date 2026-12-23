"""GH-1430: a task whose conflict lane reopened its stage under a pull request resumes.

The lane's own child (`resume --issue N --from-document`) used to die with `has nothing left
to run (developing)`: `resume_target` read only the head's landing pass, and the lane's entries
are not in it (ADR-0117). The GH-1392 and GH-1343 shapes run through `cli._resume`."""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from agentic import cli
from agentic.core.process.application import resume
from agentic.core.process.domain import conflict_lane, rules
from tests.core.process.application.test_resume import git_as_recorded, paused, raised, sub
from tests.fakes import memory_ports

PULL_REQUEST = "https://github.com/o/r/pull/1422"
UPSTREAM = "c" * 40
INSTRUCTION = f"merge {UPSTREAM} into the branch and resolve the conflicts"
ENDED_AND_REOPENED = (
    "GH-12: its run had ended (ready_for_review) and its document was reopened under its "
    "pull request: resuming from the document"
)


class _Saver:
    @asynccontextmanager
    async def __call__(self, cfg, task_id):
        yield InMemorySaver()


class _Graph:
    """The thread the delivered run left: ended at `ready_for_review`, nothing pending."""

    def __init__(self) -> None:
        values = {"id": "GH-12", "status": "ready_for_review"}
        self.snapshot = SimpleNamespace(values=values, next=(), interrupts=())

    def compile(self, checkpointer):
        return self

    async def aget_state(self, config):
        return self.snapshot


def _head(step="sync_master", **more):
    return {
        "step": step,
        "head": "a" * 40,
        "at": "2026-12-10T00:00:00+00:00",
        "resolved_at": "2026-12-10T01:00:00+00:00",
        **more,
    }


def _lane(*, closed: bool, upstream=UPSTREAM):
    entry = conflict_lane.conflict_lane_entry(
        {
            "step": "sync_master",
            "head": "a" * 40,
            "at": "2026-12-11T00:00:00+00:00",
            "upstream": upstream,
        }
    )
    return {**entry, "closed_at": "2026-12-11T01:00:00+00:00"} if closed else entry


def _document(*landing, integration="returned", **more):
    state = paused(
        status="developing",
        escalated=None,
        current_role=None,
        pull_request=PULL_REQUEST,
        landing=list(landing),
        **more,
    )
    state["subtasks"]["integration"] = sub(
        "integration",
        integration,
        "agentic/GH-12",
        "b0",
        reviewed_head="i1",
        reason=INSTRUCTION,
    )
    return state


def _ports(state):
    ports = memory_ports()
    git_as_recorded(ports)
    ports.documents.save(state)
    return ports


def _prepare(state):
    ports = _ports(state)
    return resume.prepare(
        "GH-12", resume.from_document("GH-12", ports), "document", raised(), ports
    )


@pytest.mark.parametrize("shape", ["gh_1392", "gh_1343"])
@pytest.mark.anyio
async def test_the_lane_child_resumes_a_delivered_run_from_the_document(
    shape, tmp_path, capsys, monkeypatch
):
    """The GH-1392 sequence: a resolved head sync, then the lane's open sync with its upstream,
    the integration returned, the checkpoint ended at `ready_for_review`."""
    monkeypatch.setattr(cli, "graph", _Graph())
    landing = [_head(), _lane(closed=False)]
    if shape == "gh_1343":
        landing = [_head("fix_important"), _head(), _lane(closed=False)]
    state = _document(*landing)
    cfg = cli.Configuration(product_dir=tmp_path)

    await cli._resume("GH-12", cfg, _ports(state), dry_run=True, checkpointer=_Saver())

    plain = capsys.readouterr().out
    assert ENDED_AND_REOPENED in plain
    assert "from:      document" in plain

    await cli._resume(
        "GH-12", cfg, _ports(state), from_document=True, dry_run=True, checkpointer=_Saver()
    )

    named = capsys.readouterr().out
    assert ENDED_AND_REOPENED not in named  # the flag says it already
    assert "from:      document" in named
    resumption = _prepare(state)
    assert resumption.target == "integrate"
    unit = resumption.resumed["subtasks"]["integration"]
    assert unit["status"] == "returned"
    assert UPSTREAM in unit["reason"]
    assert resumption.resumed["landing"][-1]["upstream"] == UPSTREAM  # never rewritten


@pytest.mark.anyio
async def test_an_ended_run_with_an_open_head_pass_resumes_from_the_document(
    tmp_path, capsys, monkeypatch
):
    monkeypatch.setattr(cli, "graph", _Graph())
    state = _document(_head("fix", resolved_at=None))
    cfg = cli.Configuration(product_dir=tmp_path)

    await cli._resume("GH-12", cfg, _ports(state), dry_run=True, checkpointer=_Saver())

    out = capsys.readouterr().out
    assert ENDED_AND_REOPENED in out
    assert "from:      document" in out


@pytest.mark.parametrize("documented", [True, False], ids=["not_reopened", "no_document"])
@pytest.mark.anyio
async def test_an_ended_run_with_nothing_reopened_is_still_not_paused(
    documented, tmp_path, capsys, monkeypatch
):
    monkeypatch.setattr(cli, "graph", _Graph())
    closed = _document(_head(), _lane(closed=True), integration="approved")
    ports = _ports(closed) if documented else memory_ports()
    cfg = cli.Configuration(product_dir=tmp_path)

    with pytest.raises(cli.CannotStart) as refused:
        await cli._resume("GH-12", cfg, ports, dry_run=True, checkpointer=_Saver())

    assert str(refused.value) == "GH-12 is not paused: its run ended (ready_for_review)"
    assert capsys.readouterr().out == ""


def test_a_closed_lane_entry_with_a_reopened_unit_resumes():
    assert _prepare(_document(_head(), _lane(closed=True))).target == "integrate"


def test_a_closed_lane_entry_with_every_unit_approved_reopens_nothing():
    state = _document(_head(), _lane(closed=True), integration="approved")

    assert not rules.reopened_under_pr(state)
    assert rules.resume_target(state) is None


def test_an_escalated_task_has_no_target_as_before():
    state = _document(_head(), _lane(closed=False))

    assert rules.resume_target(state) == "integrate"
    assert rules.resume_target({**state, "escalated": "stuck"}) is None


def test_a_head_entry_stamped_after_the_lane_decides_by_the_landing_pass():
    """The lane entry is no longer the last live one (`lanes_seen` stamp, GH-1347): the head's
    pass decides as it did, and a resolved head entry is no pass."""
    state = _document(_lane(closed=False), _head(lanes_seen=1))

    with pytest.raises(ValueError, match="has nothing left to run"):
        _prepare(state)
