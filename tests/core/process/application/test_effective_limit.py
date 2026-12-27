"""The accessor of the run limit in force (GH-1636), over the store in memory."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agentic.core.process.application.effective_limit import (
    EffectiveLimit,
    clear_limit,
    effective_limit,
    set_limit,
    show_limit,
)
from agentic.core.process.application.ports import StoredLimits
from agentic.core.process.domain.run_limit import AutomaticLimit, ManualLimit
from agentic.shared.configuration import Configuration
from tests.fakes import MemoryRunLimitStore

NOW = datetime(2026, 12, 26, 12, tzinfo=UTC)
CFG = Configuration(product_dir=Path("p"), max_concurrent_runs=4)


def test_with_nothing_stored_the_setting_is_the_limit():
    assert effective_limit(MemoryRunLimitStore(), CFG, NOW) == EffectiveLimit(
        4, "setting", None, ()
    )


def test_a_manual_value_is_the_limit_and_carries_its_end():
    end = NOW + timedelta(hours=1)
    store = MemoryRunLimitStore(automatic=AutomaticLimit(5, "away", NOW))
    store.set_manual(ManualLimit(2, NOW, end))
    assert effective_limit(store, CFG, NOW) == EffectiveLimit(2, "manual", end, ())


def test_a_fresh_automatic_value_is_the_limit_with_no_end():
    store = MemoryRunLimitStore(automatic=AutomaticLimit(5, "away", NOW))
    assert effective_limit(store, CFG, NOW) == EffectiveLimit(5, "automatic", None, ())


@pytest.mark.parametrize(
    ("automatic", "limit", "source"),
    [(AutomaticLimit(5, "away", NOW), 5, "automatic"), (None, 4, "setting")],
)
def test_a_damaged_manual_file_falls_through_and_keeps_its_note_on_every_read(
    automatic, limit, source
):
    store = MemoryRunLimitStore(automatic=automatic, notes=("manual.json is damaged",))
    expected = EffectiveLimit(limit, source, None, ("manual.json is damaged",))
    assert effective_limit(store, CFG, NOW) == expected
    assert effective_limit(store, CFG, NOW) == expected


def test_set_stores_the_value_and_says_the_evaluation_launcher_does_not_obey_it():
    store = MemoryRunLimitStore()
    end = NOW + timedelta(hours=1)
    assert set_limit(store, 3, end, NOW) == [
        f"run limit set to 3, until {end.isoformat()}",
        "the evaluation launcher does not obey this limit yet (#1641)",
    ]
    assert store.read().manual == ManualLimit(3, NOW, end)


@pytest.mark.parametrize(
    ("value", "until"),
    [(3, NOW), (3, NOW - timedelta(seconds=1)), (0, None), (-1, None)],
    ids=["until is now", "until is past", "zero", "negative"],
)
def test_set_refuses_and_writes_nothing(value, until):
    store = MemoryRunLimitStore()
    with pytest.raises(ValueError):
        set_limit(store, value, until, NOW)
    assert store.read() == StoredLimits()


def test_set_takes_an_end_just_after_now():
    store = MemoryRunLimitStore()
    set_limit(store, 3, NOW + timedelta(microseconds=1), NOW)
    assert effective_limit(store, CFG, NOW).source == "manual"


def test_clear_removes_the_manual_value_and_is_still_a_success_with_none():
    store = MemoryRunLimitStore(automatic=AutomaticLimit(5, "away", NOW))
    set_limit(store, 3, None, NOW)
    assert clear_limit(store) == ["no manual run limit is set now"]
    assert clear_limit(store) == ["no manual run limit is set now"]
    assert store.read() == StoredLimits(automatic=AutomaticLimit(5, "away", NOW))


DIRECTORY = Path("/state/runs/limit")


def test_show_prints_a_manual_value_with_its_end():
    store = MemoryRunLimitStore()
    end = NOW + timedelta(hours=1)
    set_limit(store, 3, end, NOW)
    assert show_limit(store, CFG, DIRECTORY, NOW) == [
        "limit: 3",
        "source: manual",
        f"until {end.isoformat()}",
        "directory: /state/runs/limit",
    ]


def test_show_goes_back_to_the_setting_at_the_end_of_a_manual_value():
    store = MemoryRunLimitStore()
    set_limit(store, 3, NOW + timedelta(hours=1), NOW)
    assert show_limit(store, CFG, DIRECTORY, NOW + timedelta(hours=1)) == [
        "limit: 4",
        "source: setting (AGENTIC_MAX_CONCURRENT_RUNS of this invocation)",
        "no end",
        "directory: /state/runs/limit",
    ]


def test_show_prints_a_fresh_automatic_value_and_each_note():
    store = MemoryRunLimitStore(
        automatic=AutomaticLimit(5, "away", NOW), notes=("manual.json is damaged",)
    )
    assert show_limit(store, CFG, DIRECTORY, NOW) == [
        "limit: 5",
        "source: automatic",
        "no end",
        "directory: /state/runs/limit",
        "note: manual.json is damaged",
    ]
