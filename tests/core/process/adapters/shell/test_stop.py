"""`was_stopped`: was a child's death a stop? (GH-1622). A fake clock and sleep, no real time."""

from __future__ import annotations

import pytest

from agentic.core.process.adapters.shell import EventStopFlag, NullStopFlag
from agentic.core.process.adapters.shell.stop import was_stopped


class _Time:
    """A clock that only moves when slept on; sets `flag` once `set_at` seconds have gone."""

    def __init__(self, flag: EventStopFlag | None = None, set_at: float = 0.0) -> None:
        self.now = 0.0
        self.sleeps = 0
        self.flag = flag
        self.set_at = set_at

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps += 1
        self.now += seconds
        if self.flag is not None and self.now >= self.set_at:
            self.flag.set()


@pytest.mark.parametrize("code", [0, 1, -9, -15, 143])
def test_a_set_flag_is_a_stop_at_once_whatever_the_code(code):
    flag, time = EventStopFlag(), _Time()
    flag.set()
    assert was_stopped(code, flag, clock=time.clock, sleep=time.sleep) is True
    assert time.sleeps == 0


@pytest.mark.parametrize("code", [0, 1, 2, -9, -1, 137])
def test_any_other_code_is_not_a_stop_and_waits_for_nothing(code):
    time = _Time()
    assert was_stopped(code, EventStopFlag(), clock=time.clock, sleep=time.sleep) is False
    assert time.sleeps == 0


@pytest.mark.parametrize("code", [-15, 143])
def test_a_flag_that_can_never_be_set_is_never_waited_for(code):
    time = _Time()
    assert was_stopped(code, NullStopFlag(), clock=time.clock, sleep=time.sleep) is False
    assert time.sleeps == 0


@pytest.mark.parametrize("code", [-15, 143])
def test_a_terminated_child_is_a_stop_when_the_flag_arrives_within_the_bound(code):
    flag = EventStopFlag()
    time = _Time(flag, set_at=1.0)
    assert was_stopped(code, flag, clock=time.clock, sleep=time.sleep) is True
    assert time.now == pytest.approx(1.0, abs=0.06)


@pytest.mark.parametrize("code", [-15, 143])
def test_the_wait_gives_up_after_two_seconds_when_the_flag_never_arrives(code):
    time = _Time()
    assert was_stopped(code, EventStopFlag(), clock=time.clock, sleep=time.sleep) is False
    assert time.now == pytest.approx(2.0, abs=0.06)
