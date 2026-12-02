"""GH-1239 part 2: an `IssueState` through the cache entry and back."""

from dataclasses import fields
from datetime import UTC, datetime

import pytest

from agentic.core.process.application.issue_cache import state_of
from agentic.core.process.application.ports import IssueState
from agentic.core.process.domain.issue_cache import decode, encode, entry_of

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize("blocked_by", [None, (), (4,)])
@pytest.mark.parametrize("labels", [None, ()])
def test_an_open_state_survives_the_entry(
    blocked_by: tuple[int, ...] | None, labels: tuple[str, ...] | None
) -> None:
    state = IssueState("OPEN", "", blocked_by, None, labels)
    entry = entry_of(5, "2026-11-30T11:00:00Z", state, NOW)
    assert entry is not None
    assert state_of(entry) == state
    assert state_of(entry).closing_merge_commit is None


def test_every_field_of_a_state_survives_entry_encode_decode_and_state_of() -> None:
    state = IssueState("OPEN", "", (4, 5), None, ("agentic", "x"), (7, 8))
    assert {f.name for f in fields(IssueState)} == {
        "state",
        "state_reason",
        "blocked_by",
        "closing_merge_commit",
        "labels",
        "body_blocked_by",
    }
    entry = entry_of(5, "2026-11-30T11:00:00Z", state, NOW)
    assert entry is not None
    back = state_of(decode(encode({5: entry}))[5])
    assert {f.name: getattr(back, f.name) for f in fields(IssueState)} == {
        f.name: getattr(state, f.name) for f in fields(IssueState)
    }


def test_a_closed_state_makes_no_entry() -> None:
    assert entry_of(5, "stamp", IssueState("CLOSED", "COMPLETED", (), "abc"), NOW) is None
