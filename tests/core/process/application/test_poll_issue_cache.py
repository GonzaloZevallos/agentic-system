"""The poller's issue-read cache (GH-1239, part 3): `poll.run_once` over a scripted `gh` that
feeds the real `GhTracker` and `GhInbox`, counted by the real `kind_of` in an
`InProcessGhCallLog`.

Seam: `poll.run_once`."""

from __future__ import annotations

import functools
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
from agentic.core.process.application.ports import (
    IssueState,
    Mergeable,
    OpenPullRequestRow,
    OpenPullRequests,
    Upstream,
)
from agentic.core.process.domain import rules
from agentic.core.process.domain.hold import HELD_LIMIT
from agentic.core.process.domain.issue_cache import IssueCacheEntry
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
        self.payload_bodies: dict[int, str | None] = {}
        self.orphans: set[int] = set()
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
            body = {"body": self.payload_bodies[number]} if number in self.payload_bodies else {}
            if number in self.closed:
                return json.dumps(
                    {"state": "closed", "state_reason": "completed", "labels": labels, **body}
                )
            return json.dumps({"state": "open", "state_reason": None, "labels": labels, **body})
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
    for n in script.orphans:
        ports.documents.save({"id": f"GH-{n}", "status": "planned"})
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
REAL_ORPHANS = poll.gather_orphans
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

    def orphans(*args: Any, **kwargs: Any) -> Any:
        out = REAL_ORPHANS(*args, **kwargs)
        seen.by_issue.update(args[9])  # the orphan pass's own judgements
        return out

    monkeypatch.setattr(poll, "gather_orphans", orphans)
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
        ("api_graphql", "closes"): 36,  # gather_closes' pull-request read per delivered task
        ("api_graphql", "pr_read"): 36,  # assess_merge's pull-request read per delivered task
        ("api_rest", "blocker_verdict"): 6,  # the 3 shared open blockers
        ("api_rest", "launch_blockers"): 328,  # 164 candidates, 2 REST each
        ("api_rest", "needs_human"): 72,  # 36 delivered tasks, 2 REST each, always live
        ("api_rest", "thread"): 36,  # the delivered tasks' comments
        ("issue_list", "other"): 4,
        ("issue_view", "launch_blockers"): 151,  # blank-body fallbacks (GH-1320)
    }
    assert ("issue_view", "other") not in first.calls


def test_a_payload_body_with_text_makes_no_issue_view_and_a_blank_one_keeps_the_live_read(
    tmp_path, monkeypatch, capsys
) -> None:
    """GH-1320: the body fallback reads the `issue_state` payload; only a candidate whose payload
    body is absent or blank reads the issue a second time, and that read is a `launch_blockers`
    one. The breakdown is printed for the record."""
    script = ScriptedGh()
    for n in script.stamps:
        script.payload_bodies[n] = "A description with no blocker line."
    script.payload_bodies[20], script.payload_bodies[21] = "   ", None
    first = play(tmp_path, monkeypatch, script, None)
    print(breakdown_text("payload bodies", first.calls))

    assert first.calls[("issue_view", "launch_blockers")] == 2
    assert not any(
        kind == "issue_view" and caller != "launch_blockers" for kind, caller in first.calls
    )
    assert sorted(int(argv[3]) for argv in script.argvs if argv[1:3] == ["issue", "view"]) == [
        20,
        21,
    ]


def texts(script: ScriptedGh, text: str, *numbers: int) -> None:
    """The same body in the `issue_state` payload and in `gh issue view`."""
    for n in numbers or tuple(script.stamps):
        script.payload_bodies[n] = text
        script.bodies[n] = text


def paired(tmp_path, monkeypatch, script, path, minutes=1) -> tuple[Round, Round]:
    """A cached and an uncached round over the same GitHub, the cached one on `path`'s file."""
    later = NOW + timedelta(minutes=minutes)
    cached = play(tmp_path, monkeypatch, script, FilesystemIssueReadCache(path), later)
    uncached = play(tmp_path, monkeypatch, script, None, later)
    assert cached.decided() == uncached.decided()
    return cached, uncached


def test_a_body_edited_with_a_new_stamp_is_read_live_by_the_cached_round(
    tmp_path, monkeypatch
) -> None:
    script, path = ScriptedGh(), tmp_path / "cache.json"
    texts(script, "No blocker line here.")
    play(tmp_path, monkeypatch, script, FilesystemIssueReadCache(path))
    texts(script, "Blocked by: #904", 20)  # a held issue, native blockers ()
    script.stamps[20] = "2026-12-01T00:00:00Z"

    cached, uncached = paired(tmp_path, monkeypatch, script, path)

    assert cached.edges[20] == uncached.edges[20] == (904,)


def test_a_native_404_alternating_with_an_empty_list_decides_the_same(
    tmp_path, monkeypatch
) -> None:
    script, path = ScriptedGh(), tmp_path / "cache.json"
    texts(script, "Blocked by: #904", 20)
    for n in range(1, 13):  # a held issue's native edge is the TTL's alone (declared), so none
        script.blocked_by[n] = []
    script.deps_status = 404
    play(tmp_path, monkeypatch, script, FilesystemIssueReadCache(path))
    for minutes, status in ((1, 200), (2, 404), (3, 200)):
        script.deps_status = status
        cached, uncached = paired(tmp_path, monkeypatch, script, path, minutes)
        assert cached.edges[20] == uncached.edges[20] == (904,)


def test_a_blank_body_is_still_doubt_in_both_rounds(tmp_path, monkeypatch) -> None:
    script, path = ScriptedGh(), tmp_path / "cache.json"
    texts(script, "No blocker line here.")
    play(tmp_path, monkeypatch, script, FilesystemIssueReadCache(path))
    texts(script, "", UNBLOCKED)
    script.stamps[UNBLOCKED] = "2026-12-01T00:00:00Z"

    cached, uncached = paired(tmp_path, monkeypatch, script, path)

    assert UNBLOCKED not in launched(cached) + launched(uncached)
    assert cached.by_issue[UNBLOCKED] == uncached.by_issue[UNBLOCKED]


def test_a_version_1_cache_file_reads_cold_and_decides_the_same(tmp_path, monkeypatch) -> None:
    script, path = ScriptedGh(), tmp_path / "cache.json"
    texts(script, "No blocker line here.")
    play(tmp_path, monkeypatch, script, FilesystemIssueReadCache(path))
    document = json.loads(path.read_text())
    assert document["version"] == 2 and len(document["entries"]) > len(HELD) // 2
    for entry in document["entries"]:
        del entry["body_blocked_by"]
    path.write_text(json.dumps({"version": 1, "entries": document["entries"]}))

    cached, _ = paired(tmp_path, monkeypatch, script, path)

    assert len(cached.reads) > len(HELD)  # cold: the held issues are read too


@pytest.mark.parametrize("stamp_moves", [False, True])
def test_a_body_edited_after_the_cached_read_of_an_orphan_decides_the_same(
    tmp_path, monkeypatch, stamp_moves
) -> None:
    script, path = ScriptedGh(), tmp_path / "cache.json"
    texts(script, "No blocker line here.")
    script.orphans = {UNBLOCKED}
    play(tmp_path, monkeypatch, script, FilesystemIssueReadCache(path))
    texts(script, "Blocked by: #904", UNBLOCKED)
    if stamp_moves:
        script.stamps[UNBLOCKED] = "2026-12-01T00:00:00Z"

    cached, uncached = paired(tmp_path, monkeypatch, script, path)

    assert cached.by_issue[UNBLOCKED] == uncached.by_issue[UNBLOCKED]
    assert cached.by_issue[UNBLOCKED] and not launched(cached)


def test_a_held_candidate_with_a_cached_body_blocker_costs_no_issue_view(
    tmp_path, monkeypatch
) -> None:
    """The saving: held #20 has native `()` and a cached `body_blocked_by=(7,)`; its payload
    carries no body. The cached round serves it (0 `issue_view`), the uncached one reads the
    issue live (1)."""
    script, path = ScriptedGh(), tmp_path / "cache.json"
    seeded = IssueCacheEntry(20, script.stamps[20], (), ("agentic",), (7,), NOW)
    FilesystemIssueReadCache(path).save({20: seeded})

    def views(round_: Callable[[], Round]) -> int:
        before = len(script.argvs)
        round_()
        return sum(1 for a in script.argvs[before:] if a[1:4] == ["issue", "view", "20"])

    later = NOW + timedelta(minutes=1)
    cached_cost = views(
        lambda: play(tmp_path, monkeypatch, script, FilesystemIssueReadCache(path), later)
    )
    uncached_cost = views(lambda: play(tmp_path, monkeypatch, script, None, later))

    assert (cached_cost, uncached_cost) == (0, 1)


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


# GH-1322: the PullMemo of the poller, over the memory tracker counted per GhCaller.
URL7 = merge_plans.URL.format(7)


def _listed(
    updated: str = "u1", head: str = merge_plans.HEAD, mergeable: Mergeable | None = "MERGEABLE"
):
    row = OpenPullRequestRow(
        number=7,
        url=URL7,
        updated_at=updated,
        head_oid=head,
        base_ref="master",
        base_oid=merge_plans.MASTER,
        mergeable=mergeable,
    )
    return OpenPullRequests(rows=(row,))


def _empty_listing():
    return OpenPullRequests(rows=())


def _memo_ports(*numbers: int):
    from dataclasses import replace

    from tests.fakes import CallerLog

    log = CallerLog()
    ports = replace(merge_plans._ports(*numbers), gh_calls=log)
    ports.tracker.caller_log = log
    return ports


def _one_round(tmp_path, ports, memo=None):
    return poll.run_once(
        Configuration(product_dir=tmp_path, max_concurrent_runs=1),
        ports,
        MemoryRunRegistry(),
        FakeLauncher(),
        NOW,
        "agentic",
        sleep=lambda s: None,
        lock=LockDouble(),
        current_boot=None,
        pull_memo=memo,
    )


def _assess(ports, pulls):
    raw = ports.documents.load("GH-7")
    return poll.assess_merge(
        ports,
        "GH-7",
        raw,
        7,
        frozenset(),
        merge_plans.MASTER,
        cfg=None,
        memo=poll.StackMemo(),
        pulls=pulls,
    )


def _plain(tmp_path, state="OPEN", head=None):
    """The round's lines with no memo over a fresh PR in `state` (the live reading)."""
    import dataclasses

    ports = _memo_ports(7)
    ports.tracker.prs[URL7] = dataclasses.replace(
        merge_plans._pr(state), head_oid=head or merge_plans.HEAD
    )
    return _one_round(tmp_path, ports)


def _plain_decision(mergeable: Mergeable | None, head: str = merge_plans.HEAD):
    """The merge decision of a live read that reports `mergeable` against the master tip."""
    import dataclasses

    ports = _memo_ports(7)
    ports.tracker.prs[URL7] = dataclasses.replace(
        merge_plans._pr(), mergeable=mergeable, base_oid=merge_plans.MASTER, head_oid=head
    )
    return _assess(ports, None).decision


def _count(ports, verb: str, caller: str) -> int:
    return ports.tracker.read_log.count((verb, caller))


def test_open_then_merged_and_dropped_from_a_complete_listing_is_read_live_and_closed(tmp_path):
    from agentic.core.process.domain.pull_memo import PullMemo

    ports = _memo_ports(7)
    ports.tracker.open_pull_requests_result = _listed()
    memo = PullMemo()
    plain = _one_round(tmp_path, _memo_ports(7))
    first = _one_round(tmp_path, ports, memo)
    assert first == plain
    assert memo.entries[URL7].state == "OPEN"
    assert (_count(ports, "pull_request", "closes"), _count(ports, "pull_request", "pr_read")) == (
        0,
        1,
    )
    assert _count(ports, "open_pull_requests", "pr_list") == 1
    _one_round(tmp_path, ports, memo)
    assert _count(ports, "pull_request", "pr_read") == 1  # served from the memo
    ports.tracker.prs[URL7] = merge_plans._pr("MERGED")
    ports.tracker.open_pull_requests_result = _empty_listing()
    memo.round += 1
    assert poll.gather_closes(ports, poll.PullRound(memo, ports)) == [7]
    assert _count(ports, "pull_request", "closes") == 1


def test_closed_unmerged_over_three_rounds_is_read_once(tmp_path):
    from agentic.core.process.domain.pull_memo import PullMemo

    ports = _memo_ports(7)
    ports.tracker.prs[URL7] = merge_plans._pr("CLOSED")
    ports.tracker.open_pull_requests_result = _empty_listing()
    memo = PullMemo()
    plain = _plain(tmp_path, "CLOSED")
    for _ in range(3):
        assert _one_round(tmp_path, ports, memo) == plain
    assert [r for r in ports.tracker.read_log if r[0] == "pull_request"] == [
        ("pull_request", "closes")
    ]


def test_closed_then_reopened_and_listed_is_read_live(tmp_path):
    from agentic.core.process.domain.pull_memo import PullMemo

    ports = _memo_ports(7)
    ports.tracker.prs[URL7] = merge_plans._pr("CLOSED")
    ports.tracker.open_pull_requests_result = _empty_listing()
    memo = PullMemo()
    _one_round(tmp_path, ports, memo)
    ports.tracker.prs[URL7] = merge_plans._pr("OPEN")
    ports.tracker.open_pull_requests_result = _listed()
    assert _one_round(tmp_path, ports, memo) == _plain(tmp_path, "OPEN")
    assert memo.entries[URL7].state == "OPEN"
    assert _count(ports, "pull_request", "pr_read") == 1


def test_closed_reopened_and_merged_unseen_is_judged_closed_for_at_most_the_ttl(tmp_path):
    from agentic.core.process.domain import pull_memo as pm

    ports = _memo_ports(7)
    ports.tracker.prs[URL7] = merge_plans._pr("CLOSED")
    ports.tracker.open_pull_requests_result = _empty_listing()
    memo = pm.PullMemo()
    pm.advanced(memo)
    assert poll.gather_closes(ports, poll.PullRound(memo, ports)) == []
    ports.tracker.prs[URL7] = merge_plans._pr("MERGED")
    assert poll.gather_closes(ports) == [7]  # no memo: live, closed at once
    for _ in range(pm.CLOSED_TTL_ROUNDS - 1):
        pm.advanced(memo)
        assert poll.gather_closes(ports, poll.PullRound(memo, ports)) == []
    pm.advanced(memo)
    assert poll.gather_closes(ports, poll.PullRound(memo, ports)) == [7]


def test_mergeable_unknown_then_mergeable_with_updated_at_unchanged_decides_as_live():
    from agentic.core.process.domain.pull_memo import PullMemo

    ports = _memo_ports(7)
    memo = PullMemo()
    ports.tracker.open_pull_requests_result = _listed()
    _assess(ports, poll.PullRound(memo, ports))  # the live read, stored without mergeable
    decided = []
    for mergeable in ("UNKNOWN", "MERGEABLE", "CONFLICTING"):
        ports.tracker.open_pull_requests_result = _listed(mergeable=mergeable)
        assessed = _assess(ports, poll.PullRound(memo, ports))
        assert assessed.pull_request.mergeable == mergeable
        assert assessed.decision == _plain_decision(mergeable)
        decided.append(assessed.decision)
    assert decided[2] != decided[1]  # the row's reading moved the decision, updated_at did not
    assert _count(ports, "pull_request", "pr_read") == 1


def test_a_head_that_moves_between_rounds_is_read_live_and_decides_as_live():
    from agentic.core.process.domain.pull_memo import PullMemo

    ports = _memo_ports(7)
    memo = PullMemo()
    ports.tracker.open_pull_requests_result = _listed()
    _assess(ports, poll.PullRound(memo, ports))
    ports.tracker.head_oid = "c" * 40  # a human commit: the row moves with it
    ports.tracker.open_pull_requests_result = _listed("u2", "c" * 40)
    moved = _assess(ports, poll.PullRound(memo, ports))
    assert moved.pull_request.head_oid == "c" * 40
    assert moved.decision == _plain_decision(None, "c" * 40)
    assert _count(ports, "pull_request", "pr_read") == 2


def test_a_push_after_the_listing_is_judged_on_the_old_head_and_the_next_round_agrees():
    from agentic.core.process.domain.pull_memo import PullMemo

    c, d = "c" * 40, "d" * 40
    ports = _memo_ports(7)
    memo = PullMemo()
    ports.tracker.head_oid = c
    ports.tracker.open_pull_requests_result = _listed("u2", c)
    _assess(ports, poll.PullRound(memo, ports))  # stored under the row (u2, c)
    ports.tracker.after_listing = lambda: setattr(ports.tracker, "head_oid", d)
    stale = _assess(ports, poll.PullRound(memo, ports))  # the push lands after the listing read
    assert _count(ports, "pull_request", "pr_read") == 1  # served: no live read saw d
    assert stale.pull_request.head_oid == stale.facts.pr_head == c  # nothing is judged on d
    assert stale.decision == _plain_decision(None, c)
    assert stale.decision.kind != "merge"
    ports.tracker.after_listing = None
    ports.tracker.open_pull_requests_result = _listed("u3", d)
    nxt = _assess(ports, poll.PullRound(memo, ports))
    assert nxt.pull_request.head_oid == d
    assert nxt.decision == _plain_decision(None, d)
    assert memo.entries[URL7].head_oid == d


def test_an_open_read_whose_head_moved_before_the_read_is_not_stored():
    from agentic.core.process.domain.pull_memo import PullMemo

    ports = _memo_ports(7)
    memo = PullMemo()
    ports.tracker.head_oid = "c" * 40
    ports.tracker.open_pull_requests_result = _listed("u2", merge_plans.HEAD)
    assessed = _assess(ports, poll.PullRound(memo, ports))
    assert assessed.pull_request.head_oid == "c" * 40
    assert memo.entries == {}


def test_a_cut_listing_reads_everything_live(tmp_path):
    from agentic.core.process.domain.pull_memo import PullMemo

    ports = _memo_ports(7)
    ports.tracker.open_pull_requests_result = None
    memo = PullMemo()
    plain = _plain(tmp_path)
    for _ in range(2):
        assert _one_round(tmp_path, ports, memo) == plain
    assert _count(ports, "pull_request", "closes") == 2
    assert _count(ports, "pull_request", "pr_read") == 2
    assert memo.entries == {}


def test_a_round_with_no_delivered_pull_request_never_lists(tmp_path):
    from agentic.core.process.domain.pull_memo import PullMemo

    ports = _memo_ports()
    _one_round(tmp_path, ports, PullMemo())
    assert ports.tracker.read_log == []


# GH-1333: the round-only `CiRound` (the batched CI read) over the memory tracker, counted per
# GhCaller. Seams: `poll.assess_merge`, `poll.evaluate_landing_order`, `poll.gather_merges`,
# `poll.CiRound.read` and `poll.CiRound.report`.
URL5, URL6 = merge_plans.URL.format(5), merge_plans.URL.format(6)


@functools.cache
def _green():
    from tests.core.process.application.test_merge_ci import _check, _report

    return _report(_check())


def _ci_world(*numbers: int):
    """Delivered tasks with the checks recorded, the stack declaring the `web` CI and every pull
    request's live report green; the tracker's caller is the ports' own `CallerLog`."""
    import dataclasses

    from tests.fakes import CallerLog, MemoryStack

    log = CallerLog()
    ports = dataclasses.replace(
        merge_plans._ports(*numbers),
        stack=MemoryStack(checks={"tests": "run tests"}, ci=("web",)),
        gh_calls=log,
    )
    ports.tracker.caller_log = log
    ports.tracker.ci_answers = {merge_plans.URL.format(n): _green() for n in numbers}
    return ports


class _CiSpy:
    """Every `ci_reports` batch and every live `ci_report`, each with the caller that asked."""

    def __init__(self, ports, monkeypatch) -> None:
        self.batches: list[tuple[list[str], str]] = []
        self.singles: list[tuple[str, str]] = []
        log, tracker = ports.gh_calls, ports.tracker
        batch, single = tracker.ci_reports, tracker.ci_report

        def caller() -> str:
            return getattr(log, "current", "other")

        def ci_reports(references):
            self.batches.append((list(references), caller()))
            return batch(references)

        def ci_report(reference):
            self.singles.append((reference, caller()))
            return single(reference)

        monkeypatch.setattr(tracker, "ci_reports", ci_reports)
        monkeypatch.setattr(tracker, "ci_report", ci_report)


def _assess_with(ports, number: int, ci_round):
    return poll.assess_merge(
        ports,
        f"GH-{number}",
        ports.documents.load(f"GH-{number}"),
        number,
        frozenset(),
        merge_plans.MASTER,
        cfg=None,
        memo=poll.StackMemo(),
        ci_round=ci_round,
    )


def _gather(ports, **more):
    from tests.core.process.application.test_poll import _Locks

    lines: list[str] = []
    found = poll.gather_merges(
        ports,
        frozenset(),
        merge_plans.MASTER,
        more.pop("lock", _Locks()),
        lines,
        dry_run=False,
        memo=poll.StackMemo(),
        **more,
    )
    return found, lines


def test_a_ci_alias_failure_reads_only_that_reference_live_and_decides_as_without_the_batch(
    monkeypatch,
):
    from agentic.core.process.domain.ci import CiUnreadable

    ports = _ci_world(5, 6)
    spy = _CiSpy(ports, monkeypatch)
    ci_round = poll.CiRound({URL5: _green(), URL6: CiUnreadable("gh_unreadable")})
    batched = [_assess_with(ports, 5, ci_round), _assess_with(ports, 6, ci_round)]
    assert spy.singles == [(URL6, "pr_ci")]  # the batched report of #5 is used, #6 read live
    spy.singles.clear()
    plain = [_assess_with(ports, 5, None), _assess_with(ports, 6, None)]
    assert spy.singles == [(URL5, "pr_ci"), (URL6, "pr_ci")]
    assert [a.decision for a in batched] == [a.decision for a in plain]
    assert [a.report for a in batched] == [a.report for a in plain]


def test_a_reference_missing_from_the_batch_is_read_live(monkeypatch):
    ports = _ci_world(5, 6)
    spy = _CiSpy(ports, monkeypatch)
    ci_round = poll.CiRound({URL5: _green()})
    assessed = _assess_with(ports, 6, ci_round)
    assert spy.singles == [(URL6, "pr_ci")]
    assert assessed.decision == _assess_with(ports, 6, None).decision


def test_an_empty_ci_round_makes_no_call_and_behaves_as_none(monkeypatch):
    ports = _ci_world(5)
    spy = _CiSpy(ports, monkeypatch)
    ci_round = poll.CiRound.read(ports, [])
    assert spy.batches == [] and ci_round == poll.CiRound({})
    with_round = _assess_with(ports, 5, ci_round)
    assert spy.singles == [(URL5, "pr_ci")]
    spy.singles.clear()
    assert _assess_with(ports, 5, None).decision == with_round.decision
    assert spy.singles == [(URL5, "pr_ci")]


def test_a_batched_report_is_used_and_read_under_pr_ci(monkeypatch):
    ports = _ci_world(5, 6)
    spy = _CiSpy(ports, monkeypatch)
    ci_round = poll.CiRound.read(ports, [URL5, URL6])
    assert spy.batches == [([URL5, URL6], "pr_ci")]
    assert ci_round.report(ports, URL5) == _green()
    assert spy.singles == []


def test_the_batch_holds_the_assessable_references_and_no_busy_one(monkeypatch):
    ports = _ci_world(5, 6)
    spy = _CiSpy(ports, monkeypatch)
    found, _ = _gather(ports, busy=frozenset({"GH-6"}))
    assert found == [5]
    assert spy.batches == [([URL5], "pr_ci")]
    assert spy.singles == []  # the batch served #5


def test_gather_merges_judges_each_delivered_task_over_one_load_of_its_document(monkeypatch):
    ports = _ci_world(5, 6)
    loads: list[str] = []
    load = ports.documents.load

    def counted(task_id):
        loads.append(task_id)
        return load(task_id)

    monkeypatch.setattr(ports.documents, "load", counted)
    ordering: list[list[str]] = []
    evaluate = poll.evaluate_landing_order

    def spied(*args, **kwargs):
        before = len(loads)
        ordering.append(loads[:before])  # what the round loaded before the order was built
        round_ = evaluate(*args, **kwargs)
        ordering.append(loads[before:])  # what the order's own loop loaded
        return round_

    monkeypatch.setattr(poll, "evaluate_landing_order", spied)
    _gather(ports)
    assert ordering == [["GH-5", "GH-6"], []]


def test_a_lock_that_appears_after_the_candidates_changes_neither_the_batch_nor_the_assessed_set(
    monkeypatch,
):
    from tests.core.process.application.test_poll import _Locks

    ports = _ci_world(5, 6)
    spy = _CiSpy(ports, monkeypatch)
    candidates = poll._landing_candidates(ports, frozenset(), frozenset(), _Locks())
    assert [(task_id, assessable) for task_id, _, _, assessable in candidates] == [
        ("GH-5", True),
        ("GH-6", True),
    ]
    ci_round = poll.CiRound.read(ports, [URL5, URL6])
    appeared = _Locks(alive={"GH-5"})  # a run lock shows up after the candidates were judged
    round_ = poll.evaluate_landing_order(
        ports,
        frozenset(),
        merge_plans.MASTER,
        appeared,
        memo=poll.StackMemo(),
        candidates=candidates,
        ci_round=ci_round,
    )
    assert [type(e.outcome) for e in round_.entries] == [poll.MergeAssessment] * 2
    # the order never asks the lock again: the member is not marked busy by the late lock
    assert [e.member is not None and e.member.busy for e in round_.entries] == [False, False]
    assert spy.batches == [([URL5, URL6], "pr_ci")] and spy.singles == []


def test_the_order_never_asks_the_lock_again_for_a_judged_candidate(monkeypatch):
    from tests.core.process.application.test_poll import _Locks

    ports = _ci_world(5, 6)
    lock = _Locks()
    asked: list[str] = []
    refusal = lock.refusal
    monkeypatch.setattr(lock, "refusal", lambda task_id: asked.append(task_id) or refusal(task_id))
    candidates = poll._landing_candidates(ports, frozenset(), frozenset(), lock)
    assert asked == ["GH-5", "GH-6"]  # the one judgement per task
    asked.clear()
    poll.evaluate_landing_order(
        ports,
        frozenset(),
        merge_plans.MASTER,
        lock,
        memo=poll.StackMemo(),
        candidates=candidates,
    )
    assert asked == []


def test_a_product_that_declares_no_ci_makes_no_batch_call(monkeypatch):
    import dataclasses

    from tests.fakes import MemoryStack

    ports = dataclasses.replace(_ci_world(5, 6), stack=MemoryStack(checks={"tests": "run tests"}))
    spy = _CiSpy(ports, monkeypatch)
    found, _ = _gather(ports)
    assert found == [5] and spy.batches == [] and spy.singles == []


def test_a_busy_or_locked_member_is_a_candidate_but_not_assessable():
    from tests.core.process.application.test_poll import _Locks

    ports = _ci_world(5, 6)
    candidates = poll._landing_candidates(
        ports, frozenset(), frozenset({"GH-5"}), _Locks(alive={"GH-6"})
    )
    assert [(task_id, assessable) for task_id, _, _, assessable in candidates] == [
        ("GH-5", False),
        ("GH-6", False),
    ]
    assert poll._landing_candidates(ports, frozenset({5, 6}), frozenset(), _Locks()) == []


def test_the_landing_order_is_the_same_with_and_without_the_candidates_passed(monkeypatch):
    from tests.core.process.application.test_poll import _Locks

    ports = _ci_world(5, 6)
    lock = _Locks()

    def order(**more):
        round_ = poll.evaluate_landing_order(
            ports, frozenset(), merge_plans.MASTER, lock, memo=poll.StackMemo(), **more
        )
        return round_.head, [(e.task_id, e.number) for e in round_.entries]

    candidates = poll._landing_candidates(ports, frozenset(), frozenset(), lock)
    assert order(candidates=candidates) == order()


def test_land_and_merge_still_read_the_ci_live(monkeypatch, tmp_path):
    from tests.core.process.application.test_landing_fix import _land
    from tests.core.process.application.test_merge_ci import _check, _report, _run, _world

    merging = _world(_report(_check()))
    spy = _CiSpy(merging, monkeypatch)
    _run(merging, tmp_path)
    assert spy.batches == [] and [ref for ref, _ in spy.singles] == [URL5]

    landing = _world(_report(_check("web", "FAILURE", run=7)))
    landing_spy = _CiSpy(landing, monkeypatch)
    _land(landing, tmp_path, FakeLauncher())
    assert landing_spy.batches == [] and landing_spy.singles != []
