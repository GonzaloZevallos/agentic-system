"""The counted poller round (GH-1333): what two `poll.run_once` rounds over an unchanged queue
launch, by `GhCallKind` and by `GhCaller`, with the poller's memos wired as `cli` wires them.

Seam: `poll.run_once` with the real `GhTracker` and `GhInbox` over a scripted `Run` that spawns
no child, and a real `InProcessGhCallLog`. The fixture is #1279's (`test_poll_gh_calls`): delivered
tasks awaiting their landing, a declared CI gate, the issue-read cache wired; resized to six
delivered members, five of them with `merge.thread_needed(raw)` true and one (an owner decision
stamped as not built) with it false.

The clock: every issue's `updatedAt` is stamped NOW - 5 min, at least `SETTLE` (60 s) older than
round 1's `read_at`, because a stamp under SETTLE stores nothing in the thread memo (the issue may
still be written in the same second). Round 1 is the cold start of a process: it pays the full
count and asserts only its thread reads. From round 2 on the bound holds. No read fails here.

Out of scope, with no escalated task in the fixture: the thread reads of the format-hold and the
rate-limit notice (`_announce_format_hold`, `_send_rate_limit_notice`), which only read for
escalated tasks and stay live."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agentic.core.process.adapters.filesystem.issue_cache import FilesystemIssueReadCache
from agentic.core.process.adapters.github.gh_call_log import InProcessGhCallLog
from agentic.core.process.adapters.github.inbox import GhInbox
from agentic.core.process.adapters.github.tracker import GhTracker
from agentic.core.process.application import poll
from agentic.core.process.application.conflict_record import ConflictCarry
from agentic.core.process.application.ports import IssueComment, Upstream
from agentic.core.process.domain.gh_calls import GhCallKind
from agentic.core.process.domain.pull_memo import PullMemo
from agentic.core.process.domain.terminal_states import TerminalMemo
from agentic.core.process.domain.thread_memo import SETTLE, ThreadMemo
from agentic.shared.configuration import Configuration
from tests.core.process.application.test_poll_gh_calls import LockDouble
from tests.fakes import FakeLauncher, MemoryRunRegistry, MemoryStack, memory_ports

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
STAMP = (NOW - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
HEAD, MASTER, ADVANCED = "a" * 40, "b" * 40, "c" * 40
NUMBERS = (1, 2, 3, 4, 5, 6)
UNTHREADED = 6  # the member with an owner decision stamped as not built: no thread read
THREADED = tuple(n for n in NUMBERS if n != UNTHREADED)
BOUND = 20


def _pull_url(number: int) -> str:
    return f"https://github.com/o/r/pull/{number}"


def _check(name: str) -> dict[str, Any]:
    return {
        "__typename": "CheckRun",
        "id": f"id-{name}",
        "name": name,
        "status": "COMPLETED",
        "conclusion": "SUCCESS",
        "detailsUrl": "https://github.com/o/r/actions/runs/1/job/2",
    }


def _ci_node() -> dict[str, Any]:
    contexts = {"nodes": [_check("web")], "pageInfo": {"hasNextPage": False, "endCursor": None}}
    commit = {"oid": HEAD, "statusCheckRollup": {"contexts": contexts}}
    return {
        "createdAt": "2026-11-10T07:00:00Z",
        "baseRefName": "master",
        "headRefOid": HEAD,
        "commits": {"nodes": [{"commit": commit}]},
    }


@dataclass
class Github:
    """The `Run` of the fixture: answers by what `gh` is asked, records each argv, starts nothing.
    `master` is the base the open-PR listing reports."""

    master: str = MASTER
    stamps: dict[int, str] = field(default_factory=dict)
    argvs: list[Sequence[str]] = field(default_factory=list)

    def __call__(self, args: Sequence[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.argvs.append(args)
        return subprocess.CompletedProcess(args, 0, self.answer(list(args)), "")

    def answer(self, argv: list[str]) -> str:
        if argv[1:3] == ["issue", "list"]:
            if argv[argv.index("--label") + 1] != "agentic":
                return "[]"
            rows = [
                {
                    "number": n,
                    "updatedAt": self.stamps.get(n, STAMP),
                    "labels": [{"name": "agentic"}],
                }
                for n in NUMBERS
            ]
            return json.dumps(rows)
        if argv[1:3] == ["api", "graphql"]:
            return self.graphql(" ".join(argv))
        if argv[1] == "api" and "/dependencies/blocked_by" in argv[-1]:
            return "HTTP/2.0 200 OK\r\ncontent-type: application/json\r\n\r\n[]"
        if argv[1] == "api" and re.search(r"/issues/\d+$", argv[-1]):
            body = {"state": "open", "state_reason": None, "labels": [], "body": "A plain one."}
            return json.dumps(body)
        return "[]"

    def graphql(self, text: str) -> str:
        if "pullRequests(" in text:
            nodes = [
                {
                    "number": n,
                    "url": _pull_url(n),
                    "updatedAt": STAMP,
                    "headRefOid": HEAD,
                    "baseRefName": "master",
                    "baseRefOid": self.master,
                    "mergeable": "MERGEABLE",
                }
                for n in NUMBERS
            ]
            page = {"nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}
            return json.dumps({"data": {"repository": {"pullRequests": page}}})
        if "pr0: pullRequest" in text:
            asked = re.findall(r"pr(\d+): pullRequest\(number: (\d+)\)", text)
            return json.dumps({"data": {"repository": {f"pr{i}": _ci_node() for i, _ in asked}}})
        if "statusCheckRollup" in text:
            return json.dumps({"data": {"repository": {"pullRequest": _ci_node()}}})
        pull = {
            "state": "OPEN",
            "createdAt": "2026-11-10T07:00:00Z",
            "mergedAt": None,
            "headRefOid": HEAD,
            "baseRefOid": self.master,
            "mergeable": "MERGEABLE",
            "commits": {"nodes": []},
        }
        return json.dumps({"data": {"repository": {"pullRequest": pull}}})


@dataclass
class Memos:
    """The poller's memos as `cli` makes them, one set per process."""

    terminal: TerminalMemo = field(default_factory=TerminalMemo)
    thread: ThreadMemo[IssueComment] = field(default_factory=ThreadMemo)
    conflict: ConflictCarry = field(default_factory=ConflictCarry)
    pull: PullMemo = field(default_factory=PullMemo)


class Process:
    """One poller process over the fixture: its ports, its log and its memos; `round_` is one
    `run_once`, returning what that round alone launched."""

    def __init__(self, tmp_path: Path, *, memos: bool) -> None:
        self.run = Github()
        self.log = InProcessGhCallLog()
        self.memos = Memos() if memos else None
        cache = FilesystemIssueReadCache(tmp_path / "cache.json") if memos else None
        self.ports = memory_ports(
            tracker=GhTracker(tmp_path, self.run, calls=self.log),
            inbox=GhInbox(tmp_path, run=self.run, calls=self.log),
            stack=MemoryStack(ci=("web",)),
            issue_cache=cache,
            gh_calls=self.log,
        )
        self.ports.workspace.upstream_answer = Upstream("origin/master", MASTER, None)
        for master in (MASTER, ADVANCED):
            self.ports.workspace.conflict_answers[(HEAD, master)] = False
        for number in NUMBERS:
            self.ports.documents.save(
                {
                    "id": f"GH-{number}",
                    "status": "ready_for_review",
                    "pull_request": _pull_url(number),
                    "subtasks": {
                        "only": {"id": "only", "status": "approved", "reviewed_head": HEAD}
                    },
                    "merge_checks": {"head": HEAD, "master": MASTER, "passed": True},
                    "landing_queued_at": f"2026-11-10T08:{number:02d}:00+00:00",
                    **({"owner_decision_unbuilt": True} if number == UNTHREADED else {}),
                }
            )
        self.threads = 0
        original = self.ports.tracker.timestamped_comments  # the adapter's, counted at the call

        def reading(task_id: str) -> list[IssueComment]:
            self.threads += 1
            return original(task_id)

        setattr(self.ports.tracker, "timestamped_comments", reading)
        self.tmp_path = tmp_path

    def round_(self, now: datetime) -> Counted:
        before = self.threads
        memos = self.memos
        poll.run_once(
            Configuration(product_dir=self.tmp_path),
            self.ports,
            MemoryRunRegistry(),
            FakeLauncher(),
            now,
            "agentic",
            lock=LockDouble(),
            current_boot=None,
            register_timeout_s=0,
            sleep=lambda seconds: None,
            terminal_memo=memos.terminal if memos else None,
            thread_memo=memos.thread if memos else None,
            conflict_carry=memos.conflict if memos else None,
            pull_memo=memos.pull if memos else None,
        )
        drained = self.log.drain_all()
        return Counted(dict(drained.by_caller), self.threads - before)


@dataclass
class Counted:
    """One round's calls: `by_caller` is `(kind, caller) -> n`; `threads` the thread reads the
    tracker made."""

    by_caller: Mapping[tuple[GhCallKind, str], int]
    threads: int

    def caller(self, name: str) -> int:
        return sum(n for (_, who), n in self.by_caller.items() if who == name)

    def kind(self, name: str) -> int:
        return sum(n for (kind, _), n in self.by_caller.items() if kind == name)

    def breakdown(self) -> dict[str, int]:
        return {f"{kind}[{who}]": n for (kind, who), n in sorted(self.by_caller.items())}


def _control(tmp_path, monkeypatch) -> Counted:
    """A round with the memos and the CI batch off: every read of each delivered task is live."""
    monkeypatch.setattr(poll.CiRound, "read", classmethod(lambda cls, ports, refs: cls({})))
    return Process(tmp_path, memos=False).round_(NOW)


def _said(counted: Counted) -> str:
    return f"per-caller breakdown: {counted.breakdown()}, thread reads: {counted.threads}"


def test_a_round_with_the_memos_and_the_ci_batch_off_launches_at_least_20_calls(
    tmp_path, monkeypatch
) -> None:
    control = _control(tmp_path, monkeypatch)

    assert sum(control.by_caller.values()) >= BOUND, _said(control)
    assert control.caller("pr_ci") == len(THREADED)  # one live read each, no batch
    assert control.caller("closes") == len(NUMBERS)


def _steady(process: Process) -> Counted:
    cold = process.round_(NOW)  # round 1 is the cold start of the process: only its threads
    assert cold.threads == len(THREADED)
    return process.round_(NOW + timedelta(minutes=1))


def test_a_steady_round_over_an_unchanged_queue_launches_under_20_calls(tmp_path) -> None:
    steady = _steady(Process(tmp_path, memos=True))
    said = _said(steady)

    graphql_side = sum(
        steady.kind(k) for k in ("api_graphql", "issue_view", "issue_list", "pr_list", "pr_view")
    )
    assert graphql_side < BOUND, said
    assert steady.kind("api_rest") < BOUND, said
    assert steady.caller("pr_read") == 0, said
    assert steady.caller("closes") == 0, said
    assert steady.caller("pr_ci") == 1, said
    assert steady.caller("pr_list") == 1, said
    assert steady.caller("thread") == 0 and steady.threads == 0, said
    assert steady.by_caller.get(("api_rest", "needs_human"), 0) == 0, said


def test_a_moved_stamp_reads_that_thread_once_more(tmp_path) -> None:
    process = Process(tmp_path, memos=True)
    _steady(process)
    process.run.stamps[2] = (NOW - timedelta(minutes=4)).strftime("%Y-%m-%dT%H:%M:%SZ")

    moved = process.round_(NOW + timedelta(minutes=2))

    assert moved.threads == 1 and moved.caller("thread") == 1, _said(moved)


def test_a_stamp_under_settle_stores_nothing_and_reads_every_round(tmp_path) -> None:
    process = Process(tmp_path, memos=True)
    fresh = (NOW + timedelta(minutes=1) - SETTLE / 2).strftime("%Y-%m-%dT%H:%M:%SZ")
    process.run.stamps[2] = fresh
    process.round_(NOW)

    second = process.round_(NOW + timedelta(minutes=1))

    assert second.threads == 1, _said(second)


def test_master_advancing_between_rounds_still_reads_no_pull_request(tmp_path) -> None:
    process = Process(tmp_path, memos=True)
    process.round_(NOW)
    process.run.master = ADVANCED
    process.ports.workspace.upstream_answer = Upstream("origin/master", ADVANCED, None)

    advanced = process.round_(NOW + timedelta(minutes=1))

    assert advanced.caller("pr_read") == 0, _said(advanced)
    assert advanced.caller("pr_ci") == 1, _said(advanced)
