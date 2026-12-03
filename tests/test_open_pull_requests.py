"""The paged open pull request listing (GH-1321 part 1), unwired.

Seams: `read_page`, `GhTracker.open_pull_requests` over a recorded `gh` runner,
`CachedIssueStates.open_pull_requests`, and an `ast` scan of `agentic/` for callers."""

from __future__ import annotations

import ast
import json
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from agentic.core.process.adapters.github import GhTracker
from agentic.core.process.adapters.github.open_pull_requests import (
    OPEN_PULL_REQUESTS_QUERY,
    read_page,
)
from agentic.core.process.adapters.github.tracker import _MERGEABLE
from agentic.core.process.application.issue_reads import CachedIssueStates
from agentic.core.process.application.ports import OpenPullRequestRow, OpenPullRequests
from tests.fakes import MemoryTracker

ROOT = Path(__file__).resolve().parent.parent


def _row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "number": 1,
        "url": "https://github.com/o/r/pull/1",
        "updatedAt": "2026-12-01T00:00:00Z",
        "headRefOid": "h" * 40,
        "baseRefName": "master",
        "baseRefOid": "b" * 40,
        "mergeable": "MERGEABLE",
    }
    row.update(overrides)
    return {key: value for key, value in row.items() if value is not ...}


def _page(rows: list[dict[str, Any]], has_next: bool = False, cursor: str | None = "c") -> dict:
    return {
        "data": {
            "repository": {
                "pullRequests": {
                    "nodes": rows,
                    "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
                }
            }
        }
    }


class Gh:
    """A `gh` runner answering one scripted page per call; a `None` step is a failed call."""

    def __init__(self, *pages: dict | None) -> None:
        self.pages = list(pages)
        self.argv: list[list[str]] = []

    def __call__(self, args: Sequence[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert self.pages, f"no page left for {list(args)}"
        self.argv.append(list(args))
        page = self.pages.pop(0)
        if page is None:
            raise subprocess.CalledProcessError(1, args, output="", stderr="no auth")
        return subprocess.CompletedProcess(args, 0, json.dumps(page), "")


def _tracker(*pages: dict | None) -> tuple[GhTracker, Gh]:
    gh = Gh(*pages)
    return GhTracker(Path("/p"), gh), gh


def _numbers(listing: OpenPullRequests | None) -> list[int]:
    assert listing is not None
    return [row.number for row in listing.rows]


def _chain(count: int, last_has_next: bool = False) -> list[dict | None]:
    return [
        _page([_row(number=n + 1)], has_next=n < count - 1 or last_has_next, cursor=f"c{n}")
        for n in range(count)
    ]


def test_a_two_page_walk_follows_the_cursor() -> None:
    tracker, gh = _tracker(
        _page([_row(number=1)], True, "c1"), _page([_row(number=2)], False, "c2")
    )
    assert _numbers(tracker.open_pull_requests()) == [1, 2]
    assert len(gh.argv) == 2
    assert not any(arg.startswith("cursor=") for arg in gh.argv[0])
    assert gh.argv[1][-2:] == ["-f", "cursor=c1"]


def test_exactly_five_pages_with_the_last_closing_the_listing_are_all_read() -> None:
    tracker, gh = _tracker(*_chain(5))
    assert _numbers(tracker.open_pull_requests()) == [1, 2, 3, 4, 5]
    assert len(gh.argv) == 5


def test_a_fifth_page_with_a_next_page_is_none_and_asks_no_sixth() -> None:
    tracker, gh = _tracker(*_chain(5, last_has_next=True))
    assert tracker.open_pull_requests() is None
    assert len(gh.argv) == 5


def test_a_failed_third_page_is_none_and_asks_no_fourth() -> None:
    first, second, *_ = _chain(2, last_has_next=True)
    tracker, gh = _tracker(first, second, None)
    assert tracker.open_pull_requests() is None
    assert len(gh.argv) == 3


@pytest.mark.parametrize(
    "bad",
    [_row(url=...), _row(number=True), _row(headRefOid=""), "not a row", _row(number=0)],
    ids=["missing-field", "bool-number", "empty-oid", "not-a-dict", "zero-number"],
)
def test_a_malformed_row_is_none(bad: Any) -> None:
    tracker, _ = _tracker(_page([_row(number=2), bad]))
    assert tracker.open_pull_requests() is None


def test_a_number_repeated_across_pages_is_none() -> None:
    tracker, _ = _tracker(_page([_row(number=1)], True, "c1"), _page([_row(number=1)]))
    assert tracker.open_pull_requests() is None


def test_a_repeated_cursor_is_none() -> None:
    tracker, _ = _tracker(
        _page([_row(number=1)], True, "c"), _page([_row(number=2)], True, "c"), _page([])
    )
    assert tracker.open_pull_requests() is None


def test_errors_next_to_valid_data_is_none() -> None:
    page = {**_page([_row()]), "errors": [{"message": "partial"}]}
    tracker, _ = _tracker(page)
    assert tracker.open_pull_requests() is None


@pytest.mark.parametrize("cursor", ["", None])
def test_a_next_page_without_a_cursor_is_none(cursor: str | None) -> None:
    tracker, _ = _tracker(_page([_row()], True, cursor))
    assert tracker.open_pull_requests() is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("MERGEABLE", "MERGEABLE"),
        ("CONFLICTING", "CONFLICTING"),
        ("UNKNOWN", "UNKNOWN"),
        ("BOGUS", None),
        ([], None),
        (..., None),
    ],
)
def test_mergeable_maps_through_the_trackers_map_and_never_reads_clean(
    value: object, expected: str | None
) -> None:
    tracker, _ = _tracker(_page([_row(mergeable=value)]))
    listing = tracker.open_pull_requests()
    assert listing is not None
    [row] = listing.rows
    assert row.mergeable == expected
    assert row.number == 1


def test_read_page_reads_unknown_as_none_when_the_map_has_no_unknown() -> None:
    page = read_page(_page([_row(mergeable="UNKNOWN")]), {"MERGEABLE": "MERGEABLE"})
    assert page is not None
    assert page[0][0].mergeable is None


def test_read_page_refuses_a_page_that_is_not_an_object() -> None:
    assert read_page([], _MERGEABLE) is None
    assert read_page({"data": {"repository": None}}, _MERGEABLE) is None


def test_the_query_pins_the_order_the_state_and_the_page_size() -> None:
    assert "orderBy: {field: CREATED_AT, direction: ASC}" in OPEN_PULL_REQUESTS_QUERY
    assert "states: OPEN" in OPEN_PULL_REQUESTS_QUERY
    assert "first: 100" in OPEN_PULL_REQUESTS_QUERY


FORWARD = "core/process/application/issue_reads.py"
# GH-1322: the poller's round reads the listing once, under `pr_list`, in `PullRound.listing`.
POLLER = "core/process/application/poll.py"


def _wiring_violations(root: Path) -> list[str]:
    """The `.open_pull_requests(...)` calls under `root` that are not the one forward in
    `core/process/application/issue_reads.py` or the one read of the poller's round in
    `core/process/application/poll.py`, as `path:line`; a second call in either file is one
    too, and a tree without the forward reports `missing forward`."""
    found: list[str] = []
    forwards = 0
    polled = 0
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "open_pull_requests"
            ):
                if relative == FORWARD and forwards == 0:
                    forwards += 1
                elif relative == POLLER and polled == 0:
                    polled += 1
                else:
                    found.append(f"{relative}:{node.lineno}")
    return found if forwards else ["missing forward", *found]


def test_only_the_decorators_forward_calls_open_pull_requests_under_agentic() -> None:
    """GH-1321 part 1's Guard, loosened by GH-1322 for the poller's one listing read."""
    assert _wiring_violations(ROOT / "agentic") == []


def test_the_guard_rejects_a_caller_outside_the_forward_and_a_second_forward(
    tmp_path: Path,
) -> None:
    forward = tmp_path / "core/process/application/issue_reads.py"
    forward.parent.mkdir(parents=True)
    forward.write_text("def f(t):\n    return t.open_pull_requests()\n", encoding="utf-8")
    assert _wiring_violations(tmp_path) == []
    forward.write_text("def f(t):\n    return None\n", encoding="utf-8")
    assert _wiring_violations(tmp_path) == ["missing forward"]
    forward.write_text("def f(t):\n    return t.open_pull_requests()\n", encoding="utf-8")
    (tmp_path / "poller.py").write_text("x = tracker.open_pull_requests()\n", encoding="utf-8")
    assert _wiring_violations(tmp_path) == ["poller.py:1"]
    poller = tmp_path / POLLER
    poller.write_text("def f(t):\n    return t.open_pull_requests()\n", encoding="utf-8")
    assert _wiring_violations(tmp_path) == ["poller.py:1"]
    poller.write_text(
        "def f(t):\n    t.open_pull_requests()\n    return t.open_pull_requests()\n",
        encoding="utf-8",
    )
    assert _wiring_violations(tmp_path) == [f"{POLLER}:3", "poller.py:1"]
    poller.unlink()
    forward.write_text(
        "def f(t):\n    t.open_pull_requests()\n    return t.open_pull_requests()\n",
        encoding="utf-8",
    )
    assert _wiring_violations(tmp_path) == [
        "core/process/application/issue_reads.py:3",
        "poller.py:1",
    ]


@pytest.mark.parametrize(
    "result",
    [OpenPullRequests((OpenPullRequestRow(3, "u", "t", "h", "master", "b", None),)), None],
)
def test_cached_issue_states_forwards_the_inner_listing(result: OpenPullRequests | None) -> None:
    inner = MemoryTracker()
    inner.open_pull_requests_result = result
    cached = CachedIssueStates(inner, {}, {}, datetime(2026, 12, 1, tzinfo=UTC))
    assert cached.open_pull_requests() is result
