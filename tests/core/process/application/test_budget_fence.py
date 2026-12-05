"""`fence` (GH-1134), the account budget stopping a delivery before its first GitHub write:
its own table, `deliver`'s pause with a short budget, and the resume that follows it."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest

from agentic.core.process.application.deliver import deliver
from agentic.core.process.application.escalate import escalate
from agentic.core.process.application.github_budget import fence
from agentic.core.process.application.ports import TrackerRateLimited
from agentic.core.process.domain import rules
from agentic.core.process.domain.github_budget import (
    DELIVER_COST,
    UNKNOWN,
    Budget,
    ResourceBudget,
)
from agentic.core.process.domain.task import apply
from agentic.shared.configuration import Configuration
from tests.fakes import memory_ports

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 5, 12, 0, 0, tzinfo=UTC)
RESET = NOW + timedelta(hours=1)


def clock(at: datetime = NOW):
    return lambda: at.isoformat(timespec="seconds")


@dataclass
class FixedBudget:
    """A `GithubBudget` that answers one budget."""

    budget: Budget

    def current(self) -> Budget:
        return self.budget

    def stored(self) -> Budget:
        return self.budget


def with_resources(amount_of, reset: datetime, fetched_at: datetime) -> Budget:
    left = {r: ResourceBudget(amount_of(need), reset) for r, need in DELIVER_COST.items()}
    return Budget({"core": None, "graphql": None, "search": None, **left}, fetched_at)


def short(reset: datetime = RESET, fetched_at: datetime = NOW) -> Budget:
    """Every resource one point short of what a delivery asks for."""
    return with_resources(lambda need: need - 1, reset, fetched_at)


def enough(fetched_at: datetime = NOW) -> Budget:
    return with_resources(lambda need: need, RESET, fetched_at)


def ports_with(budget: Budget | None, at: datetime = NOW):
    return memory_ports(
        github_budget=None if budget is None else FixedBudget(budget), now=clock(at)
    )


# --- the fence on its own ---------------------------------------------------------------


def test_without_a_budget_port_the_fence_returns():
    fence(ports_with(None), DELIVER_COST)


@pytest.mark.parametrize(
    "budget",
    [UNKNOWN, short(fetched_at=NOW - timedelta(minutes=5)), enough()],
    ids=["unknown", "expired", "enough"],
)
def test_an_unknown_expired_or_sufficient_budget_returns(budget):
    fence(ports_with(budget), DELIVER_COST)


def test_a_fresh_short_budget_raises_with_the_reset():
    with pytest.raises(TrackerRateLimited) as stopped:
        fence(ports_with(short()), DELIVER_COST)
    assert stopped.value.resets_at == RESET
    assert "github budget short for" in str(stopped.value)


def test_a_fresh_short_budget_past_its_reset_returns():
    fence(ports_with(short(reset=NOW - timedelta(seconds=1))), DELIVER_COST)


def test_the_fence_reads_its_instant_from_ports_now_alone():
    # Short, and fresh at the port's instant, but that instant is past the reset: it starts.
    later = RESET + timedelta(seconds=1)
    fence(ports_with(short(fetched_at=later), at=later), DELIVER_COST)


# --- deliver ----------------------------------------------------------------------------

TASK = {
    "id": "GH-12",
    "title": "Dashboard",
    "description": "How is my gym doing.",
    "type": "feature",
    "sections": {"PM": "### Consolidated definition\n\nSix numbers."},
}


@pytest.fixture
def cfg(tmp_path):
    return Configuration(product_dir=tmp_path)


def no_write(ports):
    tracker = ports.tracker
    assert tracker.pull_requests == [] and tracker.comments == [] and tracker.labels == []
    assert ports.workspace.events == []


async def test_a_fresh_short_budget_pauses_the_delivery_with_the_reset_and_writes_nothing(cfg):
    ports = ports_with(short())
    patch = await deliver(TASK, cfg, ports)

    no_write(ports)
    assert patch["escalation_class"] == "failure" and patch["escalation_cause"] is None
    assert rules.auto_resumable({**TASK, **patch}) == "github_rate_limit"
    failure = [e for e in patch["pause_log"] if e["kind"] == "failure"][-1]
    assert failure["value"] == "github_rate_limit"
    assert failure["resets_at"] == RESET.isoformat()
    await escalate({**TASK, **patch}, cfg, ports)
    assert ports.tracker.labels == [] and ports.tracker.comments == []


async def test_an_unknown_budget_delivers(cfg):
    ports = ports_with(UNKNOWN)
    await deliver(TASK, cfg, ports)
    assert len(ports.tracker.pull_requests) == 1


async def test_a_short_budget_past_its_reset_delivers(cfg):
    ports = ports_with(short(reset=NOW - timedelta(seconds=1)))
    await deliver(TASK, cfg, ports)
    assert len(ports.tracker.pull_requests) == 1


# --- deliver resume ---------------------------------------------------------------------

HEAD = "a" * 40
REVIEW = rules.review_section("api")
SCENARIO = {
    "name": "sales-list",
    "volume": 100000,
    "volume_unit": "rows",
    "basis": "a year of sales",
    "budgets": [{"metric": "time", "limit": 200, "unit": "ms", "source": "issue", "basis": "x"}],
}
FULL_CHECKS = {
    "version": 1,
    "head": HEAD,
    "passed": True,
    "duration_s": 9.0,
    "declared": {"tests": "pytest"},
    "results": [{"name": "tests", "passed": True}],
    "witness": None,
}


def run(role, section=None, **more):
    return {"role": role, "section": section or role, "cost_usd": 0.1, "version": 1, **more}


def first_delivery(*extra_runs, **more):
    """An integrated task, all approved, the full run passed on its head, no pull request."""
    return {
        **TASK,
        "subtasks": {"api": {"status": "approved"}},
        "task_head": HEAD,
        "owner_rules_seen": HEAD,
        "full_checks": FULL_CHECKS,
        "runs": [run("Tech Lead", REVIEW), *extra_runs],
        **more,
    }


RESUME_STATES = {
    "no verifier": first_delivery(),
    "copy_review": first_delivery(
        run("Tech Writer", "Tech Writer: review"), flags={"touches_copy": True}
    ),
    "final_validation": first_delivery(
        run("PM", "PM: final validation"), flags={"touches_ui": True}
    ),
    "qa_performance": first_delivery(
        run("QA Performance", "QA Performance", perf_verdict="approved", perf_head=HEAD),
        performance=[SCENARIO],
    ),
}


@pytest.mark.parametrize("state", RESUME_STATES.values(), ids=RESUME_STATES.keys())
async def test_a_delivery_paused_by_the_fence_resumes_through_integrate_back_to_deliver(state, cfg):
    assert rules.verifiers_due(state) == ()
    ports = ports_with(short())
    patch = await deliver(state, cfg, ports)
    no_write(ports)
    paused = apply(state, patch)
    assert paused["escalation_class"] == "failure"

    resumed = apply(paused, rules.resumed(paused, None, at=NOW.isoformat(), by_poller=True))

    assert rules.resume_target(resumed) == "integrate"
    assert rules.after_integrate(resumed) == "deliver"
    assert resumed["runs"] == state["runs"]
    assert resumed["full_checks"] == state["full_checks"]
