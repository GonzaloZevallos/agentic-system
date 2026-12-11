"""Which names a check run can carry, read from a product's own workflows (GH-485). Pure:
the workflow texts come in, a verdict on the plan's `ci_required` names comes out; the
plan stage reads the files from the task base and `schemas.plan_check_for` calls `refusals`.

A check run is named after its job: the job's literal `name:` or, with none, its id; a
matrix job reports once per combination, `e2e (1)`. `ci.matches` reads a declared name as
the exact run or its matrix expansions `<name> (<values>)` (GH-535), so a matrix job's id is
a name the plan may ask for; the id of a job whose literal `name:` is another is the defect,
and this module says so while the plan is written. It only refuses what the workflows prove:
a reusable workflow (`uses:`), a name built from an expression or text that does not parse is
undecidable, and an undecidable name passes."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import yaml

WORKFLOWS_DIR = ".github/workflows"

Reason = Literal["named"]

_WORKFLOW_PATH = re.compile(r"\.github/workflows/[\w.-]+\.ya?ml")


def touched_workflows(texts: Iterable[str]) -> frozenset[str]:
    """The workflow files `texts` (a plan's `required_paths`, its subtasks' titles, briefs
    and seams) name: a plan that names one is taken to change it."""
    return frozenset(found for text in texts for found in _WORKFLOW_PATH.findall(text))


@dataclass(frozen=True)
class WrongId:
    """A job id no check run carries: its literal `name:` is what reports (`named`)."""

    reason: Reason
    literal_name: str
    file: str


@dataclass(frozen=True)
class WorkflowNames:
    """What the workflows prove about check-run names. `carriable`: names a job reports (a
    matrix job's name stands for all its expansions). `wrong_ids`: job ids that are provably
    not a check-run name. `undecidable`: some job reports under a name the text cannot
    settle."""

    carriable: frozenset[str]
    wrong_ids: Mapping[str, WrongId]
    undecidable: bool


def check_run_names(texts: Mapping[str, str]) -> WorkflowNames | None:
    """The names of the workflows in `texts` (path -> YAML text), or `None` when there is
    none, one does not parse or holds no `jobs`: nothing can be proved from it."""
    jobs: list[tuple[str, str, dict[str, Any]]] = []
    for path, text in texts.items():
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError:
            return None
        found = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(found, dict) or not found:
            return None
        for job_id, body in found.items():
            jobs.append((str(job_id), path, body if isinstance(body, dict) else {}))
    if not jobs:
        return None
    carriable: set[str] = set()
    undecidable = False
    verdicts: dict[str, tuple[str, str]] = {}
    for job_id, path, body in jobs:
        label = body.get("name")
        literal = None if label is None else str(label)
        if "uses" in body or (literal is not None and "${{" in literal):
            undecidable = True
        elif literal is not None and literal != job_id:
            verdicts[job_id] = (literal, path)
            carriable.add(literal)
        else:
            carriable.add(literal or job_id)
    wrong = {
        job_id: WrongId("named", literal, path)
        for job_id, (literal, path) in verdicts.items()
        if job_id not in carriable
    }
    return WorkflowNames(frozenset(carriable), wrong, undecidable)


def _limit_seconds(body: Mapping[str, Any]) -> int | None:
    """A job's own `timeout-minutes` in seconds: only a positive int or float (a bool is
    neither) counts; an expression, a string, zero, a negative or no key is `None`."""
    value = body.get("timeout-minutes")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return round(value * 60)


def job_limits(texts: Mapping[str, str], touched: frozenset[str]) -> Mapping[str, int | None]:
    """The job-level `timeout-minutes` of each check-run name of `texts` (path -> YAML text), in
    seconds (GH-1416): the literal `name:`, else the job id, as `check_run_names` names them.
    `None` for a name whose limit cannot be told: an expression, a string, a non-positive or
    absent value, a timeout set only on a step, one name declared in two workflows with different
    limits, and every job of a file in `touched` (it wins over another workflow declaring the
    same name). A `uses:` job and a name holding `${{` are left out; YAML that does not parse, or
    a file with no `jobs` mapping, makes the whole result empty. GitHub's 360-minute default is
    never assumed.

    Callers pass the workflows of the task base, as for `check_run_names`; `touched` is required
    and part 2 must derive it from the head's diff, never from the plan's text."""
    limits: dict[str, int | None] = {}
    for path, text in texts.items():
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError:
            return {}
        found = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(found, dict) or not found:
            return {}
        for job_id, body in found.items():
            job: Mapping[str, Any] = body if isinstance(body, dict) else {}
            label = job.get("name")
            literal = None if label is None else str(label)
            if "uses" in job or (literal is not None and "${{" in literal):
                continue
            name = literal or str(job_id)
            limit = None if path in touched else _limit_seconds(job)
            if name in limits and limits[name] != limit:
                limit = None
            limits[name] = limit
    return limits


def refusals(
    required: Iterable[str],
    workflow: WorkflowNames | None,
    stack_ci: Sequence[str],
    touched: frozenset[str],
) -> list[str]:
    """One readable reason per `required` name the workflows prove no check run carries,
    for a plan whose paths declare `touched` workflow files (a plan that changes the
    workflow may add the job it requires). Nothing is refused without a proof: no
    workflow read, an undecidable name, a stack `ci:` name, a touched workflow."""
    if workflow is None:
        return []
    reasons: list[str] = []
    for name in required:
        if name in workflow.carriable or name in stack_ci:
            continue
        wrong = workflow.wrong_ids.get(name)
        if wrong is not None:
            if wrong.file not in touched:
                reasons.append(_wrong_id_reason(name, wrong))
        elif not workflow.undecidable and not touched:
            reasons.append(_unknown_reason(name, workflow, stack_ci))
    return reasons


def _wrong_id_reason(name: str, wrong: WrongId) -> str:
    return (
        f"ci_required `{name}` is the id of a job in {wrong.file} whose check run is "
        f"named `{wrong.literal_name}`: CI names match exactly, so require "
        f"`{wrong.literal_name}`"
    )


def _unknown_reason(name: str, workflow: WorkflowNames, stack_ci: Sequence[str]) -> str:
    known = sorted({*workflow.carriable, *stack_ci})
    return (
        f"ci_required `{name}` is not a name any check run of this product's workflows can "
        f"carry; the names that can: {', '.join(f'`{k}`' for k in known)}. If the plan adds "
        f"the job, declare its workflow under {WORKFLOWS_DIR}/ in `required_paths`"
    )
