"""The notice around a reflection run: one issue after three failures in a row, closed by the
first reflection that works, and never a change to what the run returns or raises.

Seam: the public entry of `application/reflect_notice.py`."""

from __future__ import annotations

from dataclasses import replace

import pytest

from agentic.core.process.application.ports import ListMayBeCut
from agentic.core.process.application.reflect_notice import with_failure_notice
from agentic.core.process.application.reflect_run import Outcome
from agentic.core.process.domain import playbook as pb
from agentic.core.process.domain.landing import IssueRef
from agentic.core.process.domain.reflection_health import (
    NOTICE_MARKER,
    NOTICE_TITLE,
    ReflectionHealth,
)
from agentic.core.process.domain.tracker_refs import issue_number
from tests.fakes import FakeReflectionRecord, MemoryInbox, MemoryTracker

pytestmark = pytest.mark.anyio

PRODUCT = "0123456789ab"
NOW = "2026-12-01T10:00:00.000+00:00"
URL = "https://github.com/o/r/issues/7"
WORKED = Outcome(1, 0, read_playbooks=True)
NEUTRAL = Outcome(0, 0)


class World:
    """The notice's collaborators; the tracker's writes show in the inbox's listing."""

    def __init__(self, record: FakeReflectionRecord | None = None) -> None:
        self.record = record or FakeReflectionRecord()
        self.inbox = MemoryInbox()
        self.inbox.refs = []
        self.tracker = MemoryTracker(url=URL)
        self.tracker.inbox = self.inbox

    async def run(self, result: Outcome | BaseException) -> Outcome:
        async def reflection() -> Outcome:
            if isinstance(result, BaseException):
                raise result
            return result

        return await with_failure_notice(
            reflection(), self.record, self.inbox, self.tracker, PRODUCT, NOW
        )

    async def fail(self, error: Exception | None = None) -> None:
        error = error or ValueError("boom")
        with pytest.raises(type(error)) as caught:
            await self.run(error)
        assert caught.value is error

    def shows(self, *numbers: int, title: str = NOTICE_TITLE, body: str = NOTICE_MARKER) -> None:
        assert self.inbox.refs is not None
        self.inbox.refs += [
            IssueRef(f"https://github.com/o/r/issues/{n}", title, body) for n in numbers
        ]

    @property
    def health(self):
        return self.record.records[PRODUCT]


async def test_the_third_failure_opens_one_issue_a_later_one_updates_it_and_success_closes_it():
    world = World()

    await world.fail()
    await world.fail()
    assert world.inbox.refs_calls == 0 and world.tracker.opened_issues == []
    await world.fail()
    [(title, body)] = world.tracker.opened_issues
    assert title == NOTICE_TITLE and NOTICE_MARKER in body
    assert "3 runs in a row" in body and NOW in body and "the run raised ValueError" in body
    assert world.tracker.opened_label_sets == [()]
    assert (world.health.issue, world.health.pending) == (7, False)

    world.shows(7)  # the list now holds the opened issue
    await world.fail()
    [(number, updated)] = world.tracker.updated_bodies
    assert number == 7 and "4 runs in a row" in updated
    assert world.tracker.comments == [] and world.tracker.commented_issues == []
    assert len(world.tracker.opened_issues) == 1

    assert await world.run(WORKED) is WORKED
    assert world.tracker.closed_issues == ["GH-7"]
    assert "work" in world.tracker.close_comments["GH-7"]
    assert (world.health.streak, world.health.issue, world.health.pending) == (0, None, False)


def seeded(streak: int, *, pending: bool, **fails) -> World:
    health = ReflectionHealth(streak, None, "the run raised ValueError", NOW, pending)
    return World(FakeReflectionRecord({PRODUCT: health}, **fails))


def one_line(capsys, error_class: str) -> None:
    [line] = capsys.readouterr().err.splitlines()
    assert line.endswith(f": {error_class}")


def break_step(world: World, step: str) -> str:
    """Make one step of the notice fail; returns the class its stderr line must name."""
    if step == "load":
        world.record.load_error = OSError("unreadable")
    elif step == "save":
        world.record.save_error = OSError("read only")
    elif step == "lookup":
        world.inbox.refs_error = ValueError("gh failed")
    elif step == "cut list":
        world.inbox.refs_error = ListMayBeCut("cut")
    elif step == "open":
        world.tracker.open_issue_fails_on = {0}
    elif step == "update":
        world.shows(7)
        world.tracker.body_errors = {7}
    classes = {"load": "OSError", "save": "OSError", "cut list": "ListMayBeCut"}
    return classes.get(step, "ValueError")


def repair(world: World) -> None:
    world.record.load_error = world.record.save_error = world.inbox.refs_error = None
    world.tracker.open_issue_fails_on = set()
    world.tracker.body_errors = set()


@pytest.mark.parametrize("step", ["load", "save", "lookup", "cut list", "open", "update"])
async def test_a_failing_step_of_the_notice_leaves_the_original_exception_and_one_line(
    step, capsys
):
    world = seeded(2, pending=False)
    error_class = break_step(world, step)

    await world.fail(KeyError("a bug"))

    one_line(capsys, error_class)
    assert world.tracker.opened_issues == [] and world.tracker.updated_bodies == []
    if step not in ("load", "save"):
        assert (world.health.streak, world.health.pending) == (3, True)


@pytest.mark.parametrize("step", ["lookup", "cut list", "open", "update"])
@pytest.mark.parametrize("later", [NEUTRAL, ValueError("again")], ids=["neutral", "failure"])
async def test_a_later_run_pays_the_debt_of_a_failed_call(step, later, capsys):
    world = seeded(2, pending=False)
    break_step(world, step)
    await world.fail()
    repair(world)

    if isinstance(later, Exception):
        await world.fail(later)
    else:
        assert await world.run(later) is later

    paid = world.tracker.updated_bodies if step == "update" else world.tracker.opened_issues
    assert len(paid) == 1 and not world.health.pending
    assert world.health.streak == (4 if isinstance(later, Exception) else 3)


@pytest.mark.parametrize("step", ["load", "save"])
async def test_a_record_that_cannot_be_used_stops_the_notice_before_the_tracker(step, capsys):
    world = seeded(3, pending=True)
    error_class = break_step(world, step)

    assert await world.run(WORKED) is WORKED

    one_line(capsys, error_class)
    assert world.inbox.refs_calls == 0 and world.tracker.closed_issues == []
    repair(world)
    world.shows(7)
    await world.run(WORKED)
    assert world.tracker.closed_issues == ["GH-7"]


@pytest.mark.parametrize("later", [NEUTRAL, WORKED], ids=["neutral", "success"])
async def test_a_failed_close_keeps_the_outcome_and_the_debt_until_a_later_run(later, capsys):
    world = seeded(3, pending=False)
    world.shows(7)
    world.tracker.close_issue_failures = [ValueError("gh failed")]

    assert await world.run(WORKED) is WORKED

    one_line(capsys, "ValueError")
    assert (world.health.streak, world.health.pending) == (0, True)
    await world.run(later)
    assert world.tracker.closed_issues == ["GH-7"] and not world.health.pending


async def test_a_lookup_that_finds_nothing_to_close_clears_the_debt():
    world = World()

    await world.run(WORKED)

    assert world.inbox.refs_calls == 1 and world.tracker.closed_issues == []
    assert (world.health.streak, world.health.pending) == (0, False)
    await world.run(WORKED)
    assert world.inbox.refs_calls == 1


async def test_several_matches_update_the_lowest_and_close_all_and_others_are_left_alone():
    world = seeded(2, pending=False)
    world.shows(12, 9)
    world.shows(1, title="The playbook reflection keeps failing again")
    world.shows(2, body="no marker")

    await world.fail()

    [(number, _)] = world.tracker.updated_bodies
    assert number == 9 and world.tracker.opened_issues == [] and world.health.issue == 9
    await world.run(WORKED)
    assert world.tracker.closed_issues == ["GH-9", "GH-12"]
    # The tracker ignores an id it cannot parse, silently.
    assert [issue_number(i) for i in world.tracker.closed_issues] == [9, 12]


async def test_an_issue_closed_by_hand_gets_a_new_one_on_the_next_failure():
    world = seeded(2, pending=False)
    await world.fail()

    await world.fail()  # the list no longer holds the first one

    assert len(world.tracker.opened_issues) == 2 and world.tracker.updated_bodies == []


async def test_a_neutral_run_with_no_record_does_nothing():
    world = World()

    assert await world.run(NEUTRAL) is NEUTRAL

    assert world.record.saved == [] and world.inbox.refs_calls == 0


async def test_a_new_failure_below_the_threshold_leaves_a_debt_to_close_waiting():
    world = seeded(0, pending=True)
    world.shows(7)

    await world.fail()

    assert world.inbox.refs_calls == 0 and world.tracker.closed_issues == []
    assert (world.health.streak, world.health.pending) == (1, True)


async def test_a_neutral_run_below_the_threshold_leaves_the_record_and_the_tracker():
    world = seeded(1, pending=True)
    before = world.health

    await world.run(NEUTRAL)

    assert world.inbox.refs_calls == 0 and world.record.saved == [] and world.health == before


@pytest.mark.parametrize("stop", [KeyboardInterrupt(), SystemExit(2)])
async def test_a_base_exception_passes_through_with_the_record_unread_and_unwritten(stop, capsys):
    # A read would print the notice's own line.
    world = seeded(2, pending=True, load_error=RuntimeError("read"))

    with pytest.raises(type(stop)) as caught:
        await world.run(stop)

    assert caught.value is stop
    assert world.record.saved == [] and capsys.readouterr().err == ""


async def test_a_second_save_that_fails_after_the_open_does_not_open_a_second_issue(capsys):
    world = seeded(2, pending=False, save_error=OSError("full"), failing_save=2)

    await world.fail()

    one_line(capsys, "OSError")
    assert len(world.tracker.opened_issues) == 1 and world.health.pending
    repair(world)
    world.shows(7)
    await world.fail()
    assert len(world.tracker.opened_issues) == 1


async def test_a_second_save_that_fails_after_the_close_keeps_the_debt_for_a_neutral_run(capsys):
    world = seeded(3, pending=False, save_error=OSError("full"), failing_save=2)
    world.shows(7)

    assert await world.run(WORKED) is WORKED

    one_line(capsys, "OSError")
    assert world.tracker.closed_issues == ["GH-7"] and world.health.pending
    repair(world)
    world.inbox.refs = []  # the closed issue left the open list
    await world.run(NEUTRAL)
    assert world.tracker.closed_issues == ["GH-7"] and not world.health.pending


def broken_playbook_error() -> ValueError:
    with pytest.raises(ValueError) as caught:
        pb.read("items: [sekret-lesson: : :", "developer")
    return caught.value


@pytest.mark.parametrize(
    "error",
    [broken_playbook_error(), OSError(2, "No such file", "/tmp/sekret-lesson/reflected.yaml")],
    ids=["broken yaml", "temporary path"],
)
async def test_no_text_of_a_failure_reaches_the_issue_the_record_or_the_line(error, capsys):
    assert "sekret-lesson" in str(error)
    world = seeded(2, pending=False)
    await world.fail(error)
    world.shows(7)
    await world.fail(error)
    await world.run(WORKED)
    world.inbox.refs_error = error  # and the notice's own failure, on its stderr line
    world.record.records[PRODUCT] = replace(world.health, streak=2)
    await world.fail(error)

    written = [
        *world.tracker.opened_issues,
        *world.tracker.updated_bodies,
        world.tracker.close_comments,
        [health.to_data() for _, health in world.record.saved],
        capsys.readouterr().err,
    ]
    assert "sekret-lesson" not in str(written)
