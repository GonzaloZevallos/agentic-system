"""The poller's issue-read cache (GH-1239, part 3): `poll.run_once` over a scripted `gh` that
feeds the real `GhTracker` and `GhInbox`, counted by the real `kind_of` in an
`InProcessGhCallLog`.

Seam: `poll.run_once`."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agentic.core.process.adapters.github.gh_call_log import InProcessGhCallLog
from agentic.core.process.adapters.github.inbox import GhInbox
from agentic.core.process.adapters.github.tracker import GhTracker
from agentic.core.process.application import poll
from agentic.core.process.application.ports import Upstream
from agentic.shared.configuration import Configuration
from tests.core.process.application import test_poll_merge as merge_plans
from tests.fakes import FakeLauncher, MemoryRunRegistry, memory_ports

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
HELD = range(1, 163)
DELIVERED = range(163, 199)
SHARED = (901, 902, 903)
BLOCKED_BY_QUEUED, UNBLOCKED = 199, 200


class LockDouble:
    def acquire(self, task_id: str, command: str) -> None:
        return None

    def release(self, task_id: str) -> None:
        return None

    def read(self, task_id: str) -> None:
        return None

    def refusal(self, task_id: str) -> None:
        return None


class ScriptedGh:
    """The counted fixture as `gh` would answer it."""

    def __init__(self) -> None:
        self.argvs: list[list[str]] = []
        self.stamps = {n: f"2026-11-30T00:00:{n % 60:02d}Z" for n in range(1, 201)}
        self.blocked_by: dict[int, list[int]] = {n: [] for n in range(1, 904)}
        for n in range(1, 13):
            self.blocked_by[n] = list(SHARED)
        self.blocked_by[BLOCKED_BY_QUEUED] = [1]
        self.bodies: dict[int, str] = {}

    def __call__(self, args: Sequence[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        argv = list(args)
        self.argvs.append(argv)
        return subprocess.CompletedProcess(args, 0, self.answer(argv), "")

    def answer(self, argv: list[str]) -> str:
        if argv[1:3] == ["issue", "list"]:
            if "--label" in argv:
                label = argv[argv.index("--label") + 1]
                if label == "agentic-hold":
                    return json.dumps([{"number": n} for n in HELD])
                return json.dumps([{"number": n, "updatedAt": s} for n, s in self.stamps.items()])
            return json.dumps(
                [
                    {
                        "url": f"https://github.com/o/r/issues/{n}",
                        "title": "t",
                        "body": "",
                        "labels": [],
                    }
                    for n in self.stamps
                ]
            )
        if argv[1:3] == ["issue", "view"]:
            return json.dumps({"title": "t", "body": self.bodies.get(int(argv[3]), "A body.")})
        if argv[1:3] == ["pr", "list"]:
            return json.dumps([])
        path = next((a for a in argv if a.startswith("repos/")), "")
        found = re.search(r"/issues/(\d+)(/dependencies/blocked_by\?per_page=100)?$", path)
        if argv[1] == "api" and found:
            number = int(found.group(1))
            if found.group(2):
                rows = [{"number": b} for b in self.blocked_by.get(number, [])]
                return "HTTP/2.0 200 OK\r\ncontent-type: application/json\r\n\r\n" + json.dumps(
                    rows
                )
            labels = [{"name": "agentic"}] if number in self.stamps else []
            return json.dumps({"state": "open", "state_reason": None, "labels": labels})
        if argv[1:3] == ["api", "graphql"]:
            pull = {
                "state": "OPEN",
                "createdAt": "2026-11-01T00:00:00Z",
                "mergedAt": None,
                "mergeCommit": None,
                "headRefOid": merge_plans.HEAD,
                "commits": {"nodes": []},
            }
            return json.dumps({"data": {"repository": {"pullRequest": pull}}})
        return "[]"


def counted_ports(tmp_path: Path, script: ScriptedGh, log: InProcessGhCallLog):
    ports = memory_ports(
        tracker=GhTracker(tmp_path, script, calls=log),
        inbox=GhInbox(tmp_path, run=script, calls=log),
        gh_calls=log,
    )
    ports.workspace.upstream_answer = Upstream("origin/master", merge_plans.MASTER, None)
    ports.workspace.conflict_answers[(merge_plans.HEAD, merge_plans.MASTER)] = False
    for n in DELIVERED:
        ports.documents.save(
            {
                "id": f"GH-{n}",
                "status": "ready_for_review",
                "pull_request": merge_plans.URL.format(n),
                "subtasks": {
                    "only": {"id": "only", "status": "approved", "reviewed_head": merge_plans.HEAD}
                },
                "merge_checks": {
                    "head": merge_plans.HEAD,
                    "master": merge_plans.MASTER,
                    "passed": True,
                },
            }
        )
    return ports


def test_step0_the_counted_fixture_is_over_the_target_by_calls_no_cache_serves(
    tmp_path,
) -> None:
    """GH-1239 Step 0, the uncached round of the issue's fixture: 200 queued (162 held, 36
    delivered with open PRs, one candidate blocked by a queued issue, one unblocked), 12 held
    sharing 3 open blockers outside the queue, 40 open PRs' worth of delivered tasks.

    The breakdown per `GhCallKind[GhCaller]` is asserted below. The GraphQL floor without
    `issue_state` is `issue_list` 4 + `issue_view` 151 + `api_graphql` 72 = 227, so the pin of
    `queue_entries` applies (it can save one `issue_list`), and the counted target
    (`api_graphql + issue_view + issue_list + pr_list + pr_view < 20`) stays out of reach
    even pinned: 150 of the 151 `issue_view` are `Inbox.task` body fallbacks, because a
    candidate with no native blocker reads its body (`rules.blocker_numbers`, an empty native
    list reads like `None`), and the 72 `api_graphql` are the two pull-request reads of each
    delivered task. Neither is an `issue_state` read, so no cache of `issue_state` moves them."""
    script, log = ScriptedGh(), InProcessGhCallLog()
    ports = counted_ports(tmp_path, script, log)

    poll.run_once(
        Configuration(product_dir=tmp_path, max_concurrent_runs=1),
        ports,
        MemoryRunRegistry(),
        FakeLauncher(),
        NOW,
        "agentic",
        sleep=lambda s: None,
        lock=LockDouble(),
        current_boot=None,
    )

    assert dict(log.drain_all().by_caller) == {
        ("api_graphql", "other"): 72,  # pr_view twice per delivered task
        ("api_rest", "blocker_verdict"): 6,  # the 3 shared open blockers
        ("api_rest", "launch_blockers"): 328,  # 164 candidates, 2 REST each
        ("api_rest", "needs_human"): 72,  # 36 delivered tasks, 2 REST each, always live
        ("api_rest", "other"): 36,  # the delivered tasks' comments
        ("issue_list", "other"): 4,
        ("issue_view", "other"): 151,  # body fallbacks of the candidates with no native blocker
    }
