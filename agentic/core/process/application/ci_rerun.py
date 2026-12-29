"""The tests CI failed, on the way to a reopened Developer: the excerpt and the plan of those
tests from one log read, and the counts-only record on the Developer's run. No command runs
and nothing is scheduled here."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..domain import ci_rerun as rerun
from ..domain.presubmit import RerunForm
from ..domain.task import TaskState
from . import ci_excerpt
from .ports import Ports


def excerpt_and_plan(
    state: TaskState, ports: Ports, unit: str, head: str, forms: Mapping[str, RerunForm]
) -> tuple[str, rerun.CiRerunPlan | None]:
    """The excerpt of `ci_excerpt.developer_excerpt` and the plan of the tests CI failed for
    `unit`, or no plan when their ids are not due. Blocking: the caller runs it in a thread.
    Never raises, and a failure over the ids costs the ids alone, never the excerpt."""
    try:
        source = rerun.due(state, unit)
        ids_need_logs = source is not None and rerun.reads_logs(source, forms)
    except Exception:
        source, ids_need_logs = None, False
    excerpt, logs = ci_excerpt.developer_excerpt_and_logs(
        state, ports, unit, head, ids_need_logs=ids_need_logs
    )
    if source is None:
        return excerpt, None
    try:
        return excerpt, rerun.build_plan(source, forms, logs)
    except Exception:
        # Logs nothing could be made of.
        return excerpt, rerun.CiRerunPlan(source, {}, {"no_log": 1}, False)


def recorded(
    patch: dict[str, Any], plan: rerun.CiRerunPlan | None, ports: Ports, path: Path
) -> dict[str, Any]:
    """`patch` with what became of `plan` on the run it wrote, about the head delivered at
    `path`; unchanged with no plan or no run."""
    if plan is None or not patch.get("runs"):
        return patch
    record = rerun.verdict(plan, ports.workspace.head(path))
    return {**patch, "runs": [*patch["runs"][:-1], {**patch["runs"][-1], "ci_rerun": record}]}
