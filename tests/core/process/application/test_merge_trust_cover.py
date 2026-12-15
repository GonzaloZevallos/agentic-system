"""`TrustCover` (GH-1245): one gate call per master, the choice of the decision, `skipped`,
`disable` and the zero reads of a product without the key."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from agentic.core.process.application import merge_trust_cover
from agentic.core.process.application.merge_trust_cover import TrustCover
from agentic.core.process.application.merge_trust_gate import TrustDecision
from agentic.core.process.domain.merge_trust import DeltaVerdict

A, B, C = "a" * 40, "b" * 40, "c" * 40  # recorded master, current master, head
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
TRUST = TrustDecision(DeltaVerdict("disjoint"), (True, "open"), A)
FULL = TrustDecision(DeltaVerdict("disjoint"), (False, "stale"), A)


def _cover(
    monkeypatch: pytest.MonkeyPatch, answers: dict[str, TrustDecision | None]
) -> tuple[TrustCover, list[str]]:
    calls: list[str] = []

    def gate(*args: Any) -> TrustDecision | None:
        calls.append(args[4])
        return answers.get(args[4])

    monkeypatch.setattr(merge_trust_cover, "trust_gate", gate)
    ports: Any = None
    cover = TrustCover(ports, {}, 7, C, B, ("x.py",), {}, lambda: NOW, lambda _: None)
    return cover, calls


def test_the_gate_runs_once_per_master_including_a_none(monkeypatch):
    cover, calls = _cover(monkeypatch, {A: TRUST})
    assert cover.consult(A) is TRUST and cover.consult(A) is TRUST
    assert cover.consult(B) is None and cover.consult(B) is None
    assert calls == [A, B]


def test_a_decision_that_is_not_trust_is_not_kept_as_a_flip(monkeypatch):
    cover, _ = _cover(monkeypatch, {})
    cover.note_flip(FULL)
    assert not cover.flipped


def test_skipped_only_when_flipped_and_nothing_ran(monkeypatch):
    cover, _ = _cover(monkeypatch, {A: TRUST})
    cover.note_flip(TRUST)
    assert cover.record(False, False).mode == "trust"
    assert cover.record(True, False).mode == "full"
    assert cover.record(False, True).mode == "full"


def test_without_a_flip_the_record_is_full_and_prefers_a_master_behind_over_the_same_master(
    monkeypatch,
):
    cover, _ = _cover(monkeypatch, {A: FULL, B: TRUST})
    assert cover.consult(A) is FULL
    record = cover.record(False, False)
    assert (record.mode, record.open_cause, record.green_master) == ("full", "stale", A)
    other, _ = _cover(monkeypatch, {B: same_master_decision()})
    assert other.record(False, False).open_cause is None


def same_master_decision() -> TrustDecision:
    return TrustDecision(DeltaVerdict("disjoint"), None, B)


def test_disable_clears_everything_and_stops_the_gate(monkeypatch):
    cover, calls = _cover(monkeypatch, {A: TRUST})
    cover.consult(A)
    cover.note_flip(TRUST)
    cover.disable()
    assert not cover.flipped
    assert cover.consult(A) is None and cover.record(False, False) is None
    cover.note_flip(TRUST)
    assert not cover.flipped
    assert calls == [A]


def test_a_product_without_the_key_has_no_record(monkeypatch):
    cover, _ = _cover(monkeypatch, {})
    assert cover.record(False, False) is None
