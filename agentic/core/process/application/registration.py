"""The wait for a spawned child to show up in the run registry (issue #137, GH-270): the
poller's after each spawn, and the `land` child's after it spawned the resume it owes. It
lives apart so the landing can use it without importing the poller."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from ..domain.rules import RunKind
from .ports import RunRegistry

REGISTER_WAIT_S = 60.0
REGISTER_POLL_INTERVAL_S = 1.0


@dataclass(frozen=True)
class ResumeStart:
    """What became of the resume a `land` spawned (GH-1555): `registered`, `exited` without
    ever registering, or `pending`, still alive and unregistered when the wait ran out.
    `detail` says why it exited, or where to look for a pending one."""

    state: Literal["registered", "exited", "pending"]
    detail: str = ""


def await_registration(
    registry: RunRegistry,
    task_id: str,
    timeout_s: float,
    sleep: Callable[[float], None],
    *,
    kind: RunKind | None = None,
    product: str | None = None,
    gone: Callable[[], bool] | None = None,
) -> bool:
    """Up to `timeout_s`, in `REGISTER_POLL_INTERVAL_S` steps, until a child of `task_id`
    shows up in `registry.live()` (Human decision, issue #137): so a second poll round never
    counts a slot this round's own spawn has not registered into yet, which is what let
    a round exceed `AGENTIC_MAX_CONCURRENT_RUNS` before this. `kind` and `product`, when
    given, narrow the match to that kind and that product (GH-270): the resume a land spawned
    is a `role` of its own product, never the land's own entry nor another product's task of
    the same id; with neither, any entry of the task id matches, as before. Returns whether it
    showed up in time -- best-effort only, the same shape `cli._registered`'s own write
    already has: a child that never registers within the timeout is not retried here,
    and the caller goes on rather than hang forever on one that crashed before it could.
    `gone`, when given, says the child's process has ended (GH-1555): the wait then stops
    early with `False`. It is asked only after the registry was read."""
    waited = 0.0
    while True:
        if any(
            r.task_id == task_id
            and (kind is None or r.kind == kind)
            and (product is None or r.product == product)
            for r in registry.live()
        ):
            return True
        if waited >= timeout_s or (gone is not None and gone()):
            return False
        sleep(REGISTER_POLL_INTERVAL_S)
        waited += REGISTER_POLL_INTERVAL_S
