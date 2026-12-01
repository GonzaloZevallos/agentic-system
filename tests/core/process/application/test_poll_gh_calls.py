"""The baseline of one poller round's `gh` calls (GH-939): what a `poll.run_once` round over a
fixture product launches, by kind, and what GitHub's per-connection rule says that costs.

Seam: `poll.run_once` with real `GhTracker` and `GhInbox` adapters over a counting fake `Run`
that records each argv and spawns no child. The log is this test's own `InProcessGhCallLog`;
nothing here touches `composition.process_call_log()`. If a change makes a round launch more or
fewer `gh` calls, this test is where the number moves and the reviewer sees it."""

from __future__ import annotations

import dataclasses
import json
import math
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agentic import composition
from agentic.core.process.adapters.github.format_fix_reads import GhFormatFixReads, GhRepoSlug
from agentic.core.process.adapters.github.gh_call_log import InProcessGhCallLog
from agentic.core.process.adapters.github.inbox import GhInbox
from agentic.core.process.adapters.github.tracker import GhTracker
from agentic.core.process.application import landing_plan, poll
from agentic.core.process.application.format_release import FormatReleaseCarry
from agentic.core.process.application.ports import IssueComment, IssueState, QueueEntry, Upstream
from agentic.core.process.application.round_reads import QueueLabels
from agentic.core.process.application.worktree_sweep import SweepCarry
from agentic.core.process.domain import playbook_candidates, rules
from agentic.core.process.domain.gh_calls import GH_CALL_KINDS, GhCallKind, kind_of
from agentic.core.process.domain.terminal_states import OpenView, TerminalMemo, served
from agentic.core.process.domain.thread_memo import ThreadMemo
from agentic.shared.configuration import Configuration
from tests.conftest import zero_calls
from tests.core.process.application import test_format_release as format_released
from tests.core.process.application import test_landing_plan as landing_plans
from tests.core.process.application import test_poll_format_retakes as held
from tests.core.process.application import test_poll_merge as merge_plans
from tests.core.process.application import test_split_sweep as split_sweeps
from tests.core.process.application.test_poll import _cfg
from tests.core.process.application.test_poll import _round as _poll_round
from tests.fakes import (
    FakeLauncher,
    FakeStopFlag,
    MemoryRunRegistry,
    MemoryStack,
    MemoryTracker,
    MemoryWorkspace,
    memory_ports,
)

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


# --- GH-1223 part 2: every poller issue read charges its own caller -------------------------------

CALLER_MERGED_PR = {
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


class IssueScript:
    """A `Run` that answers by argv: the REST read of issue N and its `blocked_by` list from
    `views` (a number absent from it fails), `gh issue view N` for its closing pull request,
    `gh api graphql` with a merged pull request, `gh repo view` with `o/r`."""

    def __init__(self, views: Mapping[int, dict[str, Any]]) -> None:
        self.views = dict(views)
        self.argvs: list[Sequence[str]] = []

    def __call__(self, args: Sequence[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.argvs.append(args)
        argv = list(args)
        path = next((a for a in argv if a.startswith("repos/")), "")
        found = re.search(r"/issues/(\d+)(/dependencies/blocked_by\?per_page=100)?$", path)
        if argv[1] == "api" and found and int(found.group(1)) in self.views:
            if found.group(2):
                rows = "HTTP/2.0 200 OK\r\ncontent-type: application/json\r\n\r\n[]"
                return subprocess.CompletedProcess(args, 0, rows, "")
            return subprocess.CompletedProcess(args, 0, json.dumps(self.views[int(found[1])]), "")
        if argv[1:3] == ["issue", "view"] and int(argv[3]) in self.views:
            closing = self.views[int(argv[3])]["closedByPullRequestsReferences"]
            return subprocess.CompletedProcess(
                args, 0, json.dumps({"closedByPullRequestsReferences": closing}), ""
            )
        if argv[1:3] == ["api", "graphql"]:
            return subprocess.CompletedProcess(args, 0, json.dumps(CALLER_MERGED_PR), "")
        if argv[1:3] == ["repo", "view"]:
            return subprocess.CompletedProcess(args, 0, json.dumps({"nameWithOwner": "o/r"}), "")
        return subprocess.CompletedProcess(args, 1, "", "boom")


def view(state: str = "OPEN", *, labels: tuple[str, ...] = (), closed_by: int | None = None):
    """The REST payload of an issue; `closedByPullRequestsReferences` is what `gh issue view`
    answers for its closing pull request (`closed_by`), and REST never reads it."""
    return {
        "state": state.lower(),
        "state_reason": "completed" if state == "CLOSED" else None,
        "labels": [{"name": name} for name in labels],
        "closedByPullRequestsReferences": (
            [] if closed_by is None else [{"url": f"https://github.com/o/r/pull/{closed_by}"}]
        ),
    }


class ReadingTracker(MemoryTracker):
    """The memory tracker for everything but the issue read, which goes through a real
    `GhTracker` over `script` and so is counted into `log`."""

    def __init__(self, tmp_path: Path, script: IssueScript, log: InProcessGhCallLog) -> None:
        super().__init__()
        self.real = GhTracker(tmp_path, script, calls=log)

    def issue_state(self, number: int) -> IssueState:
        return self.real.issue_state(number)


READ = 2  # one live `issue_state` is two REST calls: the issue and its blockers


def charged(log: InProcessGhCallLog) -> dict[tuple[GhCallKind, str], int]:
    return dict(log.drain_all().by_caller)


def test_the_composition_hands_the_adapters_log_to_the_ports(tmp_path) -> None:
    log = InProcessGhCallLog()
    ports = composition._ports(Configuration(product_dir=tmp_path), FakeStopFlag(), calls=log)
    script = IssueScript({5: view()})
    tracker = GhTracker(tmp_path, script, calls=ports.gh_calls)

    with ports.gh_calls.caller("needs_human"):
        tracker.issue_state(5)

    assert ports.gh_calls is log
    assert charged(log) == {("api_rest", "needs_human"): READ}


def test_a_failed_read_does_not_leave_its_caller_set_for_the_next_read(tmp_path) -> None:
    log = InProcessGhCallLog()
    script = IssueScript({6: view()})  # 5 is unreadable
    ports = memory_ports(tracker=ReadingTracker(tmp_path, script, log), gh_calls=log)

    with pytest.raises(Exception):  # noqa: B017, PT011 - any read failure, as the sites catch
        with ports.gh_calls.caller("landing"):
            ports.tracker.issue_state(5)
    ports.tracker.issue_state(6)

    assert charged(log) == {
        ("api_rest", "landing"): 1,
        ("api_rest", "other"): READ,
    }  # 5 fails on its first call


def test_landing_release_driven_directly_charges_landing(tmp_path) -> None:
    log = InProcessGhCallLog()
    script = IssueScript({5: view("OPEN", labels=())})
    ports = memory_ports(tracker=ReadingTracker(tmp_path, script, log), gh_calls=log)
    ports.tracker.timestamped["GH-5"] = [
        IssueComment("Escalated: x", "2026-10-23T06:05:00+00:00"),
        IssueComment("merge master in", "2026-10-23T06:47:00+00:00"),
    ]
    raw = landing_plans._escalated()

    release = landing_plan.release(ports, Configuration(product_dir=tmp_path), "GH-5", raw, 5)

    assert release.released is True
    assert charged(log) == {("api_rest", "landing"): READ}


def run_round(tmp_path: Path, ports: Any, **extra: Any) -> list[str]:
    registry = extra.pop("registry", None) or MemoryRunRegistry()
    return poll.run_once(
        Configuration(product_dir=tmp_path, max_concurrent_runs=2),
        ports,
        registry,
        FakeLauncher(),
        datetime(2026, 11, 27, tzinfo=UTC),
        "agentic",
        sleep=lambda seconds: None,
        lock=LockDouble(),
        current_boot=None,
        **extra,
    )


def test_launch_blockers_and_blocker_verdict_charge_their_own_callers(tmp_path) -> None:
    log = InProcessGhCallLog()
    run = BlockerRun()
    ports = memory_ports(
        tracker=GhTracker(tmp_path, run, calls=log),
        inbox=GhInbox(tmp_path, run=run, calls=log),
        gh_calls=log,
    )

    run_round(tmp_path, ports)
    by_caller = charged(log)

    assert by_caller[("api_rest", "launch_blockers")] == len(CANDIDATES) * READ
    assert by_caller[("api_rest", "blocker_verdict")] >= 1  # the closed blocker, read live
    assert by_caller[("api_graphql", "blocker_verdict")] >= 1  # its closing pull request
    assert ("api_rest", "other") not in by_caller


def test_a_closure_served_by_the_memo_opens_no_blocker_verdict_scope(tmp_path) -> None:
    log = InProcessGhCallLog()
    run = BlockerRun()
    ports = memory_ports(
        tracker=GhTracker(tmp_path, run, calls=log),
        inbox=GhInbox(tmp_path, run=run, calls=log),
        gh_calls=log,
    )
    memo = TerminalMemo()
    run_round(tmp_path, ports, terminal_memo=memo)
    first = charged(log)[("api_rest", "blocker_verdict")]

    run_round(tmp_path, ports, terminal_memo=memo)

    by_caller = charged(log)
    # Round 2 serves the closed blocker from the memo: only the open one is read live.
    assert by_caller[("api_rest", "blocker_verdict")] == first - READ
    assert by_caller[("api_rest", "launch_blockers")] == len(CANDIDATES) * READ


def test_worktree_sweep_charges_its_own_caller(tmp_path) -> None:
    log = InProcessGhCallLog()
    script = IssueScript({7: view("CLOSED", closed_by=60)})
    workspace = MemoryWorkspace()
    workspace.stale_checkouts = ["GH-7"]
    ports = memory_ports(
        workspace=workspace,
        tracker=ReadingTracker(tmp_path, script, log),
        stack=MemoryStack(product="mine"),
        gh_calls=log,
    )

    run_round(tmp_path, ports, sweep_carry=SweepCarry())

    by_caller = charged(log)
    assert by_caller[("api_rest", "worktree_sweep")] == READ
    assert by_caller[("api_graphql", "worktree_sweep")] == 1  # the closing pull request
    assert ("api_rest", "other") not in by_caller
    assert "GH-7" in workspace.removed_checkouts  # the sweep ran, so the read was its own


FIX_URL = "https://github.com/o/r/issues/50"


def format_held_round(
    tmp_path: Path, numbers: tuple[int, ...]
) -> dict[tuple[GhCallKind, str], int]:
    log = InProcessGhCallLog()
    script = IssueScript({50: view("CLOSED", closed_by=60)})
    fixes = GhFormatFixReads(
        GhTracker(tmp_path, script, calls=log),
        GhRepoSlug(tmp_path, script, calls=log),
        lambda sha: True,
        calls=log,
    )
    ports = memory_ports(documents=format_released._OmitsNone(), gh_calls=log, format_fixes=fixes)
    for number in numbers:
        held._pause(
            ports, counts={held.RULE: 2}, hold={**held.HOLD, "issue_url": FIX_URL}, number=number
        )
    ports.tracker._queue = list(numbers)
    poll.run_once(
        held._cfg(tmp_path, max_concurrent_runs=2),
        ports,
        MemoryRunRegistry(),
        FakeLauncher(),
        held.T0 + timedelta(days=2),
        "agentic",
        sleep=held._no_sleep,
        lock=format_released._Locks(),
        current_boot="boot",
        format_release_carry=FormatReleaseCarry(),
    )
    return charged(log)


def test_format_release_charges_its_own_caller(tmp_path) -> None:
    by_caller = format_held_round(tmp_path, (19,))

    assert by_caller[("api_rest", "format_release")] == READ
    assert by_caller[("api_graphql", "format_release")] == 1
    assert ("api_rest", "other") not in by_caller


def test_two_holds_sharing_one_fix_issue_read_it_once_for_format_release(tmp_path) -> None:
    by_caller = format_held_round(tmp_path, (19, 20))

    assert by_caller[("api_rest", "format_release")] == READ


# --- the sites reached through documents rather than the queue ------------------------------------


def reading_ports(tmp_path: Path, views: Mapping[int, dict[str, Any]], log: InProcessGhCallLog):
    """Memory ports whose issue read goes through a real `GhTracker` over `IssueScript(views)`
    and is counted into `log`, as in the rows above."""
    script = IssueScript(views)
    return memory_ports(tracker=ReadingTracker(tmp_path, script, log), gh_calls=log)


def test_an_escalated_document_with_a_closed_issue_charges_the_reflect_read_to_other(
    tmp_path,
) -> None:
    """Plain row, not an xfail: `reflect_run._closed_escalations` has no caller of its own in
    `GhCaller` yet, so its read stays on `other`. The day a `reflect` caller exists this fails,
    and the row must move to it."""
    log = InProcessGhCallLog()
    ports = reading_ports(tmp_path, {9: view("CLOSED")}, log)
    ports.documents.save(
        {
            "id": "GH-9",
            "status": "waiting_on_human",
            "sections": {playbook_candidates.HUMAN: "### Decision 1\nstop"},
        }
    )

    run_round(tmp_path, ports)

    by_caller = charged(log)
    assert by_caller[("api_rest", "other")] >= 1
    assert not any(kind == "api_rest" and who != "other" for kind, who in by_caller)


def merge_round_ports(tmp_path: Path, views: Mapping[int, dict[str, Any]], log, *numbers: int):
    """The ready, approved tasks of `test_poll_merge` over a tracker whose issue read is real."""
    ports = reading_ports(tmp_path, views, log)
    ports.workspace.upstream_answer = Upstream("origin/master", merge_plans.MASTER, None)
    ports.workspace.conflict_answers[(merge_plans.HEAD, merge_plans.MASTER)] = False
    for number in numbers:
        merge_plans._ready(ports, number)
    return ports


def test_needs_human_charges_its_own_caller(tmp_path) -> None:
    log = InProcessGhCallLog()
    ports = merge_round_ports(tmp_path, {5: view("OPEN")}, log, 5)

    run_round(tmp_path, ports)

    by_caller = charged(log)
    assert by_caller[("api_rest", "needs_human")] >= 1
    assert ("api_rest", "other") not in by_caller


def escalate_landing(ports: Any, number: int) -> None:
    """Task `number` as a landing diagnose that failed left it, a human having answered."""
    task_id = f"GH-{number}"
    ports.documents.save(
        {
            **ports.documents.load(task_id),
            "merge_failures": {"head": merge_plans.HEAD, "count": 3, "failure": "gh_rejected"},
            "escalated": "Landing Diagnoser did not deliver after 1 attempt: max_turns",
            "escalation_class": "failure",
            "landing": [
                {
                    "head": merge_plans.HEAD,
                    "step": "diagnose",
                    "refusal": "merge_failed",
                    "at": landing_plans.ATTEMPT_AT,
                    "failure": "max_turns",
                }
            ],
        }
    )
    ports.tracker.timestamped[task_id] = [
        IssueComment("Escalated: x", landing_plans.ESCALATED_AT),
        IssueComment("merge master in", landing_plans.ANSWERED_AT),
    ]


def test_a_round_that_asks_for_the_release_of_an_escalated_landing_charges_landing(
    tmp_path,
) -> None:
    log = InProcessGhCallLog()
    ports = merge_round_ports(tmp_path, {5: view("OPEN")}, log, 5)
    escalate_landing(ports, 5)

    run_round(tmp_path, ports)

    by_caller = charged(log)
    assert by_caller[("api_rest", "landing")] >= 1
    assert ("api_rest", "other") not in by_caller


STACK_PARENT = {
    "issue": 4,
    "task_id": "GH-4",
    "head": merge_plans.HEAD,
    "started_at": "2026-11-16T10:00:00Z",
}


def test_a_stacked_child_in_the_merge_round_charges_stack_facts(tmp_path) -> None:
    log = InProcessGhCallLog()
    ports = merge_round_ports(tmp_path, {4: view("OPEN"), 6: view("OPEN")}, log)
    merge_plans._ready(ports, 6, stack_parent=STACK_PARENT)

    run_round(tmp_path, ports)

    by_caller = charged(log)
    assert by_caller[("api_rest", "stack_facts")] >= 1  # the parent, read for the child
    assert by_caller[("api_rest", "needs_human")] >= 1  # the child's own, from the order
    assert ("api_rest", "landing") not in by_caller
    assert ("api_rest", "other") not in by_caller


def test_split_sweep_charges_its_own_caller(tmp_path) -> None:
    log = InProcessGhCallLog()
    ports = reading_ports(tmp_path, {8: view("CLOSED"), 9: view("CLOSED")}, log)
    ports.documents.save(
        split_sweeps.split_state(split_repointed_at="2026-11-01T00:00:00Z"),
    )
    ports.tracker._queue = [5]

    run_round(tmp_path, ports)

    by_caller = charged(log)
    assert by_caller[("api_rest", "split_sweep")] >= 1  # the parts, read once each
    assert ("api_rest", "other") not in by_caller


# --- GH-1212: the thread memo of ready tasks ---------------------------------------------------
# Seam: `poll.run_once` over in-memory ports with a counting tracker. With `refused` the decision
# is forced to a refusal the poller notes, so the merge-decision read and the refusal-note read
# both run on the one task.

OLD_STAMP = "2026-11-20T00:00:00Z"
ROUND_AT = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)


class Thread:
    """One ready task, #5, its tracker counting every thread read."""

    def __init__(self, monkeypatch, stamp: str = OLD_STAMP, refused: bool = False) -> None:
        self.ports = merge_plans._ports(5)
        self.ports.tracker._queue = [5]
        self.ports.tracker.queue_updated[5] = stamp
        self.ports.inbox.issues["5"] = {"id": "GH-5", "title": "t", "description": "no blockers"}
        self.reads = 0
        self.fail_reads = 0  # the next reads that fail
        original = self.ports.tracker.timestamped_comments

        def reading(task_id: str) -> list[IssueComment]:
            self.reads += 1
            if self.fail_reads:
                self.fail_reads -= 1
                raise ValueError("gh issue view failed: scripted")
            return original(task_id)

        setattr(self.ports.tracker, "timestamped_comments", reading)  # count at the call
        if refused:
            assess = poll.assess_merge

            def assessed(*args, **kwargs):
                result = assess(*args, **kwargs)
                return dataclasses.replace(
                    result, decision=rules.MergeDecision("refuse", "criteria_unreadable")
                )

            monkeypatch.setattr(poll, "assess_merge", assessed)

    def cycle(self, tmp_path, memo: ThreadMemo[IssueComment] | None) -> tuple[list[str], int]:
        before = self.reads
        lines = _poll_round(
            _cfg(tmp_path),
            self.ports,
            MemoryRunRegistry(),
            FakeLauncher(),
            ROUND_AT,
            thread_memo=memo,
        )
        return lines, self.reads - before


def test_an_unchanged_stamp_reads_the_thread_once_across_cycles_and_both_readers(
    tmp_path, monkeypatch
) -> None:
    thread = Thread(monkeypatch, refused=True)
    memo: ThreadMemo[IssueComment] = ThreadMemo()

    first, first_reads = thread.cycle(tmp_path, memo)
    assert any("refusal noted" in line for line in first)  # the note reader ran too
    _, second_reads = thread.cycle(tmp_path, memo)
    _, third_reads = thread.cycle(tmp_path, memo)

    assert (first_reads, second_reads, third_reads) == (1, 0, 0)


def test_a_changed_stamp_reads_the_thread_once_more(tmp_path, monkeypatch) -> None:
    thread = Thread(monkeypatch, refused=True)
    memo: ThreadMemo[IssueComment] = ThreadMemo()
    thread.cycle(tmp_path, memo)
    thread.cycle(tmp_path, memo)

    thread.ports.tracker.queue_updated[5] = "2026-11-21T00:00:00Z"
    _, changed_reads = thread.cycle(tmp_path, memo)
    _, after_reads = thread.cycle(tmp_path, memo)

    assert (changed_reads, after_reads) == (1, 0)


def test_a_failed_read_on_cycle_one_is_read_again_on_cycle_two(tmp_path, monkeypatch) -> None:
    thread = Thread(monkeypatch)
    thread.fail_reads = 1
    memo: ThreadMemo[IssueComment] = ThreadMemo()

    _, first_reads = thread.cycle(tmp_path, memo)
    _, second_reads = thread.cycle(tmp_path, memo)
    _, third_reads = thread.cycle(tmp_path, memo)

    assert (first_reads, second_reads, third_reads) == (1, 1, 0)


def test_a_stamp_too_recent_to_trust_is_read_every_cycle(tmp_path, monkeypatch) -> None:
    thread = Thread(monkeypatch, stamp="2026-11-27T11:59:30Z")
    memo: ThreadMemo[IssueComment] = ThreadMemo()

    _, first_reads = thread.cycle(tmp_path, memo)
    _, second_reads = thread.cycle(tmp_path, memo)

    assert (first_reads, second_reads) == (1, 1)


def test_without_a_memo_every_cycle_reads_as_before(tmp_path, monkeypatch) -> None:
    thread = Thread(monkeypatch, refused=True)

    _, first_reads = thread.cycle(tmp_path, None)
    _, second_reads = thread.cycle(tmp_path, None)

    # Round 1: the merge read and the refusal-note read; round 2: the note is recorded, so only
    # the merge read.
    assert (first_reads, second_reads) == (2, 1)


def test_a_served_cycle_decides_like_a_live_one_and_a_new_decision_follows_a_new_stamp(
    tmp_path, monkeypatch
) -> None:
    thread = Thread(monkeypatch)
    memo: ThreadMemo[IssueComment] = ThreadMemo()

    first, _ = thread.cycle(tmp_path, memo)
    second, second_reads = thread.cycle(tmp_path, memo)
    assert second == first and second_reads == 0

    thread.ports.tracker.timestamped["GH-5"] = [
        IssueComment("Escalated: a question for the owner", "2026-11-21T00:00:00Z")
    ]
    thread.ports.tracker.queue_updated[5] = "2026-11-21T00:00:01Z"
    escalated, escalated_reads = thread.cycle(tmp_path, memo)

    assert escalated_reads == 1 and escalated != first


# --- GH-1320: the poller's PR, CI and thread reads charge their own callers --------------------
# Seam: `poll.run_once` over the #1279 fixture (`_ScaleRun`: 200 queued issues, the first
# `DELIVERED` of them delivered tasks), real `GhTracker` and `GhInbox`, a scripted `Run`, a real
# log.

DELIVERED = 5
BLANK = 150  # a candidate (not a delivered task) whose body the control blanks


class _BodyRun(_ScaleRun):
    """The #1279 `Run` with every issue's REST payload carrying a body with no `Blocked by:` line,
    except `blank`'s, whose body is empty: that issue's body blockers are unknown."""

    def __init__(self, blank: int | None = None) -> None:
        super().__init__()
        self.blank = blank

    def __call__(self, args: Sequence[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        done = super().__call__(args, **kwargs)
        argv = list(args)
        if argv[1] == "api" and "/dependencies/blocked_by" in argv[-1]:
            # `_ScaleRun` reads the path at `argv[2]`, which `-i` takes here: answer the 200 here.
            empty = "HTTP/2.0 200 OK\r\ncontent-type: application/json\r\n\r\n[]"
            return subprocess.CompletedProcess(args, 0, empty, "")
        if argv[1:3] == ["issue", "view"]:  # the live fallback: an issue with a title, no body
            return subprocess.CompletedProcess(args, 0, json.dumps({"title": "t", "body": ""}), "")
        if argv[1] == "api" and re.search(r"/issues/\d+$", argv[2]):
            body = json.loads(done.stdout)
            number = int(argv[2].rsplit("/", 1)[1])
            body["body"] = "" if number == self.blank else "A plain description."
            return subprocess.CompletedProcess(args, 0, json.dumps(body), "")
        return done


def _caller_round(tmp_path: Path, blank: int | None = None) -> InProcessGhCallLog:
    """One `run_once` over the fixture with a declared CI gate, and the log of what it launched."""
    run = _BodyRun(blank)
    log = InProcessGhCallLog()
    ports = memory_ports(
        tracker=GhTracker(tmp_path, run, calls=log),
        inbox=GhInbox(tmp_path, run=run, calls=log),
        stack=MemoryStack(ci=("web",)),
        gh_calls=log,
    )
    ports.workspace.upstream_answer = Upstream("origin/master", MASTER, None)
    ports.workspace.conflict_answers[(HEAD, MASTER)] = False
    for number in range(1, DELIVERED + 1):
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
    return log


def test_a_round_of_readable_bodies_charges_no_pr_ci_or_thread_read_to_other(tmp_path) -> None:
    by_caller = charged(_caller_round(tmp_path))

    breakdown = {f"{kind}[{who}]": n for (kind, who), n in sorted(by_caller.items())}
    print("GhCallKind[GhCaller] of one round:", breakdown)  # noqa: T201 - the breakdown asked for
    assert ("issue_view", "other") not in by_caller
    assert by_caller[("api_graphql", "closes")] >= 1 or ("api_graphql", "pr_read") in by_caller
    assert by_caller[("api_graphql", "pr_read")] >= DELIVERED
    assert any(kind in {"api_graphql", "api_rest"} for kind, who in by_caller if who == "pr_ci")
    assert any(who == "thread" for _kind, who in by_caller)
    assert not any(who == "other" and kind in {"pr_view", "api_graphql"} for kind, who in by_caller)
    assert ("issue_view", "launch_blockers") not in by_caller


def test_a_blank_body_candidate_reads_the_issue_live_under_launch_blockers(tmp_path) -> None:
    """The control: with one blank body (and native `()`), the zero above is not vacuous."""
    by_caller = charged(_caller_round(tmp_path, blank=BLANK))

    assert by_caller[("issue_view", "launch_blockers")] == 1
    assert ("issue_view", "other") not in by_caller


def test_a_thread_read_inside_an_outer_caller_is_charged_to_thread(tmp_path) -> None:
    """The innermost scope wins: `_thread` opens `thread` under a surrounding `landing`."""
    log = InProcessGhCallLog()
    run = _BodyRun()
    ports = memory_ports(
        tracker=GhTracker(tmp_path, run, calls=log),
        inbox=GhInbox(tmp_path, run=run, calls=log),
        gh_calls=log,
    )

    with ports.gh_calls.caller("landing"):
        poll._thread(ports, "GH-5", 5, None)

    by_caller = charged(log)
    assert by_caller and {who for _kind, who in by_caller} == {"thread"}
