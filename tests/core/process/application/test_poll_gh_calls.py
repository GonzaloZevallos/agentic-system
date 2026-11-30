"""The baseline of one poller round's `gh` calls (GH-939): what a `poll.run_once` round over a
fixture product launches, by kind, and what GitHub's per-connection rule says that costs.

Seam: `poll.run_once` with real `GhTracker` and `GhInbox` adapters over a counting fake `Run`
that records each argv and spawns no child. The log is this test's own `InProcessGhCallLog`;
nothing here touches `composition.process_call_log()`. If a change makes a round launch more or
fewer `gh` calls, this test is where the number moves and the reviewer sees it."""

from __future__ import annotations

import json
import math
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from agentic.core.process.adapters.github.gh_call_log import InProcessGhCallLog
from agentic.core.process.adapters.github.inbox import GhInbox
from agentic.core.process.adapters.github.tracker import GhTracker
from agentic.core.process.application import poll
from agentic.core.process.application.ports import QueueEntry, Upstream
from agentic.core.process.application.round_reads import QueueLabels
from agentic.core.process.domain.gh_calls import GH_CALL_KINDS, GhCallKind, kind_of
from agentic.core.process.domain.terminal_states import OpenView, TerminalMemo, served
from agentic.shared.configuration import Configuration
from tests.conftest import zero_calls
from tests.fakes import FakeLauncher, MemoryRunRegistry, memory_ports

# The `--json` fields that are connections of their own in GitHub's GraphQL schema.
NESTED_CONNECTIONS = frozenset({"labels", "comments", "assignees", "reviews", "commits", "files"})
PAGE_NODES = 100  # the nodes of one page of a connection: the model's page size
# GH-1277: what asking for `labels` adds to one page of the queue read. A nested `labels(first:100)`
# connection under a 100-node page is about 101 requests, which GitHub's rule rounds to 1 point.
LABELS_POINTS_PER_PAGE = 1
GRAPHQL_KINDS: frozenset[GhCallKind] = frozenset({"issue_list", "issue_view", "pr_list", "pr_view"})


def estimated_points(argv: Sequence[str], items_returned: int) -> int:
    """A yardstick model of GitHub's per-connection rule, NOT a measurement: it never reads
    `used`. Each GraphQL-backed `gh` command is one query of at most 100 nodes on its root
    connection (1 point); each nested connection named in `--json` adds one point per query
    only when the root returned something to nest under. `gh api` and every other command cost
    nothing here. The real `used` also moves with other processes and with `gh`'s own paging,
    which is why the poller's `round C points` is compared with this, never equated."""
    if kind_of(argv[1:]) not in GRAPHQL_KINDS:
        return 0
    pages = max(1, math.ceil(items_returned / PAGE_NODES))
    points = pages
    if items_returned and "--json" in argv:
        fields = argv[argv.index("--json") + 1].split(",")
        points += pages * sum(1 for field in fields if field in NESTED_CONNECTIONS)
    return points


class CountingRun:
    """A `Run` that answers every call with an empty JSON list, records each argv and starts
    no process."""

    def __init__(self) -> None:
        self.argvs: list[Sequence[str]] = []

    def __call__(self, args: Sequence[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.argvs.append(args)
        return subprocess.CompletedProcess(args, 0, "[]", "")


class LockDouble:
    def acquire(self, task_id: str, command: str) -> None:
        return None

    def release(self, task_id: str) -> None:
        return None

    def read(self, task_id: str) -> None:
        return None

    def refusal(self, task_id: str) -> None:
        return None


def one_round(tmp_path: Path) -> tuple[list[str], CountingRun, Mapping[GhCallKind, int]]:
    log = InProcessGhCallLog()
    run = CountingRun()
    ports = memory_ports(
        tracker=GhTracker(tmp_path, run, calls=log),
        inbox=GhInbox(tmp_path, run=run, calls=log),
    )
    lines = poll.run_once(
        Configuration(product_dir=tmp_path),
        ports,
        MemoryRunRegistry(),
        FakeLauncher(),
        datetime(2026, 11, 27, tzinfo=UTC),
        "agentic",
        lock=LockDouble(),
        current_boot=None,
    )
    return lines, run, log.drain()


def test_an_idle_round_launches_four_issue_lists_and_nothing_else(tmp_path) -> None:
    lines, run, calls = one_round(tmp_path)

    assert lines == ["agentic: poll: nothing to do this round"]
    assert {kind: calls[kind] for kind in GH_CALL_KINDS} == zero_calls(issue_list=4)
    assert sum(calls.values()) == len(run.argvs)  # every launch the fake saw was counted


def test_the_recorded_argv_say_which_lists_a_round_reads(tmp_path) -> None:
    _, run, _ = one_round(tmp_path)

    labels = [argv[argv.index("--label") + 1] if "--label" in argv else None for argv in run.argvs]
    assert labels == ["agentic", "agentic", "agentic-hold", None]


def test_the_round_asks_for_labels_in_exactly_one_of_its_agentic_lists(tmp_path) -> None:
    """GH-1277: the count of `issue list --label agentic` calls is the one it was; the round's
    own queue read is the only one that carries labels."""
    _, run, _ = one_round(tmp_path)

    agentic = [a for a in run.argvs if "--label" in a and a[a.index("--label") + 1] == "agentic"]
    fields = [a[a.index("--json") + 1] for a in agentic]
    assert len(agentic) == 2
    assert sorted(fields) == ["number,updatedAt", "number,updatedAt,labels"]


class _QueueRun(CountingRun):
    """A `CountingRun` whose listing holds `queued` issues, each with an empty label set."""

    def __init__(self, queued: int) -> None:
        super().__init__()
        self.body = json.dumps(
            [{"number": n, "updatedAt": "", "labels": []} for n in range(1, queued + 1)]
        )

    def __call__(self, args: Sequence[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        super().__call__(args, **kwargs)
        return subprocess.CompletedProcess(args, 0, self.body, "")


def _queue_points(tracker_call: str, queued: int) -> int:
    """The model's points of one `tracker_call` (`queue`, `queue_entries`) over `queued` issues."""
    run = _QueueRun(queued)
    getattr(GhTracker(Path("/p"), run), tracker_call)()
    return sum(estimated_points(argv, queued) for argv in run.argvs)


def test_asking_for_labels_costs_at_most_one_point_per_page_in_the_model() -> None:
    """The test's MODEL of GitHub's rule, not a measurement: the queue read of 200 queued
    issues, before (`queue`) and after (`queue_entries`) adding `labels`. How many of them are
    delivered tasks (0 or 20) changes what `_needs_human` reads afterwards, not this read. The
    model gives 2 -> 4: a delta of 2 points over 2 pages, within `LABELS_POINTS_PER_PAGE` per
    page. The real figure is `agentic.gh.round_points` of a poller round after the merge."""
    pages = math.ceil(200 / PAGE_NODES)
    before = _queue_points("queue", 200)
    after = _queue_points("queue_entries", 200)
    assert (before, after) == (2, 4)
    assert after - before <= LABELS_POINTS_PER_PAGE * pages


QUEUED = 200
HEAD, MASTER = "a" * 40, "b" * 40


class _ScaleRun(CountingRun):
    """A `Run` for a round over `QUEUED` queued issues: the `agentic` listing answers all of
    them (each labelled `agentic` only), an issue read answers an open issue without labels,
    its blockers none, everything else an empty list. `items` is what each call returned."""

    def __init__(self) -> None:
        super().__init__()
        self.items: list[int] = []

    def __call__(self, args: Sequence[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        super().__call__(args, **kwargs)
        argv = list(args)
        if argv[1:3] == ["issue", "list"] and argv[argv.index("--label") + 1] == "agentic":
            rows = [
                {"number": n, "updatedAt": "", "labels": [{"name": "agentic"}]}
                for n in range(1, QUEUED + 1)
            ]
            self.items.append(len(rows))
            return subprocess.CompletedProcess(args, 0, json.dumps(rows), "")
        self.items.append(0)
        if argv[1:3] == ["api", "graphql"]:
            pull_request = {
                "state": "OPEN",
                "createdAt": "2026-11-10T07:00:00Z",
                "mergedAt": None,
                "headRefOid": HEAD,
                "baseRefOid": MASTER,
                "mergeable": "MERGEABLE",
                "commits": {"nodes": []},
            }
            answer = {"data": {"repository": {"pullRequest": pull_request}}}
            return subprocess.CompletedProcess(args, 0, json.dumps(answer), "")
        if argv[1] == "api" and argv[2].endswith("/dependencies/blocked_by?per_page=100"):
            return subprocess.CompletedProcess(
                args, 0, "HTTP/2.0 200 OK\r\ncontent-type: application/json\r\n\r\n[]", ""
            )
        if argv[1] == "api" and "/issues/" in argv[2]:
            body = {"state": "open", "state_reason": None, "labels": []}
            return subprocess.CompletedProcess(args, 0, json.dumps(body), "")
        return subprocess.CompletedProcess(args, 0, "[]", "")

    def points(self) -> int:
        return sum(estimated_points(a, n) for a, n in zip(self.argvs, self.items))

    def issue_reads(self, numbers: range) -> int:
        paths = {f"repos/{{owner}}/{{repo}}/issues/{n}" for n in numbers}
        return sum(1 for a in self.argvs if a[1] == "api" and a[2] in paths)


def _scale_round(tmp_path: Path, delivered: int, with_labels: bool) -> _ScaleRun:
    """One `run_once` over the 200 queued issues, the first `delivered` of them delivered tasks
    awaiting their landing. `with_labels` False is the round of before GH-1277: the queue read
    is `queue()`'s (no `labels`), so every label reads live."""
    run = _ScaleRun()
    log = InProcessGhCallLog()
    ports = memory_ports(
        tracker=GhTracker(tmp_path, run, calls=log), inbox=GhInbox(tmp_path, run=run, calls=log)
    )
    ports.workspace.upstream_answer = Upstream("origin/master", MASTER, None)
    ports.workspace.conflict_answers[(HEAD, MASTER)] = False
    for number in range(1, delivered + 1):
        ports.documents.save(
            {
                "id": f"GH-{number}",
                "status": "ready_for_review",
                "pull_request": f"https://github.com/o/r/pull/{number}",
                "subtasks": {"only": {"id": "only", "status": "approved", "reviewed_head": HEAD}},
                "merge_checks": {"head": HEAD, "master": MASTER, "passed": True},
                "landing_queued_at": f"2026-11-10T08:{number:02d}:00+00:00",
            }
        )

    def without_labels(round_ports):
        """The queue read of before: `queue()` (no `labels`), every label unknown."""
        numbers = round_ports.tracker.queue()
        documents = {n: round_ports.documents.load(round_ports.inbox.task_id(n)) for n in numbers}
        entries = [QueueEntry(n, "") for n in numbers]
        return documents, QueueLabels(entries, round_ports.inbox.issue_of)

    with pytest.MonkeyPatch.context() as patch:
        if not with_labels:
            patch.setattr(poll, "queue_snapshot", without_labels)
        poll.run_once(
            Configuration(product_dir=tmp_path),
            ports,
            MemoryRunRegistry(),
            FakeLauncher(),
            datetime(2026, 11, 27, tzinfo=UTC),
            "agentic",
            lock=LockDouble(),
            current_boot=None,
            register_timeout_s=0,
            sleep=lambda seconds: None,
        )
    return run


@pytest.mark.parametrize("delivered", [0, 20])
def test_a_round_of_200_queued_issues_costs_at_most_one_point_per_page_more_with_labels(
    tmp_path, delivered
) -> None:
    """The test's MODEL of GitHub's rule (`estimated_points`), not a measurement: the same
    scripted round over 200 queued issues, `delivered` of them delivered tasks, with the labels
    in the queue read and without (the round of before). The delta is within
    `LABELS_POINTS_PER_PAGE` per page of the queue read, and the delivered tasks' own issue
    reads (`gh api`, 0 points in the model) are gone. The real figure is the poller's
    `agentic.gh.round_points` after the merge."""
    pages = math.ceil(QUEUED / PAGE_NODES)
    (tmp_path / "after").mkdir()
    (tmp_path / "before").mkdir()
    after = _scale_round(tmp_path / "after", delivered, with_labels=True)
    before = _scale_round(tmp_path / "before", delivered, with_labels=False)

    assert after.points() - before.points() == LABELS_POINTS_PER_PAGE * pages == 2
    assert after.points() - before.points() <= LABELS_POINTS_PER_PAGE * pages
    delivered_numbers = range(1, delivered + 1)
    assert after.issue_reads(delivered_numbers) == 0
    assert before.issue_reads(delivered_numbers) == delivered


def test_the_estimated_points_of_an_idle_round_are_one_per_empty_list(tmp_path) -> None:
    _, run, _ = one_round(tmp_path)

    assert sum(estimated_points(argv, items_returned=0) for argv in run.argvs) == 4


def test_the_model_charges_a_nested_connection_only_under_a_returned_node() -> None:
    argv = ["gh", "issue", "list", "--json", "url,title,body,labels", "--limit", "1000"]

    assert estimated_points(argv, items_returned=0) == 1
    assert estimated_points(argv, items_returned=3) == 2
    assert estimated_points(["gh", "api", "rate_limit"], items_returned=3) == 0


# --- GH-992: the terminal memo of determinate blocker closures --------------------------------

CLOSED_BLOCKER = 50  # CLOSED, COMPLETED, closed by pull request 60 whose merge commit is known
OPEN_BLOCKER = 200
CANDIDATES = (100, 101)


def issue_url(number: int) -> str:
    return f"https://github.com/o/r/issues/{number}"


class BlockerRun:
    """A counting `Run` that answers a queue of `CANDIDATES`, each held by `CLOSED_BLOCKER` and
    `OPEN_BLOCKER`. `closed_blocker_state` and `open_listing` may be changed between rounds;
    `open_listing` is the issue numbers of the open listing, or `None` for a failed read."""

    def __init__(self) -> None:
        self.argvs: list[Sequence[str]] = []
        self.items: list[int] = []
        self.closed_blocker_state = "CLOSED"
        self.open_listing: list[int] | None = [*CANDIDATES, OPEN_BLOCKER]

    def __call__(self, args: Sequence[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.argvs.append(args)
        answer = self.answer(list(args))
        if answer is None:
            self.items.append(0)
            return subprocess.CompletedProcess(args, 1, "", "boom")
        self.items.append(len(answer) if isinstance(answer, list) else 1)
        stdout = answer if isinstance(answer, str) else json.dumps(answer)
        return subprocess.CompletedProcess(args, 0, stdout, "")

    def answer(self, argv: list[str]) -> Any:
        if argv[1:3] == ["issue", "list"]:
            if "--label" in argv:
                label = argv[argv.index("--label") + 1]
                return [{"number": n} for n in CANDIDATES] if label == "agentic" else []
            if self.open_listing is None:
                return None
            return [
                {"url": issue_url(n), "title": "t", "body": "", "labels": []}
                for n in self.open_listing
            ]
        if argv[1:3] == ["issue", "view"]:  # only the closing-PR lookup stays on `issue view`
            return {"closedByPullRequestsReferences": [{"url": "https://github.com/o/r/pull/60"}]}
        path = next((a for a in argv if a.startswith("repos/")), "")
        found = re.search(r"/issues/(\d+)(/dependencies/blocked_by\?per_page=100)?$", path)
        if argv[1] == "api" and found:
            number = int(found.group(1))
            return self.dependencies(number) if found.group(2) else self.issue(number)
        if argv[1:3] == ["api", "graphql"]:
            return {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "state": "MERGED",
                            "createdAt": "2026-11-01T00:00:00Z",
                            "mergedAt": "2026-11-02T00:00:00Z",
                            "mergeCommit": {"oid": "abc123"},
                            "commits": {"nodes": []},
                        }
                    }
                }
            }
        return []

    def issue(self, number: int) -> dict[str, Any]:
        if number == CLOSED_BLOCKER:
            closed = self.closed_blocker_state == "CLOSED"
            return self.payload("closed" if closed else "open", "completed" if closed else None)
        return self.payload("open", None)

    def dependencies(self, number: int) -> str:
        """The `gh api -i` stdout of the blocked_by list: a 200 with headers and the rows."""
        rows = (
            [{"number": CLOSED_BLOCKER}, {"number": OPEN_BLOCKER}] if number in CANDIDATES else []
        )
        return "HTTP/2.0 200 OK\r\ncontent-type: application/json\r\n\r\n" + json.dumps(rows)

    @staticmethod
    def payload(state: str, reason: str | None) -> dict[str, Any]:
        return {"state": state, "state_reason": reason, "labels": []}


class Totals:
    """What a run of rounds cost: the calls by kind and the model's estimated points."""

    def __init__(self, run: BlockerRun, log: InProcessGhCallLog) -> None:
        self.run = run
        self.log = log

    def calls(self) -> int:
        return len(self.run.argvs)

    def points(self) -> int:
        return sum(estimated_points(a, n) for a, n in zip(self.run.argvs, self.run.items))

    def reads_of(self, number: int) -> int:
        path = f"repos/{{owner}}/{{repo}}/issues/{number}"
        return sum(1 for a in self.run.argvs if a[1:3] == ["api", path])


def rounds(
    tmp_path: Path,
    count: int,
    memo: TerminalMemo | None,
    before: Callable[[BlockerRun, int], None] = lambda run, index: None,
) -> tuple[Totals, list[list[str]]]:
    log = InProcessGhCallLog()
    run = BlockerRun()
    ports = memory_ports(
        tracker=GhTracker(tmp_path, run, calls=log),
        inbox=GhInbox(tmp_path, run=run, calls=log),
    )
    registry = MemoryRunRegistry()
    lines: list[list[str]] = []
    for index in range(count):
        before(run, index)
        lines.append(
            poll.run_once(
                Configuration(product_dir=tmp_path),
                ports,
                registry,
                FakeLauncher(),
                datetime(2026, 11, 27, tzinfo=UTC),
                "agentic",
                lock=LockDouble(),
                current_boot=None,
                terminal_memo=memo,
            )
        )
    return Totals(run, log), lines


def test_a_shared_memo_lowers_the_calls_and_points_of_a_second_round(tmp_path) -> None:
    without, lines_without = rounds(tmp_path, 2, None)
    with_memo, lines_with = rounds(tmp_path, 2, TerminalMemo())

    assert lines_with == lines_without  # no decision changes
    assert with_memo.calls() < without.calls()
    assert with_memo.points() < without.points()
    assert with_memo.reads_of(CLOSED_BLOCKER) == 1  # round 1 reads it, round 2 is served


def test_two_candidates_sharing_a_closed_blocker_read_it_once_in_a_round(tmp_path) -> None:
    without, _ = rounds(tmp_path, 1, None)
    with_memo, _ = rounds(tmp_path, 1, TerminalMemo())

    # GH-1238: the round's own reader already shares the read between candidates, memo or not.
    assert without.reads_of(CLOSED_BLOCKER) == 1
    assert with_memo.reads_of(CLOSED_BLOCKER) == 1


def test_a_reopened_blocker_in_the_open_listing_is_read_live_and_judged_open(tmp_path) -> None:
    memo = TerminalMemo()

    def reopen(run: BlockerRun, index: int) -> None:
        if index:
            run.closed_blocker_state = "OPEN"
            run.open_listing = [*CANDIDATES, CLOSED_BLOCKER, OPEN_BLOCKER]

    totals, lines = rounds(tmp_path, 2, memo, before=reopen)
    expected, expected_lines = rounds(tmp_path, 2, None, before=reopen)

    assert totals.reads_of(CLOSED_BLOCKER) == 2  # one live read per round: the memo serves nothing
    assert lines == expected_lines  # the same decision as with no memo
    reopened_view = OpenView(memo, frozenset({CLOSED_BLOCKER}))
    assert served(memo, CLOSED_BLOCKER, reopened_view) is None


def test_a_failed_open_listing_reads_exactly_as_with_no_memo(tmp_path) -> None:
    def failed(run: BlockerRun, index: int) -> None:
        run.open_listing = None

    without, lines_without = rounds(tmp_path, 2, None, before=failed)
    memo = TerminalMemo()
    with_memo, lines_with = rounds(tmp_path, 2, memo, before=failed)

    assert [list(a) for a in with_memo.run.argvs] == [list(a) for a in without.run.argvs]
    assert lines_with == lines_without


def test_a_cut_open_listing_reads_exactly_as_with_no_memo(tmp_path) -> None:
    def cut(run: BlockerRun, index: int) -> None:
        run.open_listing = list(range(1000, 2000))  # as long as the limit it was asked for

    without, _ = rounds(tmp_path, 2, None, before=cut)
    with_memo, _ = rounds(tmp_path, 2, TerminalMemo(), before=cut)

    assert [list(a) for a in with_memo.run.argvs] == [list(a) for a in without.run.argvs]


def test_a_closure_kept_by_a_good_round_is_not_served_on_a_round_with_a_failed_listing(
    tmp_path,
) -> None:
    def fails_after_the_first(run: BlockerRun, index: int) -> None:
        run.open_listing = None if index else [*CANDIDATES, OPEN_BLOCKER]

    totals, _ = rounds(tmp_path, 2, TerminalMemo(), before=fails_after_the_first)

    # One live read per round (GH-1238): the failed listing leaves no closure to serve.
    assert totals.reads_of(CLOSED_BLOCKER) == 2
