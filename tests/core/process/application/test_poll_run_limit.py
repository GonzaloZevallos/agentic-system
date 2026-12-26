"""GH-1637: the poll round counts the live runs against the effective run limit, read from
the limit store, on in-memory ports and a fixed clock."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from agentic.core.process.application.ports import IssueState
from agentic.core.process.domain.run_limit import AutomaticLimit, ManualLimit
from tests.core.process.application.test_poll import (
    ESCALATED_AT,
    PACE_NOW,
    _cfg,
    _round,
    _seed_body,
    _spent_run,
)
from tests.core.process.application.test_poll_exempt import _child, _land_round, _owed_lands
from tests.fakes import FakeLauncher, MemoryRunLimitStore, MemoryRunRegistry, memory_ports

LAUNCHED = "agentic: poll: launch #5 -> pid 4242"
NO_SLOT = "agentic: poll: launch #5 waiting (no_slot)"


def _queued_issue(**over):
    ports = memory_ports(**over)
    ports.tracker._queue = [5]
    ports.tracker.states[5] = IssueState("OPEN", "", (), None)
    _seed_body(ports, 5)
    return ports


def _roles(live: int):
    return [_child("role", f"GH-{n}", pid=n) for n in range(1, live + 1)]


def _manual_at(ports, value: int, now: datetime, until: datetime | None = None):
    ports.run_limits_store.set_manual(ManualLimit(value, now - timedelta(hours=1), until))


def _manual(ports, value: int, until: datetime | None = None):
    _manual_at(ports, value, ESCALATED_AT, until)


def _lines(tmp_path, ports, live: int, setting: int, **cfg):
    return _round(
        _cfg(tmp_path, max_concurrent_runs=setting, **cfg),
        ports,
        MemoryRunRegistry(_roles(live)),
        FakeLauncher(),
        ESCALATED_AT,
    )


def test_a_manual_value_below_the_setting_holds_the_next_rounds_launch(tmp_path):
    ports = _queued_issue()
    assert _lines(tmp_path, ports, live=1, setting=2) == [LAUNCHED]

    _manual(ports, 1)

    assert _lines(tmp_path, ports, live=1, setting=2) == [NO_SLOT]


def test_a_manual_value_above_the_setting_lets_the_next_rounds_launch_out(tmp_path):
    ports = _queued_issue()
    assert _lines(tmp_path, ports, live=2, setting=1) == [NO_SLOT]

    _manual(ports, 3)

    assert _lines(tmp_path, ports, live=2, setting=1) == [LAUNCHED]


def test_after_until_the_limit_goes_back_to_the_setting_with_no_command(tmp_path):
    ports = _queued_issue()
    _manual(ports, 3, until=ESCALATED_AT)

    assert _lines(tmp_path, ports, live=2, setting=1) == [NO_SLOT]
    assert _lines(tmp_path, ports, live=0, setting=1) == [LAUNCHED]


def test_a_fresh_automatic_value_is_the_cap_of_the_round(tmp_path):
    ports = _queued_issue(
        run_limits_store=MemoryRunLimitStore(automatic=AutomaticLimit(3, "away", ESCALATED_AT))
    )

    assert _lines(tmp_path, ports, live=2, setting=1) == [LAUNCHED]


def test_a_damaged_file_adds_exactly_one_note_and_the_setting_still_holds(tmp_path):
    damaged = MemoryRunLimitStore(notes=("run limit file manual.json is damaged",))
    ports = _queued_issue(run_limits_store=damaged)

    assert _lines(tmp_path, ports, live=1, setting=2) == [
        "agentic: poll: run limit file manual.json is damaged",
        LAUNCHED,
    ]


def test_pacing_still_holds_the_launch_back_under_a_higher_manual_value(tmp_path):
    ports = _queued_issue()
    ports.documents.save(
        {"id": "GH-1", "title": "t", "description": "d", "runs": [_spent_run(10, 200.0)]}
    )
    _manual_at(ports, 5, PACE_NOW)

    lines = _round(
        _cfg(tmp_path, max_concurrent_runs=1, spend_pacing=True),
        ports,
        MemoryRunRegistry(_roles(1)),
        FakeLauncher(),
        PACE_NOW,
    )

    assert lines == ["agentic: poll: launch #5 waiting (pacing)"]


# ---- the reserved slot of a model land counts on the same number ------------------------


@pytest.mark.parametrize(
    ("manual", "live", "expected"),
    [
        (None, 2, "agentic: poll: land #5 -> pid 4242"),  # the setting: 2 + headroom
        (1, 2, "agentic: poll: land #5 waits: no_slot"),
        (3, 3, "agentic: poll: land #5 -> pid 4242"),
    ],
)
def test_the_land_slots_follow_the_effective_limit_plus_the_headroom(
    tmp_path, manual, live, expected
):
    ports = _owed_lands()
    if manual is not None:
        _manual(ports, manual)

    lines, launcher, _ = _land_round(tmp_path, ports, _roles(live), cap=2)

    assert lines == [expected]
    assert len(launcher.spawned) == ("->" in expected)
