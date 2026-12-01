"""The poller's issue-read cache (GH-1239, part 3): `poll.run_once` over a scripted `gh` that
feeds the real `GhTracker` and `GhInbox`, counted by the real `kind_of` in an
`InProcessGhCallLog`.

Seam: `poll.run_once`."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agentic.core.process.adapters.filesystem.issue_cache import FilesystemIssueReadCache
from agentic.core.process.adapters.github.gh_call_log import InProcessGhCallLog
from agentic.core.process.adapters.github.inbox import GhInbox
from agentic.core.process.adapters.github.tracker import GhTracker
from agentic.core.process.application import poll
from agentic.core.process.application.ports import IssueState, Upstream
from agentic.core.process.domain import rules
from agentic.core.process.domain.hold import HELD_LIMIT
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
        self.held = set(HELD)
        self.held_cut = False
        self.closed: set[int] = set()
        self.deps_status = 200

    def __call__(self, args: Sequence[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        argv = list(args)
        self.argvs.append(argv)
        return subprocess.CompletedProcess(args, 0, self.answer(argv), "")

    def answer(self, argv: list[str]) -> str:
        if argv[1:3] == ["issue", "list"]:
            if "--label" in argv:
                label = argv[argv.index("--label") + 1]
                if label == "agentic-hold":
                    rows = range(HELD_LIMIT) if self.held_cut else sorted(self.held)
                    return json.dumps([{"number": n} for n in rows])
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
                status = {200: "200 OK", 404: "404 Not Found", 500: "500 Server Error"}
                head = f"HTTP/2.0 {status[self.deps_status]}\r\ncontent-type: application/json"
                return head + "\r\n\r\n" + json.dumps(rows if self.deps_status == 200 else {})
            labels = [{"name": "agentic"}] if number in self.stamps else []
            if number in self.closed:
                return json.dumps(
                    {"state": "closed", "state_reason": "completed", "labels": labels}
                )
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


class SpyTracker(GhTracker):
    """The real `GhTracker`, noting which numbers `issue_state` reached `gh` for."""

    reads: list[int]

    def issue_state(self, number: int) -> IssueState:
        self.reads.append(number)
        return super().issue_state(number)


def counted_ports(
    tmp_path: Path,
    script: ScriptedGh,
    log: InProcessGhCallLog,
    cache: FilesystemIssueReadCache | None = None,
):
    tracker = SpyTracker(tmp_path, script, calls=log)
    tracker.reads = []
    ports = memory_ports(
        tracker=tracker,
        issue_cache=cache,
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


REAL_LAUNCHES, REAL_EDGES = poll.gather_launches, poll.launch_edges
Breakdown = dict[tuple[str, str], int]


@dataclass
class Round:
    """What one `run_once` said and decided, as the observers saw it."""

    lines: list[str] = field(default_factory=list)
    spawned: list[list[str]] = field(default_factory=list)
    reports: list[rules.BlockerReport] = field(default_factory=list)
    by_issue: dict[int, rules.BlockerReport] = field(default_factory=dict)
    edges: dict[int, tuple[int, ...]] = field(default_factory=dict)
    reads: list[int] = field(default_factory=list)
    calls: Breakdown = field(default_factory=dict)

    def decided(self) -> tuple[object, ...]:
        return (self.lines, self.spawned, self.reports, self.by_issue, self.edges)

    def total(self) -> int:
        return sum(self.calls.values())


def play(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    script: ScriptedGh,
    cache: FilesystemIssueReadCache | None,
    now: datetime = NOW,
) -> Round:
    """One `run_once` over a fresh in-memory run state, `script` as the whole of GitHub."""
    log, seen = InProcessGhCallLog(), Round()
    ports = counted_ports(tmp_path, script, log, cache)

    def launches(*args: Any, **kwargs: Any) -> list[rules.LaunchCandidate]:
        out = REAL_LAUNCHES(*args, **kwargs)
        seen.reports, seen.by_issue = list(args[4]), dict(args[5])
        return out

    def edges(*args: Any) -> dict[int, tuple[int, ...]]:
        seen.edges = REAL_EDGES(*args)
        return seen.edges

    monkeypatch.setattr(poll, "gather_launches", launches)
    monkeypatch.setattr(poll, "launch_edges", edges)
    launcher = FakeLauncher()
    seen.lines = poll.run_once(
        Configuration(product_dir=tmp_path, max_concurrent_runs=1),
        ports,
        MemoryRunRegistry(),
        launcher,
        now,
        "agentic",
        sleep=lambda s: None,
        lock=LockDouble(),
        current_boot=None,
    )
    seen.spawned = launcher.spawned
    assert isinstance(ports.tracker, SpyTracker)
    seen.reads = ports.tracker.reads
    seen.calls = dict(log.drain_all().by_caller)
    return seen


def test_the_uncached_round_breakdown_is_the_counted_baseline(tmp_path, monkeypatch) -> None:
    """GH-1239 Step 0, the uncached round of the issue's fixture: 200 queued (162 held, 36
    delivered with open PRs, one candidate blocked by a queued issue, one unblocked), 12 held
    sharing 3 open blockers outside the queue, 40 open PRs' worth of delivered tasks.

    The breakdown per `GhCallKind[GhCaller]` is asserted exactly. The GraphQL floor without
    `issue_state` is `issue_list` 4 + `issue_view` 151 + `api_graphql` 72 = 227, so the round's
    `queue_entries` read is pinned; 150 of the 151 `issue_view` are body fallbacks (an empty
    native list reads like `None`) and the 72 `api_graphql` are the delivered tasks' two
    pull-request reads each: neither is an `issue_state` read, which is why the original target of
    `< 20` moved to #1312 (it caches those reads)."""
    first = play(tmp_path, monkeypatch, ScriptedGh(), None)

    assert first.calls == {
        ("api_graphql", "other"): 72,  # pr_view twice per delivered task
        ("api_rest", "blocker_verdict"): 6,  # the 3 shared open blockers
        ("api_rest", "launch_blockers"): 328,  # 164 candidates, 2 REST each
        ("api_rest", "needs_human"): 72,  # 36 delivered tasks, 2 REST each, always live
        ("api_rest", "other"): 36,  # the delivered tasks' comments
        ("issue_list", "other"): 4,
        ("issue_view", "other"): 151,  # body fallbacks of the candidates with no native blocker
    }


def with_deps(status: int) -> Callable[[ScriptedGh], None]:
    return lambda s: setattr(s, "deps_status", status)


def nothing(script: ScriptedGh) -> None:
    return None


def flip_the_label(script: ScriptedGh) -> None:
    script.held.add(UNBLOCKED)
    script.stamps[UNBLOCKED] = "2026-12-01T00:00:00Z"


def block_on_an_outside_issue(script: ScriptedGh) -> None:
    script.blocked_by[UNBLOCKED] = [904]


def close_the_outside_blocker(script: ScriptedGh) -> None:
    script.closed.add(904)  # the candidate is unchanged: its stamp stays


def queued_blocker_leaves(script: ScriptedGh) -> None:
    del script.stamps[1]
    script.closed.add(1)


# (setup before the warm round, change before the second round, cache file corrupted)
SCENARIOS = {
    "label flip with a changed stamp": (nothing, flip_the_label, False),
    "blocker closed, candidate unchanged": (
        block_on_an_outside_issue,
        close_the_outside_blocker,
        False,
    ),
    "queued blocker leaves the queue": (nothing, queued_blocker_leaves, False),
    "corrupt cache file": (nothing, nothing, True),
    "404 dependencies": (with_deps(404), nothing, False),
    "500 dependencies": (with_deps(500), nothing, False),
}


@pytest.mark.parametrize("name", SCENARIOS)
def test_a_cached_round_decides_what_an_uncached_one_does(tmp_path, monkeypatch, name) -> None:
    setup, change, corrupt = SCENARIOS[name]
    script, path = ScriptedGh(), tmp_path / "cache.json"
    setup(script)
    play(tmp_path, monkeypatch, script, FilesystemIssueReadCache(path))  # warms the file
    change(script)
    if corrupt:
        path.write_text("{ not json")
    later = NOW + timedelta(minutes=1)

    cached = play(tmp_path, monkeypatch, script, FilesystemIssueReadCache(path), later)
    uncached = play(tmp_path, monkeypatch, script, None, later)

    assert cached.decided() == uncached.decided()


def test_a_stale_native_edge_of_a_held_issue_only_picks_the_slot_inside_the_ttl(
    tmp_path, monkeypatch
) -> None:
    """Scenario 7: held issue 7 stops depending on 200 with its stamp unchanged. Its cached edge
    still weighs 200 for the slot until the TTL ends; launches stay a subset of the uncached ones
    and no held issue launches."""
    script, path = ScriptedGh(), tmp_path / "cache.json"
    script.blocked_by[BLOCKED_BY_QUEUED] = []
    script.blocked_by[7] = [UNBLOCKED]
    play(tmp_path, monkeypatch, script, FilesystemIssueReadCache(path))
    script.blocked_by[7] = []

    inside = NOW + timedelta(minutes=1)
    cached = play(tmp_path, monkeypatch, script, FilesystemIssueReadCache(path), inside)
    uncached = play(tmp_path, monkeypatch, script, None, inside)

    assert cached.edges[7] == (UNBLOCKED,) and uncached.edges[7] == ()
    # Every other line of the round is the same: only the two candidates' launch lines and held
    # #7's own hold line (the stale edge feeds its own weight and line, which is declared) differ.
    slot_lines = tuple(f"launch #{n} " for n in (BLOCKED_BY_QUEUED, UNBLOCKED, 7))

    def rest(lines: list[str]) -> list[str]:
        return [
            x for x in lines if not x.startswith(tuple(f"agentic: poll: {t}" for t in slot_lines))
        ]

    assert rest(cached.lines) == rest(uncached.lines)
    # The reports differ in one place: held #7's own stale report (its cached blocked_by).
    assert len(cached.reports) == len(uncached.reports)
    assert [r for r, u in zip(cached.reports, uncached.reports, strict=True) if r != u] == [
        rules.BlockerReport(open=(UNBLOCKED,))
    ]
    assert {k: v for k, v in cached.by_issue.items() if k != 7} == {
        k: v for k, v in uncached.by_issue.items() if k != 7
    }
    assert cached.by_issue[7] == rules.BlockerReport(open=(UNBLOCKED,))
    assert {k: v for k, v in cached.edges.items() if k != 7} == {
        k: v for k, v in uncached.edges.items() if k != 7
    }
    assert launched(cached) == [UNBLOCKED] and launched(uncached) == [BLOCKED_BY_QUEUED]
    assert set(launched(cached)) <= {BLOCKED_BY_QUEUED, UNBLOCKED}
    assert not set(launched(cached)) & set(HELD)
    # The rest of the round is the uncached one's: the stale edge is held issue 7's own report
    # (its hold line), every other report matches, and only lines about 7 or a candidate differ.
    assert {n: r for n, r in cached.by_issue.items() if n != 7} == {
        n: r for n, r in uncached.by_issue.items() if n != 7
    }
    assert cached.by_issue[7].open == (UNBLOCKED,) and uncached.by_issue[7].open == ()
    differing = set(cached.lines) ^ set(uncached.lines)
    about = (7, BLOCKED_BY_QUEUED, UNBLOCKED)  # 7: the stale edge feeds its own hold line
    assert all(any(f"#{n} " in line for n in about) for line in differing), differing

    after = NOW + timedelta(minutes=31)
    assert (
        play(tmp_path, monkeypatch, script, FilesystemIssueReadCache(path), after).decided()
        == play(tmp_path, monkeypatch, script, None, after).decided()
    )


class FailingSave(FilesystemIssueReadCache):
    def save(self, entries: Any) -> None:
        raise PermissionError("read-only")


def test_a_failed_save_prints_one_line_and_the_round_goes_on(tmp_path, monkeypatch) -> None:
    script = ScriptedGh()

    failed = play(tmp_path, monkeypatch, script, FailingSave(tmp_path / "cache.json"))
    plain = play(tmp_path, monkeypatch, script, None)

    note = "agentic: poll: issue cache not saved (PermissionError)"
    assert failed.lines.count(note) == 1
    assert [line for line in failed.lines if line != note] == plain.lines
    assert launched(failed) == launched(plain) != []
    assert not (tmp_path / "cache.json").exists()


def breakdown_text(label: str, calls: Breakdown) -> str:
    return f"{label}: total {sum(calls.values())}; " + ", ".join(
        f"{kind}[{caller}]={count}" for (kind, caller), count in sorted(calls.items())
    )


@pytest.mark.parametrize("status", [200, 404])
def test_a_steady_round_with_a_warm_cache_costs_less_and_writes_nothing(
    tmp_path, monkeypatch, status, capsys
) -> None:
    """Warm cache, unchanged queue: only the unheld candidates (199, 200) and the blocker they
    share with the queue (1) are read live for the launch judgement; the other `issue_state`
    reads are the 3 outside blockers the queue stamps cannot cover and the delivered tasks'
    `needs_human` (live by design). The round makes fewer calls than the uncached one by at least
    the number of held issues it served. The two breakdowns are printed for the record."""
    script, path = ScriptedGh(), tmp_path / "cache.json"
    script.deps_status = status
    play(tmp_path, monkeypatch, script, FilesystemIssueReadCache(path))
    before = path.stat().st_mtime_ns
    later = NOW + timedelta(minutes=1)

    steady = play(tmp_path, monkeypatch, script, FilesystemIssueReadCache(path), later)
    uncached = play(tmp_path, monkeypatch, script, None, later)

    report = (
        breakdown_text("uncached", uncached.calls) + "\n" + breakdown_text("steady", steady.calls)
    )
    print(report)
    launch_reads = [n for n in steady.reads if n not in DELIVERED]
    assert path.stat().st_mtime_ns == before, report
    assert len(launch_reads) <= 3 + len(SHARED), report
    rejudged = {UNBLOCKED, BLOCKED_BY_QUEUED} | ({1} if status == 200 else set())
    assert rejudged <= set(launch_reads) and not set(launch_reads) & (set(HELD) - {1}), report
    assert uncached.total() - steady.total() >= len(HELD), report


def test_a_round_that_starts_nothing_leaves_the_cache_file_byte_identical(
    tmp_path, monkeypatch
) -> None:
    script, path = ScriptedGh(), tmp_path / "cache.json"
    play(tmp_path, monkeypatch, script, FilesystemIssueReadCache(path))
    kept = path.read_bytes()
    script.held_cut = True  # a held list that may be cut: the round starts nothing
    script.stamps[UNBLOCKED] = "2026-12-01T00:00:00Z"

    held = play(
        tmp_path, monkeypatch, script, FilesystemIssueReadCache(path), NOW + timedelta(hours=2)
    )

    assert launched(held) == []
    assert path.read_bytes() == kept


def launched(round_: Round) -> list[int]:
    """The issues a round started a run for (`agentic run --issue N`)."""
    return [int(argv[3]) for argv in round_.spawned if argv[1:3] == ["run", "--issue"]]


class UnwritableCache(FilesystemIssueReadCache):
    def save(self, entries: Any) -> None:
        raise PermissionError("read-only volume")


def test_a_cache_that_cannot_be_saved_says_so_and_the_round_goes_on(tmp_path, monkeypatch) -> None:
    script = ScriptedGh()

    unsaved = play(tmp_path, monkeypatch, script, UnwritableCache(tmp_path / "cache.json"))
    uncached = play(tmp_path, monkeypatch, script, None)

    assert "agentic: poll: issue cache not saved (PermissionError)" in unsaved.lines
    assert [line for line in unsaved.lines if "not saved" not in line] == uncached.lines
    assert unsaved.spawned == uncached.spawned
