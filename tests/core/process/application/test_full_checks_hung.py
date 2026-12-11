"""`full_checks` over a job that hung until its `timeout-minutes` (GH-1418 part 2): the limits are
read from git lazily, the node's injected `now` judges the hang, the wait is held while a job can
still become hung, and the hung job is red with its entry on the record. Fake ports: the scripted
tracker answers `watched_branch_ci` as a function of the node's injected clock, `sleep` moves that
clock, and `now=` is a function of its own, so no wait costs real time."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from agentic.core.process.application.checkouts import task_base, task_checkout
from agentic.core.process.application.full_checks import full_checks_mode
from agentic.core.process.application.ports import Upstream
from agentic.core.process.domain import rules
from agentic.core.process.domain.ci import (
    HUNG_MARGIN_S,
    CiCheck,
    CiReport,
    DispatchedRun,
)
from agentic.core.process.domain.presubmit import CiDispatch
from agentic.core.process.domain.task import INTEGRATION, apply
from agentic.shared.configuration import Configuration
from tests.fakes import (
    MERGE_BASE,
    MemoryCommands,
    MemoryStack,
    MemoryTracker,
    MemoryWorkspace,
    full_checks_in_task_checkout,
    memory_ports,
)

pytestmark = pytest.mark.anyio

CFG = Configuration(product_dir=MemoryWorkspace.ROOT, check_timeout_s=600.0, ci_start_grace_s=300.0)
FULL = "c" * 40
SECOND = "f" * 40
UPSTREAM = "d" * 40
LINK = "https://github.com/o/r/actions/runs/7"
T0 = datetime(2026, 12, 11, 10, 0, tzinfo=UTC)
STARTED = "2026-12-11T10:00:00Z"
DISPATCH = CiDispatch(workflow="ci.yml", sha_input="sha")
WORKFLOW = ".github/workflows/ci.yml"
ODD = "shard `x`\n<!-- a --> b -->"

Now = Callable[[], datetime]


class Clock:
    """A clock only `sleep` moves; `held` makes it move nothing (`slept` still counts)."""

    def __init__(self, *, held: bool = False) -> None:
        self.now = 0.0
        self.held = held
        self.slept = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept += seconds
        if not self.held:
            self.now += seconds


def fixed(seconds: float) -> Now:
    """A `now` that never moves: `seconds` after the job started."""

    def now() -> datetime:
        return T0 + timedelta(seconds=seconds)

    return now


def following(clock: Clock, ahead: float = 0.0) -> Now:
    """A `now` that moves with the clock's sleeps, `ahead` seconds before GitHub's."""

    def now() -> datetime:
        return T0 + timedelta(seconds=clock.slept + ahead)

    return now


class Workspace(MemoryWorkspace):
    """The head is scripted; the workflow at a revision has one job per name of `minutes_at` (the
    `minutes` for any other revision). `untrusted_base` is a base whose diff touches CI."""

    def __init__(self, minutes: dict[str, int]) -> None:
        super().__init__()
        self.tip = FULL
        self.minutes = minutes
        self.minutes_at: dict[str, dict[str, int]] = {}
        self.untrusted_base: str | None = None

    def full_head(self, path):
        return self.tip

    def tree_names(self, ref, directory):
        self.tree_names_calls.append((ref, directory))
        return ("ci.yml",)

    def show(self, ref, relative):
        minutes = self.minutes_at.get(ref, self.minutes)
        jobs = {name: {"name": name, "timeout-minutes": value} for name, value in minutes.items()}
        return json.dumps({"jobs": jobs})

    def changed_paths(self, base, head):
        self.diff_reads.append((base, head))
        return (WORKFLOW,) if base == self.untrusted_base else self.diff_paths


class Tracker(MemoryTracker):
    def __init__(self, clock, workspace, watched, listing=()) -> None:
        super().__init__()
        self.clock = clock
        self.workspace = workspace
        self.watched = watched
        self.listing = listing

    def watched_branch_ci(self, branch):
        self.watched_reads.append(branch)
        return self.watched(self.clock.now, self.workspace.tip)

    def dispatched_ci(self, workflow, since):
        self.dispatched_reads.append((workflow, since))
        return self.listing


def running(name="unit", link=None):
    return CiCheck(name, "IN_PROGRESS", None, link or f"{LINK}/{name}", started_at=STARTED)


def cancelled(name="unit", seconds=300, link=None):
    return CiCheck(
        name,
        "COMPLETED",
        "CANCELLED",
        f"{LINK}/{name}" if link is None else link,
        started_at=STARTED,
        completed_at=(T0 + timedelta(seconds=seconds)).isoformat(),
    )


def web_ok():
    return CiCheck("web", "COMPLETED", "SUCCESS", "https://github.com/o/r/actions/runs/8/web")


def report(head, *checks, live=True):
    ids = frozenset({"7"}) if live else frozenset()
    return CiReport(head, None, None, None, (*checks, web_ok()), not live, running_runs=ids)


def state_of(**more) -> dict:
    subtask = {
        "id": INTEGRATION,
        "title": "integration",
        "brief": "b",
        "seams": ["s"],
        "depends_on": [],
        "status": "approved",
        "branch": "agentic/GH-1",
        "base": "b",
    }
    return {
        "id": "GH-1",
        "title": "Hung",
        "description": "d",
        "type": "feature",
        "sections": {"PM": "### Consolidated definition\n\nx"},
        "subtasks": {INTEGRATION: subtask},
        "task_head": FULL,
        **more,
    }


def ports_of(clock, watched, *, minutes=None, listing=(), ci=("unit", "web")):
    workspace = Workspace({"unit": 5, "web": 5} if minutes is None else minutes)
    stack = MemoryStack(checks={"tests": "pytest"}, delivery_checks=("tests",), ci=ci)
    tracker = Tracker(clock, workspace, watched, listing)
    ports = memory_ports(
        stack=stack, commands=MemoryCommands(), tracker=tracker, workspace=workspace
    )
    ports.workspace.upstream_answer = Upstream("origin/master", UPSTREAM, None)
    ports.stack.declared_ci_dispatch_at[UPSTREAM] = DISPATCH
    return ports


async def run(state, ports, clock, now):
    return await full_checks_in_task_checkout(
        state, CFG, ports, sleep=clock.sleep, clock=clock, now=now, push_sleep=lambda _s: None
    )


def hung_entries(patch):
    return [e for e in patch["full_checks"]["results"] if "hung" in e]


def section(patch):
    return "\n".join(patch["sections"].values())


def assert_returned_red(patch, ports):
    """Back to the Developer as red: no escalation, no rerun, no dispatch, no local command."""
    assert patch["full_checks"]["passed"] is False
    assert patch["subtasks"][INTEGRATION]["status"] == "returned"
    assert "escalation_cause" not in patch
    assert ports.commands.ran == [] and ports.tracker.dispatch_calls == []
    assert "ci_cancel_rerun" not in patch and "ci_ghost_dispatch" not in patch


def workflow_reads(ports):
    return [ref for ref, _ in ports.workspace.tree_names_calls]


async def test_a_job_still_running_past_its_deadline_is_red_on_the_first_head_and_the_second():
    clock = Clock()
    ports = ports_of(clock, lambda t, head: report(head, running()))
    patch = await run(state_of(), ports, clock, following(clock))
    assert_returned_red(patch, ports)
    assert clock.now == 600.0  # started + the 300 s limit + HUNG_MARGIN_S
    [entry] = hung_entries(patch)
    assert entry["name"] == "unit" and entry["hung"] == {"limit_s": 300, "phase": "running"}
    assert entry["link"] == f"{LINK}/unit"
    assert "`unit` is still running past its `timeout-minutes` (5 min)" in section(patch)
    ports.workspace.tip = SECOND
    again = Clock()
    ports.tracker.clock = again
    second = await run(apply(state_of(), patch), ports, again, following(again))
    assert second["full_checks"]["passed"] is False and hung_entries(second)
    assert second["full_checks"]["head"] == SECOND
    assert second.get("escalation_cause") not in ("ci_run_unfinished", "no_verdict")


async def test_a_cancelled_job_is_red_at_once_with_its_phase_and_an_empty_link_kept():
    clock = Clock()
    ports = ports_of(clock, lambda t, head: report(head, cancelled(link=""), live=False))
    patch = await run(state_of(), ports, clock, following(clock))
    assert_returned_red(patch, ports)
    assert clock.slept == 0.0
    [entry] = hung_entries(patch)
    assert entry["link"] == "" and entry["hung"] == {"limit_s": 300, "phase": "cancelled"}
    assert "`unit` hit its `timeout-minutes` (5 min)" in section(patch)


async def test_the_first_read_already_hung_on_the_speculated_path_is_red_with_no_sleep():
    clock = Clock()
    ports = ports_of(clock, lambda t, head: report(head, running()))
    speculation = {"head": FULL, "pushed_at": T0.isoformat()}
    patch = await run(state_of(ci_speculation=speculation), ports, clock, fixed(5000))
    assert_returned_red(patch, ports)
    assert clock.slept == 0.0 and patch["full_checks"]["speculative"] is True
    assert hung_entries(patch)


async def test_a_hung_dispatched_job_of_an_untrusted_head_is_red_on_the_first_read():
    clock = Clock()
    listed = DispatchedRun(
        run_id=99,
        event="workflow_dispatch",
        display_title=f"CI {FULL}",
        status="in_progress",
        created_at="2026-12-11T10:00:00Z",
        link=f"{LINK}/99",
        jobs=(running(), web_ok()),
    )
    ports = ports_of(clock, lambda t, head: None, listing=(listed,))
    ports.workspace.diff_paths = (WORKFLOW,)
    patch = await run(state_of(), ports, clock, fixed(5000))
    record = patch["full_checks"]
    assert record["ran_on"] == "ci_dispatch" and record["passed"] is False
    assert patch["subtasks"][INTEGRATION]["status"] == "returned"
    assert "escalation_cause" not in patch and hung_entries(patch)
    assert clock.slept == 0.0
    assert workflow_reads(ports) == [UPSTREAM]  # the dispatched mapping once, never the pushed one


async def test_only_the_hung_extension_waits_past_the_timeout_and_then_gets_cancelled_red():
    clock = Clock()

    def watched(t, head):
        if t < 900:
            return report(head, running())
        return report(head, cancelled(seconds=900), live=False)

    ports = ports_of(clock, watched, minutes={"unit": 15, "web": 15})
    patch = await run(state_of(), ports, clock, following(clock))
    assert_returned_red(patch, ports)
    assert clock.now == 900.0  # past check_timeout_s (600), under the cap (1200)
    assert hung_entries(patch)[0]["hung"]["phase"] == "cancelled"
    assert len(workflow_reads(ports)) == 1  # one mapping over every poll


async def test_the_cap_gives_timed_out_when_now_is_fixed_and_the_clock_moves():
    clock = Clock()
    ports = ports_of(clock, lambda t, head: report(head, running()), minutes={"unit": 20})
    patch = await run(state_of(), ports, clock, fixed(0))
    assert clock.now == 2 * CFG.check_timeout_s
    assert patch["full_checks"]["passed"] is False and hung_entries(patch) == []
    assert "Not finished within" in section(patch)


async def test_the_deadline_passing_while_the_clock_is_held_is_red():
    clock = Clock(held=True)
    ports = ports_of(clock, lambda t, head: report(head, running()))
    patch = await run(state_of(), ports, clock, following(clock))
    assert clock.now == 0.0 and clock.slept == 600.0
    assert hung_entries(patch)[0]["hung"]["phase"] == "running"


@pytest.mark.parametrize("minutes", [14, 16], ids=["deadline-under-cap", "deadline-over-cap"])
async def test_the_cap_splits_a_deadline_just_under_it_from_one_just_over(minutes):
    deadline = minutes * 60 + HUNG_MARGIN_S
    clock = Clock()
    ports = ports_of(clock, lambda t, head: report(head, running()), minutes={"unit": minutes})
    patch = await run(state_of(), ports, clock, following(clock))
    if deadline < 2 * CFG.check_timeout_s:
        assert hung_entries(patch) and clock.now == deadline
    else:
        assert hung_entries(patch) == [] and clock.now == 2 * CFG.check_timeout_s


async def test_both_extensions_end_at_the_cap_and_never_at_their_sum_in_either_order():
    ends = []
    for ghost_from in (0, 700):
        clock = Clock()

        def watched(t, head, ghost_from=ghost_from):
            live = frozenset({"7", "9"}) if t >= ghost_from else frozenset({"7"})
            queued = frozenset({"9"}) if t >= ghost_from else frozenset()
            return CiReport(head, None, None, None, (running(), web_ok()), False, live, queued)

        ports = ports_of(clock, watched, minutes={"unit": 20})
        await run(state_of(), ports, clock, fixed(0))
        ends.append(clock.now)
    assert ends == [2 * CFG.check_timeout_s] * 2


async def test_a_clock_200_s_ahead_of_github_is_not_hung_until_it_is_past_the_margin():
    clock = Clock()
    ports = ports_of(clock, lambda t, head: report(head, running()))
    patch = await run(state_of(), ports, clock, following(clock, ahead=200))
    assert hung_entries(patch)
    assert clock.now == 420.0  # limit + 101 s of real time; at limit - 1 s it was still waiting
    assert len(ports.tracker.watched_reads) == 15


async def test_a_limit_raised_by_a_master_merge_keeps_the_run_waiting_at_the_task_bases_deadline():
    clock = Clock()
    ports = ports_of(clock, lambda t, head: report(head, running()))
    ports.workspace.untrusted_base = task_base(state_of(), ports)  # its diff touches CI
    ports.workspace.minutes_at[MERGE_BASE] = {"unit": 30, "web": 30}
    patch = await run(state_of(), ports, clock, following(clock))
    assert clock.now == 2 * CFG.check_timeout_s  # waited past 600 s, where the base's limit hangs
    assert hung_entries(patch) == []
    assert workflow_reads(ports) == [MERGE_BASE]


async def test_the_local_path_and_the_mode_read_no_workflow():
    clock = Clock()
    local = ports_of(clock, lambda t, head: report(head, running()), ci=())
    await run(state_of(), local, clock, following(clock))
    assert workflow_reads(local) == []
    ports = ports_of(clock, lambda t, head: report(head, running()))
    full_checks_mode(state_of(), CFG, ports, task_checkout(state_of(), CFG, ports))
    assert workflow_reads(ports) == []


async def test_an_undeclared_hung_job_is_recorded_raw_cleaned_in_the_line_and_settled_by_a_green():
    clock = Clock()
    unit = CiCheck("unit", "COMPLETED", "FAILURE", f"{LINK}/unit", started_at=STARTED)
    odd = cancelled(ODD, link=f"{LINK}/odd")
    ports = ports_of(
        clock,
        lambda t, head: report(head, unit, odd, live=False),
        minutes={"unit": 5, "web": 5, ODD: 5},
    )
    patch = await run(state_of(), ports, clock, following(clock))
    assert_returned_red(patch, ports)
    [entry] = hung_entries(patch)
    assert entry["name"] == ODD and entry["link"] == f"{LINK}/odd"  # the name as reported
    [line] = [x for x in section(patch).split("\n\n") if "timeout-minutes" in x]
    assert "\n" not in line and "<!--" not in line and "-->" not in line
    assert line.startswith("`shard x") and line.endswith("hit its `timeout-minutes` (5 min)")
    assert line.count("`") == 4
    # the next head is green: every `full_checks:` row of the red run is settled
    ports.workspace.tip = SECOND
    green = Clock()
    ports.tracker.clock = green
    ports.tracker.watched = lambda t, head: CiReport(
        head,
        None,
        None,
        None,
        (CiCheck("unit", "COMPLETED", "SUCCESS", f"{LINK}/u"), web_ok()),
        True,
    )
    after = await run(apply(state_of(), patch), ports, green, following(green))
    assert after["full_checks"]["passed"] is True
    rows = patch["findings"]
    assert f"full_checks:{ODD}" in [r["location"] for r in rows]
    assert all(rules.full_checks_settles(r, after["full_checks"]["version"]) for r in rows)


async def test_a_declared_hung_name_is_settled_by_a_green_head():
    clock = Clock()
    ports = ports_of(clock, lambda t, head: report(head, running()))
    patch = await run(state_of(), ports, clock, following(clock))
    ports.workspace.tip = SECOND
    green = Clock()
    ports.tracker.clock = green
    ports.tracker.watched = lambda t, head: CiReport(
        head,
        None,
        None,
        None,
        (CiCheck("unit", "COMPLETED", "SUCCESS", f"{LINK}/u"), web_ok()),
        True,
    )
    after = await run(apply(state_of(), patch), ports, green, following(green))
    version = after["full_checks"]["version"]
    assert after["full_checks"]["passed"] is True and patch["findings"]
    assert all(rules.full_checks_settles(r, version) for r in patch["findings"])
