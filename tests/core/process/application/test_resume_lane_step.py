"""GH-1347: the unstarted-pass message of `resume.prepare` names the step of the last live head
entry, read through `landing_plan.live_entries`, so a conflict-lane entry never names it and a
list holding only lane entries never raises `IndexError`."""

from __future__ import annotations

import pytest

from agentic.core.process.application import resume
from agentic.core.process.domain import conflict_lane
from agentic.core.process.domain.rules import landing_pass
from tests.core.process.application.test_resume import paused, raised, sub
from tests.fakes import memory_ports

PULL_REQUEST = "https://github.com/o/r/pull/7"


def _state(*landing):
    approved = {
        "api": sub("api", "approved", "agentic/GH-12.api", "b1", reviewed_head="a2"),
        "domain": sub("domain", "approved", "agentic/GH-12.domain", "b1", reviewed_head="d2"),
    }
    return paused(
        escalated=None, pull_request=PULL_REQUEST, subtasks=approved, landing=list(landing)
    )


def _head(step):
    return {"step": step, "head": "a" * 40, "at": "2026-12-03T00:00:00+00:00"}


def _lane(step):
    # Closed: an open lane entry is a stage reopened under the pull request (GH-1430) and resumes.
    return {
        **conflict_lane.conflict_lane_entry(_head(step)),
        "closed_at": "2026-12-03T01:00:00+00:00",
    }


def test_the_message_names_the_step_of_the_head_entry():
    state = _state(_head("fix_important"))
    assert landing_pass(state) == "unstarted"

    with pytest.raises(ValueError, match=r"landing pass \(fix_important\) recorded and not"):
        resume.prepare("GH-12", state, "document", raised(), memory_ports())


def test_a_lane_entry_after_the_head_entry_does_not_name_its_step():
    state = _state(_head("fix_important"), _lane("sync_master"))

    with pytest.raises(ValueError) as refused:
        resume.prepare("GH-12", state, "document", raised(), memory_ports())

    message = str(refused.value)
    assert "(fix_important)" in message
    assert "sync_master" not in message


def test_only_lane_entries_leave_the_step_out_and_raise_no_index_error(monkeypatch):
    state = _state(_lane("sync_master"))
    # Only the head view is empty: the pass itself is read as unstarted by the rule that
    # decides it, which this test pins so that the message branch is the one reached.
    monkeypatch.setattr(resume.rules, "landing_pass", lambda _state: "unstarted")

    with pytest.raises(ValueError) as refused:
        resume.prepare("GH-12", state, "document", raised(), memory_ports())

    assert not isinstance(refused.value, IndexError)
    message = str(refused.value)
    assert "has a landing pass recorded and not started" in message
    assert "sync_master" not in message
