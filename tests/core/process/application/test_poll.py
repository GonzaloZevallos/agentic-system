"""Issue #137: the poller's own scenarios (gather -> rules.poll_plan -> execute),
against in-memory ports and a fixed clock -- never a real `gh`, a real `Popen` or a
real clock. `run_once` is synchronous: no graph, no role, nothing to await."""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime, timedelta, timezone

import pytest

from agentic.core.process.adapters.github.tracker import pull_request_number
from agentic.core.process.application import poll
from agentic.core.process.application.footprint_round import FOOTPRINT_DOCS_MAX, FootprintCarry
from agentic.core.process.application.ports import (
    IssueComment,
    IssueState,
    LaunchAttempt,
    ListMayBeCut,
    LockRecord,
    RunRegistration,
    StackHint,
    TrackerTimedOut,
    TrackerUnreachable,
    Upstream,
)
from agentic.core.process.application.split import split
from agentic.core.process.domain import account_reset, rate_limit, retakes, rules
from agentic.core.process.domain.docs import Docs
from agentic.core.process.domain.landing import IssueRef
from agentic.core.process.domain.roles import INTERVIEW_SOLUTION
from agentic.core.process.domain.task import PullRequest
from agentic.shared.configuration import Configuration
from tests.fakes import (
    FakeLauncher,
    FakeReaper,
    MemoryInbox,
    MemoryRunRegistry,
    MemoryStack,
    MemoryTracker,
    MemoryWorkspace,
    memory_ports,
    unstamped,
)

ESCALATED_AT = datetime(2026, 10, 2, 19, 30, tzinfo=UTC)


class _TrackerWithPullRequest(MemoryTracker):
    """`MemoryTracker`'s own shape, with `pull_request` answered from a canned map --
    the one verb this file's close scenario needs that `MemoryTracker` does not
    otherwise carry (the same gap `tests/test_cli.py`'s own `FakePullRequestTracker`
    fills for `close`)."""

    def __init__(self, prs: dict[str, PullRequest | None] | None = None):
        super().__init__()
        self.prs = prs or {}

    def pull_request(self, reference: str) -> PullRequest | None:
        pull_request_number(reference)  # the real adapter's parse, before anything else
        return self.prs.get(reference)


def test_a_bare_issue_number_fails_through_the_tracker_with_a_pull_request_map():
    tracker = _TrackerWithPullRequest({"9": None})
    for reference in ("9", "GH-9"):
        with pytest.raises(ValueError, match="not a pull request URL"):
            tracker.pull_request(reference)


def _cfg(tmp_path, **over):
    return Configuration(product_dir=tmp_path, **over)


def _paused(task_id, escalated, pause_log, **more):
    return {"id": task_id, "escalated": escalated, "pause_log": pause_log, **more}


class _Locks:
    """A `RunLock` for the poller's reads: `records` is what the lock files hold, `alive`
    the task ids whose process is still running. `acquire`, `release` and
    `keep_at_shutdown` raise: the poller must never take, drop or rewrite a lock."""

    def __init__(self, records: dict[str, LockRecord] | None = None, alive: set[str] | None = None):
        self.records = records or {}
        self.alive = alive or set()
        self.reads: list[str] = []
        self.kept_crashed: list[tuple[str, str]] = []

    def read(self, task_id):
        self.reads.append(task_id)
        return self.records.get(task_id)

    def refusal(self, task_id):
        return "held" if task_id in self.alive else None

    def acquire(self, task_id, command):
        raise AssertionError("the poller must never acquire a run's lock")

    def release(self, task_id):
        raise AssertionError("the poller must never release a run's lock")

    def keep_at_shutdown(self, task_id):
        raise AssertionError("the poller must never rewrite a run's lock")

    def keep_crashed(self, task_id, system_version):
        # Recorded, never acted on: a test asserts the poller left it empty.
        self.kept_crashed.append((task_id, system_version))

    def keep_stopped(self, task_id, pid):
        raise AssertionError("the poller must never rewrite a run's lock")

    def mark_stopped_recordless(self, task_id):
        raise AssertionError("the poller must never write a lock")


def _no_sleep(seconds: float) -> None:
    """The default `sleep` every test but the ones about the wait itself inject: a
    real `time.sleep` here would make a scenario that never registers block for the
    full `REGISTER_WAIT_S` (Human decision, issue #137)."""


def _round(cfg, ports, registry, launcher, now, **kw):
    kw.setdefault("sleep", _no_sleep)
    kw.setdefault("argv0", "agentic")
    kw.setdefault("lock", _Locks())
    kw.setdefault("current_boot", "boot-now")
    return poll.run_once(cfg, ports, registry, launcher, now, **kw)


def _seed_body(ports, number: int, description: str = "a plain description, no blockers") -> None:
    """GH-142: with native blockers empty or absent, `_blocker_numbers` reads the
    issue's own body -- so a scenario whose candidate has no native blockers must
    seed the inbox itself, never rely on the empty `MemoryInbox` the fixture starts
    with (that would hit `KeyError` by accident, not a scripted, declared outcome)."""
    ports.inbox.issues[str(number)] = {
        "id": f"GH-{number}",
        "title": "t",
        "description": description,
    }


def test_an_account_limit_resumes_once_its_own_wait_elapses_not_before(tmp_path):
    ports = memory_ports()
    ports.documents.save(
        _paused(
            "GH-19",
            "Developer failed 2 times: API Error: 429",
            [
                {"kind": "failure", "value": "account_limit", "section": "Developer"},
                {"kind": "failure", "value": "account_limit", "section": "Developer"},
                {"kind": "escalation", "value": "failure"},
            ],
        )
    )
    ports.tracker.timestamped["GH-19"] = [
        IssueComment(
            body="Escalated: Developer failed 2 times: API Error: 429",
            created_at="2026-10-02T19:30:00Z",
        )
    ]
    registry = MemoryRunRegistry()
    launcher = FakeLauncher()
    cfg = _cfg(tmp_path)

    too_soon = ESCALATED_AT + timedelta(minutes=5)
    assert _round(cfg, ports, registry, launcher, too_soon) == [
        "agentic: poll: nothing to do this round"
    ]
    assert launcher.spawned == []

    due = ESCALATED_AT + timedelta(minutes=16)  # ACCOUNT_LIMIT_SCHEDULE[0] == 15
    lines = _round(cfg, ports, registry, launcher, due)
    assert lines == ["agentic: poll: resume #19 -> pid 4242"]
    assert launcher.spawned == [
        [
            "agentic",
            "resume",
            "--issue",
            "19",
            "--yes",
            "--detach",
            "--by-poller",
            "--product-dir",
            str(tmp_path),
        ]
    ]
    assert ports.tracker.comments == [("GH-19", "Auto-resumed: account limit")]


def _paused_account_limit(ports, number: int, runs: list[dict]) -> None:
    task_id = f"GH-{number}"
    ports.documents.save(
        _paused(
            task_id,
            "Developer failed 2 times: API Error: 429",
            [
                {"kind": "failure", "value": "account_limit", "section": "Developer"},
                {"kind": "failure", "value": "account_limit", "section": "Developer"},
                {"kind": "escalation", "value": "failure"},
            ],
            runs=runs,
        )
    )
    ports.tracker.timestamped[task_id] = [
        IssueComment(
            body="Escalated: Developer failed 2 times: API Error: 429",
            created_at="2026-10-02T19:30:00Z",
        )
    ]


def test_run_once_resumes_the_task_closest_to_merge_when_one_slot_is_free(tmp_path):
    # GH-362: the ranks `rules.closeness` reads from each task document reach `poll_plan`.
    # #19 (lower number) has no runs, #20 has reached development: with one slot, #20 goes.
    ports = memory_ports()
    _paused_account_limit(ports, 19, [])
    _paused_account_limit(
        ports, 20, [{"role": "Developer", "section": "Developer: api", "cost_usd": 1.0}]
    )
    launcher = FakeLauncher()
    due = ESCALATED_AT + timedelta(minutes=16)
    lines = _round(_cfg(tmp_path, max_concurrent_runs=1), ports, MemoryRunRegistry(), launcher, due)
    assert lines == ["agentic: poll: resume #20 -> pid 4242"]
    assert [argv[3] for argv in launcher.spawned] == ["20"]


def test_run_once_with_equal_ranks_resumes_the_lowest_issue(tmp_path):
    ports = memory_ports()
    _paused_account_limit(ports, 19, [])
    _paused_account_limit(ports, 20, [])
    launcher = FakeLauncher()
    due = ESCALATED_AT + timedelta(minutes=16)
    _round(_cfg(tmp_path, max_concurrent_runs=1), ports, MemoryRunRegistry(), launcher, due)
    assert [argv[3] for argv in launcher.spawned] == ["19"]


def test_a_questions_escalation_never_auto_resumes_however_long_it_waits(tmp_path):
    ports = memory_ports()
    ports.documents.save(
        _paused(
            "GH-20",
            "PM could not decide 1 question(s)",
            [{"kind": "escalation", "value": "questions"}],
        )
    )
    ports.tracker.timestamped["GH-20"] = [
        IssueComment(
            body="Escalated: PM could not decide 1 question(s)", created_at="2026-10-02T19:30:00Z"
        )
    ]
    registry = MemoryRunRegistry()
    launcher = FakeLauncher()
    well_past = ESCALATED_AT + timedelta(days=1)
    assert _round(_cfg(tmp_path), ports, registry, launcher, well_past) == [
        "agentic: poll: nothing to do this round"
    ]
    assert launcher.spawned == []


def test_an_issue_with_an_open_blocker_does_not_launch(tmp_path):
    ports = memory_ports()
    ports.tracker._queue = [5]
    ports.tracker.states[5] = IssueState("OPEN", "", (3,), None)
    ports.tracker.states[3] = IssueState("OPEN", "", None, None)
    registry = MemoryRunRegistry()
    launcher = FakeLauncher()
    lines = _round(_cfg(tmp_path), ports, registry, launcher, ESCALATED_AT)
    assert lines == ["agentic: poll: nothing to do this round"]
    assert launcher.spawned == []


def test_an_issue_with_every_blocker_closed_launches(tmp_path):
    ports = memory_ports()
    ports.tracker._queue = [5]
    ports.tracker.states[5] = IssueState("OPEN", "", (3,), None)
    ports.tracker.states[3] = IssueState("CLOSED", "NOT_PLANNED", None, None)
    registry = MemoryRunRegistry()
    launcher = FakeLauncher()
    lines = _round(_cfg(tmp_path), ports, registry, launcher, ESCALATED_AT)
    assert lines == ["agentic: poll: launch #5 -> pid 4242"]
    assert launcher.spawned == [
        ["agentic", "run", "--issue", "5", "--detach", "--product-dir", str(tmp_path)]
    ]
    assert registry.attempts[("product", 5)].prior == 1


def test_a_blocker_whose_ancestor_check_raises_a_git_error_does_not_launch(tmp_path):
    """Tech Lead's blocking finding: `is_ancestor` can raise `GitError` for a real git
    failure (never for an unknown object, which answers `False` instead), and that must
    read as an unresolved blocker, not escape `run_once` and end the long-lived `_poll`
    loop, which has no handler of its own."""
    ports = memory_ports()
    ports.tracker._queue = [5]
    ports.tracker.states[5] = IssueState("OPEN", "", (3,), None)
    ports.tracker.states[3] = IssueState("CLOSED", "COMPLETED", None, "deadbeef")
    ports.workspace.ancestor_errors = {"deadbeef"}
    registry = MemoryRunRegistry()
    launcher = FakeLauncher()
    lines = _round(_cfg(tmp_path), ports, registry, launcher, ESCALATED_AT)
    assert lines == ["agentic: poll: nothing to do this round"]
    assert launcher.spawned == []


def test_a_blocker_whose_issue_state_raises_does_not_launch(tmp_path):
    """Tech Lead's blocking finding: a `gh` failure reading a blocker's own state (here,
    `ValueError`, the shape `GhTracker._gh` raises it in) counts as an unresolved
    blocker -- "ante la duda, no lanza" -- the same as the git failure above, not an
    exception `run_once` propagates."""
    ports = memory_ports()
    ports.tracker._queue = [5]
    ports.tracker.states[5] = IssueState("OPEN", "", (3,), None)
    ports.tracker.state_errors = {3}
    registry = MemoryRunRegistry()
    launcher = FakeLauncher()
    lines = _round(_cfg(tmp_path), ports, registry, launcher, ESCALATED_AT)
    assert lines == ["agentic: poll: nothing to do this round"]
    assert launcher.spawned == []


def test_empty_native_blockers_fall_back_to_the_body_and_block_on_an_open_one(tmp_path):
    """GH-142 (apostrophe #8): native blockers answer `()` -- GitHub's own shape for
    "no native dependency" -- so the body's own `Blocked by: #7` line is read, and #7
    is still OPEN: the candidate must not launch."""
    ports = memory_ports()
    ports.tracker._queue = [5]
    ports.tracker.states[5] = IssueState("OPEN", "", (), None)
    ports.tracker.states[7] = IssueState("OPEN", "", (), None)
    _seed_body(ports, 5, "Blocked by: #7")
    registry = MemoryRunRegistry()
    launcher = FakeLauncher()
    lines = _round(_cfg(tmp_path), ports, registry, launcher, ESCALATED_AT)
    assert lines == ["agentic: poll: nothing to do this round"]
    assert launcher.spawned == []


def test_empty_native_blockers_with_no_body_line_launches(tmp_path):
    """The other side of the same fallback: native blockers are `()` and the body
    carries no `Blocked by:` line at all, so there is nothing to block on."""
    ports = memory_ports()
    ports.tracker._queue = [5]
    ports.tracker.states[5] = IssueState("OPEN", "", (), None)
    _seed_body(ports, 5)
    registry = MemoryRunRegistry()
    launcher = FakeLauncher()
    lines = _round(_cfg(tmp_path), ports, registry, launcher, ESCALATED_AT)
    assert lines == ["agentic: poll: launch #5 -> pid 4242"]


@pytest.mark.anyio
async def test_the_bodies_of_three_independent_parts_leave_nothing_to_wait_for(tmp_path):
    """GH-841: the parts of a split with no edge carry no `Blocked by:` line, so the poller
    reads no blocker and no unknown for any of them (the launch rules are untouched)."""
    parts = [
        {"title": f"Part {n}", "body": f"Do {n}.", "depends_on": [], "depends_on_reasons": []}
        for n in (1, 2, 3)
    ]
    opened = memory_ports()
    state = {"id": "GH-53", "title": "t", "description": "d", "status": "planned", "parts": parts}
    await split(state, _cfg(tmp_path), opened)

    ports = memory_ports()
    for number, (_, body) in enumerate(opened.tracker.opened_issues, 5):
        ports.tracker.states[number] = IssueState("OPEN", "", (), None)
        _seed_body(ports, number, body)
        report = poll._blocked(_cfg(tmp_path), ports, number, lambda: Upstream("HEAD", None, None))
        assert report == rules.BlockerReport()
        assert not report.open and not report.unknown


def test_non_empty_native_blockers_win_over_a_contradicting_body(tmp_path):
    """Non-empty native blockers never read the body at all (the plan's own
    invariant): #3 is `NOT_PLANNED` (resolved) and the body's own `Blocked by: #9`
    line would block if read, but it never is -- the candidate launches."""
    ports = memory_ports()
    ports.tracker._queue = [5]
    ports.tracker.states[5] = IssueState("OPEN", "", (3,), None)
    ports.tracker.states[3] = IssueState("CLOSED", "NOT_PLANNED", None, None)
    ports.tracker.states[9] = IssueState("OPEN", "", (), None)
    _seed_body(ports, 5, "Blocked by: #9")
    registry = MemoryRunRegistry()
    launcher = FakeLauncher()
    lines = _round(_cfg(tmp_path), ports, registry, launcher, ESCALATED_AT)
    assert lines == ["agentic: poll: launch #5 -> pid 4242"]


def test_an_unreadable_body_does_not_launch_and_records_no_attempt(tmp_path):
    """GH-142: native blockers are `()`, so the body is read -- and this candidate's
    body cannot be read at all (`MemoryInbox.task_errors`, the same declared-failure
    pattern `MemoryTracker.state_errors` already uses). `_blocked` treats the
    `ValueError` as blocked, "ante la duda, no lanza", and nothing is recorded in
    `launch_attempts` for a candidate that never actually launched."""
    ports = memory_ports(inbox=MemoryInbox(task_errors={5}))
    ports.tracker._queue = [5]
    ports.tracker.states[5] = IssueState("OPEN", "", (), None)
    registry = MemoryRunRegistry()
    launcher = FakeLauncher()
    lines = _round(_cfg(tmp_path), ports, registry, launcher, ESCALATED_AT)
    assert lines == ["agentic: poll: nothing to do this round"]
    assert launcher.spawned == []
    assert registry.attempts == {}


def test_nothing_launches_when_the_machine_wide_cap_is_full(tmp_path):
    ports = memory_ports()
    ports.tracker._queue = [5]
    ports.tracker.states[5] = IssueState("OPEN", "", (), None)
    _seed_body(ports, 5)
    registry = MemoryRunRegistry(
        entries=[RunRegistration(pid=1, host="h", product="other-product", task_id="GH-1")]
    )
    launcher = FakeLauncher()
    lines = _round(_cfg(tmp_path, max_concurrent_runs=1), ports, registry, launcher, ESCALATED_AT)
    assert lines == ["agentic: poll: launch #5 waiting (no_slot)"]
    assert launcher.spawned == []


def test_the_same_candidate_launches_once_the_cap_has_a_free_slot(tmp_path):
    """The cap test's own twin: the same unblocked candidate (empty native blockers,
    a body with no `Blocked by:` line), with an empty registry instead of a full one,
    does launch -- so the cap test above is proven to fail for the cap, not because
    GH-142's own fallback silently swallowed the candidate."""
    ports = memory_ports()
    ports.tracker._queue = [5]
    ports.tracker.states[5] = IssueState("OPEN", "", (), None)
    _seed_body(ports, 5)
    registry = MemoryRunRegistry()
    launcher = FakeLauncher()
    lines = _round(_cfg(tmp_path, max_concurrent_runs=1), ports, registry, launcher, ESCALATED_AT)
    assert lines == ["agentic: poll: launch #5 -> pid 4242"]


def test_a_merged_pull_request_is_closed_only_once(tmp_path):
    merged = PullRequest(
        state="MERGED",
        created_at="2026-10-01T00:00:00Z",
        merged_at="2026-10-02T00:00:00Z",
        commits=(),
        merge_commit="c0ffee",
    )
    tracker = _TrackerWithPullRequest({"https://github.com/o/r/pull/7": merged})
    ports = memory_ports(tracker=tracker)
    ports.workspace.upstream_answer = Upstream("HEAD", None, None)
    ports.documents.save({"id": "GH-3", "pull_request": "https://github.com/o/r/pull/7"})
    registry = MemoryRunRegistry()
    launcher = FakeLauncher()
    cfg = _cfg(tmp_path)

    lines = _round(cfg, ports, registry, launcher, ESCALATED_AT)
    assert lines == ["agentic: poll: close #3 -> pid 4242"]
    assert launcher.spawned == [
        ["agentic", "close", "--issue", "3", "--product-dir", str(tmp_path)]
    ]

    # A second round, the document still unchanged (no real `close` child ran): since
    # this fake never flips `closed_at`, the real guarantee -- one close per merge -- is
    # the document's own `closed_at` once `close` runs, not this fixture's business to
    # simulate; what this file proves is that `gather_closes` reads the document, not
    # the pull request's state alone, and a document already carrying `closed_at` drops
    # out. Simulate that here directly.
    ports.documents.record_closure("GH-3", {"closed_at": "2026-10-02T00:05:00Z"})
    lines = _round(cfg, ports, registry, launcher, ESCALATED_AT)
    assert lines == ["agentic: poll: nothing to do this round"]
    assert len(launcher.spawned) == 1


def test_a_human_comment_after_the_last_system_comment_blocks_auto_resume(tmp_path):
    """Human decision 1 (issue #137): a comment that is not the system's own, posted
    after the system's last one, means a person is talking -- the poller leaves the
    task to the human, however long it has already waited."""
    ports = memory_ports()
    ports.documents.save(
        _paused(
            "GH-19",
            "Developer failed 2 times: API Error: 429",
            [
                {"kind": "failure", "value": "account_limit", "section": "Developer"},
                {"kind": "failure", "value": "account_limit", "section": "Developer"},
                {"kind": "escalation", "value": "failure"},
            ],
        )
    )
    ports.tracker.timestamped["GH-19"] = [
        IssueComment(
            body="Escalated: Developer failed 2 times: API Error: 429",
            created_at="2026-10-02T19:30:00Z",
        ),
        IssueComment(body="hold off, I'm looking into it", created_at="2026-10-02T19:35:00Z"),
    ]
    registry = MemoryRunRegistry()
    launcher = FakeLauncher()
    well_past = ESCALATED_AT + timedelta(days=1)
    assert _round(_cfg(tmp_path), ports, registry, launcher, well_past) == [
        "agentic: poll: nothing to do this round"
    ]
    assert launcher.spawned == []
    assert ports.tracker.comments == []  # never posted Auto-resumed: either


def test_a_human_comment_before_the_last_auto_resumed_still_resumes(tmp_path):
    """The flip side: a human spoke, but the system (a previous `Auto-resumed:`) spoke
    again after -- the human's own comment is not the *last* one, so this is not the
    shape Human decision 1 names."""
    ports = memory_ports()
    ports.documents.save(
        _paused(
            "GH-19",
            "Developer failed 2 times: API Error: 429",
            [
                {"kind": "failure", "value": "account_limit", "section": "Developer"},
                {"kind": "failure", "value": "account_limit", "section": "Developer"},
                {"kind": "escalation", "value": "failure"},
            ],
        )
    )
    ports.tracker.timestamped["GH-19"] = [
        IssueComment(
            body="Escalated: Developer failed 2 times: API Error: 429",
            created_at="2026-10-02T19:30:00Z",
        ),
        IssueComment(body="try again please", created_at="2026-10-02T19:40:00Z"),
        IssueComment(body="Auto-resumed: account limit", created_at="2026-10-02T19:45:00Z"),
    ]
    registry = MemoryRunRegistry()
    launcher = FakeLauncher()
    due = datetime(2026, 10, 2, 20, 10, tzinfo=UTC)  # 30 min after the 2nd auto-resume's own slot
    lines = _round(_cfg(tmp_path), ports, registry, launcher, due)
    assert lines == ["agentic: poll: resume #19 -> pid 4242"]


def test_the_wait_for_registration_gives_up_after_its_own_timeout_without_hanging(tmp_path):
    """Rejected input for Human decision 2: a child that never registers must not hang
    the round forever -- the wait gives up once `REGISTER_WAIT_S` of (faked) sleeping
    has passed, and the round still finishes."""
    ports = memory_ports()
    ports.tracker._queue = [5]
    ports.tracker.states[5] = IssueState("OPEN", "", (), None)
    _seed_body(ports, 5)
    registry = MemoryRunRegistry()
    launcher = FakeLauncher()
    slept: list[float] = []

    def counting_sleep(seconds: float) -> None:
        slept.append(seconds)

    lines = poll.run_once(
        _cfg(tmp_path),
        ports,
        registry,
        launcher,
        ESCALATED_AT,
        "agentic",
        sleep=counting_sleep,
        lock=_Locks(),
        current_boot=None,
    )
    assert lines == ["agentic: poll: launch #5 -> pid 4242"]
    assert sum(slept) == poll.REGISTER_WAIT_S  # it gave up, never registering
    assert registry.live() == []  # still nothing registered: the fake never adds one


def test_a_child_that_registers_while_waited_for_occupies_the_next_rounds_slot(tmp_path):
    """Human decision 2, the positive case: once the spawned child shows up in
    `registry.live()` (simulated here as a side effect of the injected `sleep`, as a
    slow-starting real child would), the very next round -- with the cap at 1 --
    neither launches nor resumes anything more."""
    ports = memory_ports()
    ports.tracker._queue = [5]
    ports.tracker.states[5] = IssueState("OPEN", "", (), None)
    _seed_body(ports, 5)
    registry = MemoryRunRegistry()
    launcher = FakeLauncher()
    registered = False

    def slow_register(seconds: float) -> None:
        nonlocal registered
        if not registered:
            registry.entries.append(
                RunRegistration(pid=4242, host="h", product="product", task_id="GH-5")
            )
            registered = True

    cfg = _cfg(tmp_path, max_concurrent_runs=1)
    first = poll.run_once(
        cfg,
        ports,
        registry,
        launcher,
        ESCALATED_AT,
        "agentic",
        sleep=slow_register,
        lock=_Locks(),
        current_boot=None,
    )
    assert first == ["agentic: poll: launch #5 -> pid 4242"]
    assert registered  # the wait polled until it showed up, not the full 60 s

    second = poll.run_once(
        cfg,
        ports,
        registry,
        launcher,
        ESCALATED_AT,
        "agentic",
        sleep=slow_register,
        lock=_Locks(),
        current_boot=None,
    )
    assert second == ["agentic: poll: launch #5 waiting (schedule)"]
    assert len(launcher.spawned) == 1  # the second round launched nothing more


def _merged_pr(number: int) -> PullRequest:
    return PullRequest(
        state="MERGED",
        created_at="2026-10-01T00:00:00Z",
        merged_at="2026-10-02T00:00:00Z",
        commits=(),
        merge_commit=f"c0ffee{number}",
    )


def test_a_spawn_failure_does_not_stop_the_rounds_other_actions(tmp_path):
    """Acceptance (a): a `Launcher` that raises `FileNotFoundError` on action 1 of 3
    still runs actions 2 and 3, and action 1's own line says `not launched`."""
    prs = {f"https://github.com/o/r/pull/{n}": _merged_pr(n) for n in (7, 8, 9)}
    tracker = _TrackerWithPullRequest(prs)
    ports = memory_ports(tracker=tracker)
    ports.workspace.upstream_answer = Upstream("HEAD", None, None)
    for issue, pr in zip((3, 4, 5), (7, 8, 9), strict=True):
        ports.documents.save(
            {"id": f"GH-{issue}", "pull_request": f"https://github.com/o/r/pull/{pr}"}
        )
    registry = MemoryRunRegistry()
    launcher = FakeLauncher(fails={0})
    lines = _round(_cfg(tmp_path), ports, registry, launcher, ESCALATED_AT)
    assert lines[0].startswith("agentic: poll: close #3 -> not launched: ")
    assert lines[1] == "agentic: poll: close #4 -> pid 4242"
    assert lines[2] == "agentic: poll: close #5 -> pid 4242"
    assert launcher.spawned == [
        ["agentic", "close", "--issue", "4", "--product-dir", str(tmp_path)],
        ["agentic", "close", "--issue", "5", "--product-dir", str(tmp_path)],
    ]


def test_a_resume_whose_spawn_fails_posts_no_comment_and_never_waits(tmp_path):
    """Acceptance (b): the comment order is inverted from a plain `pid N` resume --
    `AUTO_RESUMED` only goes up once the spawn itself returned a pid, so a failed spawn
    leaves no comment and never awaits registration (a wait that would only ever time
    out, since nothing was launched to register)."""
    ports = memory_ports()
    ports.documents.save(
        _paused(
            "GH-19",
            "Developer failed 2 times: API Error: 429",
            [
                {"kind": "failure", "value": "account_limit", "section": "Developer"},
                {"kind": "failure", "value": "account_limit", "section": "Developer"},
                {"kind": "escalation", "value": "failure"},
            ],
        )
    )
    ports.tracker.timestamped["GH-19"] = [
        IssueComment(
            body="Escalated: Developer failed 2 times: API Error: 429",
            created_at="2026-10-02T19:30:00Z",
        )
    ]
    registry = MemoryRunRegistry()
    launcher = FakeLauncher(fails={0})
    slept: list[float] = []
    due = ESCALATED_AT + timedelta(minutes=16)
    lines = poll.run_once(
        _cfg(tmp_path),
        ports,
        registry,
        launcher,
        due,
        "agentic",
        sleep=slept.append,
        lock=_Locks(),
        current_boot=None,
    )
    assert len(lines) == 1
    assert lines[0].startswith("agentic: poll: resume #19 -> not launched (not counted): ")
    assert ports.tracker.comments == []  # never posted Auto-resumed:
    assert slept == []  # never awaited registration


def test_a_launch_whose_spawn_fails_still_counts_its_own_attempt(tmp_path):
    """Acceptance (c), first attempt: `record_launch` ran before the failed spawn, so
    the failure still spends an attempt against the issue's own calendar, and the line
    names it -- `attempt 1 of 6`, with the schedule not yet spent."""
    ports = memory_ports()
    ports.tracker._queue = [5]
    ports.tracker.states[5] = IssueState("OPEN", "", (), None)
    _seed_body(ports, 5)
    registry = MemoryRunRegistry()
    launcher = FakeLauncher(fails={0})
    lines = _round(_cfg(tmp_path), ports, registry, launcher, ESCALATED_AT)
    assert len(lines) == 1
    assert lines[0].startswith("agentic: poll: launch #5 -> not launched (attempt 1 of 6): ")
    assert "calendar spent" not in lines[0]
    assert registry.attempts[("product", 5)].prior == 1


def test_a_launch_whose_spawn_fails_on_the_last_attempt_says_the_calendar_is_spent(tmp_path):
    """Acceptance (c), last attempt: with 5 prior attempts already on record, this
    failure is the 6th and last the schedule (`LAUNCH_SCHEDULE`, length 6) allows
    -- the line says so, for a human to notice."""
    ports = memory_ports()
    ports.tracker._queue = [5]
    ports.tracker.states[5] = IssueState("OPEN", "", (), None)
    _seed_body(ports, 5)
    registry = MemoryRunRegistry()
    registry.attempts[("product", 5)] = LaunchAttempt(
        since=ESCALATED_AT - timedelta(minutes=121), prior=5
    )
    launcher = FakeLauncher(fails={0})
    lines = _round(_cfg(tmp_path), ports, registry, launcher, ESCALATED_AT)
    assert len(lines) == 1
    assert lines[0].startswith("agentic: poll: launch #5 -> not launched (attempt 6 of 6)")
    assert "; calendar spent, needs a human: " in lines[0]
    assert registry.attempts[("product", 5)].prior == 6


def test_every_launched_action_uses_the_argv0_passed_in(tmp_path):
    """Acceptance (d): every spawned child's own argv starts with the `argv0` this
    call passed explicitly -- never a literal `"agentic"` `poll.py` picked on its own,
    which is the whole point of this issue's fix."""
    ports = memory_ports()
    ports.tracker._queue = [5]
    ports.tracker.states[5] = IssueState("OPEN", "", (), None)
    _seed_body(ports, 5)
    registry = MemoryRunRegistry()
    launcher = FakeLauncher()
    lines = poll.run_once(
        _cfg(tmp_path),
        ports,
        registry,
        launcher,
        ESCALATED_AT,
        "/venv/bin/agentic",
        sleep=_no_sleep,
        lock=_Locks(),
        current_boot=None,
    )
    assert lines == ["agentic: poll: launch #5 -> pid 4242"]
    assert launcher.spawned[0][0] == "/venv/bin/agentic"


# ---- `agentic reflect --all` (ADR-0043) ---------------------------------------------------


def _reflect_ports(tmp_path, started_at: str, closed: bool):
    from agentic.core.process.domain import playbook_candidates as pc

    ports = memory_ports()
    if started_at:
        ports.workspace.files[("HEAD", pc.LEDGER_FILE)] = pc.render_ledger(
            pc.Ledger(started_at=started_at)
        )
    if closed:
        ports.documents.save({"id": "GH-9", "title": "t", "description": "d"})
        ports.documents.record_closure(
            "GH-9", {"closed_at": "2026-10-06T09:00:00.000+00:00", "delivery_outcome": "merged"}
        )
    return ports


def test_the_poller_launches_reflect_only_when_a_kept_closed_task_awaits(tmp_path):
    ports = _reflect_ports(tmp_path, "2026-10-05T00:00:00+00:00", closed=True)
    launcher = FakeLauncher()
    lines = _round(_cfg(tmp_path), ports, MemoryRunRegistry(), launcher, ESCALATED_AT)
    assert launcher.spawned == [["agentic", "reflect", "--all", "--product-dir", str(tmp_path)]]
    assert lines == ["agentic: poll: reflect 1 task(s) -> pid 4242"]


def test_the_poller_launches_reflect_for_a_product_with_no_ledger_and_a_closed_task(tmp_path):
    """The first pass starts without a person (ADR-0056 addendum): no clock yet is not
    nothing to do when a delivery already landed."""
    ports = _reflect_ports(tmp_path, "", closed=True)
    launcher = FakeLauncher()
    lines = _round(_cfg(tmp_path), ports, MemoryRunRegistry(), launcher, ESCALATED_AT)
    assert launcher.spawned == [["agentic", "reflect", "--all", "--product-dir", str(tmp_path)]]
    assert lines == ["agentic: poll: reflect 1 task(s) -> pid 4242"]


def test_the_poller_does_not_launch_reflect_with_nothing_eligible(tmp_path):
    # A closed task before the clock, and no closed task at all: never a launch.
    for started_at, closed in (("2026-10-07T00:00:00+00:00", True), ("x", False), ("", False)):
        ports = _reflect_ports(tmp_path, started_at, closed)
        launcher = FakeLauncher()
        lines = _round(_cfg(tmp_path), ports, MemoryRunRegistry(), launcher, ESCALATED_AT)
        assert launcher.spawned == []
        assert lines == ["agentic: poll: nothing to do this round"]


@pytest.mark.parametrize(
    ("fails", "outcome"),
    [
        (None, "pid 4242"),
        ({0}, "not launched: [Errno 2] No such file or directory"),
    ],
)
def test_a_malformed_pull_request_listing_never_fails_the_poll_round(
    tmp_path, monkeypatch, fails, outcome
):
    """Unreadable pending is not "nothing to do": the child is launched to read again and
    say why, and the line names the error's class, never its message."""
    from agentic.core.process.application import reflect_run

    def malformed(cfg, ports):
        raise KeyError("mergeCommit")

    monkeypatch.setattr(reflect_run, "pending", malformed)
    ports = _reflect_ports(tmp_path, "2026-10-05T00:00:00+00:00", closed=True)
    launcher = FakeLauncher(fails=fails)
    lines = _round(_cfg(tmp_path), ports, MemoryRunRegistry(), launcher, ESCALATED_AT)
    argv = ["agentic", "reflect", "--all", "--product-dir", str(tmp_path)]
    assert launcher.spawned == ([] if fails else [argv])
    assert lines == [
        f"agentic: poll: reflect (pending tasks could not be read: KeyError) -> {outcome}"
    ]


def _two_candidates_with_merged_blockers(ports) -> None:
    ports.tracker._queue = [5, 6]
    ports.tracker.states[5] = IssueState("OPEN", "", (3,), None)
    ports.tracker.states[6] = IssueState("OPEN", "", (4,), None)
    ports.tracker.states[3] = IssueState("CLOSED", "COMPLETED", None, "aaa111")
    ports.tracker.states[4] = IssueState("CLOSED", "COMPLETED", None, "bbb222")


def test_an_empty_queue_never_asks_for_the_upstream(tmp_path):
    ports = memory_ports()
    _round(_cfg(tmp_path), ports, MemoryRunRegistry(), FakeLauncher(), ESCALATED_AT)
    assert ports.workspace.upstream_calls == 0


def test_candidates_with_no_blockers_never_ask_for_the_upstream(tmp_path):
    ports = memory_ports()
    ports.tracker._queue = [5, 6]
    for number in (5, 6):
        ports.tracker.states[number] = IssueState("OPEN", "", (), None)
        _seed_body(ports, number)
    _round(_cfg(tmp_path), ports, MemoryRunRegistry(), FakeLauncher(), ESCALATED_AT)
    assert ports.workspace.upstream_calls == 0


def test_two_candidates_with_merged_blockers_fetch_once_and_judge_against_that_tip(tmp_path):
    ports = memory_ports()
    _two_candidates_with_merged_blockers(ports)
    ports.workspace.upstream_answer = Upstream("origin/master", "f00dcafe", None)
    ports.workspace.ancestors = {"aaa111", "bbb222"}
    _round(_cfg(tmp_path), ports, MemoryRunRegistry(), FakeLauncher(), ESCALATED_AT)
    assert ports.workspace.upstream_calls == 1
    assert [ref for _, _, ref in ports.workspace.ancestor_checks] == ["f00dcafe", "f00dcafe"]


def test_an_upstream_with_no_sha_judges_against_head_and_keeps_both_blocked(tmp_path):
    ports = memory_ports()
    _two_candidates_with_merged_blockers(ports)
    ports.workspace.upstream_answer = Upstream("HEAD", None, "HEAD is unborn")
    registry = MemoryRunRegistry()
    launcher = FakeLauncher()
    lines = _round(_cfg(tmp_path), ports, registry, launcher, ESCALATED_AT)
    assert ports.workspace.upstream_calls == 1
    assert {ref for _, _, ref in ports.workspace.ancestor_checks} == {"HEAD"}
    assert launcher.spawned == []
    assert lines == [
        "agentic: poll: upstream: HEAD is unborn",
        "agentic: poll: nothing to do this round",
    ]


def test_the_upstream_note_is_one_line_of_the_round_however_many_blockers_judged(tmp_path):
    ports = memory_ports()
    _two_candidates_with_merged_blockers(ports)
    ports.workspace.upstream_answer = Upstream("origin/master", "f00dcafe", "fetch failed")
    ports.workspace.ancestors = {"aaa111", "bbb222"}
    lines = _round(_cfg(tmp_path), ports, MemoryRunRegistry(), FakeLauncher(), ESCALATED_AT)
    assert lines.count("agentic: poll: upstream: fetch failed") == 1


# GH-172: an account-limit pause is retaken on a flat 15-minute calendar counted per
# account window, and an interview keeps its ceiling for retakes that ran a round.


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _run_time(moment: datetime) -> str:
    return moment.isoformat(timespec="milliseconds")


def _chase_comments(
    probes: int, first: datetime = ESCALATED_AT, period_min: int = 16
) -> list[IssueComment]:
    """One `Escalated:`, then `probes` pairs of `Auto-resumed:` + `Escalated:`, a
    `period_min` apart: the shape a chase that kept hitting the same 429 leaves."""
    comments = [IssueComment(body="Escalated: cut", created_at=_stamp(first))]
    for k in range(1, probes + 1):
        at = first + timedelta(minutes=period_min * k)
        comments.append(IssueComment(body="Auto-resumed: account limit", created_at=_stamp(at)))
        comments.append(
            IssueComment(body="Escalated: cut", created_at=_stamp(at + timedelta(minutes=1)))
        )
    return comments


def _account_limit_ports(section: str, comments: list[IssueComment], runs: list[dict]):
    ports = memory_ports()
    ports.documents.save(
        _paused(
            "GH-19",
            "Developer failed 2 times: API Error: 429",
            [
                {"kind": "failure", "value": "account_limit", "section": section},
                {"kind": "escalation", "value": "failure"},
            ],
            runs=runs,
        )
    )
    ports.tracker.timestamped["GH-19"] = comments
    return ports


def _retaken(ports, now: datetime, tmp_path) -> bool:
    launcher = FakeLauncher()
    lines = _round(_cfg(tmp_path), ports, MemoryRunRegistry(), launcher, now)
    return lines == ["agentic: poll: resume #19 -> pid 4242"]


def test_an_account_limit_pause_gets_a_fresh_window_once_a_run_delivered_after_its_probes(
    tmp_path,
):
    comments = _chase_comments(probes=24)
    last_probe = ESCALATED_AT + timedelta(minutes=16 * 24)
    now = last_probe + timedelta(minutes=1 + 16)
    delivered = [
        {
            "role": "Developer",
            "section": "Developer",
            "started_at": _run_time(last_probe + timedelta(seconds=10)),
            "ended_at": _run_time(last_probe + timedelta(seconds=40)),
        }
    ]
    # Rejected input: with no delivered run the same 24 probes are one window, spent.
    spent = _account_limit_ports("Developer", comments, runs=[])
    assert not _retaken(spent, now, tmp_path)
    # A delivered run after the last probe: the next 429 is a new window, retaken 15
    # minutes after its own `Escalated:` though earlier probes exist.
    fresh = _account_limit_ports("Developer", comments, runs=delivered)
    assert not _retaken(fresh, last_probe + timedelta(minutes=1 + 14), tmp_path)
    assert _retaken(fresh, now, tmp_path)


def test_an_account_limit_pause_whose_run_ends_are_unreadable_counts_the_whole_chase(tmp_path):
    comments = _chase_comments(probes=24)
    now = ESCALATED_AT + timedelta(minutes=16 * 24 + 1 + 16)
    runs = [{"role": "Developer", "section": "Developer", "ended_at": "not a time"}]
    assert not _retaken(_account_limit_ports("Developer", comments, runs), now, tmp_path)


def _delivered_at(moment: datetime) -> list[dict]:
    return [
        {
            "role": "Developer",
            "section": "Developer",
            "started_at": _run_time(moment),
            "ended_at": _run_time(moment + timedelta(seconds=30)),
        }
    ]


def test_past_the_chase_max_an_account_limit_pause_is_retaken_hourly_not_left_to_a_human(tmp_path):
    # GH-239 edits the case that asserted the chase backstop handed the pause to a human.
    # A cheap role keeps delivering (a fresh window each time) while another keeps
    # hitting a 429: the whole-chase count, which a delivered run never resets, moves the
    # pause from the 15-minute calendar to the hourly one.
    last_probe_at = ESCALATED_AT + timedelta(minutes=16 * 96)
    escalated_at = last_probe_at + timedelta(minutes=1)
    over = _account_limit_ports(
        "Developer", _chase_comments(probes=96), _delivered_at(last_probe_at)
    )
    assert not _retaken(over, escalated_at + timedelta(minutes=59), tmp_path)
    assert _retaken(over, escalated_at + timedelta(minutes=61), tmp_path)
    under_at = ESCALATED_AT + timedelta(minutes=16 * 95)
    under = _account_limit_ports("Developer", _chase_comments(probes=95), _delivered_at(under_at))
    assert _retaken(under, under_at + timedelta(minutes=1 + 16), tmp_path)
    # Rejected input: the same 96 probes of an upstream pause never get the hourly slot.
    assert not _retaken(
        _upstream_ports(_chase_comments(probes=96)), escalated_at + timedelta(minutes=61), tmp_path
    )


def _upstream_ports(comments: list[IssueComment]):
    ports = memory_ports()
    ports.documents.save(
        _paused(
            "GH-19",
            "Developer failed 2 times: 503",
            [
                {"kind": "failure", "value": "upstream", "section": "Developer"},
                {"kind": "escalation", "value": "failure"},
            ],
        )
    )
    ports.tracker.timestamped["GH-19"] = comments
    return ports


def test_the_persisted_escalation_labels_only_when_the_predicate_says(tmp_path, monkeypatch):
    probes = 96 + 168
    comments = _chase_comments(probes=probes, period_min=60)
    now = ESCALATED_AT + timedelta(minutes=60 * probes + 90)
    asked: list[dict] = []

    def not_a_human(state):
        asked.append(dict(state))
        return False

    monkeypatch.setattr(rules, "needs_a_human", not_a_human)
    ports = _account_limit_ports("Developer", comments, runs=[])
    _round(_cfg(tmp_path), ports, MemoryRunRegistry(), FakeLauncher(), now)
    assert asked and asked[0]["escalated"] == rules.ACCOUNT_LIMIT_PERSISTED
    assert ports.tracker.labels == []
    assert len(ports.tracker.comments) == 1  # the escalation is still told (the label is not)


def test_a_spent_hourly_week_escalates_the_pause_as_a_failure_once(tmp_path):
    probes = 96 + 168
    comments = _chase_comments(probes=probes, period_min=60)
    now = ESCALATED_AT + timedelta(minutes=60 * probes + 90)
    ports = _account_limit_ports("Developer", comments, runs=[])
    lines = _round(_cfg(tmp_path), ports, MemoryRunRegistry(), FakeLauncher(), now)
    assert lines == ["agentic: poll: #19 account limit persisted 7 days -> left to the human"]
    saved = ports.documents.load("GH-19")
    assert saved["escalated"] == "account limit persisted 7 days"
    assert saved["escalation_class"] == "failure"
    assert unstamped(saved["pause_log"][-2:]) == [
        {"kind": "failure", "value": "other", "section": ""},
        {"kind": "escalation", "value": "failure"},
    ]
    assert ("GH-19", "needs-human") in ports.tracker.labels
    ((_, body),) = ports.tracker.comments
    assert body.startswith("Escalated: account limit persisted 7 days")
    # Written once: the next round finds nothing to retake and nothing to say.
    again = _round(
        _cfg(tmp_path), ports, MemoryRunRegistry(), FakeLauncher(), now + timedelta(hours=2)
    )
    assert again == ["agentic: poll: nothing to do this round"]
    assert len(ports.tracker.comments) == 1


def test_a_hundred_and_sixty_seven_hourly_probes_still_retake(tmp_path):
    probes = 96 + 167
    comments = _chase_comments(probes=probes, period_min=60)
    now = ESCALATED_AT + timedelta(minutes=60 * probes + 1 + 61)
    assert _retaken(_account_limit_ports("Developer", comments, runs=[]), now, tmp_path)


def test_an_account_limit_interview_pause_with_a_productive_retake_goes_to_a_human(tmp_path):
    section = INTERVIEW_SOLUTION.section
    comments = _chase_comments(probes=1)
    probe = ESCALATED_AT + timedelta(minutes=16)
    now = probe + timedelta(minutes=1 + 16)
    round_run = {
        "role": INTERVIEW_SOLUTION.interviewer.name,
        "section": section,
        "started_at": _run_time(probe + timedelta(seconds=20)),
        "ended_at": _run_time(probe + timedelta(minutes=5)),
    }
    # The retake ran an interview round: the ceiling is spent, nobody retakes it.
    productive = _account_limit_ports(section, comments, [round_run])
    assert not _retaken(productive, now, tmp_path)
    # Control: the retake's 429 arrived on turn 1 and ran no round, so the ceiling
    # still stands and the next slot is retaken.
    unproductive = _account_limit_ports(section, comments, [])
    assert _retaken(unproductive, now, tmp_path)
    # Fail closed: a round whose start is unreadable counts as spent.
    unreadable = _account_limit_ports(section, comments, [{**round_run, "started_at": "?"}])
    assert not _retaken(unreadable, now, tmp_path)


def test_an_upstream_interview_pause_keeps_its_single_retake_and_never_reads_the_runs(tmp_path):
    section = INTERVIEW_SOLUTION.section
    malformed = [
        {
            "role": INTERVIEW_SOLUTION.interviewer.name,
            "section": section,
            "started_at": "garbage",
            "ended_at": "garbage",
        }
    ]

    def _ports(comments: list[IssueComment]):
        ports = memory_ports()
        ports.documents.save(
            _paused(
                "GH-19",
                "Tech Lead failed 2 times: 503",
                [
                    {"kind": "failure", "value": "upstream", "section": section},
                    {"kind": "escalation", "value": "failure"},
                ],
                runs=malformed,
            )
        )
        ports.tracker.timestamped["GH-19"] = comments
        return ports

    assert _retaken(
        _ports(_chase_comments(probes=0)), ESCALATED_AT + timedelta(minutes=16), tmp_path
    )
    after_one = _chase_comments(probes=1)
    now = ESCALATED_AT + timedelta(days=1)
    assert not _retaken(_ports(after_one), now, tmp_path)


# --- GH-176: a run a reboot interrupted is retaken -----------------------------------


def _dead_lock(task_id: str, boot_id: str | None = "boot-old", **more) -> dict[str, LockRecord]:
    return {task_id: LockRecord(777, "h", "2026-10-05T08:00:00Z", "agentic run", boot_id, **more)}


def _open_task(ports, task_id: str = "GH-30", status: str = "developing", **more) -> None:
    ports.documents.save({"id": task_id, "status": status, **more})
    # Every retake shape needs the issue in the tray (GH-466): open, with the `agentic` label.
    ports.tracker._queue = [*ports.tracker._queue, int(task_id.removeprefix("GH-"))]


def test_gather_retakes_retakes_a_run_whose_lock_is_from_a_previous_boot():
    ports = memory_ports()
    _open_task(ports)
    locks = _Locks(_dead_lock("GH-30"))
    assert poll.gather_retakes(ports, locks, "boot-now") == ([30], [])
    assert locks.reads == ["GH-30"]  # read, never acquired: `_Locks.acquire` raises


def test_gather_retakes_retakes_a_same_boot_death_like_a_crash():
    ports = memory_ports()
    _open_task(ports)
    locks = _Locks(_dead_lock("GH-30", boot_id="boot-now"))
    assert poll.gather_retakes(ports, locks, "boot-now") == ([30], [])


def test_gather_retakes_says_stopped_at_shutdown_for_a_marked_record_the_rule_cannot_read():
    ports = memory_ports()
    ports.documents.save({"id": "GH-30"})  # no `status`: the human's
    ports.tracker._queue = [30]
    locks = _Locks(_dead_lock("GH-30", boot_id="boot-now", stopped_at_shutdown=True))
    _, lines = poll.gather_retakes(ports, locks, "boot-now")
    assert "#30 stopped at shutdown (lock pid 777" in lines[0]


def test_gather_retakes_retakes_a_dead_record_without_a_boot_id():
    ports = memory_ports()
    _open_task(ports)
    retakes, lines = poll.gather_retakes(ports, _Locks(_dead_lock("GH-30", boot_id=None)), "b")
    assert retakes == [30] and lines == []


def test_gather_retakes_leaves_a_live_lock_alone_and_says_nothing():
    ports = memory_ports()
    _open_task(ports)
    locks = _Locks(_dead_lock("GH-30"), alive={"GH-30"})
    assert poll.gather_retakes(ports, locks, "boot-now") == ([], [])


def test_gather_retakes_leaves_a_task_out_of_the_tray_alone():
    ports = memory_ports()
    _open_task(ports)
    ports.tracker._queue = []  # the label was removed: the hold
    assert poll.gather_retakes(ports, _Locks(_dead_lock("GH-30")), "boot-now") == ([], [])


def test_gather_retakes_skips_closed_escalated_and_delivered_tasks():
    ports = memory_ports()
    _open_task(ports, "GH-31", closed_at="2026-10-05")
    _open_task(ports, "GH-32", escalated="Developer failed")
    _open_task(ports, "GH-33", pull_request="https://x/pull/3")
    _open_task(ports, "GH-34", status="ready_for_review")
    locks = _Locks({t: r for n in (31, 32, 33, 34) for t, r in _dead_lock(f"GH-{n}").items()})
    assert poll.gather_retakes(ports, locks, "boot-now") == ([], [])


def test_gather_retakes_stops_at_the_cap_after_three_retakes_and_says_so():
    ports = memory_ports()
    _open_task(ports)
    retaken = IssueComment(
        body="Retaken after reboot: previous boot", created_at="2026-10-05T09:00:00Z"
    )
    ports.tracker.timestamped["GH-30"] = [
        IssueComment(body="a human decision", created_at="2026-10-05T07:00:00Z"),
        retaken,
        retaken,
    ]
    locks = _Locks(_dead_lock("GH-30"))
    assert poll.gather_retakes(ports, locks, "boot-now") == ([30], [])  # two of three spent
    ports.tracker.timestamped["GH-30"].append(retaken)
    spent: dict[int, poll.RetakesSpent] = {}
    retakes, lines = poll.gather_retakes(ports, locks, "boot-now", spent=spent)
    assert retakes == [] and lines == []  # nothing written, nothing said: `execute` announces
    assert spent[30].shape == "reboot" and spent[30].used == 3 and spent[30].pid == 777


def test_a_human_comment_resets_the_retake_count():
    ports = memory_ports()
    _open_task(ports)
    retaken = IssueComment(
        body="Retaken after reboot: previous boot", created_at="2026-10-05T09:00:00Z"
    )
    ports.tracker.timestamped["GH-30"] = [
        retaken,
        retaken,
        retaken,
        IssueComment(body="try again", created_at="2026-10-05T10:00:00Z"),
    ]
    assert poll.gather_retakes(ports, _Locks(_dead_lock("GH-30")), "boot-now")[0] == [30]


def test_retaken_is_a_system_comment_a_resume_reads_past():
    from agentic.core.process.application import resume

    assert poll.RETAKEN in resume.SYSTEM_COMMENTS


def test_execute_runs_a_retake_as_a_detached_resume_and_never_records_a_launch():
    from agentic.core.process.domain import rules

    ports = memory_ports()
    _open_task(ports)
    registry = MemoryRunRegistry()
    launcher = FakeLauncher()
    lines = poll.execute(
        [rules.PollAction("retake", 30)],
        _cfg("/p"),
        ports,
        registry,
        launcher,
        ESCALATED_AT,
        "agentic",
        register_timeout_s=0.0,
        sleep=_no_sleep,
    )
    assert launcher.spawned == [
        [
            "agentic",
            "resume",
            "--issue",
            "30",
            "--yes",
            "--detach",
            "--by-poller",
            "--product-dir",
            "/p",
        ]
    ]
    assert registry.attempts == {}  # `record_launch` was never called
    assert ports.tracker.comments == [("GH-30", "Retaken after reboot: previous boot")]
    assert lines == [
        "agentic: poll: retake #30 -> pid 4242",
        "agentic: poll: retake #30 -> not registered (retake 1 of 3)",
    ]


def test_a_retake_whose_spawn_fails_posts_no_comment():
    from agentic.core.process.domain import rules

    ports = memory_ports()
    launcher = FakeLauncher(fails={0})
    lines = poll.execute(
        [rules.PollAction("retake", 30)],
        _cfg("/p"),
        ports,
        MemoryRunRegistry(),
        launcher,
        ESCALATED_AT,
        "agentic",
        register_timeout_s=0.0,
        sleep=_no_sleep,
    )
    assert ports.tracker.comments == []
    assert lines[0].startswith("agentic: poll: retake #30 -> not launched")


def test_execute_has_no_catch_all_launch_for_an_unknown_kind():
    """The rejected input: an action kind no branch knows must raise, never launch."""
    import pytest

    from agentic.core.process.domain import rules

    registry = MemoryRunRegistry()
    launcher = FakeLauncher()
    with pytest.raises(AssertionError):
        poll.execute(
            [rules.PollAction("bogus", 30)],  # type: ignore[arg-type]
            _cfg("/p"),
            memory_ports(),
            registry,
            launcher,
            ESCALATED_AT,
            "agentic",
        )
    assert launcher.spawned == [] and registry.attempts == {}


def test_a_round_retakes_before_anything_spawns_from_the_untouched_lock_record():
    ports = memory_ports()
    _open_task(ports)
    locks = _Locks(_dead_lock("GH-30"))
    before = dict(locks.records)
    launcher = FakeLauncher()
    lines = _round(_cfg("/p"), ports, MemoryRunRegistry(), launcher, ESCALATED_AT, lock=locks)
    assert lines[0] == "agentic: poll: retake #30 -> pid 4242"
    assert locks.records == before


def test_retakes_count_against_the_machine_cap():
    ports = memory_ports()
    _open_task(ports, "GH-30")
    _open_task(ports, "GH-31")
    locks = _Locks({**_dead_lock("GH-30"), **_dead_lock("GH-31")})
    registry = MemoryRunRegistry([RunRegistration(pid=1, host="h", product="p", task_id="GH-9")])
    launcher = FakeLauncher()
    lines = _round(
        _cfg("/p", max_concurrent_runs=2), ports, registry, launcher, ESCALATED_AT, lock=locks
    )
    assert [a[3] for a in launcher.spawned] == ["30"]
    assert len(launcher.spawned) == 1  # one slot free: the second retake waits
    assert lines[0] == "agentic: poll: retake #30 -> pid 4242"


def test_a_round_retakes_a_same_boot_death_instead_of_leaving_it_to_the_human():
    ports = memory_ports()
    _open_task(ports)
    locks = _Locks(_dead_lock("GH-30", boot_id="boot-now"))
    launcher = FakeLauncher()
    lines = _round(_cfg("/p"), ports, MemoryRunRegistry(), launcher, ESCALATED_AT, lock=locks)
    assert lines[0] == "agentic: poll: retake #30 -> pid 4242"


def _retaken_comments(count: int) -> list[IssueComment]:
    retaken = IssueComment(
        body="Retaken after reboot: previous boot", created_at="2026-10-01T09:00:00Z"
    )
    human = IssueComment(body="a human decision", created_at="2026-10-01T07:00:00Z")
    return [human, *[retaken] * count]


def test_a_round_leaves_a_run_to_the_human_once_its_three_retakes_are_spent():
    ports = memory_ports()
    _open_task(ports)
    ports.tracker.timestamped["GH-30"] = _retaken_comments(poll.retake_rules.RETAKE_MAX)
    launcher = FakeLauncher()
    lines = _round(
        _cfg("/p"),
        ports,
        MemoryRunRegistry(),
        launcher,
        ESCALATED_AT,
        lock=_Locks(_dead_lock("GH-30")),
    )
    assert launcher.spawned == []
    assert ports.tracker.labels == [("GH-30", "needs-human")]
    [(_, notice)] = ports.tracker.comments
    assert notice.startswith("Retakes spent: crashed: the run died after a reboot (lock pid 777")
    assert "3 of 3 retakes, over " in notice and notice.endswith("`agentic resume --issue 30`.")
    assert lines == [
        "agentic: poll: #30 retake budget spent (crashed: the run died after a reboot; 3 of 3), "
        "left to the human: agentic resume --issue 30"
    ]


def test_a_round_still_retakes_a_run_with_two_of_its_three_retakes_spent():
    ports = memory_ports()
    _open_task(ports)
    ports.tracker.timestamped["GH-30"] = _retaken_comments(2)
    launcher = FakeLauncher()
    lines = _round(
        _cfg("/p"),
        ports,
        MemoryRunRegistry(),
        launcher,
        ESCALATED_AT,
        lock=_Locks(_dead_lock("GH-30")),
    )
    assert lines[0] == "agentic: poll: retake #30 -> pid 4242"
    assert "retake 3 of 3" in lines[1]
    assert len(launcher.spawned) == 1


# -- spend pacing (GH-177) ---------------------------------------------------------------

PACE_NOW = datetime(2026, 10, 6, 12, 0, tzinfo=UTC)


def _spent_run(ended_ago_min: int, cost: float, length_min: int = 60, **more) -> dict:
    end = PACE_NOW - timedelta(minutes=ended_ago_min)
    return {
        "started_at": (end - timedelta(minutes=length_min)).isoformat(),
        "ended_at": end.isoformat(),
        "cost_usd": cost,
        **more,
    }


def _paced_ports(runs: list[dict]):
    """A queue with one launchable issue (#5) and a closed-off task whose `runs` carry
    the spend."""
    ports = memory_ports()
    ports.tracker._queue = [5]
    ports.tracker.states[5] = IssueState("OPEN", "", (), None)
    _seed_body(ports, 5)
    ports.documents.save({"id": "GH-1", "title": "t", "description": "d", "runs": runs})
    return ports


def _one_live() -> list[RunRegistration]:
    return [RunRegistration(pid=1, host="h", product="other-product", task_id="GH-1")]


def test_with_pacing_off_nothing_is_published_or_read_and_the_actions_are_todays(tmp_path):
    ports = _paced_ports([_spent_run(10, 500.0)])
    registry = MemoryRunRegistry(entries=_one_live())
    launcher = FakeLauncher()
    cfg = _cfg(tmp_path, max_concurrent_runs=2)
    lines = _round(cfg, ports, registry, launcher, PACE_NOW)
    assert lines == ["agentic: poll: launch #5 -> pid 4242"]
    assert registry.publish_calls == [] and registry.spend_calls == []


def test_pacing_on_with_spend_over_pace_and_a_live_run_holds_the_launch_back(tmp_path):
    ports = _paced_ports([_spent_run(10, 200.0)])
    registry = MemoryRunRegistry(entries=_one_live())
    launcher = FakeLauncher()
    cfg = _cfg(tmp_path, max_concurrent_runs=2, spend_pacing=True)
    lines = _round(cfg, ports, registry, launcher, PACE_NOW)
    assert lines == ["agentic: poll: launch #5 waiting (pacing)"]
    assert launcher.spawned == []
    assert len(registry.publish_calls) == 1 and len(registry.spend_calls) == 1


def test_pacing_on_with_spend_under_pace_and_a_live_run_launches(tmp_path):
    ports = _paced_ports([_spent_run(10, 5.0)])
    registry = MemoryRunRegistry(entries=_one_live())
    launcher = FakeLauncher()
    cfg = _cfg(tmp_path, max_concurrent_runs=2, spend_pacing=True)
    lines = _round(cfg, ports, registry, launcher, PACE_NOW)
    assert lines == ["agentic: poll: launch #5 -> pid 4242"]


def test_pacing_on_with_an_empty_machine_launches_even_over_pace(tmp_path):
    ports = _paced_ports([_spent_run(10, 500.0)])
    registry = MemoryRunRegistry()
    launcher = FakeLauncher()
    cfg = _cfg(tmp_path, max_concurrent_runs=2, spend_pacing=True)
    lines = _round(cfg, ports, registry, launcher, PACE_NOW)
    assert lines == ["agentic: poll: launch #5 -> pid 4242"]


def test_pacing_publishes_this_products_runs_under_its_own_document_dir_and_name(tmp_path):
    ports = _paced_ports([_spent_run(10, 5.0)])
    ports.stack.declared_product = "apostrophe"
    registry = MemoryRunRegistry()
    cfg = _cfg(tmp_path, max_concurrent_runs=1, spend_pacing=True)
    _round(cfg, ports, registry, FakeLauncher(), PACE_NOW)
    [(root, product, runs, now)] = registry.publish_calls
    assert root == tmp_path / ".agentic/tasks" and product == "apostrophe" and now == PACE_NOW
    assert [r.cost_usd for r in runs] == [5.0]
    assert registry.spend_calls == [PACE_NOW - timedelta(hours=5)]


def test_spend_that_another_product_published_counts_toward_the_pace(tmp_path):
    ports = _paced_ports([])
    registry = MemoryRunRegistry(entries=_one_live())
    registry.publish_spend(
        tmp_path / "elsewhere",
        "gym",
        [
            rules_spend_run(
                PACE_NOW - timedelta(minutes=70), PACE_NOW - timedelta(minutes=10), 300.0
            )
        ],
        PACE_NOW,
    )
    launcher = FakeLauncher()
    cfg = _cfg(tmp_path, max_concurrent_runs=2, spend_pacing=True)
    assert _round(cfg, ports, registry, launcher, PACE_NOW) == [
        "agentic: poll: launch #5 waiting (pacing)"
    ]
    assert launcher.spawned == []


def rules_spend_run(start: datetime, end: datetime, cost: float):
    from agentic.core.process.domain.rules import SpendRun

    return SpendRun(start, end, cost)


def test_a_run_with_no_ended_at_is_counted_in_a_note_and_never_raises(tmp_path):
    ports = _paced_ports(
        [
            {"started_at": PACE_NOW.isoformat(), "cost_usd": 4.0},
            {
                "started_at": PACE_NOW.isoformat(),
                "ended_at": "2026-10-06T11:00:00",
                "cost_usd": 1.0,
            },
            _spent_run(10, 2.0),
        ]
    )
    registry = MemoryRunRegistry()
    cfg = _cfg(tmp_path, max_concurrent_runs=1, spend_pacing=True)
    lines = _round(cfg, ports, registry, FakeLauncher(), PACE_NOW)
    assert lines == [
        "agentic: poll: 2 runs without timestamps not counted",
        "agentic: poll: launch #5 -> pid 4242",
    ]
    assert [r.cost_usd for r in registry.publish_calls[0][2]] == [2.0]


def test_registry_notes_come_before_the_skip_note(tmp_path):
    ports = _paced_ports([{"cost_usd": 4.0}])
    registry = MemoryRunRegistry()
    registry.spend_notes = ["agentic: poll: spend file abc.json unreadable, skipped"]
    cfg = _cfg(tmp_path, max_concurrent_runs=1, spend_pacing=True)
    lines = _round(cfg, ports, registry, FakeLauncher(), PACE_NOW)
    assert lines[:2] == [
        "agentic: poll: spend file abc.json unreadable, skipped",
        "agentic: poll: 1 runs without timestamps not counted",
    ]


def test_only_cost_usd_is_summed_never_the_subagent_or_failed_share(tmp_path):
    ports = _paced_ports(
        [_spent_run(10, 1.0, length_min=30, subagent_cost_usd=900.0, failed_cost_usd=900.0)]
    )
    registry = MemoryRunRegistry(entries=_one_live())
    cfg = _cfg(tmp_path, max_concurrent_runs=2, spend_pacing=True)
    lines = _round(cfg, ports, registry, FakeLauncher(), PACE_NOW)
    assert lines == ["agentic: poll: launch #5 -> pid 4242"]


def test_the_pace_never_holds_back_a_close_while_it_holds_the_launch(tmp_path):
    merged = PullRequest(
        state="MERGED",
        created_at="2026-10-01T00:00:00Z",
        merged_at="2026-10-02T00:00:00Z",
        commits=(),
        merge_commit="c0ffee",
    )
    ports = memory_ports(tracker=_TrackerWithPullRequest({"https://github.com/o/r/pull/7": merged}))
    ports.workspace.upstream_answer = Upstream("HEAD", None, None)
    ports.tracker._queue = [5]
    ports.tracker.states[5] = IssueState("OPEN", "", (), None)
    _seed_body(ports, 5)
    ports.documents.save(
        {
            "id": "GH-3",
            "pull_request": "https://github.com/o/r/pull/7",
            "runs": [_spent_run(10, 500.0)],
        }
    )
    registry = MemoryRunRegistry(entries=_one_live())
    cfg = _cfg(tmp_path, max_concurrent_runs=2, spend_pacing=True)
    lines = _round(cfg, ports, registry, FakeLauncher(), PACE_NOW)
    assert lines == [
        "agentic: poll: close #3 -> pid 4242",
        "agentic: poll: launch #5 waiting (pacing)",
    ]


# -- what counts against the cap (RunKind) --------------------------------------------------


def _live(kind: str, pid: int = 1) -> RunRegistration:
    return RunRegistration(pid=pid, host="h", product="other-product", task_id="GH-1", kind=kind)


def _launchable(tmp_path):
    ports = memory_ports()
    ports.tracker._queue = [5]
    ports.tracker.states[5] = IssueState("OPEN", "", (), None)
    _seed_body(ports, 5)
    return ports


def test_a_live_merge_or_checks_land_does_not_take_a_slot_of_the_cap(tmp_path):
    for exempt in ("merge", "land_checks"):
        ports = _launchable(tmp_path)
        registry = MemoryRunRegistry(entries=[_live("role"), _live(exempt, pid=2)])
        launcher = FakeLauncher()
        lines = _round(
            _cfg(tmp_path, max_concurrent_runs=2), ports, registry, launcher, ESCALATED_AT
        )
        assert lines == ["agentic: poll: launch #5 -> pid 4242"], exempt


def test_a_live_model_land_and_a_role_fill_the_cap_but_a_merge_beside_them_changes_nothing(
    tmp_path,
):
    """The rejected input: counted children (`role`, `land_model`) alone fill the cap, and
    a merge beside them neither frees a slot nor takes one."""
    for entries in (
        [_live("role"), _live("role", pid=2)],
        [_live("role"), _live("land_model", pid=2)],
        [_live("role"), _live("land_model", pid=2), _live("merge", pid=3)],
    ):
        ports = _launchable(tmp_path)
        launcher = FakeLauncher()
        lines = _round(
            _cfg(tmp_path, max_concurrent_runs=2),
            ports,
            MemoryRunRegistry(entries=entries),
            launcher,
            ESCALATED_AT,
        )
        assert lines == ["agentic: poll: launch #5 waiting (no_slot)"]
        assert launcher.spawned == []


def test_a_record_that_names_no_kind_still_takes_a_slot(tmp_path):
    ports = _launchable(tmp_path)
    registry = MemoryRunRegistry(
        entries=[RunRegistration(pid=1, host="h", product="p", task_id="GH-1")]
    )
    launcher = FakeLauncher()
    lines = _round(_cfg(tmp_path, max_concurrent_runs=1), ports, registry, launcher, ESCALATED_AT)
    assert lines == ["agentic: poll: launch #5 waiting (no_slot)"]


def test_the_pace_sees_only_the_counted_runs_so_a_live_merge_is_an_empty_machine(tmp_path):
    ports = _paced_ports([_spent_run(10, 500.0)])
    registry = MemoryRunRegistry(entries=[_live("merge")])
    launcher = FakeLauncher()
    cfg = _cfg(tmp_path, max_concurrent_runs=2, spend_pacing=True)
    lines = _round(cfg, ports, registry, launcher, PACE_NOW)
    assert lines == ["agentic: poll: launch #5 -> pid 4242"]
    held = _paced_ports([_spent_run(10, 500.0)])
    lines = _round(cfg, held, MemoryRunRegistry(entries=[_live("role")]), FakeLauncher(), PACE_NOW)
    assert lines == ["agentic: poll: launch #5 waiting (pacing)"]


# -- a stalled gh call (GH-266) ------------------------------------------------------------


class _CommentStalls(MemoryTracker):
    def __init__(self, error):
        super().__init__()
        self.error = error

    def comment(self, task_id, text):
        raise self.error


def _retake(tracker):
    from agentic.core.process.domain import rules

    ports = memory_ports(tracker=tracker)
    _open_task(ports)
    return poll.execute(
        [rules.PollAction("retake", 30)],
        _cfg("/p"),
        ports,
        MemoryRunRegistry(),
        FakeLauncher(),
        ESCALATED_AT,
        "agentic",
        register_timeout_s=0.0,
        sleep=_no_sleep,
    )


def test_a_comment_that_times_out_after_a_spawn_keeps_the_spawn_line_and_still_waits():
    lines = _retake(_CommentStalls(TrackerTimedOut("gh issue comment timed out after 60 s")))
    assert lines == [
        "agentic: poll: retake #30 -> pid 4242",
        "agentic: poll: retake #30 -> comment timed out",
        "agentic: poll: retake #30 -> not registered (retake 1 of 3)",
    ]


def test_a_comment_that_cannot_reach_github_after_a_spawn_keeps_the_spawn_and_names_the_error():
    error = TrackerUnreachable("gh issue comment could not reach GitHub (error connecting to)")
    tracker = _CommentStalls(error)
    ports = memory_ports(tracker=tracker)
    _open_task(ports)
    registry = MemoryRunRegistry()
    launcher = FakeLauncher()
    from agentic.core.process.domain import rules

    waits: list[float] = []
    lines = poll.execute(
        [rules.PollAction("retake", 30)],
        _cfg("/p"),
        ports,
        registry,
        launcher,
        ESCALATED_AT,
        "agentic",
        register_timeout_s=0.5,
        sleep=waits.append,
    )
    assert lines == [
        "agentic: poll: retake #30 -> pid 4242",
        "agentic: poll: retake #30 -> comment failed: "
        "gh issue comment could not reach GitHub (error connecting to)",
        "agentic: poll: retake #30 -> not registered (retake 1 of 3)",
    ]
    assert len(launcher.spawned) == 1 and waits  # the child runs on; the wait still ran
    assert registry.registered_kinds == []


def test_a_comment_failing_with_any_other_value_error_still_escapes():
    with pytest.raises(ValueError, match="scripted") as raised:
        _retake(_CommentStalls(ValueError("scripted")))
    assert not isinstance(raised.value, TrackerTimedOut)


class _ReadsStall(MemoryTracker):
    """`queue()` is the GH-348 sweep's read and answers; the round's documents (GH-627,
    GH-1277) are read through `queue_entries`, before the registry's lock is taken. The stall
    this scenario is about is that one."""

    def queue(self):
        return []

    def queue_entries(self):
        raise TrackerTimedOut("gh issue list timed out after 60 s")

    def list_pull_requests(self):
        raise TrackerTimedOut("gh pr list timed out after 60 s")


def test_a_round_whose_reads_time_out_holds_no_registry_lock_and_acts_on_nothing(tmp_path):
    import fcntl

    from agentic.core.process.adapters.filesystem import FilesystemRunRegistry

    ports = memory_ports(tracker=_ReadsStall())
    _open_task(ports)
    registry = FilesystemRunRegistry(tmp_path / "runs")
    launcher = FakeLauncher()
    with pytest.raises(TrackerTimedOut):
        _round(_cfg(tmp_path), ports, registry, launcher, ESCALATED_AT)
    (tmp_path / "runs").mkdir(exist_ok=True)
    with open(tmp_path / "runs" / ".lock", "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises if still held
    assert launcher.spawned == [] and ports.tracker.comments == []
    assert [path for path in (tmp_path / "runs").iterdir() if path.name != ".lock"] == []


# --- GH-282: the processes a run left are reaped by that run's own scope -------------

_LEFT = ({"pid": 5, "command": "uv run sample_app.py", "outcome": "kill"},)


_SCOPE_CALLS = [
    ("run", "GH-30", 777, None),
    ("run", "check", 777, None),
    ("run", "perf", 777, None),
]


def test_a_spent_same_boot_death_is_reaped_by_its_pid_when_the_notice_is_written():
    reaper = FakeReaper(reaped=_LEFT, reaped_runs=_LEFT)
    ports = memory_ports(reaper=reaper)
    _open_task(ports)
    ports.tracker.timestamped["GH-30"] = _retaken_comments(3)
    locks = _Locks(_dead_lock("GH-30", boot_id="boot-now"))

    spent: dict[int, poll.RetakesSpent] = {}
    poll.gather_retakes(ports, locks, "boot-now", spent=spent)
    assert reaper.calls == []  # gathering reaps nothing: that is `execute`'s
    lines = _round(_cfg("/p"), ports, MemoryRunRegistry(), FakeLauncher(), ESCALATED_AT, lock=locks)

    assert reaper.calls == _SCOPE_CALLS  # never `reap_task`
    assert lines[0].startswith("agentic: poll: #30 reaped 3 processes: `uv run sample_app.py`")


def test_a_spent_same_boot_death_says_nothing_extra_when_the_reap_found_nothing():
    reaper = FakeReaper()
    ports = memory_ports(reaper=reaper)
    _open_task(ports)
    ports.tracker.timestamped["GH-30"] = _retaken_comments(3)
    locks = _Locks(_dead_lock("GH-30", boot_id="boot-now"))

    lines = _round(_cfg("/p"), ports, MemoryRunRegistry(), FakeLauncher(), ESCALATED_AT, lock=locks)

    assert reaper.calls == _SCOPE_CALLS
    assert not any("reaped" in line for line in lines)


@pytest.mark.parametrize("boot_id", ["boot-old", None])
def test_gather_retakes_reaps_nothing_for_an_other_boot_or_unknown_boot_record(boot_id):
    reaper = FakeReaper(reaped=_LEFT, reaped_runs=_LEFT)
    ports = memory_ports(reaper=reaper)
    _open_task(ports)

    poll.gather_retakes(ports, _Locks(_dead_lock("GH-30", boot_id=boot_id)), "boot-now")

    assert reaper.calls == []


def test_gather_retakes_reaps_nothing_for_a_live_lock():
    reaper = FakeReaper(reaped=_LEFT, reaped_runs=_LEFT)
    ports = memory_ports(reaper=reaper)
    _open_task(ports)

    poll.gather_retakes(
        ports, _Locks(_dead_lock("GH-30", boot_id="boot-now"), alive={"GH-30"}), "boot-now"
    )

    assert reaper.calls == []


def test_the_poller_neither_launches_nor_retakes_nor_resumes_nor_closes_a_split_task(tmp_path):
    ports = memory_ports()
    ports.documents.save({"id": "GH-53", "status": "split", "parts": [{"title": "t"}]})
    ports.tracker._queue = {53}
    launcher = FakeLauncher()
    lines = _round(_cfg(tmp_path), ports, MemoryRunRegistry(), launcher, ESCALATED_AT)

    assert lines == ["agentic: poll: nothing to do this round"]
    assert launcher.spawned == []


# --- GH-308: a run that raised under the graph is retaken by the poller --------------


def _crashed_lock(task_id: str = "GH-30", version: str = "abc123") -> dict[str, LockRecord]:
    return _dead_lock(task_id, boot_id="boot-now", crashed_version=version)


def _crash_comments(*keys: str) -> list[IssueComment]:
    """A human comment, then one `Retaken after crash:` comment per key, as `execute` writes."""
    from agentic.core.process.domain import rules

    human = IssueComment(body="a human decision", created_at="2026-10-05T07:00:00Z")
    retaken = [
        IssueComment(
            body=poll.RETAKEN_AFTER_CRASH + rules.crash_retake_comment(key, key, n, 2),
            created_at="2026-10-05T09:00:00Z",
        )
        for n, key in enumerate(keys, start=1)
    ]
    return [human, *retaken]


def _gather_crash(ports, locks, version="abc123"):
    crash: dict[int, poll.CrashRetake] = {}
    result = poll.gather_retakes(
        ports, locks, "boot-now", system_version=lambda: version, crash=crash
    )
    return result, crash


def test_retaken_after_crash_is_a_system_comment_a_resume_reads_past():
    from agentic.core.process.application import resume

    assert poll.RETAKEN_AFTER_CRASH in resume.SYSTEM_COMMENTS


def test_gather_retakes_returns_a_crashed_same_boot_run_apart_with_its_counts():
    ports = memory_ports()
    _open_task(ports)
    ports.tracker.timestamped["GH-30"] = _crash_comments("abc123")
    (retakes, lines), crash = _gather_crash(ports, _Locks(_crashed_lock("GH-30", "abc123+dirty")))
    assert (retakes, lines) == ([], [])
    assert crash == {30: poll.CrashRetake(1, "abc123+dirty", "abc123")}


def test_the_system_version_is_read_only_for_a_crash_mark_and_once_per_round():
    ports = memory_ports()
    _open_task(ports, "GH-30")
    _open_task(ports, "GH-31")
    _open_task(ports, "GH-32")
    calls: list[int] = []

    def version():
        calls.append(1)
        return "abc123"

    plain = _Locks(_dead_lock("GH-32"))
    poll.gather_retakes(ports, plain, "boot-now", system_version=version)
    assert calls == []
    both = _Locks({**_crashed_lock("GH-30"), **_crashed_lock("GH-31")})
    poll.gather_retakes(ports, both, "boot-now", system_version=version, crash={})
    assert calls == [1]


def test_a_crash_retake_is_spawned_with_its_own_comment_and_counted_line():
    ports = memory_ports()
    _open_task(ports)
    launcher = FakeLauncher()
    lines = _round(
        _cfg("/p"),
        ports,
        MemoryRunRegistry(),
        launcher,
        ESCALATED_AT,
        lock=_Locks(_crashed_lock("GH-30", "abc123+dirty")),
        system_version=lambda: "abc123",
    )
    assert lines[0] == "agentic: poll: retake #30 -> pid 4242"
    assert lines[1] == "agentic: poll: retake #30 -> not registered (retake 1 of 3)"
    assert ports.tracker.comments == [
        (
            "GH-30",
            "Retaken after crash: run raised under abc123+dirty; resuming under abc123 "
            "(retake 1 of 3)",
        )
    ]
    assert len(launcher.spawned) == 1


def test_a_round_leaves_a_crash_to_the_human_once_the_shared_budget_is_spent():
    ports = memory_ports()
    _open_task(ports)
    ports.tracker.timestamped["GH-30"] = _crash_comments("abc123", "abc123", "abc123")
    launcher = FakeLauncher()
    locks = _Locks(_crashed_lock("GH-30"))
    kw = {"lock": locks, "system_version": lambda: "abc123"}
    lines = _round(_cfg("/p"), ports, MemoryRunRegistry(), launcher, ESCALATED_AT, **kw)
    assert len(lines) == 1
    assert lines[0].startswith("agentic: poll: #30 retake budget spent (crashed: the run raised")
    assert lines[0].endswith("left to the human: agentic resume --issue 30")
    assert launcher.spawned == [] and len(ports.tracker.comments) == 1


def test_a_human_comment_resets_both_crash_counts():
    ports = memory_ports()
    _open_task(ports)
    ports.tracker.timestamped["GH-30"] = [
        *_crash_comments("abc123", "abc123"),
        IssueComment(body="try again", created_at="2026-10-05T10:00:00Z"),
    ]
    (_, _), crash = _gather_crash(ports, _Locks(_crashed_lock("GH-30")))
    assert crash == {30: poll.CrashRetake(0, "abc123", "abc123")}


@pytest.mark.parametrize("version", ["unknown", "unknown+dirty", None, ""])
def test_a_crash_under_an_unknown_system_version_is_still_retaken(version):
    ports = memory_ports()
    _open_task(ports)
    launcher = FakeLauncher()
    lines = _round(
        _cfg("/p"),
        ports,
        MemoryRunRegistry(),
        launcher,
        ESCALATED_AT,
        lock=_Locks(_crashed_lock("GH-30")),
        system_version=lambda: version,
    )
    assert lines[0] == "agentic: poll: retake #30 -> pid 4242"
    assert "resuming under unknown (retake 1 of 3)" in ports.tracker.comments[0][1]


def test_a_spent_same_boot_crash_is_reaped_when_the_notice_is_written():
    reaper = FakeReaper(reaped=_LEFT, reaped_runs=_LEFT)
    ports = memory_ports(reaper=reaper)
    _open_task(ports)
    ports.tracker.timestamped["GH-30"] = _crash_comments("abc123", "abc123", "abc123")
    (_, lines), _ = _gather_crash(ports, _Locks(_crashed_lock("GH-30")))
    assert reaper.calls == [] and lines == []
    _round(
        _cfg("/p"),
        ports,
        MemoryRunRegistry(),
        FakeLauncher(),
        ESCALATED_AT,
        lock=_Locks(_crashed_lock("GH-30")),
        system_version=lambda: "abc123",
    )
    assert reaper.calls == _SCOPE_CALLS


def test_a_crash_mark_on_a_task_that_is_not_interrupted_retakes_nothing():
    ports = memory_ports()
    _open_task(ports, "GH-30", status="ready_for_review")
    _open_task(ports, "GH-31", escalated="Developer failed")
    locks = _Locks({**_crashed_lock("GH-30"), **_crashed_lock("GH-31")})
    (result, crash) = _gather_crash(ports, locks)
    assert result == ([], []) and crash == {}


# GH-344 blocker-resolution: blockers settled by slices or by a tracker-only task, and the
# line that says why a whole queue is stalled.

NOT_LAUNCHED = "agentic: poll: nothing to do this round"
BLOCKED_PREFIX = "agentic: poll: queue blocked by closed issues it cannot resolve: "


def _blocked_candidate(ports, blocker_state: IssueState, document: dict | None, number=5):
    ports.tracker._queue = [number]
    ports.tracker.states[number] = IssueState("OPEN", "", (3,), None)
    ports.tracker.states[3] = blocker_state
    if document is not None:
        ports.documents.save({"id": "GH-3", **document})
    ports.workspace.upstream_answer = Upstream("origin/master", "f00dcafe", None)


def _sliced_document(**over) -> dict:
    return {
        "closed_by_slices": ["#10", "#11"],
        "subtasks": {
            "api": {"reviewed_head": "aaa111"},
            "ui": {"reviewed_head": "bbb222"},
            "integration": {"reviewed_head": "ccc333"},
        },
        **over,
    }


def _go(tmp_path, ports) -> tuple[list[str], FakeLauncher]:
    launcher = FakeLauncher()
    lines = _round(_cfg(tmp_path), ports, MemoryRunRegistry(), launcher, ESCALATED_AT)
    return lines, launcher


def test_a_task_closed_through_slices_resolves_when_every_slice_head_is_in_the_upstream(tmp_path):
    ports = memory_ports()
    _blocked_candidate(ports, IssueState("CLOSED", "COMPLETED", None, None), _sliced_document())
    ports.workspace.ancestors = {"aaa111", "bbb222"}
    lines, _ = _go(tmp_path, ports)
    assert lines == ["agentic: poll: launch #5 -> pid 4242"]
    assert {ref for _, _, ref in ports.workspace.ancestor_checks} == {"f00dcafe"}


def test_a_task_closed_through_slices_stays_a_blocker_when_one_head_is_not_in_the_upstream(
    tmp_path,
):
    ports = memory_ports()
    _blocked_candidate(ports, IssueState("CLOSED", "COMPLETED", None, None), _sliced_document())
    ports.workspace.ancestors = {"aaa111"}
    lines, launcher = _go(tmp_path, ports)
    assert launcher.spawned == []
    assert lines == [BLOCKED_PREFIX + "#3 (slices not in upstream)"]


def test_a_slice_close_with_no_units_recorded_is_a_blocker_with_no_merge(tmp_path):
    ports = memory_ports()
    document = _sliced_document(subtasks={})
    _blocked_candidate(ports, IssueState("CLOSED", "COMPLETED", None, None), document)
    lines, launcher = _go(tmp_path, ports)
    assert launcher.spawned == []
    assert lines == [BLOCKED_PREFIX + "#3 (no merge recorded)"]


def test_a_closed_task_with_no_document_merge_or_slices_names_no_merge_recorded(tmp_path):
    ports = memory_ports()
    _blocked_candidate(ports, IssueState("CLOSED", "COMPLETED", None, None), None)
    lines, _ = _go(tmp_path, ports)
    assert lines == [BLOCKED_PREFIX + "#3 (no merge recorded)"]


def test_a_merge_that_the_upstream_cannot_see_names_merge_not_in_upstream(tmp_path):
    ports = memory_ports()
    _blocked_candidate(ports, IssueState("CLOSED", "COMPLETED", None, "aaa111"), None)
    lines, _ = _go(tmp_path, ports)
    assert lines == [BLOCKED_PREFIX + "#3 (merge not in upstream)"]


def test_a_tracker_only_task_closed_as_completed_resolves_with_no_ancestor_check(tmp_path):
    ports = memory_ports()
    _blocked_candidate(
        ports, IssueState("CLOSED", "COMPLETED", None, None), {"status": "tracker_only"}
    )
    lines, _ = _go(tmp_path, ports)
    assert lines == ["agentic: poll: launch #5 -> pid 4242"]
    assert ports.workspace.ancestor_checks == []


def test_a_tracker_only_task_closed_as_not_planned_resolves_as_before(tmp_path):
    ports = memory_ports()
    _blocked_candidate(
        ports, IssueState("CLOSED", "NOT_PLANNED", None, None), {"status": "tracker_only"}
    )
    lines, _ = _go(tmp_path, ports)
    assert lines == ["agentic: poll: launch #5 -> pid 4242"]


def test_a_tracker_only_task_still_open_never_resolves(tmp_path):
    ports = memory_ports()
    _blocked_candidate(ports, IssueState("OPEN", "", None, None), {"status": "tracker_only"})
    lines, launcher = _go(tmp_path, ports)
    assert launcher.spawned == []
    assert lines == [NOT_LAUNCHED]


def test_a_slice_close_on_an_open_issue_never_resolves(tmp_path):
    ports = memory_ports()
    _blocked_candidate(ports, IssueState("OPEN", "", None, None), _sliced_document())
    ports.workspace.ancestors = {"aaa111", "bbb222"}
    lines, launcher = _go(tmp_path, ports)
    assert launcher.spawned == []
    assert lines == [NOT_LAUNCHED]


def test_a_closed_blocker_with_an_unrecognised_state_reason_says_nothing_about_it(tmp_path):
    ports = memory_ports()
    _blocked_candidate(ports, IssueState("CLOSED", "SOME_FUTURE", None, None), None)
    lines, launcher = _go(tmp_path, ports)
    assert launcher.spawned == []
    assert lines == [NOT_LAUNCHED]


def test_a_candidate_with_an_unreadable_blocker_leaves_out_only_its_own_mention(tmp_path):
    ports = memory_ports()
    _blocked_candidate(ports, IssueState("CLOSED", "COMPLETED", None, None), None)
    ports.tracker._queue = [5, 6]
    ports.tracker.states[6] = IssueState("OPEN", "", (8,), None)  # 8 has no scripted state
    lines, launcher = _go(tmp_path, ports)
    assert launcher.spawned == []
    assert lines == [BLOCKED_PREFIX + "#3 (no merge recorded)"]


def test_a_queue_with_one_candidate_that_can_launch_prints_no_blocked_line(tmp_path):
    ports = memory_ports()
    _blocked_candidate(ports, IssueState("CLOSED", "COMPLETED", None, None), None)
    ports.tracker._queue = [5, 6]
    ports.tracker.states[6] = IssueState("OPEN", "", (), None)
    _seed_body(ports, 6)
    lines, _ = _go(tmp_path, ports)
    assert lines == ["agentic: poll: launch #6 -> pid 4242"]


def test_a_queue_blocked_only_by_open_issues_still_says_nothing_to_do(tmp_path):
    ports = memory_ports()
    _blocked_candidate(ports, IssueState("OPEN", "", None, None), None)
    lines, _ = _go(tmp_path, ports)
    assert lines == [NOT_LAUNCHED]


# --- GH-348: the GH-344 sweep runs on every round, with no human command ---

IDLE = "agentic: poll: nothing to do this round"
MERGED_TASK = {
    "delivery_outcome": "auto_merged",
    "merge_commit": "7a22ebfd" + "0" * 32,
    "closed_at": "2026-10-25T14:44:55Z",
    "pull_request": "https://github.com/o/r/pull/377",
}


def test_a_round_closes_the_open_issue_of_a_merged_task_whose_pull_request_had_no_closing_line(
    tmp_path,
):
    """Apostrophe #377's shape: merged, `merge_commit` recorded, the issue still open."""
    ports = _reflect_ports(tmp_path, "2026-12-01T00:00:00+00:00", closed=False)
    ports.documents.save({"id": "GH-340", **MERGED_TASK})
    ports.tracker._queue = [340]

    lines = _round(_cfg(tmp_path), ports, MemoryRunRegistry(), FakeLauncher(), ESCALATED_AT)

    assert ports.tracker.closed_issues == ["GH-340"]
    assert lines == ["agentic: close: GH-340: issue closed"]


def test_a_failing_close_leaves_the_round_idle_and_is_retried_silently(tmp_path):
    ports = _reflect_ports(tmp_path, "2026-12-01T00:00:00+00:00", closed=False)
    ports.documents.save({"id": "GH-340", **MERGED_TASK})
    ports.tracker._queue = [340]
    ports.tracker.close_issue_failures = [ValueError("gh issue close failed"), OSError("no gh")]
    cfg, registry, launcher = _cfg(tmp_path), MemoryRunRegistry(), FakeLauncher()

    first = _round(cfg, ports, registry, launcher, ESCALATED_AT)
    second = _round(cfg, ports, registry, launcher, ESCALATED_AT)
    third = _round(cfg, ports, registry, launcher, ESCALATED_AT)

    assert first == [IDLE] and second == [IDLE]
    assert third == ["agentic: close: GH-340: issue closed"]
    assert ports.tracker.closed_issues == ["GH-340"]


def test_a_round_does_not_close_the_issue_of_a_task_that_has_not_merged(tmp_path):
    ports = memory_ports()
    ports.documents.save({"id": "GH-340", "pull_request": MERGED_TASK["pull_request"]})
    ports.documents.save({"id": "GH-341", "delivery_outcome": "closed", "merge_commit": "a" * 40})
    ports.tracker._queue = [340, 341]
    _seed_body(ports, 340)
    _seed_body(ports, 341)
    ports.tracker.states[340] = IssueState("OPEN", "", None, None)
    ports.tracker.states[341] = IssueState("OPEN", "", None, None)

    lines = _round(_cfg(tmp_path), ports, MemoryRunRegistry(), FakeLauncher(), ESCALATED_AT)

    assert ports.tracker.closed_issues == []
    assert not any("close:" in line for line in lines)


class _ClosingTracker(MemoryTracker):
    """Records how many times the registry's exclusive section had been entered at each close."""

    def __init__(self, registry: MemoryRunRegistry):
        super().__init__()
        self.registry = registry
        self.entries_at_close: list[int] = []

    def close_issue(self, task_id: str, *, comment: str | None = None) -> None:
        self.entries_at_close.append(self.registry.exclusive_entries)
        super().close_issue(task_id, comment=comment)


def test_the_sweep_runs_before_the_registrys_exclusive_section(tmp_path):
    registry = MemoryRunRegistry()
    tracker = _ClosingTracker(registry)
    ports = memory_ports(tracker=tracker)
    ports.documents.save({"id": "GH-340", **MERGED_TASK})
    tracker._queue = [340]

    _round(_cfg(tmp_path), ports, registry, FakeLauncher(), ESCALATED_AT)

    assert tracker.entries_at_close == [0]
    assert registry.exclusive_entries == 1


# --- GH-355: a run a signal stopped before it wrote anything is not re-launched ---------


def test_a_stopped_run_with_a_document_and_no_lock_is_neither_launched_nor_retaken_nor_resumed(
    tmp_path,
):
    ports = memory_ports()
    ports.tracker._queue = [30]
    _seed_body(ports, 30)
    _open_task(ports, "GH-30", status="planned")
    registry, locks = MemoryRunRegistry(), _Locks()
    assert poll.gather_launches(_cfg(tmp_path), ports, registry) == []
    assert poll.gather_retakes(ports, locks, "boot-now") == ([], [])
    assert poll.gather_resumes(ports, ESCALATED_AT) == []


def test_the_same_issue_with_no_document_is_still_a_launch_candidate(tmp_path):
    ports = memory_ports()
    ports.tracker._queue = [30]
    _seed_body(ports, 30)
    launches = poll.gather_launches(_cfg(tmp_path), ports, MemoryRunRegistry())
    assert [launch.issue for launch in launches] == [30]


# --- GH-381: an account_limit pause is retaken at the reset its failure stated ----------

BA = timezone(timedelta(hours=-3))
RESET_0540 = datetime(2026, 10, 27, 5, 40, tzinfo=BA)


def _failure(resets_at: str | None) -> dict:
    entry = {"kind": "failure", "value": "account_limit", "section": "Developer"}
    return {**entry, "resets_at": resets_at} if resets_at is not None else entry


def _paused_with_reset(ports, log: list[dict], comments: list[IssueComment] | None = None) -> None:
    ports.documents.save(
        _paused(
            "GH-373",
            "Developer failed 2 times: You've hit your session limit",
            log,
        )
    )
    ports.tracker.timestamped["GH-373"] = comments or [
        IssueComment(
            body="Escalated: Developer failed 2 times: You've hit your session limit",
            created_at="2026-10-27T01:05:00-03:00",
        )
    ]


def _escalation() -> dict:
    return {"kind": "escalation", "value": "failure"}


def test_gh373_replay_waits_for_the_stated_reset_then_resumes_and_launches_nothing_before(
    tmp_path,
):
    ports = memory_ports()
    _paused_with_reset(ports, [_failure("2026-10-27T05:40:00-03:00"), _escalation()])
    ports.tracker._queue = [30]
    _seed_body(ports, 30)
    registry, launcher, cfg = MemoryRunRegistry(), FakeLauncher(), _cfg(tmp_path)

    for before in (
        datetime(2026, 10, 27, 1, 21, tzinfo=BA),  # past the calendar's first slot
        datetime(2026, 10, 27, 3, 30, tzinfo=BA),
        RESET_0540 - timedelta(seconds=1),
    ):
        lines = _round(cfg, ports, registry, launcher, before)
        assert lines == ["agentic: poll: nothing to do this round"]
        assert launcher.spawned == []

    lines = _round(cfg, ports, registry, launcher, RESET_0540)
    assert lines[0] == "agentic: poll: resume #373 -> pid 4242"
    assert [argv[1:4] for argv in launcher.spawned][0] == ["resume", "--issue", "373"]
    assert ports.tracker.comments == [("GH-373", "Auto-resumed: account limit")]


@pytest.mark.parametrize("order", [("05:40", "10:40"), ("10:40", "05:40")])
def test_the_latest_stated_reset_of_the_epoch_decides_whichever_order_it_was_logged(order):
    ports = memory_ports()
    log = [_failure(f"2026-10-27T{hhmm}:00-03:00") for hhmm in order] + [_escalation()]
    _paused_with_reset(ports, log)
    (candidate,) = poll.gather_resumes(ports, RESET_0540)
    assert candidate.resets_at == datetime(2026, 10, 27, 10, 40, tzinfo=BA)
    assert not candidate.retaken


def test_a_failure_without_a_stated_reset_is_ignored_and_none_at_all_is_no_hint():
    ports = memory_ports()
    _paused_with_reset(
        ports, [_failure(None), _failure("2026-10-27T05:40:00-03:00"), _escalation()]
    )
    assert poll.gather_resumes(ports, RESET_0540)[0].resets_at == RESET_0540
    _paused_with_reset(ports, [_failure(None), _failure(None), _escalation()])
    assert poll.gather_resumes(ports, RESET_0540)[0].resets_at is None


def test_an_unreadable_stated_reset_is_no_hint():
    ports = memory_ports()
    _paused_with_reset(
        ports, [_failure("tomorrow-ish"), _failure("2026-10-27T05:40:00"), _escalation()]
    )
    assert poll.gather_resumes(ports, RESET_0540)[0].resets_at is None


def test_only_the_current_epoch_stated_reset_counts():
    ports = memory_ports()
    old = _failure("2026-10-27T10:40:00-03:00")
    resumed = {"kind": "resumed", "value": "auto"}
    log = [old, _escalation(), resumed, _failure(None), _escalation()]
    _paused_with_reset(ports, log)
    assert poll.gather_resumes(ports, RESET_0540)[0].resets_at is None
    new = _failure("2026-10-27T05:40:00-03:00")
    _paused_with_reset(ports, [old, _escalation(), resumed, new, _escalation()])
    assert poll.gather_resumes(ports, RESET_0540)[0].resets_at == RESET_0540


def test_a_retake_after_the_escalated_comment_marks_the_pause_retaken():
    ports = memory_ports()
    escalated = IssueComment(body="Escalated: x", created_at="2026-10-27T01:05:00-03:00")
    retake = IssueComment(
        body="Auto-resumed: account limit", created_at="2026-10-27T05:40:00-03:00"
    )
    _paused_with_reset(
        ports, [_failure("2026-10-27T05:40:00-03:00"), _escalation()], [escalated, retake]
    )
    (candidate,) = poll.gather_resumes(ports, RESET_0540)
    assert candidate.retaken
    # A retake before the Escalated comment belongs to an earlier pause.
    older = IssueComment(body="Auto-resumed: account limit", created_at="2026-10-26T20:00:00-03:00")
    _paused_with_reset(
        ports, [_failure("2026-10-27T05:40:00-03:00"), _escalation()], [older, escalated]
    )
    assert not poll.gather_resumes(ports, RESET_0540)[0].retaken


def test_a_non_account_limit_pause_carries_no_stated_reset():
    ports = memory_ports()
    upstream = {
        "kind": "failure",
        "value": "upstream",
        "section": "Developer",
        "resets_at": "2026-10-27T05:40:00-03:00",
    }
    _paused_with_reset(ports, [upstream, _escalation()])
    assert poll.gather_resumes(ports, RESET_0540)[0].resets_at is None


# --- GH-466: a spent budget is announced once, on the issue --------------------------


def _spent_round(ports, locks, **kw):
    return _round(
        _cfg("/p"), ports, MemoryRunRegistry(), FakeLauncher(), ESCALATED_AT, lock=locks, **kw
    )


def _spent_task(boot_id="boot-old", **lock_more):
    ports = memory_ports()
    _open_task(ports)
    ports.tracker.timestamped["GH-30"] = _retaken_comments(poll.retake_rules.RETAKE_MAX)
    return ports, _Locks(_dead_lock("GH-30", boot_id=boot_id, **lock_more))


def test_a_spent_budget_labels_then_comments_once_and_later_rounds_say_nothing():
    ports, locks = _spent_task()
    first = _spent_round(ports, locks)
    assert ports.tracker.events == ["label", "comment"] and ports.tracker.labels == [
        ("GH-30", "needs-human")
    ]
    assert len([line for line in first if "retake budget spent" in line]) == 1
    # The comment is on the issue now: the marker is what the next round reads.
    ports.tracker.timestamped["GH-30"].append(
        IssueComment(body=ports.tracker.comments[0][1], created_at="2026-10-05T10:00:00Z")
    )
    second = _spent_round(ports, locks)
    assert second == ["agentic: poll: nothing to do this round"]
    assert len(ports.tracker.comments) == 1 and len(ports.tracker.labels) == 1


def test_a_failed_comment_is_retried_next_round_without_ending_the_round():
    ports, locks = _spent_task()
    ports.tracker.comment_failures = 1
    first = _spent_round(ports, locks)
    assert ports.tracker.comments == []
    assert any("comment failed, retried next round" in line for line in first)
    assert not any("left to the human" in line for line in first)
    second = _spent_round(ports, locks)
    assert len(ports.tracker.comments) == 1
    assert any("left to the human" in line for line in second)


def test_a_failed_label_is_a_line_and_the_comment_still_lands():
    ports, locks = _spent_task()
    ports.tracker.label_failures = 1
    lines = _spent_round(ports, locks)
    assert any("label needs-human failed" in line for line in lines)
    assert len(ports.tracker.comments) == 1


def test_gathering_a_spent_budget_writes_nothing():
    ports, locks = _spent_task()
    spent: dict[int, poll.RetakesSpent] = {}
    poll.gather_retakes(ports, locks, "boot-now", spent=spent)
    assert 30 in spent
    assert ports.tracker.labels == [] and ports.tracker.comments == []
    assert locks.records == {"GH-30": locks.records["GH-30"]}


def test_a_same_boot_death_names_its_shape_in_the_notice():
    ports, locks = _spent_task(boot_id="boot-now")
    _spent_round(ports, locks)
    assert ports.tracker.comments[0][1].startswith(
        "Retakes spent: crashed: the run died in this boot"
    )


def test_a_dead_lock_whose_document_went_unwritten_for_a_day_gets_the_stale_notice():
    ports = memory_ports()
    _open_task(ports)
    ports.documents.untouched = {"GH-30"}  # not touched inside `retakes.STALE_AFTER`
    lines = _spent_round(ports, _Locks(_dead_lock("GH-30", boot_id="boot-now")))
    [(_, notice)] = ports.tracker.comments
    assert notice.startswith("Retakes spent: stale: untouched 24 h")
    assert any("retake budget spent" in line for line in lines)


@pytest.mark.parametrize("boot_id", ["boot-old", "boot-now"])
def test_a_deliberate_stop_is_neither_retaken_nor_announced(boot_id):
    ports, _ = _spent_task()
    locks = _Locks(_dead_lock("GH-30", boot_id=boot_id, stopped_deliberately=True))
    spent: dict[int, poll.RetakesSpent] = {}
    assert poll.gather_retakes(ports, locks, "boot-now", spent=spent) == ([], [])
    assert spent == {}
    ports.tracker.timestamped["GH-30"] = []
    assert poll.gather_retakes(ports, locks, "boot-now", spent=spent) == ([], [])


def test_a_human_resumed_comment_resets_the_budget_and_the_pollers_does_not():
    ports, locks = _spent_task()
    comments = ports.tracker.timestamped["GH-30"]
    comments.append(
        IssueComment(body="Resumed by the poller: x", created_at="2026-10-05T10:00:00Z")
    )
    assert poll.gather_retakes(ports, locks, "boot-now") == ([], [])
    comments.append(IssueComment(body="Resumed: integrate", created_at="2026-10-05T11:00:00Z"))
    assert poll.gather_retakes(ports, locks, "boot-now") == ([30], [])


def test_the_crash_retake_and_the_reboot_retake_spawn_the_pollers_resume():
    ports = memory_ports()
    _open_task(ports)
    launcher = FakeLauncher()
    _round(
        _cfg("/p"),
        ports,
        MemoryRunRegistry(),
        launcher,
        ESCALATED_AT,
        lock=_Locks(_crashed_lock("GH-30")),
        system_version=lambda: "abc123",
    )
    _round(
        _cfg("/p"),
        ports,
        MemoryRunRegistry(),
        launcher,
        ESCALATED_AT,
        lock=_Locks(_dead_lock("GH-30")),
    )
    assert len(launcher.spawned) == 2
    assert all("--by-poller" in argv for argv in launcher.spawned)


# --- mechanical escalations the poller retakes (GH-593) ----------------------------------------

_CI_LOG = [{"kind": "escalation", "value": "ci", "cause": "ci_gh_unavailable"}]
_DELIVERY_LOG = [{"kind": "escalation", "value": "system_delivery", "cause": "delivery_transient"}]


def _mechanical_comments(*retaken: str) -> list[IssueComment]:
    """One `Escalated:`, then a pair of `Auto-resumed: <reason>` + `Escalated:` per retake."""
    comments = [IssueComment(body="Escalated: no verdict", created_at=_stamp(ESCALATED_AT))]
    for k, reason in enumerate(retaken, start=1):
        at = ESCALATED_AT + timedelta(hours=k)
        comments.append(IssueComment(body=f"Auto-resumed: {reason}", created_at=_stamp(at)))
        comments.append(
            IssueComment(body="Escalated: no verdict", created_at=_stamp(at + timedelta(minutes=1)))
        )
    return comments


def _mechanical_ports(log, comments):
    ports = memory_ports()
    ports.documents.save(_paused("GH-19", "GitHub CI gave no verdict", log))
    ports.tracker.timestamped["GH-19"] = comments
    return ports


@pytest.mark.parametrize(
    ("log", "comment"),
    [
        (_CI_LOG, "Auto-resumed: ci gh unavailable"),
        (_DELIVERY_LOG, "Auto-resumed: delivery transient"),
    ],
)
def test_a_mechanical_escalation_is_retaken_without_a_human_until_its_cap_is_spent(
    tmp_path, log, comment
):
    reason = comment.removeprefix("Auto-resumed: ")
    spent = None
    for prior in range(rules.MECHANICAL_RETAKE_MAX + 1):
        ports = _mechanical_ports(log, _mechanical_comments(*[reason] * prior))
        launcher = FakeLauncher()
        now = ESCALATED_AT + timedelta(days=3)
        lines = _round(_cfg(tmp_path), ports, MemoryRunRegistry(), launcher, now)
        if prior < rules.MECHANICAL_RETAKE_MAX:
            assert lines[0] == "agentic: poll: resume #19 -> pid 4242", prior
            assert ports.tracker.comments == [("GH-19", comment)]
        else:
            spent = (lines, launcher.spawned)
    # The cap spent, the pause is the human's: nothing is launched on top of the evidence.
    assert spent is not None and spent[1] == []


def test_a_task_that_alternates_two_mechanical_causes_never_passes_either_cap(tmp_path):
    mixed = ["ci gh unavailable", "delivery transient", "ci gh unavailable"]
    ports = _mechanical_ports(_DELIVERY_LOG, _mechanical_comments(*mixed))
    launcher = FakeLauncher()
    _round(_cfg(tmp_path), ports, MemoryRunRegistry(), launcher, ESCALATED_AT + timedelta(days=3))
    assert launcher.spawned == []
    assert ports.tracker.comments == []
    assert rules.MECHANICAL_RETAKE_MAX == len(mixed)
    two_so_far = _mechanical_ports(_DELIVERY_LOG, _mechanical_comments(*mixed[:2]))
    launcher = FakeLauncher()
    _round(
        _cfg(tmp_path),
        two_so_far,
        MemoryRunRegistry(),
        launcher,
        ESCALATED_AT + timedelta(days=3),
    )
    assert len(launcher.spawned) == 1


@pytest.mark.parametrize(
    "log",
    [
        [{"kind": "escalation", "value": "ci"}],  # dispatch_refused, unknown_names, no_run...
        [{"kind": "escalation", "value": "system_delivery"}],  # a refused or healed-twice delivery
        [{"kind": "escalation", "value": "failure"}],  # a push or lease the remote refused
    ],
)
def test_an_escalation_with_no_mechanical_cause_is_never_retaken(tmp_path, log):
    ports = _mechanical_ports(log, _mechanical_comments())
    launcher = FakeLauncher()
    lines = _round(
        _cfg(tmp_path), ports, MemoryRunRegistry(), launcher, ESCALATED_AT + timedelta(days=3)
    )
    assert lines == ["agentic: poll: nothing to do this round"]
    assert launcher.spawned == [] and ports.tracker.comments == []


def test_a_role_failure_by_network_and_account_limit_are_retaken_as_before():
    for reason in ("network", "account_limit"):
        state = {
            "pause_log": [
                {"kind": "failure", "value": reason, "section": "Developer"},
                {"kind": "escalation", "value": "failure"},
            ]
        }
        assert rules.auto_resumable(state) == reason
    assert rules.auto_resume_limit({}, "network") == len(rules.RETAKE_SCHEDULE)
    assert rules.auto_resume_limit({}, "account_limit") == len(rules.ACCOUNT_LIMIT_SCHEDULE)


# --- GH-627: the split sweep inside the round, and the queue read once -----------------


def test_a_round_without_a_split_document_makes_no_list_read_and_reads_the_queue_once(
    tmp_path, monkeypatch
):
    ports = memory_ports()
    ports.tracker._queue = [5]
    ports.tracker.states[5] = IssueState("OPEN", "", (), None)
    _seed_body(ports, 5)
    reads = []
    real = poll.queue_snapshot
    monkeypatch.setattr(poll, "queue_snapshot", lambda p: reads.append(1) or real(p))

    _round(_cfg(tmp_path), ports, MemoryRunRegistry(), FakeLauncher(), ESCALATED_AT)

    # The one list read is the launch order's (GH-836); the split sweep makes none.
    assert ports.inbox.refs_calls == 1 and len(reads) == 1


def test_a_round_re_points_a_split_parent_once_and_the_next_round_reads_nothing(tmp_path):
    ports = memory_ports(
        inbox=MemoryInbox(**{"7": {"id": "GH-7", "title": "t", "description": "Blocked by: #5"}})
    )
    ports.tracker.inbox = ports.inbox
    ports.inbox.refs = [IssueRef("https://github.com/o/r/issues/7", "t", "Blocked by: #5")]
    ports.documents.save(
        {
            "id": "GH-5",
            "status": "split",
            "parts": [{"title": "a", "body": "a", "depends_on": []}],
            "split_issues": {"1": "https://github.com/o/r/issues/8"},
        }
    )
    ports.tracker._queue = [5]

    first = _round(_cfg(tmp_path), ports, MemoryRunRegistry(), FakeLauncher(), ESCALATED_AT)
    assert first[0] == "agentic: split: GH-5: 1 dependents re-pointed"
    assert ports.tracker.updated_bodies == [(7, "Blocked by: #8")]
    assert ports.documents.load("GH-5")["split_repointed_at"]

    reads_after_first = ports.inbox.refs_calls
    _round(_cfg(tmp_path), ports, MemoryRunRegistry(), FakeLauncher(), ESCALATED_AT)
    # The next round's only list read is the launch order's (GH-836); the split sweep reads none.
    assert ports.inbox.refs_calls == reads_after_first + 1


def test_a_recorded_launch_attempt_with_no_document_is_not_relaunched_this_round(tmp_path):
    ports = memory_ports()
    ports.tracker._queue = [5]
    ports.tracker.states[5] = IssueState("OPEN", "", (), None)
    _seed_body(ports, 5)
    registry = MemoryRunRegistry()
    registry.attempts[(ports.stack.product(), 5)] = LaunchAttempt(ESCALATED_AT, 1, None)
    launcher = FakeLauncher()

    lines = _round(_cfg(tmp_path), ports, registry, launcher, ESCALATED_AT)

    assert launcher.spawned == [] and lines == ["agentic: poll: launch #5 waiting (schedule)"]


# --- GH-619 part 3: a split parent closed by the split sweep resolves a blocker ---


def _verdict(tmp_path, ports, number):
    upstream = Upstream("origin/main", "tip", None)
    return poll._blocker_verdict(_cfg(tmp_path), ports, number, lambda: upstream)


def _split_parent(ports, number, state, reason, **record):
    ports.tracker.states[number] = IssueState(state, reason, None, None)
    ports.documents.save({"id": f"GH-{number}", "status": "split", **record})


def test_a_split_parent_record_on_an_open_issue_claims_nothing(tmp_path):
    ports = memory_ports()
    _split_parent(ports, 9, "OPEN", "", split_closed_at="2026-11-13T10:00:00Z")
    assert _verdict(tmp_path, ports, 9) == "open"


def test_a_closed_split_parent_with_its_record_resolves(tmp_path):
    ports = memory_ports()
    _split_parent(ports, 9, "CLOSED", "COMPLETED", split_closed_at="2026-11-13T10:00:00Z")
    assert _verdict(tmp_path, ports, 9) == "resolved"


def test_a_completed_split_parent_without_the_record_has_no_merge_recorded(tmp_path):
    ports = memory_ports()
    _split_parent(ports, 9, "CLOSED", "COMPLETED")
    assert _verdict(tmp_path, ports, 9) == "no_merge_recorded"


def test_regression_guard_a_completed_rerooted_blocker_has_no_merge_recorded(tmp_path):
    """Regression guard, green before GH-1680 too: `rerooted` never resolves a blocker."""
    ports = memory_ports()
    ports.tracker.states[9] = IssueState("CLOSED", "COMPLETED", None, None)
    ports.documents.save({"id": "GH-9", "status": "rerooted"})
    assert _verdict(tmp_path, ports, 9) == "no_merge_recorded"


def test_the_split_record_does_not_resolve_a_document_that_is_not_split(tmp_path):
    ports = memory_ports()
    ports.tracker.states[9] = IssueState("CLOSED", "COMPLETED", None, None)
    ports.documents.save(
        {"id": "GH-9", "status": "done", "split_closed_at": "2026-11-13T10:00:00Z"}
    )
    assert _verdict(tmp_path, ports, 9) == "no_merge_recorded"


# --- GH-836: several launches per round, products not holding each other, dependents first ---


def _ready(ports, *numbers: int, native: dict[int, tuple[int, ...]] | None = None) -> None:
    """Queue `numbers` as unblocked candidates (or, with `native`, blocked on those issues)."""
    ports.tracker._queue = sorted({*ports.tracker._queue, *numbers})
    for number in numbers:
        ports.tracker.states[number] = IssueState("OPEN", "", (native or {}).get(number, ()), None)
        _seed_body(ports, number)


def _waiting(ports, refs: dict[int, str]) -> None:
    ports.inbox.refs = [
        IssueRef(f"https://github.com/o/r/issues/{n}", "t", b) for n, b in refs.items()
    ]


def _launched(launcher) -> list[str]:
    return [argv[argv.index("--issue") + 1] for argv in launcher.spawned if argv[1] == "run"]


def _machine_with_live(count: int = 1) -> MemoryRunRegistry:
    return MemoryRunRegistry(
        entries=[
            RunRegistration(pid=i + 1, host="h", product="other", task_id=f"GH-{900 + i}")
            for i in range(count)
        ]
    )


def test_a_round_launches_every_free_slot_in_dependents_order_and_says_why_the_rest_wait(tmp_path):
    ports = memory_ports()
    _ready(ports, 5, 6, 7)
    # 7 has two open dependents, 6 one, 5 none: 7, 6, then 5 (no slot left).
    _waiting(ports, {20: "Blocked by: #7", 21: "Blocked by: #7", 22: "Blocked by: #6"})
    launcher = FakeLauncher()
    lines = _round(
        _cfg(tmp_path, max_concurrent_runs=3), ports, _machine_with_live(), launcher, ESCALATED_AT
    )
    assert _launched(launcher) == ["7", "6"]
    assert "agentic: poll: launch #5 waiting (no_slot)" in lines
    assert not any("#7 waiting" in line or "#6 waiting" in line for line in lines)


def test_an_unlabelled_open_issue_blocked_by_a_candidate_counts_as_its_dependent(tmp_path):
    ports = memory_ports()
    _ready(ports, 5, 6)
    _waiting(ports, {30: "Blocked by: #6"})
    launcher = FakeLauncher()
    _round(_cfg(tmp_path), ports, MemoryRunRegistry(), launcher, ESCALATED_AT)
    assert _launched(launcher) == ["6"]


def test_an_open_issue_with_a_document_is_not_a_dependent(tmp_path):
    ports = memory_ports()
    _ready(ports, 5, 6, 30)
    ports.documents.save({"id": "GH-30", "status": "delivered", "pull_request": "x"})
    _waiting(ports, {30: "Blocked by: #6"})
    launcher = FakeLauncher()
    _round(_cfg(tmp_path), ports, MemoryRunRegistry(), launcher, ESCALATED_AT)
    assert _launched(launcher) == ["5"]


def test_a_candidate_blocked_only_by_a_native_dependency_counts_for_its_blocker(tmp_path):
    ports = memory_ports()
    _ready(ports, 5, 6)
    _ready(ports, 8, native={8: (6,)})  # #8 waits on #6 through the native dependency
    launcher = FakeLauncher()
    _round(_cfg(tmp_path), ports, MemoryRunRegistry(), launcher, ESCALATED_AT)
    assert _launched(launcher) == ["6"]


def test_a_cut_open_list_ranks_by_the_queue_alone_and_says_so(tmp_path):
    ports = memory_ports()
    _ready(ports, 5, 6)
    _ready(ports, 8, native={8: (6,)})
    ports.inbox.refs = [IssueRef("https://github.com/o/r/issues/40", "t", "Blocked by: #5")]
    ports.inbox.refs_error = poll.ListMayBeCut("cut")
    launcher = FakeLauncher()
    lines = _round(_cfg(tmp_path), ports, MemoryRunRegistry(), launcher, ESCALATED_AT)
    assert _launched(launcher) == ["6"]
    assert "agentic: poll: dependents from queue only (ListMayBeCut)" in lines


def test_another_products_land_wait_neither_holds_a_launch_nor_lets_a_due_resume_start(tmp_path):
    ports = memory_ports()
    _ready(ports, 5)
    _paused_account_limit(ports, 19, [])
    registry = MemoryRunRegistry()
    other = tmp_path / "other-root"
    registry.land_wait_records[other.resolve()] = (
        "apostrophe",
        ESCALATED_AT + timedelta(minutes=16),
        ESCALATED_AT,
        (7,),
    )
    launcher = FakeLauncher()
    due = ESCALATED_AT + timedelta(minutes=16)
    _round(_cfg(tmp_path, max_concurrent_runs=2), ports, registry, launcher, due)
    assert _launched(launcher) == ["5"]
    assert not any(argv[1] == "resume" for argv in launcher.spawned)


def test_gather_launches_hands_back_the_blockers_it_read(tmp_path):
    ports = memory_ports()
    _ready(ports, 5)
    _ready(ports, 8, native={8: (6,)})
    seen: dict[int, tuple[int, ...]] = {}
    poll.gather_launches(_cfg(tmp_path), ports, MemoryRunRegistry(), blockers_of=seen)
    assert seen == {5: (), 8: (6,)}


# --- GH-1291: footprint admission in the poller ---------------------------------------------

_TIP = "f" * 40
_HEAD = "c" * 40
_ISSUES = "https://github.com/o/r/issues/"


def _ref(number: int, body: str = "", *labels: str) -> IssueRef:
    return IssueRef(f"{_ISSUES}{number}", "t", body, labels or None)


class _Stack(MemoryStack):
    """The memory stack with the footprint switch and an error, as a stack can declare them."""

    def __init__(self, admission: bool = True, error: Exception | None = None, **kw) -> None:
        super().__init__(**kw)
        self.admission = admission
        self.error = error

    def footprint_admission(self, revision: str) -> bool:
        if self.error is not None:
            raise self.error
        return self.admission


class _Workspace(MemoryWorkspace):
    """Counts the footprint reads and refuses one made while the registry's section is held."""

    def __init__(self) -> None:
        super().__init__()
        self.registry: _Registry | None = None
        self.reads_under_lock = 0

    def changed_paths(self, base: str, head: str) -> tuple[str, ...]:
        if self.registry is not None and self.registry.inside:
            self.reads_under_lock += 1
        return super().changed_paths(base, head)


class _Registry(MemoryRunRegistry):
    def __init__(self, *args) -> None:
        super().__init__(*args)
        self.inside = False

    @contextlib.contextmanager
    def exclusive(self):
        with super().exclusive():
            self.inside = True
            try:
                yield
            finally:
                self.inside = False


def _held_task(ports, number: int, status: str = "developing", **more) -> None:
    ports.documents.save(
        {
            "id": f"GH-{number}",
            "title": "t",
            "description": "",
            "status": status,
            "subtasks": {"integration": {"reviewed_head": _HEAD}},
            "required_paths": ["a/b.py"],
            **more,
        }
    )


def _world(candidates: dict[int, str], held: int | None = 4, **kw):
    """A tracker queue of `candidates` (issue -> body), `held` a task in flight on `a/b.py`."""
    workspace = _Workspace()
    ports = memory_ports(workspace=workspace, stack=kw.pop("stack", _Stack()))
    workspace.upstream_answer = Upstream("origin/master", _TIP, None)
    workspace.diff_paths_by_head = {_HEAD: ("a/b.py",)}
    ports.tracker._queue = list(candidates)
    refs = [] if held is None else [_ref(held, "", *kw.pop("labels", ()))]
    for number, body in candidates.items():
        ports.tracker.states[number] = IssueState("OPEN", "", (), None)
        _seed_body(ports, number, body)
        refs.append(_ref(number, body))
    ports.inbox.refs = refs
    if held is not None:
        _held_task(ports, held, **kw)
    return ports, workspace


def _go(tmp_path, ports, registry=None, **kw):
    registry = registry if registry is not None else MemoryRunRegistry()
    launcher = FakeLauncher()
    lines = _round(_cfg(tmp_path), ports, registry, launcher, ESCALATED_AT, **kw)
    return lines, launcher


OVERLAP = "agentic: poll: launch #5 waiting (footprint_overlap #4)"


def test_a_candidate_overlapping_a_task_in_flight_waits_with_the_exact_line_once(tmp_path):
    ports, _ = _world({5: "`a/b.py`"})
    lines, launcher = _go(tmp_path, ports)
    assert lines.count(OVERLAP) == 1
    assert launcher.spawned == []


def test_a_disjoint_candidate_is_admitted_beside_the_task_in_flight(tmp_path):
    ports, _ = _world({5: "`x/y.py`"})
    lines, launcher = _go(tmp_path, ports)
    assert not any("footprint" in line for line in lines)
    assert len(launcher.spawned) == 1


def test_a_candidate_with_an_unknown_footprint_is_admitted(tmp_path):
    ports, _ = _world({5: "no paths here"})
    lines, launcher = _go(tmp_path, ports)
    assert not any("footprint" in line for line in lines)
    assert len(launcher.spawned) == 1


def test_a_cut_listing_says_footprints_unknown_and_the_round_goes_on(tmp_path):
    ports, _ = _world({5: "`a/b.py`"})
    ports.inbox.refs_error = ListMayBeCut("cut")
    lines, launcher = _go(tmp_path, ports)
    assert "agentic: poll: footprints unknown (refs_cut)" in lines
    assert len(launcher.spawned) == 1  # a body that was not read gives an unknown footprint


def test_an_unestablished_holder_blocks_the_fallback_and_a_needs_human_label_releases_it(tmp_path):
    ports, _ = _world({5: "`a/b.py`"})
    lines, launcher = _go(tmp_path, ports)
    assert OVERLAP in lines and launcher.spawned == []
    ports, _ = _world({5: "`a/b.py`"}, labels=("needs-human",))
    lines, launcher = _go(tmp_path, ports)
    assert OVERLAP not in lines and len(launcher.spawned) == 1


def test_a_task_in_flight_waiting_on_a_human_releases_the_fallback(tmp_path):
    ports, _ = _world({5: "`a/b.py`"}, status="waiting_on_human", pause_log=[])
    lines, launcher = _go(tmp_path, ports)
    assert OVERLAP not in lines
    assert len(launcher.spawned) == 1


def test_two_candidates_touching_only_the_docs_paths_are_both_launched(tmp_path):
    stack = _Stack(docs=Docs("regen", ("gen/**",)))
    ports, _ = _world({5: "`gen/a.md`", 6: "`gen/a.md`"}, held=None, stack=stack)
    launcher = FakeLauncher()
    lines = _round(
        _cfg(tmp_path, max_concurrent_runs=2), ports, MemoryRunRegistry(), launcher, ESCALATED_AT
    )
    assert not any("footprint" in line for line in lines)
    assert len(launcher.spawned) == 2


def test_the_switch_off_gives_todays_plan_with_no_footprint_line_and_no_git_read(
    tmp_path, monkeypatch
):
    seen: dict[str, object] = {}
    real = rules.poll_plan

    def spy(**kw):
        seen["footprints"] = kw["footprints"]
        seen["plan"] = real(**kw)
        seen["today"] = real(**{**kw, "footprints": None})
        return seen["plan"]

    monkeypatch.setattr(rules, "poll_plan", spy)
    ports, workspace = _world({5: "`a/b.py`"}, stack=_Stack(admission=False))
    lines, launcher = _go(tmp_path, ports)
    today = seen["today"]
    assert isinstance(today, rules.PollPlan)
    assert seen["footprints"] is None and seen["plan"] == today
    assert [a.issue for a in today.actions if a.kind == "launch"] == [5]
    assert len(launcher.spawned) == 1
    assert [d for d in today.deferred if d.kind == "launch"] == []
    assert not any("footprint" in line for line in lines)
    assert workspace.diff_reads == []


def test_a_stack_that_cannot_be_read_says_footprints_off_and_the_round_completes(tmp_path):
    ports, _ = _world({5: "`a/b.py`"}, stack=_Stack(error=ValueError("secret text")))
    lines, launcher = _go(tmp_path, ports)
    assert "agentic: poll: footprints off (stack_unreadable)" in lines
    assert not any("secret text" in line for line in lines)
    assert len(launcher.spawned) == 1


def test_no_footprint_read_runs_while_the_registry_section_is_held(tmp_path):
    ports, workspace = _world({5: "`a/b.py`"})
    registry = _Registry()
    workspace.registry = registry
    carry = FootprintCarry()
    _go(tmp_path, ports, registry, footprint_carry=carry)
    assert workspace.diff_reads and workspace.reads_under_lock == 0
    assert carry.memo == {(_TIP, _HEAD): ("a/b.py",)}


_SPLIT = "<!-- agentic-split: GH-1 part {n} depth 2 -->"


def test_a_stacked_child_with_a_hint_is_launched_beside_its_overlapping_in_flight_parent(tmp_path):
    ports, workspace = _world(
        {5: f"{_SPLIT.format(n=2)} `a/b.py`"}, status="ready_for_review", held=4
    )
    ports.stack.declared_stacking = True
    ports.tracker.states[5] = IssueState("OPEN", "", (4,), None)
    ports.tracker.states[4] = IssueState("OPEN", "", (), None)
    _seed_body(ports, 4, _SPLIT.format(n=1))
    workspace.remote_tips["agentic/GH-4"] = _TIP
    workspace.ancestors = {_HEAD}
    registry = MemoryRunRegistry()
    lines, launcher = _go(tmp_path, ports, registry)
    attempt = registry.launch_attempts(ports.stack.product(), 5)
    assert attempt is not None and attempt.stack_hint == StackHint(4, _HEAD)
    assert not any("footprint" in line for line in lines)
    assert len(launcher.spawned) == 1
    assert ("a/b.py" in workspace.diff_paths_by_head[_HEAD]) and workspace.diff_reads


def test_a_queued_child_with_an_unreadable_stack_parent_leaves_the_plain_candidate_its_line(
    tmp_path,
):
    # A launch candidate has no document, so the unreadable record sits on the queue's other
    # child (#6, taken as an orphan, never a launch); the line is the plain candidate's own.
    ports, _ = _world({5: "`a/b.py`", 6: "`a/b.py`"})
    ports.documents.save(
        {"id": "GH-6", "status": "definition_ready", "stack_parent": {"issue": "x"}}
    )
    lines, launcher = _go(tmp_path, ports)
    assert lines.count(OVERLAP) == 1
    assert not any("footprint" in line and "#6" in line for line in lines)
    assert launcher.spawned == []


def test_a_running_task_outside_the_in_flight_read_blocks_through_its_required_paths(tmp_path):
    ports, _ = _world({5: "`a/b.py`", 7: "no paths here"}, held=None)
    ports.documents.save({"id": "GH-7", "status": "definition_ready", "required_paths": ["a/b.py"]})
    registry = MemoryRunRegistry(
        [RunRegistration(pid=1, host="h", product=ports.stack.product(), task_id="GH-7")]
    )
    launcher = FakeLauncher()
    lines = _round(_cfg(tmp_path, max_concurrent_runs=2), ports, registry, launcher, ESCALATED_AT)
    assert "agentic: poll: launch #5 waiting (footprint_overlap #7)" in lines
    assert launcher.spawned == []


def test_a_stack_held_child_takes_no_document_read_and_the_forty_real_candidates_are_not_capped(
    tmp_path,
):
    held_child, real = 9, list(range(10, 50))
    assert len(real) == FOOTPRINT_DOCS_MAX
    ports, _ = _world({held_child: "`x/y.py`", **dict.fromkeys(real, "`x/y.py`")}, held=4)
    ports.documents.save({"id": "GH-4", "status": "developing", "escalated": "CI red"})
    ports.tracker.states[4] = IssueState("OPEN", "", (), None)
    ports.documents.save(
        {
            "id": f"GH-{held_child}",
            "status": "definition_ready",
            "stack_parent": {
                "issue": 4,
                "task_id": "GH-4",
                "head": _HEAD,
                "started_at": "2026-10-02T10:00:00+00:00",
            },
        }
    )
    loaded: list[str] = []
    real_load = ports.documents.load

    def recording(task_id):
        loaded.append(task_id)
        return real_load(task_id)

    ports.documents.load = recording
    lines, _ = _go(tmp_path, ports)
    assert not any("docs_capped" in line for line in lines)
    with_footprints = loaded.count(f"GH-{held_child}")
    loaded.clear()
    ports.stack.admission = False
    _go(tmp_path, ports)
    # The footprint round reads the child's document as a task document (in flight, then its
    # pause kind) and never a third time as one of the candidates.
    assert with_footprints == loaded.count(f"GH-{held_child}") + 2


# --- GH-1455: a weekly pause with a dated reset waits for it, up to seven days -----------

_WEEK_T0 = datetime(2026, 12, 14, 12, 30, tzinfo=BA)
_WEEK_TEXT = (
    "You've hit your weekly limit · resets Dec 21, 12pm (America/Argentina/Buenos_Aires) "
    "(terminal reason: api_error, HTTP 429, exit code 1)"
)
_WEEK_RESET = datetime(2026, 12, 21, 12, 0, tzinfo=BA)  # T0 + 6 d 23 h 30 min


def _weekly_pause(ports, number: int) -> None:
    stated = account_reset.reset_at(_WEEK_TEXT, _WEEK_T0)
    assert stated == _WEEK_RESET
    task_id = f"GH-{number}"
    log = [
        {**_failure(stated.isoformat()), "section": "Developer"},
        _escalation(),
    ]
    ports.documents.save(_paused(task_id, f"Developer failed 1 times: {_WEEK_TEXT}", log))
    ports.tracker.timestamped[task_id] = [
        IssueComment(
            body=f"Escalated: Developer failed 1 times: {_WEEK_TEXT}",
            created_at=_WEEK_T0.isoformat(),
        )
    ]


def _weekly_plan(ports, now, closeness=None, slots=2):
    return rules.poll_plan(
        closes=[],
        resumes=poll.gather_resumes(ports, now),
        launches=[],
        available_slots=slots,
        now=now,
        closeness=closeness or {},
    )


def test_a_weekly_pause_is_silent_and_untouched_until_its_dated_reset_then_resumes_once():
    ports = memory_ports()
    _weekly_pause(ports, 373)
    raw = ports.documents.load("GH-373") or {}
    assert not rules.needs_a_human(raw)
    for before in (
        _WEEK_T0 + timedelta(minutes=16),  # past the calendar's first slot
        _WEEK_T0 + timedelta(days=3),  # past the whole 24-slot calendar
        _WEEK_RESET - timedelta(seconds=1),
    ):
        (candidate,) = poll.gather_resumes(ports, before)
        assert candidate.resets_at == _WEEK_RESET
        assert not rules.resume_exhausted(candidate)
        assert not rules.account_limit_persisted(candidate)
        assert rules.account_paused([candidate], before)
        assert _weekly_plan(ports, before).actions == []
        # The run is gone and its document unwritten since T0: still no retake of it.
        verdict = rules.interrupted_run(
            raw,
            rules.LockFacts(other_boot=False, alive=False),
            retakes.Budget(0, None, None),
            before,
            in_tray=True,
            document_written_at=_WEEK_T0,
        )
        assert verdict == "none"
    actions = _weekly_plan(ports, _WEEK_RESET).actions
    assert [(a.kind, a.issue) for a in actions] == [("resume", 373)]


def test_two_weekly_pauses_at_their_reset_resume_by_closeness_within_the_slots():
    ports = memory_ports()
    _weekly_pause(ports, 373)
    _weekly_pause(ports, 374)
    ranks = {373: 1, 374: 3}
    both = _weekly_plan(ports, _WEEK_RESET, ranks, slots=2).actions
    assert sorted(a.issue for a in both) == [373, 374]
    (only,) = _weekly_plan(ports, _WEEK_RESET, ranks, slots=1).actions
    assert only.kind == "resume" and only.issue == 374


def test_a_github_rate_limit_pause_keeps_its_candidate_reset_plus_the_product_offset():
    ports = memory_ports()
    stated = _WEEK_T0 + timedelta(hours=1)
    entry = {"kind": "failure", "value": "github_rate_limit", "section": "Developer"}
    log = [
        {**entry, "resets_at": stated.isoformat()},
        {**_escalation(), "at": _WEEK_T0.isoformat()},
    ]
    ports.documents.save(_paused("GH-373", "GitHub rate limit", log))
    ports.tracker.timestamped["GH-373"] = [
        IssueComment(body="Escalated: GitHub rate limit", created_at=_WEEK_T0.isoformat())
    ]
    raw = ports.documents.load("GH-373") or {}
    assert rules.silent_limit_reset(raw) is None
    (candidate,) = poll.gather_resumes(ports, stated + timedelta(minutes=1))
    assert candidate.reason == "github_rate_limit"
    assert candidate.resets_at == stated + rate_limit.reset_offset(ports.stack.product())


@pytest.mark.parametrize("stop_in", ["release_fixed_holds", "gather_launches"])
def test_a_cut_round_says_a_release_already_made_exactly_once(tmp_path, monkeypatch, stop_in):
    asked: list[bool] = []

    def release(*args, **kwargs):
        if stop_in == "release_fixed_holds":
            asked.append(True)
        return ["released GH-1"]

    def launches(*args, **kwargs):
        asked.append(True)
        return []

    monkeypatch.setattr(poll, "release_fixed_holds", release)
    monkeypatch.setattr(poll, "gather_launches", launches)
    lines = _round(
        _cfg(tmp_path),
        memory_ports(),
        MemoryRunRegistry(),
        FakeLauncher(),
        ESCALATED_AT,
        stop=lambda: bool(asked),
    )
    assert lines.count("released GH-1") == 1
    assert lines[-1] == "agentic: poll: stopped before execute"
