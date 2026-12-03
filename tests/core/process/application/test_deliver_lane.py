"""GH-1347: `deliver` closes the entry of the kind `rules.lane_last` says moved last, and the
stacked task's restack row comes from the last entry of that kind on both sides of the writer.
Over the memory ports; no lane entry exists in production until GH-1335."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from agentic.core.process.application import deliver as deliver_node
from agentic.core.process.application.deliver import deliver
from agentic.core.process.domain import conflict_lane, rules, task
from agentic.core.process.domain import landing as landing_rules
from agentic.core.process.domain.task import StackParent
from agentic.shared.configuration import Configuration
from tests.fakes import MemoryInbox, MemoryStack, memory_ports

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 3, tzinfo=UTC)
AT = "2026-12-03T00:00:00+00:00"
BODY = "How is my gym doing.\n\n<!-- agentic-closes: #346 -->"
HEAD_UP = "a" * 40
LANE_UP = "b" * 40
STACKED = StackParent(issue=9, task_id="GH-9", head="c" * 40, started_at="2026-11-16T10:00:00")


class _Clock:
    @staticmethod
    def now(tz=None):
        return NOW


def _sync(upstream: str, **more) -> dict:
    return {
        "head": "d" * 40,
        "step": "sync_master",
        "refusal": "merge_conflict",
        "at": "2026-12-02T00:00:00+00:00",
        "upstream": upstream,
        "cost_base": 1.0,
        "runs_base": 0,
        **more,
    }


def _lane(upstream: str, **more) -> dict:
    return conflict_lane.conflict_lane_entry(_sync(upstream, **more))


def _state(*entries, **more) -> dict:
    return {
        "id": "GH-12",
        "title": "Dashboard",
        "description": BODY,
        "type": "feature",
        "sections": {"PM": "### Consolidated definition\n\nSix numbers."},
        "cost_usd": 3.5,
        "landing": list(entries),
        **more,
    }


async def _delivered(tmp_path, monkeypatch, state, *, contains=()):
    monkeypatch.setattr(deliver_node, "datetime", _Clock)
    ports = memory_ports(stack=MemoryStack(), inbox=MemoryInbox(unseeded_body=BODY))
    ports.workspace.ancestors.update(contains)
    patch = await deliver(state, Configuration(product_dir=tmp_path), ports)
    return ports, patch


def _by_kind(entries):
    lane = [e for e in entries if conflict_lane.is_conflict_lane(e)]
    head = [e for e in entries if not conflict_lane.is_conflict_lane(e)]
    return head, lane


async def test_the_lane_entry_is_closed_when_it_is_last_and_the_head_entry_is_left_open(
    tmp_path, monkeypatch
):
    state = _state(_sync(HEAD_UP), _lane(LANE_UP))
    assert rules.lane_last(state)

    _, patch = await _delivered(tmp_path, monkeypatch, state, contains={HEAD_UP, LANE_UP})

    [head], [lane] = _by_kind(patch["landing"])
    assert lane["resolved_at"] == AT
    assert lane["cost_usd"] == 2.5
    assert "resolved_at" not in head and "closed_at" not in head


async def test_the_head_entry_is_closed_when_it_is_last_and_the_lane_entry_is_left_open(
    tmp_path, monkeypatch
):
    state = _state(_lane(LANE_UP), _sync(HEAD_UP))
    assert not rules.lane_last(state)

    _, patch = await _delivered(tmp_path, monkeypatch, state, contains={HEAD_UP, LANE_UP})

    [head], [lane] = _by_kind(patch["landing"])
    assert head["resolved_at"] == AT
    assert "resolved_at" not in lane and "closed_at" not in lane


async def test_a_lane_sync_the_head_lacks_is_closed_unsynced_and_the_head_entry_is_left_open(
    tmp_path, monkeypatch
):
    state = _state(_sync(HEAD_UP), _lane(LANE_UP))

    _, patch = await _delivered(tmp_path, monkeypatch, state, contains={HEAD_UP})

    [head], [lane] = _by_kind(patch["landing"])
    assert lane["lacks"] == LANE_UP and "closed_at" in lane and "resolved_at" not in lane
    assert "resolved_at" not in head and "closed_at" not in head


@pytest.mark.parametrize("ancestor", [True, False], ids=["resolved", "unsynced"])
async def test_without_lane_entries_the_list_is_what_the_domain_writers_give(
    tmp_path, monkeypatch, ancestor
):
    seen: list[bool] = []
    for name in ("resolve_open", "close_unsynced"):
        writer = getattr(landing_rules, name)

        def spy(*args, _writer=writer, **kwargs):
            seen.append(kwargs.get("lane", False))
            return _writer(*args, **kwargs)

        monkeypatch.setattr(landing_rules, name, spy)
    state = _state(_sync(HEAD_UP))
    at = NOW.isoformat(timespec="seconds")
    expected = (
        landing_rules.resolve_open(state["landing"], at, 3.5)
        if ancestor
        else landing_rules.close_unsynced(state["landing"], at, 3.5, HEAD_UP)
    )
    seen.clear()

    _, patch = await _delivered(
        tmp_path, monkeypatch, state, contains={HEAD_UP} if ancestor else ()
    )

    assert patch["landing"] == expected
    assert seen and not any(seen)


def _stacked(*entries) -> dict:
    return _state(*entries, stack_parent=STACKED, runs=[{}, {}, {}])


async def test_the_restack_row_comes_from_the_head_entry_when_the_lane_entry_is_closed_first(
    tmp_path, monkeypatch
):
    closed_lane = _lane(LANE_UP, resolved_at="2026-12-02T01:00:00+00:00", cost_usd=9.0)
    state = _stacked(closed_lane, _sync(HEAD_UP))
    assert not rules.lane_last(state)

    _, patch = await _delivered(tmp_path, monkeypatch, state, contains={HEAD_UP})

    [row] = patch["stack_restacks"]
    assert (row["upstream"], row["cost_usd"]) == (HEAD_UP, 2.5)


async def test_a_closed_lane_entry_last_gives_no_row_and_leaves_the_open_head_entry(
    tmp_path, monkeypatch
):
    closed_lane = _lane(LANE_UP, resolved_at="2026-12-02T01:00:00+00:00", cost_usd=9.0)
    state = _stacked(_sync(HEAD_UP), closed_lane)
    assert rules.lane_last(state)

    _, patch = await _delivered(tmp_path, monkeypatch, state, contains={HEAD_UP, LANE_UP})

    assert "stack_restacks" not in patch
    [head], _ = _by_kind(patch["landing"])
    assert "resolved_at" not in head and "closed_at" not in head


async def test_the_restack_row_comes_from_the_lane_entry_when_it_is_open_and_last(
    tmp_path, monkeypatch
):
    closed_head = _sync(HEAD_UP, resolved_at="2026-12-02T01:00:00+00:00", cost_usd=9.0)
    state = _stacked(closed_head, _lane(LANE_UP))
    assert rules.lane_last(state)

    _, patch = await _delivered(tmp_path, monkeypatch, state, contains={HEAD_UP, LANE_UP})

    [row] = patch["stack_restacks"]
    assert (row["upstream"], row["cost_usd"]) == (LANE_UP, 2.5)
    once = task.apply(state, patch)
    assert task.apply(once, patch)["stack_restacks"] == once["stack_restacks"] == [row]
