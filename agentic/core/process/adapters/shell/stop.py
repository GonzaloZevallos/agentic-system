"""The two `StopFlag`s: the one only `run`/`resume` can mark, and the one that never is.

`NullStopFlag` is the default of every composition: a verb that is not `run` or `resume`
(`merge`, `land`, `perf`, `poll`, ...) cannot make `ShellCommands.run` raise `RunStopped`,
because nothing it holds can mark its flag. The marking one wraps a `threading.Event`, which
is safe to set from a signal handler's thread and to read from the thread of a command.

`was_stopped` answers whether a command that ended was stopped (GH-1622). A machine shutdown
can kill a command before the run hears of its own signal, so a death by SIGTERM (`-15`, or
`143` from a shell that waited for the killed process) waits up to 2 s for the flag before it
is read as the command's own result. A flag that can never be set is never waited for.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from ...application.ports import StopFlag

# What a command that SIGTERM ended returns: of the process itself, or of a shell that waited.
_TERMINATED = (-15, 143)
# How long such a death waits for the flag, and how often it looks.
_ARRIVAL_S = 2.0
_POLL_S = 0.05


class NullStopFlag:
    """A flag that is never set: `set()` does nothing."""

    def is_set(self) -> bool:
        return False

    def set(self) -> None:
        return None


class EventStopFlag:
    """A flag that can be set once and stays set."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def is_set(self) -> bool:
        return self._event.is_set()

    def set(self) -> None:
        self._event.set()


def was_stopped(
    returncode: int,
    stop: StopFlag,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """True when the flag is set, or arrives within the bound after a death by SIGTERM."""
    if stop.is_set():
        return True
    if isinstance(stop, NullStopFlag) or returncode not in _TERMINATED:
        return False
    deadline = clock() + _ARRIVAL_S
    while clock() < deadline:
        sleep(_POLL_S)
        if stop.is_set():
            return True
    return False
