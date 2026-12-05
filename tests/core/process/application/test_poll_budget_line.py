"""GH-1134: the poller's GitHub budget line, once per change.

Seams: `poll.run_once` over the fake Ports with a `BudgetCarry`, and `AccountBudget.stored` over a
`FilesystemBudgetStore` for the dry-run file check. Every instant is passed in."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agentic.core.process.adapters.filesystem.budget_store import FilesystemBudgetStore
from agentic.core.process.adapters.github.account import AccountBudget, AccountKeys
from agentic.core.process.adapters.github.gh_call_log import InProcessGhCallLog
from agentic.core.process.application import poll
from agentic.core.process.application.poll import BudgetCarry
from agentic.core.process.application.ports import TrackerRateLimited, TrackerUnreachable
from agentic.core.process.domain.github_budget import UNKNOWN, Budget, ResourceBudget
from tests.core.process.application.test_poll import _cfg, _round
from tests.fakes import FakeLauncher, MemoryRunRegistry, memory_ports

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
RESET = NOW + timedelta(minutes=30)
QUIET = "agentic: poll: nothing to do this round"


def _budget(core: int, graphql: int, search: int | None, at: datetime = NOW) -> Budget:
    def entry(left: int | None) -> ResourceBudget | None:
        return None if left is None else ResourceBudget(left, RESET)

    return Budget({"core": entry(core), "graphql": entry(graphql), "search": entry(search)}, at)


def _line(core: str, graphql: str, search: str) -> str:
    return f"agentic: poll: github budget core={core} graphql={graphql} search={search}"


class Spy:
    """A `GithubBudget` that answers from a script and counts its calls."""

    def __init__(self, *current: Budget | Exception, stored: Budget = UNKNOWN) -> None:
        self.scripted = list(current)
        self.held = stored
        self.current_calls = 0
        self.stored_calls = 0

    def current(self) -> Budget:
        self.current_calls += 1
        answer = self.scripted[min(self.current_calls, len(self.scripted)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def stored(self) -> Budget:
        self.stored_calls += 1
        return self.held


def _go(tmp_path, ports, carry, *, dry_run=False) -> list[str]:
    return _round(
        _cfg(tmp_path),
        ports,
        MemoryRunRegistry(),
        FakeLauncher(),
        NOW,
        dry_run=dry_run,
        budget_carry=carry,
    )


def test_budgets_a_a_b_print_the_line_twice_and_a_fresh_carry_prints_on_round_one(tmp_path):
    a, b = _budget(10, 20, 30), _budget(9, 20, 30)
    spy = Spy(a, a, b)
    ports = memory_ports(github_budget=spy)
    carry = BudgetCarry()
    rounds = [_go(tmp_path, ports, carry) for _ in range(3)]
    assert rounds[0][-1] == _line("10", "20", "30")
    assert rounds[1] == [QUIET]
    assert rounds[2][-1] == _line("9", "20", "30")
    assert spy.current_calls == 3 and spy.stored_calls == 0
    assert carry.last == _line("9", "20", "30")


def test_a_quiet_round_ends_with_the_nothing_to_do_line_then_the_budget_line(tmp_path):
    ports = memory_ports(github_budget=Spy(_budget(1, 2, 3)))
    assert _go(tmp_path, ports, BudgetCarry()) == [QUIET, _line("1", "2", "3")]


def test_a_missing_or_stale_resource_is_unknown(tmp_path):
    missing = memory_ports(github_budget=Spy(_budget(1, 2, None)))
    assert _go(tmp_path, missing, BudgetCarry())[-1] == _line("1", "2", "unknown")
    stale = memory_ports(github_budget=Spy(_budget(1, 2, 3, at=NOW - timedelta(minutes=5))))
    assert _go(tmp_path, stale, BudgetCarry())[-1] == _line("unknown", "unknown", "unknown")


def test_a_held_round_ends_with_the_budget_line(tmp_path):
    ports = memory_ports(github_budget=Spy(_budget(1, 2, 3)))
    ports.tracker.held_issues_error = TrackerUnreachable("gh down")
    lines = _go(tmp_path, ports, BudgetCarry())
    assert "agentic: poll: holds unread (unreachable)" in lines
    assert lines[-1] == _line("1", "2", "3")


def test_a_round_cut_by_the_rate_limit_reads_stored_and_never_current(tmp_path):
    spy = Spy(_budget(9, 9, 9), stored=_budget(0, 5, 6))
    ports = memory_ports(github_budget=spy)
    ports.tracker.held_issues_error = TrackerRateLimited("limited")
    lines = _go(tmp_path, ports, BudgetCarry())
    assert lines[-1] == _line("0", "5", "6")
    assert spy.current_calls == 0 and spy.stored_calls == 1


def test_a_round_that_raises_reads_nothing_and_says_nothing(tmp_path, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(poll, "_round", broken)
    spy = Spy(_budget(1, 2, 3))
    carry = BudgetCarry()
    with pytest.raises(RuntimeError, match="boom"):
        _go(tmp_path, memory_ports(github_budget=spy), carry)
    assert spy.current_calls == 0 and spy.stored_calls == 0 and carry.last is None


def test_without_a_budget_or_without_a_carry_there_is_no_read_and_no_line(tmp_path):
    spy = Spy(_budget(1, 2, 3))
    assert _go(tmp_path, memory_ports(github_budget=spy), None) == [QUIET]
    assert spy.current_calls == 0 and spy.stored_calls == 0
    assert _go(tmp_path, memory_ports(), BudgetCarry()) == [QUIET]


def test_a_held_round_with_no_budget_says_the_same_with_or_without_a_carry(tmp_path):
    def held() -> list[str]:
        ports = memory_ports()
        ports.tracker.held_issues_error = TrackerUnreachable("gh down")
        return _go(tmp_path, ports, None)

    ports = memory_ports()
    ports.tracker.held_issues_error = TrackerUnreachable("gh down")
    assert _go(tmp_path, ports, BudgetCarry()) == held()


def test_a_failed_read_prints_the_unread_line_once_without_the_exception_text(tmp_path):
    spy = Spy(OSError("secret detail"))
    ports = memory_ports(github_budget=spy)
    carry = BudgetCarry()
    first = _go(tmp_path, ports, carry)
    assert first[-1] == "agentic: poll: github budget unread (OSError)"
    assert "secret" not in "".join(first)
    assert _go(tmp_path, ports, carry) == [QUIET]


def _real_budget(directory: Path) -> tuple[AccountBudget, str]:
    token = "ghp_not_a_real_token"
    key = f"github.com-{hashlib.sha256(token.encode()).hexdigest()[:16]}"

    def run(*args, **kwargs):
        raise AssertionError("a dry round must not start gh")

    keys = AccountKeys(run, directory, {"GH_TOKEN": token}, lambda: NOW, calls=InProcessGhCallLog())
    store = FilesystemBudgetStore(directory / "budget")
    return AccountBudget(store, keys, run, directory, lambda: NOW), key


def test_a_dry_round_reads_the_store_only_and_leaves_the_file_byte_identical(tmp_path):
    account, key = _real_budget(tmp_path)
    store = FilesystemBudgetStore(tmp_path / "budget")
    claim = store.claim(key, NOW)
    assert claim is not None
    store.put(key, claim, _budget(7, 8, 9))
    files = sorted((tmp_path / "budget").rglob("*"))
    before = {path: path.read_bytes() for path in files if path.is_file()}
    assert before
    lines = _go(tmp_path, memory_ports(github_budget=account), BudgetCarry(), dry_run=True)
    assert lines[-1] == _line("7", "8", "9")
    assert sorted((tmp_path / "budget").rglob("*")) == files
    assert {path: path.read_bytes() for path in files if path.is_file()} == before


def test_a_dry_round_with_no_store_creates_no_file_or_directory(tmp_path):
    account, _ = _real_budget(tmp_path)
    before = sorted(tmp_path.rglob("*"))
    lines = _go(tmp_path, memory_ports(github_budget=account), BudgetCarry(), dry_run=True)
    assert lines[-1] == _line("unknown", "unknown", "unknown")
    assert sorted(tmp_path.rglob("*")) == before


def test_a_round_whose_open_issue_read_hit_the_rate_limit_reads_stored_and_never_current(tmp_path):
    spy = Spy(_budget(9, 9, 9), stored=_budget(0, 5, 6))
    ports = memory_ports(github_budget=spy)
    ports.inbox.refs_error = TrackerRateLimited("limited")
    lines = _go(tmp_path, ports, BudgetCarry())
    assert "agentic: poll: dependents from queue only (TrackerCallFailed)" in lines
    assert lines[-1] == _line("0", "5", "6")
    assert spy.current_calls == 0 and spy.stored_calls == 1
