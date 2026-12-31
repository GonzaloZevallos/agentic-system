"""The tests CI failed, on the way to a reopened Developer and back: the excerpt and the plan of
those tests from one log read, their run through the runner the delivery gate passes in, and
the counts-only record on the Developer's run with the section lines said of it. No port is
touched to run them: the gate launches each command under its own share."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from ..domain import ci_rerun as rerun
from ..domain.presubmit import CheckResult, RerunForm, rerun_form_command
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
        plan = rerun.build_plan(source, forms, logs)
    except Exception:
        # Logs nothing could be made of.
        plan = rerun.CiRerunPlan(source, {}, {"no_log": 1}, False)
    # `due` gave a source, so the red record is there.
    return excerpt, replace(plan, ran_head=state["full_checks"]["head"])


def run_ids(
    plan: rerun.CiRerunPlan,
    forms: Mapping[str, RerunForm],
    head: str,
    command_runner: Callable[[str, str], CheckResult],
    limit_s: float,
    clock: Callable[[], float],
) -> rerun.GateVerdict:
    """What one command per check of `plan.runnable` says of its ids on `head`, each command the
    check's rerun form over those ids alone, run by `command_runner(check name, command)`. No
    command starts once `limit_s` has passed since the first one started: the ids left are
    `time_limit`. An error stops the run and keeps what was judged; the ids left have no result.
    An abandoned gate is no `Exception` and goes through."""
    results: dict[str, dict[str, rerun.CiRerunResult]] = {}
    started: float | None = None
    for name, ids in plan.runnable.items():
        try:
            now = clock()
            if started is None:
                started = now
            if now - started >= limit_s:
                results[name] = dict.fromkeys(ids, "time_limit")
                continue
            form = forms[name]
            row = command_runner(name, rerun_form_command(form, ids))
            results[name] = rerun.judge(ids, row, form.test_id)
        except Exception:
            break
    return rerun.GateVerdict(head, results)


def recorded(
    patch: dict[str, Any],
    plan: rerun.CiRerunPlan | None,
    gate: rerun.GateVerdict | None,
    ports: Ports,
    path: Path,
) -> tuple[dict[str, Any], list[str]]:
    """`patch` with what became of `plan` on the run it wrote, about the head delivered at
    `path`, and the lines the Developer's section says of that same record. `gate` is what the
    delivery gate concluded. With no plan or no run, `patch` unchanged and no lines."""
    if plan is None or not patch.get("runs"):
        return patch, []
    record = rerun.verdict(plan, ports.workspace.head(path), gate=gate)
    runs = [*patch["runs"][:-1], {**patch["runs"][-1], "ci_rerun": record}]
    return {**patch, "runs": runs}, rerun.section_lines(record, plan.ran_head)
