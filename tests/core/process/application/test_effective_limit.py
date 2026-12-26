"""The accessor of the run limit in force (GH-1636), over the store in memory."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agentic.core.process.application.effective_limit import EffectiveLimit, effective_limit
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
