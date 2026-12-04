"""`application.drawing_probe.screens_due_since` (GH-1400): the count of screens a head owes,
`None` (never 0) for any read that failed."""

from __future__ import annotations

from typing import Any, cast

import pytest

from agentic.core.process.application import drawing_probe
from agentic.core.process.domain.design import Capture, Design
from agentic.core.process.domain.task import TaskState
from tests.fakes import MemoryStack, memory_ports

HEAD = "a" * 40
MASTER = "b" * 40
DESIGN = Design(
    prototype="docs/design",
    entry="home.png",
    sample_app="run app",
    compare="uv run compare",
    captures=(
        Capture(image="docs/design/home.png", screen="Home", paths=("web/home*",)),
        Capture(image="docs/design/list.png", screen="List", paths=("web/list*",)),
    ),
)
RAW = cast(TaskState, {"id": "GH-9", "status": "ready_for_review"})


def _ports(design: Design | None = DESIGN, touched: tuple[str, ...] = ()) -> Any:
    ports = memory_ports(stack=MemoryStack(design=design))
    ports.workspace.touched_by[(MASTER, HEAD)] = touched
    return ports


@pytest.mark.parametrize(
    ("touched", "due"),
    [
        (("web/home.tsx",), 1),
        (("web/home.tsx", "web/list.tsx"), 2),
        (("web/home.tsx", "web/home.css"), 1),
        (("README.md",), 0),
        ((), 0),
        # a rename out of a captured file lists both paths; a deletion lists the path itself
        (("web/home.tsx", "web/other.tsx"), 1),
    ],
)
def test_it_counts_the_captures_the_diff_touches(touched, due):
    assert drawing_probe.screens_due_since(_ports(touched=touched), RAW, HEAD, MASTER) == due


def test_it_reads_the_diff_between_master_and_the_head():
    ports = _ports(touched=("web/home.tsx",))
    drawing_probe.screens_due_since(ports, RAW, HEAD, MASTER)
    assert ports.workspace.touched_reads == [(MASTER, HEAD)]


def test_a_failed_diff_is_unread_never_zero():
    ports = _ports()
    ports.workspace.touched_error = "boom"
    assert drawing_probe.screens_due_since(ports, RAW, HEAD, MASTER) is None


def test_an_absent_design_is_unread_never_zero():
    assert drawing_probe.screens_due_since(_ports(design=None), RAW, HEAD, MASTER) is None


def test_an_unreadable_stack_is_unread_never_zero():
    ports = _ports()

    def broken(revision: str) -> Design | None:
        raise ValueError("stack unreadable")

    ports.stack.design = broken
    assert drawing_probe.screens_due_since(ports, RAW, HEAD, MASTER) is None
