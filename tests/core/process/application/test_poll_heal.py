"""GH-1296 part 2: the poller heals the product checkout's git objects in the first round of the
process and in the round after a read failed, and says (never escalates) what it could not heal.

Rounds over the fake Ports with a counting `heal_objects`; the failure signal is each of the three
structured facts the round reads: the upstream's `fetch_failed`, `ParentMemo.origin_failed` and a
`GitError` out of the ADR probe's `fetch_commit`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from agentic.core.process.application import poll
from agentic.core.process.application.ports import CheckoutCorrupt, HealReport, Upstream
from agentic.core.process.application.stack_facts import StackMemo
from agentic.shared.configuration import Configuration
from tests.core.process.application.test_poll import _round
from tests.core.process.application.test_poll_stacked_parent import CHILD
from tests.core.process.application.test_poll_stacked_parent import _ports as stacked_ports
from tests.core.process.domain.test_rules import PROBE_HEAD, _probe_facts
from tests.fakes import FakeLauncher, MemoryRunRegistry, memory_ports

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
FAILED = Upstream("origin/master", "c" * 40, "fetch failed", fetch_failed=True)
SOUND = Upstream("origin/master", "c" * 40, None)
SECRET = "/home/zeta/.local/share/agentic/quarantine/demo/ab/cdef"
TAIL = f"error: object file {SECRET} is empty\nfatal: loose object is corrupt"
UNHEALED = "agentic: poll: checkout objects unhealed ({})"


@pytest.fixture(autouse=True)
def _awaiting(monkeypatch):
    """Every round asks for the upstream, as a round with a delivered task awaiting merge does."""
    monkeypatch.setattr(poll, "awaiting_merge", lambda ports, **_: True)


def _go(tmp_path, ports, carry, *, dry_run=False):
    return _round(
        Configuration(product_dir=tmp_path),
        ports,
        MemoryRunRegistry(),
        FakeLauncher(),
        NOW,
        heal_carry=carry,
        dry_run=dry_run,
    )


def _calls(ports) -> int:
    return len(ports.workspace.journal_heal)


def _said(capsys) -> list[str]:
    return [line for line in capsys.readouterr().err.splitlines() if line]


# -- HealCarry.observe: the pure transition ------------------------------------------------------


def test_a_new_carry_is_due_and_not_failing():
    carry = poll.HealCarry()
    assert carry.due and not carry.failing


@pytest.mark.parametrize(
    ("before", "failed", "due"),
    [(False, False, False), (False, True, True), (True, True, False), (True, False, False)],
)
def test_due_rises_only_on_the_transition_from_not_failing_to_failing(before, failed, due):
    carry = poll.HealCarry(due=False, failing=before)
    carry.observe(failed)
    assert carry.due is due
    assert carry.failing is failed


def test_a_failure_that_persists_does_not_raise_due_again_once_it_was_served():
    carry = poll.HealCarry(due=False)
    carry.observe(True)
    assert carry.due
    carry.due = False
    carry.observe(True)
    carry.observe(True)
    assert not carry.due


def test_a_failure_that_ended_and_came_back_raises_due_again():
    carry = poll.HealCarry(due=False)
    carry.observe(True)
    carry.due = False
    carry.observe(False)
    assert not carry.due
    carry.observe(True)
    assert carry.due


# -- run_once: when the heal runs ----------------------------------------------------------------


def test_the_first_round_heals_and_the_next_healthy_rounds_do_not(tmp_path):
    ports = memory_ports()
    ports.workspace.upstream_answer = SOUND
    carry = poll.HealCarry()
    for _ in range(4):
        _go(tmp_path, ports, carry)
    assert _calls(ports) == 1


def test_five_rounds_with_the_fetch_always_failing_give_exactly_one_extra_heal(tmp_path):
    ports = memory_ports()
    ports.workspace.upstream_answer = FAILED
    carry = poll.HealCarry()
    for _ in range(5):
        _go(tmp_path, ports, carry)
    assert _calls(ports) == 2


def test_a_healthy_round_then_a_failing_one_gives_one_more_heal(tmp_path):
    ports = memory_ports()
    carry = poll.HealCarry()
    ports.workspace.upstream_answer = SOUND
    _go(tmp_path, ports, carry)
    _go(tmp_path, ports, carry)
    assert _calls(ports) == 1
    ports.workspace.upstream_answer = FAILED
    _go(tmp_path, ports, carry)  # sees the failure: due is raised at the end of this round
    assert _calls(ports) == 1 and carry.due
    _go(tmp_path, ports, carry)
    _go(tmp_path, ports, carry)
    assert _calls(ports) == 2
    ports.workspace.upstream_answer = SOUND
    _go(tmp_path, ports, carry)
    ports.workspace.upstream_answer = FAILED
    _go(tmp_path, ports, carry)
    _go(tmp_path, ports, carry)
    assert _calls(ports) == 3


def test_a_dry_run_round_never_heals_and_leaves_the_carry_as_it_was(tmp_path):
    ports = memory_ports()
    ports.workspace.upstream_answer = FAILED
    carry = poll.HealCarry()
    for _ in range(3):
        _go(tmp_path, ports, carry, dry_run=True)
    assert _calls(ports) == 0
    assert carry.due and not carry.failing


def test_a_round_without_a_carry_never_heals(tmp_path):
    ports = memory_ports()
    ports.workspace.upstream_answer = FAILED
    _round(Configuration(product_dir=tmp_path), ports, MemoryRunRegistry(), FakeLauncher(), NOW)
    assert _calls(ports) == 0


def test_a_round_that_never_read_the_upstream_is_not_failing(tmp_path, monkeypatch):
    monkeypatch.setattr(poll, "awaiting_merge", lambda ports, **_: False)
    ports = memory_ports()
    ports.workspace.upstream_answer = FAILED
    carry = poll.HealCarry(due=False)
    _go(tmp_path, ports, carry)
    assert ports.workspace.upstream_calls == 0
    assert not carry.due and not carry.failing


def test_a_failed_read_of_the_sweeps_own_upstream_raises_due(tmp_path, monkeypatch):
    """The sweep's upstream read is the only one of a round that judges a split part: its failure
    is the round's, though the round itself never asked for the upstream."""
    monkeypatch.setattr(poll, "awaiting_merge", lambda ports, **_: False)
    monkeypatch.setattr(
        poll.split_sweep, "sweep", lambda ports, queued, *, verdict, report_failures: [verdict(7)]
    )
    monkeypatch.setattr(
        poll, "_part_verdict", lambda cfg, ports, upstream, number: upstream() and "open"
    )
    ports = memory_ports()
    ports.workspace.upstream_answer = FAILED
    carry = poll.HealCarry(due=False)
    _go(tmp_path, ports, carry)
    assert carry.failing and carry.due
    ports.workspace.upstream_answer = SOUND
    sound = poll.HealCarry(due=False)
    _go(tmp_path, ports, sound)
    assert not sound.failing and not sound.due


# -- the other two facts of the round ------------------------------------------------------------


def test_a_failed_remote_read_of_the_stacking_judgement_raises_due(tmp_path):
    ports = stacked_ports()
    ports.stack.declared_stacking = True
    ports.workspace.remote_tip_error = "timed out"
    ports.tracker._queue = [CHILD]
    carry = poll.HealCarry(due=False)
    _go(tmp_path, ports, carry)
    assert carry.failing and carry.due


def test_a_judgement_that_read_the_remote_fine_does_not(tmp_path):
    ports = stacked_ports()
    ports.stack.declared_stacking = True
    ports.tracker._queue = [CHILD]
    carry = poll.HealCarry(due=False)
    _go(tmp_path, ports, carry)
    assert ports.workspace.remote_tip_calls and not carry.failing and not carry.due


def test_a_git_error_out_of_the_adr_probes_fetch_is_a_round_fact_on_the_memo():
    ports = memory_ports()
    ports.workspace.fetch_error = "fetch timed out"
    memo = StackMemo()
    facts = _probe_facts(touched_paths=())
    assert facts.pr_head == PROBE_HEAD
    assert poll._adr_collision(ports, {}, facts, "m" * 40, memo) is None
    assert memo.fetch_failed


def test_a_fetch_that_answers_false_is_not_a_failure():
    ports = memory_ports()
    ports.workspace.unfetchable = {PROBE_HEAD}
    memo = StackMemo()
    assert poll._adr_collision(ports, {}, _probe_facts(), "m" * 40, memo) is None
    assert ports.workspace.fetched_commits == [PROBE_HEAD]
    assert not memo.fetch_failed


def test_the_round_fails_on_any_of_its_three_facts_and_on_nothing_else():
    memo_failed = StackMemo()
    memo_failed.fetch_failed = True
    assert poll.round_failed(None, origin_failed=False, memo=StackMemo()) is False
    assert poll.round_failed(SOUND, origin_failed=False, memo=StackMemo()) is False
    assert poll.round_failed(FAILED, origin_failed=False, memo=StackMemo()) is True
    assert poll.round_failed(SOUND, origin_failed=True, memo=StackMemo()) is True
    assert poll.round_failed(None, origin_failed=False, memo=memo_failed) is True


# -- what the heal says --------------------------------------------------------------------------


def test_an_unreachable_remote_is_said_once_per_process(tmp_path, capsys):
    ports = memory_ports()
    ports.workspace.upstream_answer = SOUND
    ports.workspace.heal_answer = HealReport("unreachable", 0, "fetch_failed")
    carry = poll.HealCarry()
    _go(tmp_path, ports, carry)
    ports.workspace.upstream_answer = FAILED
    for _ in range(2):
        _go(tmp_path, ports, carry)
    ports.workspace.upstream_answer = SOUND
    _go(tmp_path, ports, carry)
    ports.workspace.upstream_answer = FAILED
    for _ in range(2):
        _go(tmp_path, ports, carry)
    assert _calls(ports) == 3
    assert _said(capsys) == [UNHEALED.format("fetch_failed")]


def test_a_full_disk_without_a_note_is_said_by_its_outcome(tmp_path, capsys):
    ports = memory_ports()
    ports.workspace.upstream_answer = SOUND
    ports.workspace.heal_answer = HealReport("no_space", 2, "")
    _go(tmp_path, ports, poll.HealCarry())
    assert _said(capsys) == [UNHEALED.format("no_space")]


def test_each_cause_is_said_once_and_never_names_a_path_or_the_fsck_tail(tmp_path, capsys):
    ports = memory_ports()
    ports.workspace.upstream_answer = SOUND
    carry = poll.HealCarry()
    ports.workspace.heal_error = CheckoutCorrupt(Path(SECRET), TAIL, "refetch_incomplete")
    _go(tmp_path, ports, carry)
    carry.due = True
    _go(tmp_path, ports, carry)
    ports.workspace.heal_error = CheckoutCorrupt(Path(SECRET), TAIL, "move_failed")
    carry.due = True
    _go(tmp_path, ports, carry)
    err = capsys.readouterr().err
    assert err.splitlines() == [
        UNHEALED.format("refetch_incomplete"),
        UNHEALED.format("move_failed"),
    ]
    assert SECRET not in err and "fatal" not in err


@pytest.mark.parametrize("outcome", ["none", "healed", "wait"])
def test_the_quiet_outcomes_say_nothing(tmp_path, capsys, outcome):
    ports = memory_ports()
    ports.workspace.upstream_answer = SOUND
    ports.workspace.heal_answer = HealReport(outcome, 0, "")
    _go(tmp_path, ports, poll.HealCarry())
    assert _calls(ports) == 1 and _said(capsys) == []


def test_a_corrupt_checkout_never_escalates_and_never_ends_the_round(tmp_path):
    ports = memory_ports()
    ports.workspace.upstream_answer = SOUND
    ports.workspace.heal_error = CheckoutCorrupt(Path(SECRET), TAIL, "refetch_incomplete")
    lines = _go(tmp_path, ports, poll.HealCarry())
    assert lines == ["agentic: poll: nothing to do this round"]
    assert ports.documents.saved == []
    assert ports.tracker.labels == [] and ports.tracker.comments == []
