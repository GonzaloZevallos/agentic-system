"""GH-1335: the poller's member construction feeds the conflict lane's own facts to
`landing_order`, so a member that already spent its lane session on this upstream sha is not
chosen again. Real task documents, no `landing_step` mock."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime

from agentic.core.process.application import poll
from agentic.core.process.application.stack_facts import StackMemo
from agentic.core.process.domain import conflict_lane, landing_order
from agentic.core.process.domain.task import UPSTREAM_KEY
from tests.core.process.application.test_poll import _Locks
from tests.core.process.application.test_poll_merge import MASTER, _ports

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
HEAD_ISSUE, SPENT, FRESH = 7, 5, 6


def _lane_session(upstream: str) -> dict[str, object]:
    return conflict_lane.conflict_lane_entry(
        {
            "step": "sync_master",
            "head": "a" * 40,
            UPSTREAM_KEY: upstream,
            "at": "2026-12-03T10:00:00+00:00",
            "closed_at": "2026-12-03T10:30:00+00:00",
            "resolved_at": "2026-12-03T10:30:00+00:00",
        }
    )


def _members(ports) -> list[landing_order.Member]:
    """The round's members built by the poller's own `_member`, then given the facts of a
    conflict that the probe would read: the head with its paths, the others in conflict."""
    out: list[landing_order.Member] = []
    for number in (HEAD_ISSUE, SPENT, FRESH):
        task_id = f"GH-{number}"
        raw = ports.documents.load(task_id)
        assessed = poll.assess_merge(
            ports, task_id, raw, number, frozenset(), MASTER, cfg=None, memo=StackMemo()
        )
        assert not isinstance(assessed, poll.Abandoned)
        member = poll._member(ports, None, _Locks(), task_id, number, raw, assessed, now=NOW)
        if number == HEAD_ISSUE:
            out.append(
                dataclasses.replace(member, paths=frozenset({"head.py"}), head_merging=False)
            )
        else:
            out.append(
                dataclasses.replace(
                    member, conflicts=True, conflict_refusal=True, paths=frozenset({f"{number}.py"})
                )
            )
    return out


def _conflicting_ports(*, spent_on: str | None):
    ports = _ports(HEAD_ISSUE, SPENT, FRESH)
    for number, at in (
        (HEAD_ISSUE, "2026-11-10T08:00:00+00:00"),
        (SPENT, "2026-11-10T09:00:00+00:00"),
        (FRESH, "2026-11-10T10:00:00+00:00"),
    ):
        ports.documents.record_closure(f"GH-{number}", {"landing_queued_at": at})
    if spent_on is not None:
        ports.documents.record_closure(f"GH-{SPENT}", {"landing": [_lane_session(spent_on)]})
    return ports


def test_a_member_that_spent_its_lane_session_on_this_sha_is_not_chosen_again():
    ports = _conflicting_ports(spent_on=MASTER)

    order, _ = landing_order.advance(_members(ports), NOW, free_slots=2, cap=1)

    assert order.head == HEAD_ISSUE
    assert order.conflict_lanes == (FRESH,)


def test_the_same_member_is_chosen_first_when_its_session_was_spent_on_another_sha():
    ports = _conflicting_ports(spent_on="c" * 40)

    order, _ = landing_order.advance(_members(ports), NOW, free_slots=2, cap=1)

    assert order.conflict_lanes == (SPENT,)
