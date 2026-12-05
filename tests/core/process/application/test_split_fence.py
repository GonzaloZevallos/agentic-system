"""`split` and the account budget (GH-1134): the fence before the first write, and the silent
`github_rate_limit` pause for a `TrackerRateLimited` at the fence or at any of its four tracker
steps, which used to be a `failure` escalation."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest

from agentic.core.process.application.ports import TrackerRateLimited
from agentic.core.process.application.split import SPLIT, split
from agentic.core.process.application.tracker_only import TRACKER_WORK
from agentic.core.process.domain import rate_limit, rules
from agentic.core.process.domain.github_budget import Budget, ResourceBudget, split_cost
from agentic.core.process.domain.task import apply
from agentic.shared.configuration import Configuration
from tests.fakes import memory_ports

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 5, 12, 0, 0, tzinfo=UTC)
RESET = NOW + timedelta(hours=1)
URL = "https://github.com/o/r/issues/{}"
PARTS = [{"title": f"Part {n}", "body": f"Do part {n}.", "depends_on": []} for n in range(1, 7)]
STATE = {
    "id": "GH-53",
    "title": "The whole app in English",
    "description": "Make the app English.",
    "status": "planned",
    "parts": PARTS,
    "invariants": [],
}
FIVE_OPEN = {**STATE, "split_issues": {str(n): URL.format(100 + n) for n in range(1, 6)}}


@dataclass
class FixedBudget:
    budget: Budget

    def current(self) -> Budget:
        return self.budget

    def stored(self) -> Budget:
        return self.budget


def budget_of(amount: int, reset: datetime = RESET) -> Budget:
    held = {r: ResourceBudget(amount, reset) for r in ("core", "graphql")}
    return Budget({"core": None, "graphql": None, "search": None, **held}, NOW)


def ports_with(budget: Budget | None):
    ports = memory_ports(
        github_budget=None if budget is None else FixedBudget(budget),
        now=lambda: NOW.isoformat(timespec="seconds"),
    )
    ports.tracker.issue_numbers_from = 106
    return ports


@pytest.fixture
def cfg(tmp_path):
    return Configuration(product_dir=tmp_path)


def no_tracker_write(ports):
    tracker = ports.tracker
    assert tracker.opened_issues == [] and tracker.comments == [] and tracker.labels == []


def last_failure(state):
    return [e for e in state["pause_log"] if e["kind"] == "failure"][-1]


# --- the fence ---------------------------------------------------------------------------


async def test_a_budget_of_exactly_what_one_part_costs_opens_only_part_six(cfg):
    ports = ports_with(budget_of(split_cost(1)["core"]))
    done = await split(FIVE_OPEN, cfg, ports)

    assert done["status"] == "split"
    assert [title for title, _ in ports.tracker.opened_issues] == ["Part 6"]


async def test_one_point_less_pauses_with_the_reset_and_writes_nothing_to_the_tracker(cfg):
    ports = ports_with(budget_of(split_cost(1)["core"] - 1))
    patch = await split(FIVE_OPEN, cfg, ports)

    no_tracker_write(ports)
    saved = ports.documents.saved[-1]
    assert patch["escalation_class"] == "failure" and patch["escalation_cause"] is None
    assert last_failure(saved)["value"] == "github_rate_limit"
    assert last_failure(saved)["resets_at"] == RESET.isoformat()
    assert rules.auto_resumable({**FIVE_OPEN, **patch}) == "github_rate_limit"


async def test_a_reset_beyond_the_wait_cap_pauses_without_one_and_writes_nothing(cfg):
    far = NOW + rate_limit.RATE_LIMIT_WAIT_MAX + timedelta(hours=1)
    ports = ports_with(budget_of(split_cost(1)["core"] - 1, reset=far))
    patch = await split(FIVE_OPEN, cfg, ports)

    no_tracker_write(ports)
    assert "resets_at" not in last_failure(ports.documents.saved[-1])
    assert rules.auto_resumable({**FIVE_OPEN, **patch}) == "github_rate_limit"


async def test_a_short_budget_past_its_reset_opens_part_six(cfg):
    ports = ports_with(budget_of(0, reset=NOW - timedelta(seconds=1)))
    done = await split(FIVE_OPEN, cfg, ports)

    assert done["status"] == "split"
    assert [title for title, _ in ports.tracker.opened_issues] == ["Part 6"]


async def test_the_fence_charges_the_base_when_no_part_is_left(cfg):
    everything = {**STATE, "split_issues": {str(n): URL.format(100 + n) for n in range(1, 7)}}
    ports = ports_with(budget_of(split_cost(0)["core"] - 1))
    patch = await split(everything, cfg, ports)

    assert ports.tracker.comments == []
    assert rules.auto_resumable({**everything, **patch}) == "github_rate_limit"


# --- every tracker step ends in the silent pause -----------------------------------------

LIMITED = TrackerRateLimited("gh: slow down")


def raises_limited(*_args, **_kwargs):
    raise LIMITED


def limit_open_issues(ports):
    ports.inbox.open_issues = raises_limited


def limit_open_issue(ports):
    ports.tracker.open_issue = raises_limited


def limit_comment_starting(prefix):
    def limit(ports):
        plain = ports.tracker.comment

        def comment(task_id, text):
            if text.startswith(prefix):
                raise LIMITED
            return plain(task_id, text)

        ports.tracker.comment = comment

    return limit


WITH_CHECKLIST = {**FIVE_OPEN, "tracker_checklist": ["Close #12 as superseded"]}
STEPS = {
    "open_issues": (FIVE_OPEN, limit_open_issues),
    "open_issue": (FIVE_OPEN, limit_open_issue),
    "checklist": (WITH_CHECKLIST, limit_comment_starting(TRACKER_WORK)),
    "split_comment": (FIVE_OPEN, limit_comment_starting(SPLIT)),
}


@pytest.mark.parametrize("step", STEPS)
async def test_a_rate_limit_at_a_tracker_step_is_the_silent_pause_and_keeps_the_parts(step, cfg):
    state, limit = STEPS[step]
    ports = ports_with(None)
    limit(ports)
    patch = await split(state, cfg, ports)

    saved = ports.documents.saved[-1]
    assert patch["escalation_class"] == "failure" and patch["escalation_cause"] is None
    assert last_failure(saved)["value"] == "github_rate_limit"
    assert rules.pause_kind(saved["pause_log"]) == "external"
    assert rate_limit.tracker_silent({**state, **patch})
    assert set(FIVE_OPEN["split_issues"]) <= set(saved["split_issues"])
    assert ports.tracker.labels == []


async def test_a_limit_mid_loop_after_an_earlier_failure_keeps_the_parts_opened_so_far(cfg):
    first = ports_with(None)
    first.tracker.open_issue_fails_on = {1}
    cut = await split(STATE, cfg, first)
    assert "part 2" in cut["escalated"]
    paused = apply(first.documents.saved[-1], cut)
    resumed = apply(paused, rules.resumed(paused, None, at=NOW.isoformat(timespec="seconds")))

    again = ports_with(None)
    again.tracker.issue_numbers_from = 102
    real = again.tracker.open_issue
    calls = []

    def open_issue(*args, **kwargs):
        calls.append(args[0])
        if len(calls) == 2:
            raise LIMITED
        return real(*args, **kwargs)

    again.tracker.open_issue = open_issue
    patch = await split(resumed, cfg, again)

    saved = again.documents.saved[-1]
    assert patch["escalation_class"] == "failure" and patch["escalation_cause"] is None
    assert last_failure(saved)["value"] == "github_rate_limit"
    assert sorted(saved["split_issues"]) == ["1", "2"]
    assert again.tracker.labels == []


async def test_a_paused_split_comment_resumes_posting_only_the_comment(cfg):
    first = ports_with(None)
    limit_comment_starting(SPLIT)(first)
    patch = await split(FIVE_OPEN, cfg, first)
    paused = apply(first.documents.saved[-1], patch)
    assert [t for t, _ in first.tracker.opened_issues] == ["Part 6"]

    resumed = apply(
        paused, rules.resumed(paused, None, at=NOW.isoformat(timespec="seconds"), by_poller=True)
    )
    assert rules.resume_target(resumed) == "split"
    again = ports_with(None)
    again.tracker.open_issue = raises_limited  # a second open_issue would pause again
    done = await split(resumed, cfg, again)

    assert done["status"] == "split"
    assert [text.startswith(SPLIT) for _, text in again.tracker.comments] == [True]


async def test_a_part_whose_marker_is_already_open_is_recorded_and_not_opened_again(cfg):
    ports = ports_with(None)
    found = URL.format(206)
    ports.inbox._open_issues = [(found, f"body\n\n{rules.split_marker('GH-53', 6, 1)}")]
    ports.tracker.open_issue = raises_limited
    done = await split(FIVE_OPEN, cfg, ports)

    assert done["status"] == "split"
    assert ports.documents.saved[-1]["split_issues"]["6"] == found
