"""CLI. `agentic run "title" "description"` runs one task through the feature path;
`agentic run --issue N` takes both from GitHub issue N of the product repo, via `gh`.
`agentic resume --issue N` resumes that task where an escalation paused it (ADR-0003).
`agentic close --issue N` reads the human's verdict on that task's pull request off
`gh`, emits it and records the closure in the task document -- no role runs and no
graph is invoked, since there is nothing left to spend (Tech Lead plan, subtask
`close-command`).

A driving adapter: it parses arguments, builds the configuration and the ports, opens
the checkpointer and invokes the graph. What a resume does is decided in
`application.resume`; the graph calls are here.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, contextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from functools import partial
from pathlib import Path
from typing import Any, Literal, NamedTuple, NoReturn, cast, get_args

import anyio
import yaml
from dotenv import load_dotenv
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command, StateSnapshot
from pydantic import ValidationError

from . import composition
from .composition import GhWait, bind_task, default_ports, graph, poll_wiring
from .core.knowledge.domain import knowledge
from .core.knowledge.domain import stack as knowledge_stack
from .core.measurement.adapters.git.eval_roots import GitEvalRoots
from .core.measurement.adapters.langfuse.scores import LangfuseScores
from .core.measurement.adapters.otel import telemetry
from .core.measurement.adapters.otel.telemetry import InvocationKind
from .core.measurement.application import dashboards as dashboards_app
from .core.measurement.application import eval_commands
from .core.measurement.application.eval_commands import (
    _eval_score,
)
from .core.measurement.application.listing_reads import Stopped, read_listing
from .core.measurement.application.ports import NO_READS, EvalRoots, EvalSpawn, NoCache, Spend
from .core.measurement.domain import (
    evaluation,
    findings_report,
    playbook_window,
    shadow_report,
    stage_report,
    task_scores,
)
from .core.measurement.domain import metrics as delivery_metrics
from .core.measurement.domain.issue_listing import (
    ListedIssue,
    Missing,
    cost_line,
    needed_numbers,
    times_for,
)
from .core.process.adapters.filesystem import (
    FilesystemRunLock,
    FilesystemRunRegistry,
    FilesystemTaskDocuments,
    liveness,
)
from .core.process.adapters.filesystem.file_inbox import FileInbox
from .core.process.adapters.filesystem.heartbeats import FilesystemHeartbeats
from .core.process.adapters.filesystem.stage0_store import FilesystemStage0Store
from .core.process.adapters.git.workspace import GitError
from .core.process.adapters.langgraph.graph import ESCALATE, PIPELINE
from .core.process.adapters.reflection_record import FilesystemReflectionRecord
from .core.process.adapters.shell import EventStopFlag, NullStopFlag, inhibitor
from .core.process.adapters.telemetry import NoTelemetry, Telemetry
from .core.process.application import (
    archive,
    board_migrate,
    close_issues,
    reflect_run,
    release,
    stacked_start,
)
from .core.process.application import perf as perfmod
from .core.process.application import poll as pollmod
from .core.process.application import resume as resuming
from .core.process.application import stop as stopmod
from .core.process.application.budget_round import BudgetCarry, budget_round
from .core.process.application.conflict_record import ConflictCarry
from .core.process.application.delivered import files_patch, size_patch
from .core.process.application.drawing_probe import DrawingCarry
from .core.process.application.dry_run import DryRunRefused, read_only_ports
from .core.process.application.effective_limit import clear_limit, set_limit, show_limit
from .core.process.application.escalate import NEEDS_HUMAN
from .core.process.application.footprint_round import FootprintCarry
from .core.process.application.format_release import FormatReleaseCarry
from .core.process.application.landing import land
from .core.process.application.master_health import MasterRedCarry
from .core.process.application.merge import MEMBER_BUSY, MergeResult, merge_task
from .core.process.application.merge_batch import merge_batch
from .core.process.application.notify import NotifyCarry
from .core.process.application.ports import (
    GhCallLog,
    Heartbeats,
    IssueComment,
    LabelTimeline,
    Launcher,
    LockHeld,
    LockRecord,
    Ports,
    ProcessReaper,
    RateLimitWatch,
    ReflectionRecord,
    RunLock,
    RunRegistry,
    RunStopped,
    Stage0Store,
    StopFlag,
    TrackerCallFailed,
    TrackerRateLimited,
    Upstream,
)
from .core.process.application.preflight import (
    PLACEHOLDERS,
    declared_stack,
    declared_stack_of,
    docs_placeholders_missing,
    no_forbidden,
    no_setup,
    old_git,
    over_cap,
    owner_over_cap,
    preflight,
    product_name,
    refuse_its_own_checkout,
    unfixed_stage0,
)
from .core.process.application.reflect_notice import with_failure_notice
from .core.process.application.registration import (
    REGISTER_WAIT_S,
    ResumeStart,
    await_registration,
)
from .core.process.application.restore import restore_task
from .core.process.application.run_role import load_prompt
from .core.process.application.stack_review import stack_review as run_stack_review
from .core.process.application.stage0_rotate import rotate
from .core.process.application.worktree_sweep import SweepCarry
from .core.process.domain import (
    board_schema,
    experiment,
    lead_time,
    legacy_names,
    reaping,
    rules,
    size_budget,
    stack_signals,
    stacking,
)
from .core.process.domain import document as task_document
from .core.process.domain import landing as landing_rules
from .core.process.domain import stack_review as stack_review_texts
from .core.process.domain.gh_calls import GhConsumer
from .core.process.domain.github_budget import Unmeasured
from .core.process.domain.landing_order import Turn
from .core.process.domain.playbook import Delta, Playbook
from .core.process.domain.pull_memo import PullMemo
from .core.process.domain.rate_limit_wait import (
    RATE_WAIT_ENV,
    RateLimitReading,
    RateWait,
    advance,
    decode,
    encode,
    waiting,
)
from .core.process.domain.roles import LANDING_DIAGNOSER, ROLES
from .core.process.domain.stage0_rotation import (
    REEXEC_MARKER,
    REEXEC_PATH_VARS,
    Unreadable,
    heartbeat_key,
    inherited_zombies,
    reexec_argv,
    reexec_blocked,
    reexec_due,
    reexec_env,
)
from .core.process.domain.task import (
    ArmAssignment,
    Carried,
    PullRequest,
    TaskInput,
    TaskState,
    TrackerFailure,
    TrackerFailureRecord,
)
from .core.process.domain.terminal_states import TerminalMemo
from .core.process.domain.thread_memo import ThreadMemo
from .core.process.domain.tracker_refs import issue_number
from .shared import stage0 as stage0_paths
from .shared.configuration import (
    ENV_PREFIX,
    LOGS_DIR,
    Configuration,
    MissingProductDir,
    arm_input,
)
from .shared.environment import without_own_toolchain
from .shared.errors import CannotStart as CannotStart

# The eval commands moved to `eval_commands`; the old names stay here as the same objects.
# `_eval_score` and `_read_eval_set` are imported above and used
# here; the rest are only re-exported. `_eval_compare` is the wrapper below.
# The exit code of a stacked start that waits on its parent (GH-858): no document, branch or
# escalation is left behind, and the poller's launch schedule spaces the next try.
STACK_WAIT_EXIT = 3
UNKNOWN_SYSTEM_VERSION = eval_commands.UNKNOWN_SYSTEM_VERSION
_fmt_figure = eval_commands._fmt_figure
_bucket_documents = eval_commands._bucket_documents
_print_scorecard = eval_commands._print_scorecard
_print_role_usage = eval_commands._print_role_usage
_print_parallel_factor = eval_commands._print_parallel_factor

# The stack review's own corpus (ADR-0034): beside `.agentic/tasks/`, never inside it,
# so `close --all`, `eval score` and `_bucket_documents` -- which reach the task corpus
# through `documents.ids()` -- stay blind to it (`document.relative_path`/
# `FilesystemTaskDocuments`'s own `subdir` keyword).
STACK_REVIEWS_SUBDIR = Path(".agentic/stack-reviews")

Checkpointer = Callable[[Configuration, str], AbstractAsyncContextManager[BaseCheckpointSaver]]
# Re-execs `argv` (already stripped of `--detach`) detached from this session and
# returns the child's pid: the shape `checkpointer` already uses, injectable on
# `_run`/`_resume` so a test asserts argv and redirection without spawning anything
# (Tech Lead plan, subtask `--detach`).
Spawner = Callable[[list[str], str], int]

# What the lock claims, said whenever it refuses (Tech Lead plan, subtask `run-lock`):
# it protects one CLI invocation from another, nothing a `langgraph dev` server runs.
LOCK_SCOPE = (
    "the lock protects `agentic run`/`agentic resume`/`agentic close`/`agentic eval run` "
    "invocations from each other; a `langgraph dev` server holds every thread in one "
    "process and is not covered by it"
)


def no_brief(ports: Ports) -> str | None:
    """Why this run reads no Brief, or None when one is on disk (ADR-0025). Never a
    refusal, the same fact `no_setup` is: a product that has not written one yet still
    runs, one warning line at a time, until its human writes one. The verdict on a
    Brief that IS present belongs to `brief_refusal`, not here."""
    if ports.knowledge.brief() is not None:
        return None
    return (
        "the product has no BRIEF.md: PM and the Tech Lead decide with no north star "
        "(ADR-0025). Write it at the product's root, and commit it:\n\n"
        + knowledge.DEFAULT_BRIEF_TEMPLATE.read_text(encoding="utf-8")
    )


def brief_refusal(ports: Ports) -> str | None:
    """Why the product's own `BRIEF.md` cannot be used, or None when it is absent (that
    is `no_brief`'s fact) or valid. The one join of the pure verdict
    (`core.knowledge.domain.knowledge.brief_refusal`) with the port that reads the
    text (ADR-0025): raised on `run`, printed on `resume`, in `main`'s per-command
    layer, next to `no_forbidden`'s own split."""
    text = ports.knowledge.brief()
    return None if text is None else knowledge.brief_refusal(text)


def _warn_docs_prompts(ports: Ports, revision: str) -> None:
    """Say, on stderr, each Tech Lead prompt that lacks the placeholder of the written-docs
    rules while the product declares `docs`. Never a refusal."""
    for message in docs_placeholders_missing(ports, revision):
        print(f"agentic: {message}", file=sys.stderr)


def _warn_over_cap(ports: Ports, revision: str) -> None:
    """Say, on stderr, each criteria document past the line cap at `revision` (GH-295,
    ADR-0055). Never a refusal, and an unreadable revision says nothing: the stack read
    just before it already refused what could be refused."""
    try:
        messages = [*over_cap(ports, revision), *owner_over_cap(ports, revision)]
    except GitError:
        return
    for message in messages:
        print(f"agentic: {message}", file=sys.stderr)


def _warn_no_tty(detach: bool) -> None:
    """The fact `run`/`resume`/`eval run` share: a process with no TTY and no
    `--detach` dies the moment its session closes (2026-09-15). Factored out so `eval
    run` prints the identical line without joining the `preflight` gate `eval` skips
    entirely (Tech Lead plan, subtask `eval-cli`)."""
    if not detach and not sys.stdin.isatty():
        print(
            "agentic: no TTY and no --detach: this process dies if its session "
            "closes (2026-09-15); pass --detach to survive it",
            file=sys.stderr,
        )


# 2026-10-05 rename: a checkpoint written before it still names the old role
# (`legacy_names.RENAME_CAUSE`, the one place the old name is spelled out), and
# `aupdate_state` with translated values is never used on an existing thread -- the
# `operator.add`/`merge` reducers (`TaskState.change_history`/`.changes_requested`/
# `.design_items`/`.pause_log`) would duplicate runs, failures and cost. A paused
# snapshot (`snapshot.interrupts` non-empty) takes the document branch instead, exactly
# as `--from-document` does; a crashed one (no interrupt) has nothing to reseed from
# safely and refuses.
_LEGACY_DISAGREEMENT_CAUSE = (
    f"this task's checkpoint {legacy_names.RENAME_CAUSE}; it resumes from its "
    "document, which was checked against git:"
)


def _legacy_crashed_message(task_id: str, ports: Ports) -> str:
    flag = resuming.issue_flag(task_id, ports)
    return (
        f"{task_id}'s checkpoint {legacy_names.RENAME_CAUSE}, and it crashed rather "
        f"than paused: resume it with `agentic resume {flag} --from-document`."
    )


LAND_TURNS: tuple[Turn, ...] = tuple(turn for turn in get_args(Turn) if turn != "waiting")
"""The turns `agentic land --turn` takes: every `Turn` but `waiting`, which no land step runs."""


@dataclass(frozen=True)
class CommandTree:
    """The argparse tree of `agentic`, built without running anything: the root parser and
    every command and sub-command by its path (`("eval", "run")`), in creation order."""

    root: argparse.ArgumentParser
    commands: Mapping[tuple[str, ...], argparse.ArgumentParser]


def build_parser() -> CommandTree:
    """The whole command line, and nothing else: it reads no environment, so the docs
    generator can walk it as `main()` does."""
    root = argparse.ArgumentParser(prog="agentic")
    commands: dict[tuple[str, ...], argparse.ArgumentParser] = {}

    def add(
        path: tuple[str, ...], subparsers: Any, name: str, **kwargs: Any
    ) -> argparse.ArgumentParser:
        created: argparse.ArgumentParser = subparsers.add_parser(name, **kwargs)
        commands[path] = created
        return created

    sub = root.add_subparsers(dest="command", required=True)
    run = add(("run",), sub, "run", help="run one task through the feature path")
    run.add_argument("title", nargs="?")
    run.add_argument("description", nargs="?")
    run.add_argument(
        "--issue",
        type=int,
        metavar="N",
        help="take title and description from GitHub issue N of the product repo (needs gh)",
    )
    run.add_argument(
        "--issue-input",
        metavar="FILE",
        help="take the task from this frozen entry file instead of a GitHub issue "
        "(an evaluation run's input; `eval run` writes it)",
    )
    run.add_argument(
        "--fresh",
        action="store_true",
        help="start over a task that is paused or ran before: its checkpoint is dropped and "
        "its previous branches, if any, archived under archive/run<N>-<sha>/ before a fresh "
        "run begins",
    )
    run.add_argument(
        experiment.ARM_FLAG,
        metavar="NAME",
        help="run the task as this arm of the product's experiment: its switches are written "
        "to the task's document and applied to every role (refused when the environment sets "
        "a switch the experiment's arms name)",
    )
    run.add_argument(
        experiment.EXPERIMENT_FILE_FLAG,
        metavar="PATH",
        help="the experiment declaration to read the arm from "
        "(default: <product>/.agentic/experiment.yaml)",
    )
    resume = add(("resume",), sub, "resume", help="resume the task of issue N where it paused")
    resume.add_argument("--issue", type=int, metavar="N", required=True)
    resume.add_argument(
        "--task-budget",
        type=float,
        metavar="USD",
        help="raise the task cap for this run, never lower it (AGENTIC_TASK_BUDGET_USD)",
    )
    resume.add_argument(
        "--estimate",
        type=_positive_usd,
        metavar="USD",
        help="the cost estimate to put in force when the task paused at the cap of its "
        "estimate (default: the one the task proposed); an error on any other pause. "
        "--task-budget governs only the flat task cap",
    )
    resume.add_argument(
        "--drawing",
        action="append",
        default=[],
        metavar="N=VERDICT",
        help="answer departure N from an approved drawing: N=accept or N=reject; repeat it for "
        "each number (an error on a task not paused on drawing departures)",
    )
    resume.add_argument(
        "--from-document",
        action="store_true",
        help="seed the state from the task document instead of the checkpoint",
    )
    resume.add_argument(
        "--dry-run", action="store_true", help="show what would resume and stop, spending nothing"
    )
    resume.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    resume.add_argument(
        "--by-poller",
        action="store_true",
        help="the poller spawned this resume (GH-466): it does not reset the retake budget",
    )
    close = add(
        ("close",),
        sub,
        "close",
        help="record the human's verdict on a task's pull request and close it",
    )
    close.add_argument("--issue", type=int, metavar="N")
    close.add_argument(
        "--all",
        action="store_true",
        help="close every task document with a pull request and no recorded closure "
        "(Tech Lead plan, subtask `close-all`)",
    )
    close.add_argument("--product-dir", help="root of the product repo (AGENTIC_PRODUCT_DIR)")
    merge = add(
        ("merge",),
        sub,
        "merge",
        help="merge a task's approved pull request when the checks pass on its head merged "
        "with the upstream master (GH-178, ADR-0045); the poller spawns it, nobody else needs to",
    )
    merge.add_argument("--issue", type=int, metavar="N", required=True)
    merge.add_argument(
        "--batch",
        type=_batch_members,
        metavar="N,N",
        help="the members of a green landing batch, in order (GH-1482, ADR-0121): each one is "
        "merged only on the batch's run, and the first that is not merged ends the command; "
        "--issue is the task the command is registered under",
    )
    merge.add_argument("--product-dir", help="root of the product repo (AGENTIC_PRODUCT_DIR)")
    land = add(
        ("land",),
        sub,
        "land",
        help="take the landing step for a task's approved pull request that the automatic "
        "merge refused (GH-239, ADR-0048); the poller spawns it, nobody else needs to",
    )
    land.add_argument("--issue", type=int, metavar="N", required=True)
    land.add_argument("--product-dir", help="root of the product repo (AGENTIC_PRODUCT_DIR)")
    land.add_argument(
        "--turn",
        choices=LAND_TURNS,
        default="head",
        help="whose turn the step is taken for: head (the default) or conflict_lane, the "
        "conflict-lane sync of a landing-order member that is not the head (GH-1303); the "
        "poller passes it only from GH-1335",
    )
    land.add_argument(
        "--run-kind",
        choices=("land_checks", "land_model"),
        default="land_model",
        help="the kind this child registers under, set by the poller at spawn: land_checks "
        "for a step that runs no model, land_model (the default) for any other",
    )
    restore = add(
        ("restore",),
        sub,
        "restore",
        help="bring an archived, approved task back from its archive/run<N>-<sha> refs -- "
        "branches, document and pull request -- so it can land without a fresh run (GH-406)",
    )
    restore.add_argument("--issue", type=int, metavar="N", required=True)
    restore.add_argument(
        "--from",
        dest="archive",
        metavar="archive/run<N>-<sha>",
        required=True,
        help="the prefix the archived run's branches live under",
    )
    restore.add_argument("--product-dir", help="root of the product repo (AGENTIC_PRODUCT_DIR)")
    stop_parser = add(
        ("stop",),
        sub,
        "stop",
        help="stop the run of issue N on purpose and mark it so the poller never retakes it "
        "(GH-466); `agentic resume --issue N` continues it",
    )
    stop_parser.add_argument("--issue", type=int, metavar="N", required=True)
    stop_parser.add_argument("--product-dir", help="root of the product repo (AGENTIC_PRODUCT_DIR)")
    eval_parser = add(
        ("eval",), sub, "eval", help="drive or score README.md 9's fixed five-task evaluation set"
    )
    eval_sub = eval_parser.add_subparsers(dest="eval_command", required=True)
    eval_run = add(
        ("eval", "run"),
        eval_sub,
        "run",
        help="run every entry of the evaluation set from its pinned base, once per arm, "
        "each in its own root and one at a time",
    )
    eval_run.add_argument(
        "--experiment",
        metavar="ID",
        help="run each entry once per arm of this experiment (master's "
        ".agentic/experiment.yaml); without it, once as `default`",
    )
    eval_run.add_argument(
        "--budget",
        type=float,
        metavar="USD",
        required=True,
        help="stop launching further tasks once the observed spend would exceed this",
    )
    eval_run.add_argument(
        "--yes",
        action="store_true",
        help="confirm the estimated spend; required to launch anything",
    )
    eval_run.add_argument(
        "--dry-run",
        action="store_true",
        help="show the set, the resolved issues and the estimate, spending nothing",
    )
    eval_run.add_argument(
        "--detach",
        action="store_true",
        help="detach this eval driver (setsid), print the pid and the log path, and exit",
    )
    eval_run.add_argument(
        "--set", metavar="PATH", help="override the product's own .agentic/eval-set.yaml"
    )
    eval_run.add_argument("--product-dir", help="root of the product repo (AGENTIC_PRODUCT_DIR)")
    eval_score = add(
        ("eval", "score"),
        eval_sub,
        "score",
        help="write one JSONL line per evaluation-set task, read off its own document",
    )
    eval_score.add_argument(
        "--out", metavar="PATH", required=True, help="destination JSONL; refuses if it exists"
    )
    eval_score.add_argument(
        "--set", metavar="PATH", help="override the product's own .agentic/eval-set.yaml"
    )
    eval_score.add_argument("--product-dir", help="root of the product repo (AGENTIC_PRODUCT_DIR)")
    eval_compare = add(
        ("eval", "compare"),
        eval_sub,
        "compare",
        help="ADR-0028's scorecard for two baselines, from task documents and local git alone",
    )
    eval_compare.add_argument("frm", metavar="from", nargs="?", help="the baseline compared from")
    eval_compare.add_argument(
        "to", metavar="to", nargs="?", help="the baseline compared against `from`"
    )
    eval_compare.add_argument(
        "--experiment",
        metavar="ID",
        help="compare the arms of one experiment against each other (instead of two baselines)",
    )
    eval_compare.add_argument(
        "--product-dir", help="root of the product repo (AGENTIC_PRODUCT_DIR)"
    )
    eval_compare.add_argument(
        "--system-repo",
        metavar="PATH",
        help="the system checkout to resolve a document's own system_commit against "
        "(defaults to the pinned stage0 checkout)",
    )
    eval_findings = add(
        ("eval", "findings"),
        eval_sub,
        "findings",
        help="where important findings and returns come from, over the task documents "
        "closed in a window (GH-354); reads documents only",
    )
    eval_findings.add_argument("--since", required=True, metavar="DATE", help="first day, ISO")
    eval_findings.add_argument("--until", required=True, metavar="DATE", help="last day, ISO")
    eval_findings.add_argument(
        "--product-dir",
        "--product",
        dest="product_dir",
        help="root of the product repo (AGENTIC_PRODUCT_DIR)",
    )
    eval_shadow = add(
        ("eval", "shadow"),
        eval_sub,
        "shadow",
        help="what the single review missed that its shadow found, over the task documents "
        "with shadow reviews (GH-473); reads documents only",
    )
    eval_shadow.add_argument(
        "--product-dir",
        "--product",
        dest="product_dir",
        help="root of the product repo (AGENTIC_PRODUCT_DIR)",
    )
    stack = add(("stack",), sub, "stack", help="the product's own stack (ADR-0034)")
    stack_sub = stack.add_subparsers(dest="stack_command", required=True)
    stack_review = add(
        ("stack", "review"),
        stack_sub,
        "review",
        help="the Tech Lead in proactive mode decides whether the product's stack "
        "still fits its Brief; never a direct change, always a proposal issue",
    )
    stack_review.add_argument(
        "--product-dir", help="root of the product repo (AGENTIC_PRODUCT_DIR)"
    )
    stack_review.add_argument(
        "--reason",
        metavar="TEXT",
        help="a reason of your own; counts as a trigger on its own and is reproduced "
        "verbatim among the signals in the issue body",
    )
    stack_review.add_argument(
        "--dry-run",
        action="store_true",
        help="show which signals hold, the anchor and what would be opened; spends "
        "nothing, takes no lock, writes no file and makes no `gh` call",
    )
    stage0_parser = add(
        ("stage0",), sub, "stage0", help="the stage0 checkouts the pollers run from (GH-622)"
    )
    stage0_sub = stage0_parser.add_subparsers(dest="stage0_command", required=True)
    stage0_rotate = add(
        ("stage0", "rotate"),
        stage0_sub,
        "rotate",
        help="move stage0's `current` to the newest green commit of master, smoked first; "
        "every outcome that keeps `current` exits 0",
    )
    stage0_rotate.add_argument(
        "--root",
        type=Path,
        default=stage0_paths.DEFAULT_ROOT,
        metavar="DIR",
        help="the rotation root (default ~/.agentic-stage0s)",
    )
    stage0_smoke = add(
        ("stage0", "smoke"),
        stage0_sub,
        "smoke",
        help="prove this stage starts and can read a product: the real preflight over ports that "
        "make no tracker, inbox or board call; exits 0, or non-zero on any failure",
    )
    stage0_smoke.add_argument(
        "--product-dir", required=True, help="root of the product repo (AGENTIC_PRODUCT_DIR)"
    )
    board = add(("board",), sub, "board", help="the GitHub Project board (GH-1166)")
    board_sub = board.add_subparsers(dest="board_command", required=True)
    board_migrate_parser = add(
        ("board", "migrate"),
        board_sub,
        "migrate",
        help="move the Project (AGENTIC_BOARD_PROJECT) to the five Etapa options and the renamed "
        "blocking-reason text field; a dry run unless --apply; run by a person, never by "
        "the poller",
    )
    board_migrate_parser.add_argument(
        "--apply", action="store_true", help="write the steps to the Project (default: print them)"
    )
    board_migrate_parser.add_argument(
        "--product-dir", help="root of the product repo (AGENTIC_PRODUCT_DIR)"
    )
    scores = add(("scores",), sub, "scores", help="a task's numbers as Langfuse scores (GH-273)")
    scores_sub = scores.add_subparsers(dest="scores_command", required=True)
    scores_backfill = add(
        ("scores", "backfill"),
        scores_sub,
        "backfill",
        help="write the scores of every finished task document of the product, once; a "
        "rerun sends the same ids, so it fills gaps and never duplicates",
    )
    scores_backfill.add_argument(
        "--product-dir", help="root of the product repo (AGENTIC_PRODUCT_DIR)"
    )
    scores_backfill.add_argument(
        "--dry-run",
        action="store_true",
        help="read every document, pull request and issue and print what would be written; "
        "writes nothing to Langfuse",
    )
    dashboards = add(
        ("dashboards",), sub, "dashboards", help="the Langfuse dashboards as code (GH-274)"
    )
    dashboards_sub = dashboards.add_subparsers(dest="dashboards_command", required=True)
    dashboards_apply = add(
        ("dashboards", "apply"),
        dashboards_sub,
        "apply",
        help="write the one dashboard, the same for both products, into the local "
        "Langfuse's Postgres, idempotently (ADR-0051)",
    )
    dashboards_apply.add_argument(
        "--product-dir", help="root of the product repo (AGENTIC_PRODUCT_DIR)"
    )
    dashboards_apply.add_argument(
        "--dry-run",
        action="store_true",
        help="print what would be created, updated and deleted; writes nothing",
    )
    dashboards_apply.add_argument(
        "--verify",
        action="store_true",
        help="also count the rows each widget reads in ClickHouse; a widget that reads none "
        "fails unless its score is omitted by design",
    )
    poll_parser = add(
        ("poll",),
        sub,
        "poll",
        help="a long-lived process per product (GH-137): closes merged pull requests, "
        "retakes a pause an external API cut caused once its own wait elapses, and "
        "launches the next unblocked issue; role runs never pass the effective run limit "
        "(`agentic runs-limit`; AGENTIC_MAX_CONCURRENT_RUNS is its last fallback), plus one "
        "reserved slot that only a land step for a delivered task may use (`rules.LAND_HEADROOM`, "
        "ADR-0045), while a merge or checks-only land child runs beside them, at most one per "
        "machine",
    )
    poll_parser.add_argument("--product-dir", help="root of the product repo (AGENTIC_PRODUCT_DIR)")
    poll_parser.add_argument(
        "--detach",
        action="store_true",
        help="detach this poller (setsid), print the pid and the log path, and exit",
    )
    poll_parser.add_argument(
        "--interval",
        type=float,
        default=60.0,
        metavar="SECONDS",
        help="how long to wait between rounds (default 60)",
    )
    poll_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="with --once: one round from reads only, printing what it would do and writing "
        "nothing; the upstream fetch is the one exception. The six sweeps are skipped, so a "
        "blocker the live close sweep would close does not release its dependent (GH-348), "
        "and the first-seen exempt stamp is not recorded; exits 1 if a call was unclassified",
    )
    poll_parser.add_argument(
        "--once", action="store_true", help="run one round and exit (only with --dry-run)"
    )
    reflect = add(
        ("reflect",),
        sub,
        "reflect",
        help="what closed tasks' returns teach each role (ADR-0043): candidate playbook "
        "deltas on the branch agentic/playbook, in one pull request for a person to merge",
    )
    reflect.add_argument("--product-dir", help="root of the product repo (AGENTIC_PRODUCT_DIR)")
    reflect_scope = reflect.add_mutually_exclusive_group(required=True)
    reflect_scope.add_argument("--issue", type=int, metavar="N", help="reflect on issue N's task")
    reflect_scope.add_argument(
        "--all", action="store_true", help="reflect on every eligible closed task, up to the cap"
    )
    reflect.add_argument(
        "--since",
        metavar="YYYY-MM-DD",
        help="reach back to tasks closed on or after this day (the first run reflects "
        "nothing older than itself otherwise)",
    )
    perf_parser = add(
        ("perf",),
        sub,
        "perf",
        help="measure a product against the performance budgets its stack declares "
        "(GH-318, ADR-0059); exits 0 within, 1 over, 2 inconclusive, 3 refused",
    )
    perf_parser.add_argument("product", help="the product's name, as its stack declares it")
    perf_parser.add_argument("scenario", nargs="?", help="one scenario; default every one")
    perf_parser.add_argument("--product-dir", help="root of the product repo (AGENTIC_PRODUCT_DIR)")
    perf_parser.add_argument(
        "--revision", metavar="SHA", help="the code under test (default HEAD); the harness is HEAD"
    )
    perf_parser.add_argument(
        "--overlay",
        action="append",
        default=[],
        metavar="PATH",
        help="copy PATH from the product's HEAD into the measured checkout (repeatable)",
    )
    runs_limit = add(
        ("runs-limit",),
        sub,
        "runs-limit",
        help="this machine's run limit: how many runs every product's poller keeps alive at "
        "once; the evaluation launcher does not obey it yet (#1641)",
    )
    runs_limit_sub = runs_limit.add_subparsers(dest="runs_limit_command", required=True)
    runs_limit_set = add(
        ("runs-limit", "set"),
        runs_limit_sub,
        "set",
        help="set the limit by hand; the next poll round obeys it, the evaluation launcher does "
        "not yet (#1641)",
    )
    runs_limit_set.add_argument("value", type=int, metavar="N", help="runs at once, 1 or more")
    runs_limit_set.add_argument(
        "--until",
        metavar="TIME",
        help="ISO 8601 instant the value ends at, local time when it has no zone; default no end",
    )
    add(
        ("runs-limit", "auto"),
        runs_limit_sub,
        "auto",
        help="remove the value set by hand",
    )
    add(
        ("runs-limit", "show"),
        runs_limit_sub,
        "show",
        help="print the limit in force, its source, its end and where it is stored",
    )
    # Only this instance: a bad flag on `perf` is a refusal (3), on every other verb it stays 2.
    perf_parser.error = partial(_perf_usage_error, perf_parser)
    for command in (run, resume):
        command.add_argument("--product-dir", help="root of the product repo (AGENTIC_PRODUCT_DIR)")
        command.add_argument(
            "--verbose", action="store_true", help="stream each role's generation to stderr"
        )
        command.add_argument(
            "--detach",
            action="store_true",
            help="detach from this session (setsid), print the pid and the log path, and exit",
        )
    return CommandTree(root=root, commands=commands)


def main() -> None:
    # `.env` in the working directory, if any. Real env vars win over it.
    load_dotenv()
    # `uv run agentic` activated our venv; nothing we spawn in the product (git, a
    # role running its tests) may inherit it. The SDK copies this process's whole
    # environment into every role's, so the scrub is here, once, after `.env` so
    # nothing reintroduces it and before anything runs.
    _replace_environ(without_own_toolchain(os.environ))
    tree = build_parser()
    parser = tree.root
    run = tree.commands[("run",)]
    resume = tree.commands[("resume",)]
    close = tree.commands[("close",)]
    eval_run = tree.commands[("eval", "run")]
    perf_parser = tree.commands[("perf",)]
    poll_parser = tree.commands[("poll",)]
    # `parse_args` minus its last line: the root parser reports a flag a subparser did not
    # recognise, so `perf` has to get it back to answer with its own exit code.
    args, unrecognized = parser.parse_known_args()
    if unrecognized:
        owner = perf_parser if args.command == "perf" else parser
        owner.error(f"unrecognized arguments: {' '.join(unrecognized)}")

    if args.command == "perf":
        sys.exit(_perf_main(args))
    if args.command == "runs-limit":
        sys.exit(_runs_limit(args))
    if args.command == "board":
        sys.exit(_board_migrate(args))
    if args.command == "stage0":
        if args.stage0_command == "smoke":
            sys.exit(_stage0_smoke(args.product_dir))
        sys.exit(_stage0_rotate(args.root))
    if args.command == "run":
        if args.issue_input is not None:
            if args.issue is not None or args.title is not None:
                run.error("--issue-input replaces the title, the description and --issue")
        elif args.issue is None and (args.title is None or args.description is None):
            run.error("give a title and a description, or --issue N")
        if args.issue is not None and args.title is not None:
            run.error("--issue replaces the title and description; give one or the other")
    elif args.command == "resume":
        # A detached child has no stdin: neither to confirm on nor to report a dry-run
        # to, so both are rejected before anything is spent (Tech Lead plan, `--detach`).
        if args.detach and args.dry_run:
            resume.error("--detach and --dry-run are exclusive: --dry-run has no child to report")
        if args.detach and not args.yes:
            resume.error("--detach requires --yes: a detached child has no stdin to confirm on")
    elif args.command == "poll":
        if args.dry_run != args.once:
            poll_parser.error("--dry-run and --once go together: --once is only a dry round")
        if args.dry_run and args.detach:
            poll_parser.error("--detach and --dry-run are exclusive: --dry-run has no child")
    elif args.command == "close":
        if args.issue is None and not args.all:
            close.error("give --issue N or --all")
        if args.issue is not None and args.all:
            close.error("--issue and --all are exclusive")
    elif args.command == "eval" and args.eval_command == "run":
        # The same fact `resume --detach` already checks, for the same reason: a
        # detached driver has no stdin, neither to confirm the estimate on nor to
        # report a dry-run to.
        if args.detach and args.dry_run:
            eval_run.error("--detach and --dry-run are exclusive: --dry-run has no child to report")
        if args.detach and not args.yes:
            eval_run.error("--detach requires --yes: a detached child has no stdin to confirm on")
    # close has neither flag to check: it never joined the `for command in (run, resume)`
    # loop above, so `--detach`/`--dry-run` are unrecognized arguments there, a parse
    # error argparse raises on its own. `eval score` is the same shape.

    # The env var outranks `configurable`, so an explicit flag has to go in as env.
    if args.product_dir:
        os.environ[ENV_PREFIX + "PRODUCT_DIR"] = args.product_dir
    if getattr(args, "verbose", False):
        os.environ[ENV_PREFIX + "VERBOSE"] = "1"
    if getattr(args, "task_budget", None) is not None:
        os.environ[ENV_PREFIX + "TASK_BUDGET_USD"] = str(args.task_budget)
    guard: Callable[..., Awaitable[None]] = _signal_guarded
    try:
        cfg = Configuration.from_sources({}, os.environ)
        # Every command but `stack review` still refuses byte for byte on a directory
        # with no `.agentic/` at all: a greenfield product has nothing else, and that
        # is exactly the case this one verb exists to run over (ADR-0034, item 4).
        if args.command != "stack" and not cfg.agentic_dir.is_dir():
            raise ValueError(f"{cfg.product_dir} is not a product repo: no .agentic/ directory")
        # Only `run`/`resume` own a flag a signal can mark; every other verb gets the one
        # that never is (composition's default), so none can raise `RunStopped`.
        stop_flag = EventStopFlag() if args.command in ("run", "resume") else None
        # Only the processes that own a task retry a `gh` call (GH-389): `run`/`resume` wait
        # at most GH_RATE_WAIT_MAX_S, the `merge`/`land` children a minute. The poller,
        # `inbox`, `close` and every other verb keep the fast failure of ADR-0050.
        gh_retry: GhWait | None = (
            "run"
            if args.command in ("run", "resume")
            else "exempt"
            if args.command in ("merge", "land")
            else None
        )
        # The bare call stays the shape of every verb that owns nothing to wait for.
        watch: RateLimitWatch | None = None
        if args.command == "poll":
            # GH-1157: one latch for the poller's tracker, inbox and board and its watch; `_poll`
            # consumes it (GH-988).
            ports, watch = poll_wiring(cfg, NullStopFlag())
        else:
            ports = (
                default_ports(cfg)
                if gh_retry is None
                else default_ports(cfg, stop_flag, gh_retry=gh_retry)
            )
        # Once per process: `poll`, `merge` and `close` record closures, which leave a lock
        # sidecar, without ever opening a checkpointer. A dry run writes nothing.
        if not getattr(args, "dry_run", False):
            composition.exclude_system_files(cfg)
        if args.command not in (
            "close",
            "eval",
            "stack",
            "poll",
            "reflect",
            "merge",
            "land",
            "restore",
            "stop",
            "scores",
            "dashboards",
        ):
            # `close` runs no role and spends nothing, so the gate that renders every
            # role's prompt and checks the product's stack before a run spends money
            # does not apply to it (Tech Lead plan, subtask `close-command`): only
            # `run` and `resume` still call it, byte-identically to before this task.
            # `eval` is the same fact one step further: `eval score` runs no role and
            # spends nothing either, and `eval run` runs no role itself -- each child
            # runs the full `preflight` for its own task at its own base, the only
            # process where its failure can still escalate (ADR-0011, third addendum;
            # Tech Lead plan, subtask `eval-cli`).
            preflight(cfg, ports)
            # Said and not enforced: the run is worth less, it is not wrong.
            for warn in (unfixed_stage0, no_setup, no_brief, old_git):
                if (warning := warn(ports)) is not None:
                    print(f"agentic: {warning}", file=sys.stderr)
            if args.command == "run":
                # Against HEAD: the revision a fresh task's stack is read at
                # (`declared_stack`'s own default). `resume` asks the same fact below,
                # against the base `declared_stack_of` actually validated, the revision
                # that run is governed by -- never both, and never joined into the loop
                # above, whose two warnings share one revision this one does not.
                if (warning := no_forbidden(ports, "HEAD")) is not None:
                    print(f"agentic: {warning}", file=sys.stderr)
                _warn_over_cap(ports, "HEAD")
                _warn_docs_prompts(ports, "HEAD")
                # A malformed Brief refuses `run` outright (ADR-0025): an
                # absent one is `no_brief`'s fact above, never this one's.
                if (problem := brief_refusal(ports)) is not None:
                    raise ValueError(problem)
            _warn_no_tty(getattr(args, "detach", False))
        elif args.command == "eval" and args.eval_command == "run":
            # `eval run` spends real money and detaches the same way `run`/`resume`
            # do; `eval score` never spends anything and skips this warning entirely.
            _warn_no_tty(args.detach)
        elif args.command == "poll":
            # `poll` spends nothing itself (every role runs in a spawned child's own
            # process); it still detaches the same way, and the same TTY warning applies.
            _warn_no_tty(args.detach)
        stop: StopCause | None = None
        if args.command == "resume":
            task_id = ports.inbox.task_id(args.issue)
            if evaluation.is_evaluation_root(cfg.product_dir):
                raise CannotStart(f"{task_id}: an evaluation run is never resumed")
            if (reason := evaluation.wiring_refusal(cfg.product_dir, task_id)) is not None:
                raise CannotStart(reason)
            ports = bind_task(ports, task_id)
            base = declared_stack_of(task_id, ports)
            if (warning := no_forbidden(ports, base)) is not None:
                print(f"agentic: {warning}", file=sys.stderr)
            _warn_over_cap(ports, base)
            _warn_docs_prompts(ports, base)
            # A malformed Brief only prints on `resume` and the run
            # proceeds: a human's edit to his own file must never strand every paused
            # task at the boot gate with no task named (ADR-0003; ADR-0025).
            if (problem := brief_refusal(ports)) is not None:
                print(f"agentic: {problem}", file=sys.stderr)
            log_file = _log_file_for(cfg, task_id)
            options = (args.from_document, args.dry_run, args.yes)
            stop = StopCause(flag=stop_flag, reaper=ports.reaper)
            work: Callable[[], Awaitable[None]] = partial(
                _resume,
                task_id,
                cfg,
                ports,
                *options,
                estimate=args.estimate,
                drawing=tuple(args.drawing),
                log_file=log_file,
                detach=args.detach,
                child_argv=_child_argv(),
                stop=stop,
                by_poller=args.by_poller,
            )
        elif args.command == "close":
            if args.all:
                work = partial(_close_all, cfg, ports, composition.label_timeline(cfg))
            else:
                task_id = ports.inbox.task_id(args.issue)
                work = partial(_close, task_id, cfg, ports, composition.label_timeline(cfg))
        elif args.command == "merge":
            task_id = ports.inbox.task_id(args.issue)
            work = partial(
                _merge,
                task_id,
                args.issue,
                cfg,
                bind_task(ports, task_id),
                composition.label_timeline(cfg),
                batch=args.batch,
            )
        elif args.command == "land":
            task_id = ports.inbox.task_id(args.issue)
            work = partial(
                _land, task_id, cfg, bind_task(ports, task_id), args.run_kind, turn=args.turn
            )
        elif args.command == "restore":
            if not _ARCHIVE_PREFIX.fullmatch(args.archive):
                raise ValueError(f"--from {args.archive!r} is not an archive/run<N>-<sha> prefix")
            task_id = ports.inbox.task_id(args.issue)
            work = partial(_restore, task_id, args.archive, cfg, bind_task(ports, task_id))
        elif args.command == "stop":
            task_id = ports.inbox.task_id(args.issue)
            work = partial(_stop, task_id, args.issue, cfg, ports)
        elif args.command == "eval":
            if args.eval_command == "run":
                log_file = _log_file_for(cfg, "eval")
                work = partial(
                    _eval_run,
                    cfg,
                    ports,
                    args.set,
                    args.experiment,
                    args.budget,
                    args.yes,
                    args.dry_run,
                    log_file=log_file,
                    detach=args.detach,
                    child_argv=_child_argv(),
                )
            elif args.eval_command == "score":
                work = partial(_eval_score, cfg, ports, args.set, args.out)
            elif args.eval_command == "findings":
                work = partial(
                    _eval_findings,
                    cfg,
                    ports,
                    date.fromisoformat(args.since),
                    date.fromisoformat(args.until),
                )
            elif args.eval_command == "shadow":
                work = partial(_eval_shadow, cfg, ports)
            else:
                if args.experiment is None and (args.frm is None or args.to is None):
                    parser.error("eval compare: give <from> <to>, or --experiment ID")
                if args.experiment is not None and (args.frm or args.to):
                    parser.error("eval compare: --experiment takes no <from> <to>")
                work = partial(
                    _eval_compare,
                    cfg,
                    ports,
                    args.frm,
                    args.to,
                    args.system_repo,
                    experiment=args.experiment,
                )
        elif args.command == "reflect":
            if args.since is not None:
                date.fromisoformat(args.since)  # ValueError -> exit 2, before anything is spent
            work = partial(
                _reflect,
                cfg,
                ports,
                None if args.all else ports.inbox.task_id(args.issue),
                args.since,
            )
        elif args.command == "scores":
            work = partial(_scores_backfill, cfg, ports, args.dry_run)
        elif args.command == "dashboards":
            work = partial(_dashboards_apply, ports, args.dry_run, args.verify)
        elif args.command == "stack":
            work = partial(_stack_review, cfg, ports, args.reason, args.dry_run)
        elif args.command == "poll":
            # A dry round writes no log file: `_log_file_for` mkdirs `.agentic/logs`.
            log_file = None if args.dry_run else _log_file_for(cfg, "poll")
            rotation_store, rotation_heartbeats = _stage0_wiring(stage0_paths.DEFAULT_ROOT)
            budget = _poll_budget_wiring(cfg.product_dir)
            request = _StopRequest()
            guard = partial(_signal_guarded, on_stop=request.ask)
            work = partial(
                _poll,
                cfg,
                ports,
                args.interval,
                log_file=log_file,
                detach=args.detach,
                child_argv=_child_argv(),
                dry_run=args.dry_run,
                stage0=rotation_store,
                heartbeats=rotation_heartbeats,
                budget_read=budget.read,
                gh_calls=budget.gh_calls,
                budget_telemetry=budget.sink,
                watch=watch,
                stop=request.asked,
            )
        else:
            if args.issue_input is not None:
                # An evaluation run's task is its frozen entry and nothing else: the inbox
                # of the run is that file for the whole process, so no read reaches `gh`.
                frozen = _frozen_inbox(Path(args.issue_input), cfg.product_dir)
                ports = replace(ports, inbox=frozen)
                task = frozen.task(frozen.issue)
            elif args.issue is not None:
                task = ports.inbox.task(args.issue)
            else:
                task = {
                    "id": f"T-{uuid.uuid4().hex[:8]}",
                    "title": args.title,
                    "description": args.description,
                }
            if (reason := evaluation.wiring_refusal(cfg.product_dir, task["id"])) is not None:
                raise CannotStart(reason)
            # A task that already has a branch is measured against its own base, which
            # may predate the day this product declared a stack: HEAD alone would let it
            # through and it would die inside a node, where nothing escalates. A task
            # with no branch answers HEAD here, already checked. `--fresh` skips this
            # entirely (ADR-0011, sixth addendum): the task's base is about to stop
            # existing under `--fresh` (archiving renames the branch it comes from), and
            # `preflight`'s own check at HEAD is what governs the checkout that follows.
            if not args.fresh:
                declared_stack_of(task["id"], ports)
            assignment, declared_id = _arm_for_run(args, cfg)
            log_file = _log_file_for(cfg, task["id"])
            stop = StopCause(flag=stop_flag, reaper=ports.reaper)
            work = partial(
                _run,
                task,
                cfg,
                bind_task(ports, task["id"]),
                args.fresh,
                assignment=assignment,
                experiment_id=declared_id,
                log_file=log_file,
                detach=args.detach,
                child_argv=_child_argv(),
                stop=stop,
            )
    except CannotStart as exc:  # `run --arm` refused before anything spends
        parser.exit(exc.code, f"agentic: {exc}\n")
    except (MissingProductDir, ValueError, OSError) as exc:
        parser.exit(2, f"agentic: {exc}\n")
    try:
        # Only `run`/`resume` carry a `StopCause`: the other commands release as ever.
        guard_args = (work,) if stop is None else (work, stop)
        anyio.run(guard, *guard_args)
    except CannotStart as exc:
        parser.exit(exc.code, f"agentic: {exc}\n")


def _frozen_inbox(path: Path, product_dir: Path) -> FileInbox:
    """The inbox over the frozen entry at `path`, refused (`CannotStart`, before anything
    spends) when the file is unreadable, its entry breaks the set's own rule
    (`evaluation.entry_refusal`), its id is not an evaluation id of its own issue, or
    `product_dir` is not an evaluation root (`evaluation.wiring_refusal`): the root, never
    the flag alone, decides that a run is wired as an evaluation."""
    try:
        inbox = FileInbox(path)
    except ValueError as exc:
        raise CannotStart(str(exc)) from exc
    if (reason := evaluation.entry_refusal(inbox.entry, path)) is not None:
        raise CannotStart(reason)
    parsed = evaluation.parse_eval_task_id(inbox.id)
    if parsed is None or parsed.issue != inbox.issue:
        raise CannotStart(f"{path}: id {inbox.id!r} is not an evaluation id of issue {inbox.issue}")
    if (reason := evaluation.wiring_refusal(product_dir, inbox.id)) is not None:
        raise CannotStart(reason)
    return inbox


def _load_declaration(path: Path) -> experiment.Experiment:
    """The experiment declaration at `path`: the one place `agentic run` reads the file."""
    try:
        data = yaml.safe_load(path.read_text())
    except OSError as exc:
        raise experiment.InvalidExperiment(f"{path}: {exc.strerror or exc}") from exc
    except yaml.YAMLError as exc:
        raise experiment.InvalidExperiment(f"{path}: not valid YAML") from exc
    return experiment.parse_experiment(data, str(path))


def _arm_for_run(
    args: argparse.Namespace, cfg: Configuration
) -> tuple[ArmAssignment | None, str | None]:
    """What `agentic run` writes as the task's `assignment`, and the id of the experiment now
    declared (what a `--fresh` run keeps the previous arm under). Without `--arm`:
    `(None, id)` for `--fresh` over a valid declaration and `(None, None)` otherwise, so a
    run that names no arm changes nothing. With it: `CannotStart` -- one line, before
    anything spends -- when the declaration is invalid, the arm is not in it, or the
    environment holds a non-default value for a switch some arm names."""
    path = (
        Path(args.experiment_file) if args.experiment_file else cfg.agentic_dir / "experiment.yaml"
    )
    if args.arm is None:
        if not args.fresh or not path.is_file():
            return None, None
        try:
            return None, _load_declaration(path).id
        except experiment.InvalidExperiment:
            return None, None
    try:
        declaration = _load_declaration(path)
    except experiment.InvalidExperiment as exc:
        raise CannotStart(str(exc)) from exc
    chosen = next((arm for arm in declaration.arms if arm.name == args.arm), None)
    if chosen is None:
        names = ", ".join(arm.name for arm in declaration.arms)
        raise CannotStart(f"{path}: no arm named {args.arm!r} (the arms are: {names})")
    if clash := experiment.conflicts(declaration, cfg):
        raise CannotStart(
            f"{experiment.ARM_FLAG} {chosen.name}: the environment sets {', '.join(clash)} to a "
            "non-default value, which would override the arm: unset it"
        )
    return experiment.assignment_of(declaration, chosen), declaration.id


def _perf_usage_error(parser: argparse.ArgumentParser, message: str) -> NoReturn:
    parser.print_usage(sys.stderr)
    parser.exit(int(perfmod.PerfExit.REFUSED), f"agentic perf: error: {message}\n")


_BOARD_PREFIX = "agentic: board migrate:"


def _board_step_line(step: board_schema.Step) -> str:
    if isinstance(step, board_schema.ReplaceOptions):
        names = [option.name for option in step.options]
        return f"step: replace the options of field {step.field_id} with {names}"
    return f"step: rename field {step.field_id} to {step.name}"


def _board_verdict_line(verdict: board_migrate.Verdict) -> str:
    match verdict:
        case board_migrate.NothingToDo():
            return "nothing to do: the Project already has the five options and the renamed field"
        case board_migrate.DryRun():
            return "dry run: nothing was written; rerun with --apply to send the steps"
        case board_migrate.Applied():
            return f"applied {len(verdict.steps)} step(s)"
        case board_migrate.Refused():
            return (
                f"refused: {verdict.found}; fix it by hand in the Project UI, then rerun "
                "agentic board migrate"
            )
        case board_migrate.Rejected():
            return f"rejected: {verdict.reason}; {board_schema.pending_step_text(verdict.failed)}"
        case board_migrate.SelfCheckFailed():
            return f"self-check failed after the steps were sent; found: {verdict.found}"
        case board_migrate.UnknownOutcome():
            step = "the failed step" if verdict.in_flight is None else "the step in flight"
            if verdict.changed is False:
                return f"{verdict.error}: nothing changed on the Project from {step}"
            if verdict.changed:
                return (
                    f"{verdict.error}: the Project changed, so rerun agentic board migrate "
                    "without --apply"
                )
            return f"{verdict.error}: the outcome is unknown, so rerun the dry run"


def _board_migrate(args: argparse.Namespace) -> int:
    """`agentic board migrate [--apply]`: the only caller of `board_migrate.migrate`; it writes
    only with `--apply`. Every line is English, prefixed, and the code is `exit_code`'s."""

    def say(line: str, *, err: bool = False) -> None:
        print(f"{_BOARD_PREFIX} {line}", file=sys.stderr if err else sys.stdout)

    if args.product_dir:
        os.environ[ENV_PREFIX + "PRODUCT_DIR"] = args.product_dir
    try:
        cfg = Configuration.from_sources({}, os.environ)
    except (MissingProductDir, ValidationError) as exc:
        say(
            f"the configuration is unusable ({type(exc).__name__}); is AGENTIC_BOARD_PROJECT "
            "<owner>/<number>?",
            err=True,
        )
        return 1
    if cfg.board_owner_and_number is None:
        say("AGENTIC_BOARD_PROJECT is not set: it must be <owner>/<number>", err=True)
        return 1
    schema = composition.board_schema(cfg)
    try:
        verdict = board_migrate.migrate(schema, args.apply)
    except Exception as exc:
        say(f"could not read the Project's fields: {type(exc).__name__}", err=True)
        return 1
    if verdict.etapa is not None:
        say(f"field {verdict.etapa.name} options: {[o.name for o in verdict.etapa.options]}")
    if isinstance(verdict, board_migrate.DryRun | board_migrate.Applied):
        for step in verdict.steps:
            say(_board_step_line(step))
    say(board_schema.uncounted_line())
    code = board_migrate.exit_code(verdict)
    say(_board_verdict_line(verdict), err=code != 0)
    if board_migrate.restart_due(verdict):
        say("restart the pollers: they cache the Project identity")
    return code


def _stage0_rotate(root: Path) -> int:
    """`agentic stage0 rotate`: one rotation by hand. `.env` was loaded by `main` into the
    environment; the pin is read from there and `.env` is never read or printed here. Every
    keep outcome exits 0."""
    pin = os.environ.get("AGENTIC_STAGE0_PIN") or None
    rotation = composition.stage0_rotation(root, os.environ)
    if isinstance(rotation, Unreadable):
        print("keep: unreadable")
        return 0
    if rotation.products == ():
        print("smoke: --help only (no installed pollers)")
    rotate(
        rotation.store,
        rotation.users,
        rotation.window,
        rotation.candidate,
        rotation.escalation,
        pin=pin,
        now=datetime.now(UTC),
        own=stage0_paths.CHECKOUT,
        heartbeats=rotation.heartbeats,
        clock=lambda: datetime.now(UTC),
        root=rotation.root,
        failure_policy=rotation.failure_policy,
        prune=rotation.prune,
        out=print,
    )
    return 0


def _stage0_smoke(product_dir: str) -> int:
    """`agentic stage0 smoke`: what a rotation asks of a candidate stage for one product (GH-1152).
    The product's configuration and ports are `poll`'s, with the tracker, the inbox and the board
    replaced by ports that raise, and the real `preflight` runs over them: the stage's code
    starts, and the product's stack, flags and prompts read. No GitHub call, so the time is a
    constant and not the length of a queue. Exits 0, or 1 on any exception; the exception type is
    the only thing said, never a port's text."""
    os.environ[ENV_PREFIX + "PRODUCT_DIR"] = product_dir
    try:
        cfg = Configuration.from_sources({}, os.environ)
        if not cfg.agentic_dir.is_dir():
            raise ValueError("not a product repo: no .agentic/ directory")
        preflight(cfg, composition.offline_ports(cfg))
    except Exception as exc:
        print(f"agentic: stage0 smoke failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


def _runs_limit(args: argparse.Namespace) -> int:
    """`agentic runs-limit set|auto|show`. The limit is the machine's, so the configuration
    takes the working directory as its product and only the store is built: no ports, no
    preflight, no `.agentic/`. Exits 0; 2 on a refused argument, with nothing written; 1 on a
    failed write or an unusable configuration."""

    def fail(code: int, line: str) -> int:
        print(f"agentic: runs-limit: {line}", file=sys.stderr)
        return code

    now = datetime.now(UTC)
    try:
        cfg = Configuration.from_sources({"product_dir": Path.cwd()}, os.environ)
    except (MissingProductDir, ValueError) as exc:  # a `ValidationError` is a `ValueError`
        return fail(1, f"the configuration is unusable ({type(exc).__name__})")
    store = composition.run_limit_store(cfg)
    try:
        if args.runs_limit_command == "set":
            until = None if args.until is None else _local_instant(args.until)
            lines = set_limit(store, args.value, until, now)
        elif args.runs_limit_command == "auto":
            lines = clear_limit(store)
        else:
            lines = show_limit(store, cfg, composition.run_limit_directory(cfg), now)
    except (ValueError, OverflowError) as exc:
        return fail(2, f"refused: {exc}")
    except OSError as exc:
        return fail(1, f"could not write the limit: {exc}")
    print("\n".join(lines))
    return 0


def _local_instant(text: str) -> datetime:
    """`text` as an aware instant: with no zone it is this machine's local time on that date.
    `ValueError` or `OverflowError` when it is not ISO 8601 or has no local form."""
    instant = datetime.fromisoformat(text)
    return instant if instant.utcoffset() is not None else instant.astimezone()


def _perf_main(args: argparse.Namespace) -> int:
    """`agentic perf`: no preflight, no graph, no span. SIGTERM and SIGHUP raise
    `PerfInterrupted` for the run only, so the `finally` of `perf` removes the worktree and
    releases the lock; the previous handlers come back on exit."""
    if args.product_dir:
        os.environ[ENV_PREFIX + "PRODUCT_DIR"] = args.product_dir
    previous = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP)}

    def interrupted(signum: int, _frame: object) -> NoReturn:
        raise perfmod.PerfInterrupted(signum)

    try:
        for number in previous:
            signal.signal(number, interrupted)
        cfg = Configuration.from_sources({}, os.environ)
        if not cfg.agentic_dir.is_dir():
            raise perfmod.PerfRefused(f"{cfg.product_dir} is not a product repo: no .agentic/")
        ports = default_ports(cfg)
        runner = composition.perf_runner(cfg, ports)
        lock = composition.perf_lock(cfg)
        code, report = perfmod.perf(
            args.product, args.scenario, args.revision, args.overlay, ports, runner, lock, cfg
        )
    except perfmod.PerfInterrupted as exc:
        print(f"agentic perf: {exc}", file=sys.stderr)
        return 128 + exc.signum
    except (MissingProductDir, ValueError, OSError) as exc:  # PerfRefused is a ValueError
        print(f"agentic perf: {exc}", file=sys.stderr)
        return int(perfmod.PerfExit.REFUSED)
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
    _print_perf(report)
    return int(code)


def _print_perf(report: perfmod.Report) -> None:
    overlay = ", ".join(report.overlay) or "none"
    print(f"harness {report.harness_sha}  code {report.code_sha}  overlay {overlay}")
    rows = [("scenario", "metric", "median", "spread", "limit", "verdict", "reason", "load")]
    for result in report.results:
        reason = result.reason or "-"
        if result.reason == "timeout" and not result.started:
            reason = "timeout (not started)"
        load = f"{_round(result.load_before)}/{_round(result.load_after)}"
        for metric in result.metrics:
            limit = f"{metric.limit.limit:g}{metric.limit.unit}"
            median, spread = _round(metric.median), _round(metric.spread)
            rows.append(
                (
                    result.scenario,
                    metric.metric,
                    median,
                    spread,
                    limit,
                    metric.outcome,
                    reason,
                    load,
                )
            )
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    for row in rows:
        print(
            "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip()
        )


def _round(value: float | None) -> str:
    return "-" if value is None else f"{value:.2f}"


@dataclass
class StopCause:
    """Why this invocation was stopped, one per invocation and handed down as an
    argument (never module state): `_signal_guarded` sets `signalled` and asks for
    `at_shutdown` before it cancels, `_invoke` sets `crashed` when the graph itself raised, and
    `_locked` reads all three in its `finally` to keep the lock record (marked for the
    shutdown, or marked as crashed) or release it.

    `flag` and `reaper` are what a signal acts on at once (only `run`/`resume` have them):
    the flag the commands of the run look at, and the reaper of the checks. `held` is the
    lock `_locked` took, so the hard deadline can settle it; `settle` makes sure exactly
    one of the deadline and `_locked`'s `finally` touches it.

    `probe` asks whether the system is shutting down (`_signal_guarded` hands it over).
    `ask_shutdown` runs it once behind `probing`, so whoever reads `at_shutdown` after a
    signal gets the answer even when the probe is still running (GH-1622)."""

    at_shutdown: bool = False
    crashed: bool = False
    signalled: bool = False
    flag: StopFlag | None = None
    reaper: ProcessReaper | None = None
    held: tuple[RunLock, str] | None = None
    lock_settled: bool = False
    settle: threading.Lock = field(default_factory=threading.Lock, repr=False)
    probe: Callable[[], bool] | None = None
    probing: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def ask_shutdown(self) -> bool:
        """`at_shutdown`, once the probe has answered. The probe runs once: a caller that
        arrives while it runs waits for that answer. With no probe, the value stays."""
        with self.probing:
            if self.probe is not None:
                self.at_shutdown = self.probe()
                self.probe = None
            return self.at_shutdown

    def settle_lock(self, lock: RunLock, task_id: str) -> None:
        """Keep the lock record or release it, once: whoever gets here second finds it done.
        Kept marked for the shutdown, marked as crashed when the graph raised with no signal,
        and kept untouched for any other signal (SIGTERM, SIGHUP, SIGINT): the record stays
        as it is, with no mark, so the poller retakes the dead run. Only `agentic stop` marks
        a deliberate stop (`application/stop.py`, before it signals). Released otherwise.
        After a signal it first runs the shutdown probe, or waits for it (`ask_shutdown`)."""
        with self.settle:
            if self.lock_settled:
                return
            self.lock_settled = True
            if self.signalled:
                self.ask_shutdown()  # the run may unwind before the signal's probe answered
            if self.at_shutdown:
                lock.keep_at_shutdown(task_id)
            elif self.signalled:
                # A signal outside a shutdown writes nothing: no `keep_stopped` (that mark is
                # `agentic stop`'s alone), no `release` (the poller needs the dead record to
                # retake the run) and no `keep_crashed`, even if the graph also raised, so the
                # poller reports `retake` rather than `retake_crash`.
                pass
            elif self.crashed:
                lock.keep_crashed(task_id, telemetry.system_version())
            else:
                lock.release(task_id)


class _StopRequest:
    """The poller's cooperative stop (GH-1500): one boolean, set from a signal handler. No lock,
    so no `threading.Event`: Python runs handlers on the main thread and they can nest, so a
    second signal would deadlock on a non-reentrant lock the first one holds."""

    def __init__(self) -> None:
        self._asked = False

    def ask(self) -> None:
        self._asked = True

    def asked(self) -> bool:
        return self._asked


def _asked(stop: Callable[[], bool] | None) -> bool:
    return stop is not None and stop()


def _system_is_stopping() -> bool:
    """True only when systemd says the whole system is shutting down, not when a human
    or a service manager merely stops this one process. Any failure answers False."""
    try:
        done = subprocess.run(
            ["systemctl", "is-system-running"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.stdout.strip() == "stopping"


# Declared, not measured: seconds the hard deadline gives the telemetry flush before it exits.
_STOP_FLUSH_CAP_S = 5.0
_STOP_SIGNALS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)


async def _signal_guarded(
    work: Callable[[], Awaitable[None]],
    stop: StopCause | None = None,
    shutdown_probe: Callable[[], bool] = _system_is_stopping,
    *,
    deadline_s: float = reaping.STOP_DEADLINE_S,
    hard_exit: Callable[[int], object] = os._exit,
    flush: Callable[[], None] = telemetry.flush,
    on_stop: Callable[[], None] | None = None,
) -> None:
    """Wraps `work` (`_run`/`_resume`, built in `main`) in a task group a SIGTERM, a SIGHUP
    or a SIGINT cancels (Tech Lead plan, subtask `signals`). This is the one place that
    restructures the `anyio.run(work)` call; every other subtask takes its shape as it
    finds it.

    Cancelling the scope is the mechanism: everything the invocation already does in a
    `finally` -- `_locked`'s lock release, `_invoke`'s telemetry flush, `task_span`'s own
    context manager exit -- runs exactly as it would on any other exception, since anyio
    delivers a cancellation as one at the current await point. Nothing is written here to
    the task document: the only `TaskState` this scope holds is the invocation's own
    `entering` snapshot (`_invoke`'s docstring), and writing it would erase every section
    this invocation's nodes already wrote, racing the fan-in (ADR-0004, fifth addendum). No
    issue comment is added either: `resume.SYSTEM_COMMENTS` is untouched, since an
    unregistered prefix would read back as a human decision on the next resume
    (`resume.human_decision`). No commit and no push either.

    A node that blocks the event loop (a command running synchronously) cannot see the
    anyio receiver, so the signal also gets a Python handler, which runs on the main
    thread whatever the loop is doing. It is idempotent: the first signal starts one
    daemon thread that marks the run's stop flag (so the commands of the run raise
    `RunStopped`), reaps the run's CHECKS and PERFORMANCE commands (`reaping.RUN_SCOPED`,
    one after the other; never a role's processes: the runner closes
    those as the cancellation unwinds it) and waits `deadline_s`. If the process is still
    alive then, it reaps the roles too, settles the lock, flushes the telemetry briefly
    and `hard_exit`s. A second signal does none of it again.

    `work`'s own exception -- `CannotStart`, an escalated run's `sys.exit`, anything --
    is caught inside the group and re-raised after it closes, never let escape the
    `async with tg:` block itself: anyio wraps whatever crosses it in an
    `ExceptionGroup`, even a lone exception, which would break `main`'s bare
    `except CannotStart` and change the exit code the invariants say must not move. A
    `RunStopped` that reaches here is the signal's cancellation seen from a command or a role.

    `shutdown_probe` is kept in `stop` (`StopCause.ask_shutdown`): the signal asks it before it
    cancels, and `_locked` asks it again, getting the same answer, when the run unwinds first.

    `on_stop` (GH-1500) is called by the Python handler on every signal, with or without a
    `stop`: it must be idempotent and take no lock. The poller's round is synchronous, so the
    cancellation cannot reach it until it returns; this is how it hears of the signal."""
    caught: list[BaseException] = []
    interrupted = False
    previous = {number: signal.getsignal(number) for number in _STOP_SIGNALS}
    finished = threading.Event()
    first = threading.Lock()  # taken by the first signal, never released
    if stop is not None:
        stop.probe = shutdown_probe

    def hard_stop(cause: StopCause) -> None:
        pid = os.getpid()
        held = cause.held
        if cause.reaper is not None:
            if held is not None:
                cause.reaper.reap_run(held[1], pid)
            for scoped in reaping.RUN_SCOPED:
                cause.reaper.reap_run(scoped, pid)
        if held is not None:
            cause.settle_lock(*held)
        flusher = threading.Thread(target=flush, daemon=True)
        flusher.start()
        flusher.join(_STOP_FLUSH_CAP_S)
        hard_exit(1)

    def stop_run(cause: StopCause) -> None:
        if cause.flag is not None:
            cause.flag.set()
        if cause.reaper is not None:
            for scoped in reaping.RUN_SCOPED:
                cause.reaper.reap_run(scoped, os.getpid())
        if not finished.wait(deadline_s):
            hard_stop(cause)

    def on_signal(_signum: int, _frame: object) -> None:
        if on_stop is not None:
            on_stop()
        if stop is None or not first.acquire(blocking=False):
            return
        stop.signalled = True
        threading.Thread(target=stop_run, args=(stop,), daemon=True).start()

    def install() -> None:
        # Only the main thread may; anywhere else the anyio receiver alone stays.
        try:
            for number in _STOP_SIGNALS:
                signal.signal(number, on_signal)
        except ValueError:
            pass

    async def watch_signals() -> None:
        nonlocal interrupted
        try:
            with anyio.open_signal_receiver(*_STOP_SIGNALS) as signals:
                # After the receiver, which installs its own handler over any earlier one.
                install()
                async for _ in signals:
                    interrupted = True
                    if stop is not None:
                        # Before the probe and the cancel: `_locked`'s `finally` reads both.
                        stop.signalled = True
                        await anyio.to_thread.run_sync(stop.ask_shutdown)
                    tg.cancel_scope.cancel()
                    return
        finally:
            # The receiver gave the default back on closing; a second signal while the run
            # unwinds must still be the no-op above, not the death of the process.
            install()

    async def run_work() -> None:
        nonlocal interrupted
        try:
            await work()
        except anyio.get_cancelled_exc_class():
            raise
        except RunStopped:
            interrupted = True
            if stop is not None:
                stop.signalled = True
        except BaseException as exc:
            caught.append(exc)
        finally:
            tg.cancel_scope.cancel()

    try:
        async with anyio.create_task_group() as tg:
            tg.start_soon(watch_signals)
            tg.start_soon(run_work)
    finally:
        finished.set()
        try:
            for number, handler in previous.items():
                signal.signal(number, signal.SIG_DFL if handler is None else handler)
        except ValueError:
            pass

    if caught:
        raise caught[0]
    if interrupted:
        # The three actions the plan asks for: telemetry flushed and the lock released,
        # both already done by `work`'s own `finally` blocks as the cancellation
        # unwound it; this is the third, a non-zero exit for whoever sent the signal.
        raise SystemExit(1)


def _configurable(task_id: str, log_file: str | None) -> dict[str, str]:
    configurable = {"thread_id": task_id}
    if log_file is not None:
        configurable["log_file"] = log_file
    return configurable


def _log_file_for(cfg: Configuration, task_id: str) -> str:
    """Where this invocation logs, computed once the task id is known (not at line
    119, where `cfg` is built and no task exists yet): `<product>/.agentic/logs/
    <task>-<UTC timestamp>.log`, to the second, so two invocations of the same task
    never share a file (README.md, 14; issue #33). Printed once, and returned as a
    plain `str`: what travels through `configurable`, which the saver persists, is a
    JSON-serialisable scalar, never a `Path` (invariant 12).

    A `--detach` child reuses its parent's path instead of minting its own: `cfg.log_file`
    is already set from `AGENTIC_LOG_FILE`, `Configuration`'s generic per-field env
    override, which `_spawn_detached` puts in the child's environment. Without that, the
    child's own `configurable["log_file"]` and the OS-redirected stdout/stderr the parent
    already told the human about would name two different files."""
    if cfg.log_file is not None:
        return str(cfg.log_file)
    return _mint_log_path(cfg, task_id)


def _mint_log_path(cfg: Configuration, label: str) -> str:
    """The stamped path itself, `_log_file_for`'s own tail, factored out for
    `SpawnLauncher` (GH-137): a poller's child always gets a fresh file, never the
    poller's own `cfg.log_file` short-circuit above, which exists only for a
    `--detach` child re-execed inside the *same* invocation, not a poller's unrelated
    grandchild."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = cfg.product_dir / LOGS_DIR / f"{label}-{stamp}.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    print(f"agentic: log at {path}")
    return str(path)


def _self_executable() -> str:
    """This process's own executable, absolute (GH-140): `sys.argv[0]`, the console
    script `pyproject.toml` declares (`agentic = "agentic.cli:main"`), resolved against
    the current directory so a relative invocation (`./bin/agentic`, or a bare
    `agentic` a shell found on `$PATH`) still names a path that keeps working from
    wherever a spawned child's own `cwd` ends up. The one source of a child's own
    argv0, here and in `cli._poll`'s own default -- `application/` never reads
    `sys.argv` or the filesystem to find it."""
    return os.path.abspath(sys.argv[0])


def _child_argv() -> list[str]:
    """This invocation's own argv, `--detach` stripped so the child can never re-detach
    (Tech Lead plan, subtask `--detach`), and `sys.argv[0]` resolved through
    `_self_executable` rather than read bare: a relative or PATH-found argv0 would
    still work for a re-exec in the same directory, but GH-140's poller spawns from
    wherever it was started, long after that directory stopped mattering."""
    return [_self_executable(), *(arg for arg in sys.argv[1:] if arg != "--detach")]


def _spawn_detached(argv: list[str], log_path: str) -> int:
    """The default `Spawner`: `_spawn_child`'s child, by its pid alone."""
    return _spawn_child(argv, log_path).pid


def _spawn_child(
    argv: list[str], log_path: str, extra_env: Mapping[str, str] | None = None
) -> subprocess.Popen[bytes]:
    """A new process image (`Popen`, never a fork -- forking
    after `setsid` would still hold this terminal's fds, and forking after
    `telemetry.configure` would carry its background export threads into a run that
    then says nothing about them), detached from this session (`start_new_session`),
    with stdin closed (a detached child cannot answer a prompt) and stdout/stderr onto
    the log file before any role runs. `AGENTIC_LOG_FILE` carries this invocation's
    already-computed, already-printed path into the child, so `_log_file_for` there
    returns the same string instead of minting a second file.

    When `Popen` itself raises (GH-140: a poller's own `argv0` not found, a bare
    `FileNotFoundError`), the log file this call opened is removed before the
    exception propagates -- but only when this very call created it (`existed`,
    checked before the `open`): a poller's own child failing every round must not leak
    one empty log file per round forever, but a log path a previous, successful
    invocation already wrote into is never this call's file to delete. The `env` this
    builds does not otherwise change beyond `extra_env`: this product's own child inherits it
    whole."""
    env = {**os.environ, **(extra_env or {}), ENV_PREFIX + "LOG_FILE": log_path}
    existed = os.path.exists(log_path)
    try:
        with open(log_path, "ab", buffering=0) as log:
            process = subprocess.Popen(
                argv,
                env=env,
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
            )
    except OSError:
        if not existed and os.path.exists(log_path):
            os.unlink(log_path)
        raise
    return process


class SpawnLauncher:
    """The real `Launcher` (GH-137): the poller's one way to close, resume or launch,
    each a detached `agentic close|resume|run` child, never a role in its own process.
    Wraps `_spawn_detached` exactly as `run`/`resume --detach` do; the log path is
    minted fresh (`_mint_log_path`, never `_log_file_for`'s `cfg.log_file`
    short-circuit, which would make every child share the poller's own log), keyed off
    the child's own command and issue number, parsed out of `argv` alone -- a poller
    action has no task id of its own to pass, by the port's own shape."""

    def __init__(self, cfg: Configuration) -> None:
        self._cfg = cfg

    def spawn(self, argv: list[str]) -> int:
        return _spawn_detached(argv, _mint_log_path(self._cfg, _poll_child_label(argv)))


def _poll_child_label(argv: list[str]) -> str:
    """`poll-<command>-<issue>` when both are found in `argv` (always, for a poller's
    own children), `poll-<command>` otherwise -- never raises on a shape this module
    does not itself build, so a double or a future caller with a different argv still
    gets a label instead of an exception."""
    command = argv[1] if len(argv) > 1 else "run"
    issue = None
    if "--issue" in argv:
        at = argv.index("--issue")
        if at + 1 < len(argv):
            issue = argv[at + 1]
    return f"poll-{command}-{issue}" if issue else f"poll-{command}"


def _refuse_if_locked(lock: RunLock, task_id: str) -> None:
    """The read-only half of `_acquire`'s check, for `--detach`'s parent: it must show a
    refusal on the human's terminal without writing the lock itself (invariant: no
    subtask writes a lock from a process that then forks or exits). Delegates the
    liveness rule and both message shapes to `lock.refusal` -- the same one `acquire`
    itself enforces -- so this copy cannot drift from it. The child re-checks
    authoritatively, atomically, through the real `_acquire` right after it re-execs;
    this only saves the human a `setsid` and a wasted log file when the answer was
    already known."""
    message = lock.refusal(task_id)
    if message is not None:
        raise CannotStart(f"{message}: {LOCK_SCOPE}")


def _replace_environ(env: dict[str, str]) -> None:
    for key in set(os.environ) - set(env):
        del os.environ[key]
    os.environ.update(env)


def _lock_for(cfg: Configuration) -> RunLock:
    return FilesystemRunLock(cfg.agentic_dir / "runs")


def _acquire(lock: RunLock, task_id: str) -> LockRecord | None:
    try:
        return lock.acquire(task_id, " ".join(sys.argv))
    except LockHeld as exc:
        raise CannotStart(f"{exc}: {LOCK_SCOPE}") from exc


def _print_lock(lock: RunLock, task_id: str) -> None:
    """What `--dry-run` shows instead of acquiring: the worried human's own tool."""
    if (record := lock.read(task_id)) is not None:
        print(
            f"lock:      pid {record.pid} on {record.host}, running since "
            f"{record.started_at} ({record.command})"
        )


@dataclass
class _PollHold:
    """Whether this process holds `poll.LOCK_KEY` right now (GH-736): the one flag the
    poller's lock exit, its heartbeats and its re-exec agree on. A process that does not hold
    the lock never releases it and never writes a heartbeat."""

    held: bool = True


@contextmanager
def _locked(
    lock: RunLock,
    task_id: str,
    stop: StopCause | None = None,
    *,
    hold: _PollHold | None = None,
) -> Iterator[LockRecord | None]:
    """Around the invocation only (Tech Lead plan): refuses before anything is spent,
    releases whether the invocation delivers, escalates or raises -- except three cases where
    the record stays, and exactly one action runs (`keep_at_shutdown`, nothing, `keep_crashed`,
    `release`, in that priority): the system shutdown stopped it (`stop.at_shutdown`), so the
    next boot can retake the run; any other signal stopped it (`stop.signalled`), so the
    record stays unmarked and the poller retakes it (only `agentic stop` marks a deliberate
    stop); or the graph itself raised (`stop.crashed`, set only by `_invoke`) with no signal,
    so the poller can retake it -- the dying process's own memoised system version is the
    right one, it is a fresh process. A `CannotStart` or an exception outside `app.ainvoke`
    releases.
    `hold` (only `_poll` passes it) gates the plain release: with `hold.held` false this
    process gave the lock away and does not release it again.
    Yields the record of the dead run it took over, if any
    (`RunLock.acquire` only ever hands back a record of this host's own, never probing
    another host's)."""
    taken_over = _acquire(lock, task_id)
    if taken_over is not None:
        print(
            f"agentic: took over the lock left by pid {taken_over.pid} on "
            f"{taken_over.host} ({taken_over.started_at}), no longer running"
        )
    if stop is not None:
        stop.held = (lock, task_id)  # what the hard deadline settles, if this never unwinds
    try:
        yield taken_over
    finally:
        if stop is None:
            if hold is None or hold.held:
                lock.release(task_id)
        else:
            # Once: the hard deadline may have settled it already (`StopCause.settle_lock`).
            stop.settle_lock(lock, task_id)


def _reap_dead_run(ports: Ports, task_id: str, taken_over: LockRecord | None) -> None:
    """The processes the dead run left (GH-282, ADR-0052), by its own pid and never the
    task's whole scope: this run's attempts may already be marked. Stderr only."""
    if taken_over is None:
        return
    if reaped := release.summary(release.release_processes(ports, task_id, run=taken_over.pid)):
        print(f"agentic: dead run {taken_over.pid} left processes: {reaped}", file=sys.stderr)


@contextmanager
def _inhibited(why: str) -> Iterator[None]:
    """Holds a sleep/shutdown inhibitor for the invocation (GH-176). Best effort, the
    same shape as `_registered`: where it is unavailable the run goes on, one stderr
    line the only trace. Entered after the lock, inside the process that runs, so there
    is a single pid and a refused run never took it."""
    with inhibitor.hold(why) as unavailable:
        if unavailable is not None:
            print(f"agentic: sleep/shutdown inhibitor unavailable: {unavailable}", file=sys.stderr)
        yield


def _low_priority(ports: Ports) -> None:
    """Gives way to the owner's own work (GH-1623, ADR-0128): this process and what it starts
    drop to low CPU priority. Best effort: where it cannot, the command goes on as it would
    have, one stderr line the only trace. Asked before the lock, in the process that runs."""
    if (reason := ports.cpu_placement.lower()) is not None:
        print(f"agentic: low CPU priority unavailable: {reason}", file=sys.stderr)


def _registry_for(cfg: Configuration) -> RunRegistry:
    return FilesystemRunRegistry(cfg.run_registry_dir)


def _reflection_record_for(cfg: Configuration) -> ReflectionRecord:
    """Beside the run registry, outside every checkout, so it survives a stage0 rotation."""
    return FilesystemReflectionRecord(cfg.run_registry_dir.parent)


@contextmanager
def _registered(
    registry: RunRegistry, product: str, task_id: str, kind: rules.RunKind = "role"
) -> Iterator[None]:
    """Registers this invocation under `Configuration.run_registry_dir` so the
    poller's own concurrency cap (`AGENTIC_MAX_CONCURRENT_RUNS`, GH-137) can count it
    across every product on this machine, under `kind`: `rules.counts_against_cap` decides
    whether it takes a slot (a `merge` or `land_checks` child does not, GH-263). Best
    effort only, the same shape every other diagnostic write in this module already has: a
    `run`/`resume` that cannot write here still runs, one stderr line the only trace -- it
    must never turn into a `CannotStart`, since nothing about the task itself failed."""
    try:
        registry.register(product, task_id, kind)
    except OSError as exc:
        print(f"agentic: could not register the run: {exc}", file=sys.stderr)
    try:
        yield
    finally:
        try:
            registry.unregister()
        except OSError as exc:
            print(f"agentic: could not clear the run registration: {exc}", file=sys.stderr)


async def _poll(
    cfg: Configuration,
    ports: Ports,
    interval_s: float,
    run_lock: RunLock | None = None,
    registry: RunRegistry | None = None,
    launcher: Launcher | None = None,
    log_file: str | None = None,
    detach: bool = False,
    child_argv: list[str] | None = None,
    spawn: Spawner | None = None,
    argv0: str | None = None,
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
    dry_run: bool = False,
    heartbeats: Heartbeats | None = None,
    stage0: Stage0Store | None = None,
    execve: Callable[..., NoReturn] = os.execve,
    proc: _Proc | None = None,
    budget_read: Callable[[], object | None] | None = None,
    gh_calls: GhCallLog | None = None,
    budget_telemetry: Telemetry | None = None,
    watch: RateLimitWatch | None = None,
    now: Callable[[], float] = time.time,
    stop: Callable[[], bool] | None = None,
) -> None:
    """`agentic poll --product-dir <dir> [--detach]` (GH-137): a long-lived process per
    product, one `poll.run_once` round every `interval_s` seconds, under the same
    per-product `FilesystemRunLock` `run`/`resume`/`close` already take -- keyed by
    `poll.LOCK_KEY` instead of a task id, so two pollers over the same product refuse
    each other the same way two `run`s over the same task already do. `--detach` re-execs
    exactly as `run --detach`/`resume --detach` do (`_detach`); `_signal_guarded`
    (`main`'s own wrapper) turns a SIGTERM/SIGHUP into a clean stop between rounds, the
    lock released on the way out.

    `argv0` names the executable every spawned child gets (GH-140); `main`'s own
    `_poll` dispatch never passes it, so the default `_self_executable()` wins -- the
    same value `_child_argv()[0]` would give, computed once there already. `argv0`
    exists for whoever calls `_poll` directly, a test among them, to pass its own
    string. Every line a round
    produced is printed with `flush=True` as soon as it is known, the process still
    alive to write it: block-buffered to a file (a redirected stdout's own default) is
    exactly how the first real poller's 32 minutes of `nothing to do` sat unseen until
    it died. `sleep` replaces the bare `anyio.sleep` call between rounds, injectable
    the same way `poll.run_once`'s own `sleep` already is, for a test to prove every
    line of a round is flushed before this ever awaits it. `dry_run` (GH-622) is `--dry-run
    --once`: one round over `read_only_ports`, no lock taken, no launcher, no sleep.

    `heartbeats` (GH-736) is where the holder of the lock says it is alive: `start` and `end`
    around each round and `stop` when anyio cancels it, written only while `hold.held`. With
    it `None` nothing is written.

    `stage0` (GH-736) makes the poller follow the rotation: at the start of every round
    `_reexec` compares its own checkout with the stage `current` names and, when they differ,
    replaces this process with the poller of that stage through `execve`. With it `None` there
    is no re-exec and no path is resolved. `proc` is where the zombies inherited across an exec
    are read and reaped (only a process that carries `AGENTIC_REEXEC_FROM` has any).

    `budget_read` (GH-939) is the zero-argument read of `gh api rate_limit`; with it `None` the
    budget step does not exist and nothing is printed or drained. With one, every round ends
    (in a `finally`, so after a failed or crashed round too) with the line `budget_round`
    returns, drained from `gh_calls` (without it the step does not run either) and sent to
    `budget_telemetry` (`NoTelemetry` when left out): `_poll_budget_wiring` builds them for `main`'s
    poll dispatch, the only caller that passes them.

    A limited round (GH-988) puts the loop in a wait (`rate_limit_wait.RateWait`): a round is
    limited when it ended on `TrackerRateLimited` or `watch.take()` says a `gh` call met the
    limit. While `waiting` a turn runs `_reexec` and beats `start` and `end` and sleeps
    `interval_s`: no `upstream()`, no round, no budget step, so nothing launches, retakes,
    resumes, merges or lands.
    The wait survives a re-exec in `AGENTIC_RATE_WAIT`, which the very first statement pops from
    `os.environ` (no spawn inherits it). `watch` is the latch and the reader of `gh api
    rate_limit`; `None` has neither, and a raised `TrackerRateLimited` still waits. `now` is the
    clock of the wait, in epoch seconds.

    `stop` (GH-1500) is the cooperative stop. A turn that starts with it set only sleeps, where
    the pending cancellation lands: no read, no round, no line, no beat. `run_once` reads it
    between its steps; after a round with it set, the rate-limit block and the budget step are
    skipped; `_reexec` does not replace a stopping process."""
    # The wait a re-exec carried; popped before anything can spawn a child that would inherit it.
    wait: RateWait | None = decode(os.environ.pop(RATE_WAIT_ENV, None), now())
    lock = run_lock if run_lock is not None else _lock_for(cfg)
    if detach:
        _detach(lock, pollmod.LOCK_KEY, child_argv or [], log_file or "", spawn)
        return
    registry = registry if registry is not None else _registry_for(cfg)
    if dry_run:
        _dry_round(cfg, ports, registry, lock)
        return
    real_launcher = launcher if launcher is not None else SpawnLauncher(cfg)
    executable = argv0 if argv0 is not None else _self_executable()
    # With a rotation no spawn goes through the `current` link, whatever argv0 says.
    spawn_as = os.path.realpath(executable) if stage0 is not None else executable
    proc = proc if proc is not None else _Proc()
    inherited = proc.children() if os.environ.get(REEXEC_MARKER) else frozenset[int]()
    told: set[Path] = set()
    hold = _PollHold()
    budget_step = _budget_step(budget_read, gh_calls, budget_telemetry)
    with _locked(lock, pollmod.LOCK_KEY, hold=hold):
        beat = _beats(heartbeats, ports, interval_s, hold)
        said: FastForwardMemory = None
        sweep_carry = SweepCarry()  # GH-824: the sweep's memory lives as long as this loop
        footprint_carry = FootprintCarry()  # GH-1291: the footprint diffs, per process
        notify_carry = NotifyCarry()  # GH-1205: what the notifier said and read, per process
        terminal_memo = TerminalMemo()  # GH-992: determinate blocker closures, per process
        thread_memo: ThreadMemo[IssueComment] = ThreadMemo()  # GH-1212: ready-task threads
        conflict_carry = ConflictCarry()  # GH-1229: the merge-tree probes of each pair, per process
        master_red_carry = MasterRedCarry()  # GH-1244: the red shas handled, per process
        pull_memo = PullMemo()  # GH-1322: delivered PR reads, validated per round, per process
        heal_carry = pollmod.HealCarry()  # GH-1296: the git object heal, per process
        drawing_carry = DrawingCarry()  # GH-1400: the screens-due reads of each pair, per process
        budget_carry = pollmod.BudgetCarry()  # GH-1134: the last budget line printed, per process
        release_carry = FormatReleaseCarry()  # GH-1020: what was said and spent, per process
        after_wait = False  # GH-988: a wait was served, its marks are still in the latch
        key = product_name(ports)
        try:
            while True:
                turn = now()
                on_wait = wait if waiting(wait, turn) else None
                if stage0 is not None:
                    if not _reexec(
                        cfg, stage0, lock, hold, execve, executable, interval_s, told, stop, on_wait
                    ):
                        return  # a live holder took the lock while this process was away
                inherited = _reap_inherited(inherited, proc)
                if _asked(stop):
                    await sleep(interval_s)
                    continue
                beat("start")
                if on_wait is not None:
                    # GH-988: no read, no round, no step: only the beats and the sleep.
                    after_wait = True
                    beat("end")
                    await sleep(interval_s)
                    continue
                if after_wait:
                    after_wait = False
                    if watch is not None:
                        watch.take()  # what was marked during the wait is not this round's
                limited = False
                clean = True
                stated: datetime | None = None
                try:
                    try:
                        # The round's one `upstream()` (GH-420): the warning and the eval set
                        # read it.
                        upstream = ports.workspace.upstream()
                        said, notice = _fast_forward_notice(ports, upstream, said)
                        for line in notice:
                            print(line, flush=True)
                        for line in pollmod.run_once(
                            cfg,
                            ports,
                            registry,
                            real_launcher,
                            datetime.now(UTC),
                            spawn_as,
                            lock=lock,
                            current_boot=liveness.current_boot_id(),
                            eval_set=_round_eval_set(ports, upstream),
                            system_version=telemetry.fresh_system_version,
                            sweep_carry=sweep_carry,
                            footprint_carry=footprint_carry,
                            notify_carry=notify_carry,
                            format_release_carry=release_carry,
                            terminal_memo=terminal_memo,
                            thread_memo=thread_memo,
                            conflict_carry=conflict_carry,
                            master_red_carry=master_red_carry,
                            pull_memo=pull_memo,
                            heal_carry=heal_carry,
                            drawing_carry=drawing_carry,
                            budget_carry=budget_carry,
                            stop=stop,
                        ):
                            print(line, flush=True)
                    except TrackerRateLimited as exc:  # GitHub's limit ended this round
                        print(f"agentic: poll: round ended early: {exc}", flush=True)
                        limited, stated = True, exc.resets_at
                    except TrackerCallFailed as exc:  # a stalled `gh` ends this round
                        print(f"agentic: poll: round ended early: {exc}", flush=True)
                        clean = False
                    if not _asked(stop):
                        if watch is not None and watch.take():
                            limited = True  # a swallowed call met the limit
                        if limited:
                            stamp = now()
                            wait = advance(wait, True, _reading(watch), stamp, key, stated)
                            if watch is not None:
                                watch.take()  # the reading's own marks start no second wait
                            if wait is not None:
                                print(
                                    "agentic: poll: GitHub rate limit; waiting "
                                    f"{round(wait.until - stamp)} s until the reset",
                                    flush=True,
                                )
                        elif clean:
                            wait = advance(wait, False, None, now(), key)
                    beat("end")
                finally:
                    if budget_step is not None and not _asked(stop):
                        budget_step()
                await sleep(interval_s)
        except anyio.get_cancelled_exc_class():
            beat("stop")  # a clean stop, inside the lock: before `_locked` releases it
            _bounded_flush("poll")  # the last round's span, never a hang
            raise


def _reading(watch: RateLimitWatch | None) -> RateLimitReading | None:
    """What `gh api rate_limit` says now (GH-988): `None` without a `watch`, when the read
    failed or when it gave a document no reading can be made of (`ValueError`)."""
    if watch is None:
        return None
    try:
        return watch.reading()
    except ValueError:
        return None


def _budget_step(
    read: Callable[[], object | None] | None,
    gh_calls: GhCallLog | None,
    sink: Telemetry | None,
) -> Callable[[], None] | None:
    """The end of a poller round's GraphQL budget line (GH-939): `None` when there is no `read`
    or no `gh_calls` (only `main`'s poll dispatch wires the process log), so nothing runs.
    Otherwise one call drains the log, reads, and prints the line; a stdout that refuses the
    line (`OSError`) costs the line, never the loop. The carry lives as long as the loop that
    built this. Synchronous on purpose: the read is bounded, and it blocks the way the round's
    other `gh` calls do."""
    if read is None or gh_calls is None:
        return None
    log = gh_calls
    exporter = sink if sink is not None else NoTelemetry()
    carry = BudgetCarry()

    def step() -> None:
        line = budget_round(read, log, carry, exporter)
        with suppress(OSError):
            print(line, flush=True)

    return step


class _PollBudget(NamedTuple):
    """What `_poll` gets for the GraphQL budget line (GH-991): the read, the process call log
    and where the line goes (the otel module, which implements `Telemetry.gh_budget`)."""

    read: Callable[[], object | None]
    gh_calls: GhCallLog
    sink: Telemetry


def _poll_budget_wiring(product_dir: Path) -> _PollBudget:
    """The one place the poller's budget line is wired, called only by `main`'s poll dispatch:
    a named function so a test fails if the sink goes back to `NoTelemetry`."""
    return _PollBudget(
        composition.budget_read(product_dir), composition.process_call_log(), telemetry
    )


def _stage0_wiring(root: Path) -> tuple[Stage0Store, Heartbeats]:
    """The store and the heartbeats of the rotation root `root` (GH-736): the one place the
    real ones are built for the poller, called only by `main`'s poll dispatch."""
    return FilesystemStage0Store(root), FilesystemHeartbeats(root)


def _proc_children() -> frozenset[int]:
    """The pids of this process's children, from `/proc/self/task/*/children`."""
    pids: set[int] = set()
    for path in Path("/proc/self/task").glob("*/children"):
        try:
            pids.update(int(pid) for pid in path.read_text().split())
        except (OSError, ValueError):
            continue
    return frozenset(pids)


def _proc_states(pids: frozenset[int]) -> dict[int, str]:
    """The state letter of each of `pids` from `/proc/<pid>/stat`; a pid it cannot read is
    left out."""
    states: dict[int, str] = {}
    for pid in pids:
        try:
            after_name = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
        except OSError:
            continue
        if after_name:
            states[pid] = after_name[0]
    return states


def _reap_pid(pid: int) -> object:
    return os.waitpid(pid, os.WNOHANG)


@dataclass(frozen=True)
class _Proc:
    """What the poller reads of `/proc` and reaps with (GH-736), injectable for a test."""

    children: Callable[[], frozenset[int]] = _proc_children
    states: Callable[[frozenset[int]], Mapping[int, str]] = _proc_states
    reap: Callable[[int], object] = _reap_pid


def _reap_inherited(inherited: frozenset[int], proc: _Proc) -> frozenset[int]:
    """One round's reap of the children this process inherited across an exec: the ones now
    in state `Z` are reaped by pid with WNOHANG (never `waitpid(-1)`: that would take a child
    the poller's own code waits for). Returns the pids still worth watching."""
    if not inherited:
        return inherited
    states = proc.states(inherited)
    dead = inherited_zombies(inherited, states)
    for pid in sorted(dead):
        try:
            proc.reap(pid)
        except OSError:
            pass  # not our child after all: nothing to reap
    return frozenset(pid for pid in inherited if pid in states and pid not in dead)


def _reexec_failed(why: object) -> None:
    print(f"agentic: poll: reexec_failed: {why}", flush=True)


def _flush_before_exec() -> None:
    """Stdout, stderr and the telemetry out before the image is replaced, on a daemon thread
    joined with `_STOP_FLUSH_CAP_S`: a flush that raises or hangs says one line and the
    re-exec goes on (the spans of the round may be lost then)."""
    problems: list[Exception] = []

    def flush() -> None:
        try:
            sys.stdout.flush()
            sys.stderr.flush()
            telemetry.flush()
        except Exception as exc:  # whatever a flush raises must not stop the re-exec
            problems.append(exc)

    flusher = threading.Thread(target=flush, daemon=True)
    flusher.start()
    flusher.join(_STOP_FLUSH_CAP_S)
    if flusher.is_alive():
        print("agentic: poll: flush before the re-exec timed out", flush=True)
    elif problems:
        print(f"agentic: poll: flush before the re-exec failed: {problems[0]}", flush=True)


def _bounded_flush(
    what: str,
    *,
    flush: Callable[[], None] = telemetry.flush,
    cap_s: float = _STOP_FLUSH_CAP_S,
) -> None:
    """The telemetry out before a process ends (GH-991), on a daemon thread joined with `cap_s`
    so a collector that hangs costs at most that: a flush that hangs or raises says one line
    (`agentic: <what>: telemetry flush timed out|failed: <ExcClass>`) and never raises."""
    problems: list[Exception] = []

    def work() -> None:
        try:
            flush()
        except Exception as exc:  # whatever a flush raises must not change the exit
            problems.append(exc)

    flusher = threading.Thread(target=work, daemon=True)
    flusher.start()
    flusher.join(cap_s)
    line = None
    if flusher.is_alive():
        line = f"agentic: {what}: telemetry flush timed out"
    elif problems:
        line = f"agentic: {what}: telemetry flush failed: {type(problems[0]).__name__}"
    if line is not None:
        with suppress(OSError):
            print(line, flush=True)


def _reexec_plan(
    cfg: Configuration, due: Path, interval_s: float, wait: RateWait | None = None
) -> tuple[str, list[str], dict[str, str], str] | None:
    """Everything a re-exec into `due` needs, checked before any side effect: the executable
    (a file the process may execute), the argv and env from the pure builders over absolute
    paths of the Configuration, and the cwd to come back to. None, with `reexec_failed`
    said, when any of it cannot be had. A wait in progress (GH-988)
    travels as `AGENTIC_RATE_WAIT`; without one the variable is not in the new environment."""
    exe = due / ".venv" / "bin" / "agentic"
    wanted = {
        "AGENTIC_PRODUCT_DIR": cfg.product_dir,
        "AGENTIC_LOG_FILE": cfg.log_file,
        "AGENTIC_SCRATCH_DIR": cfg.scratch_dir,
        "AGENTIC_RUN_REGISTRY_DIR": cfg.run_registry_dir,
    }
    try:
        if not (exe.is_file() and os.access(exe, os.X_OK)):
            raise OSError(f"{exe} is not an executable file")
        cwd = os.getcwd()
        resolved = {
            name: Path(os.path.abspath(path))
            for name, path in wanted.items()
            if name in REEXEC_PATH_VARS and path is not None
        }
        argv = reexec_argv(exe, resolved["AGENTIC_PRODUCT_DIR"], interval_s)
        carried = {k: v for k, v in os.environ.items() if k != RATE_WAIT_ENV}
        if wait is not None:
            carried[RATE_WAIT_ENV] = encode(wait)
        env = reexec_env(carried, resolved, Path(sys.executable).parent, due)
    except (OSError, ValueError, KeyError) as exc:
        _reexec_failed(exc)
        return None
    return str(exe), argv, env, cwd


def _reexec(
    cfg: Configuration,
    stage0: Stage0Store,
    lock: RunLock,
    hold: _PollHold,
    execve: Callable[..., NoReturn],
    argv0: str,
    interval_s: float,
    told: set[Path],
    stop: Callable[[], bool] | None = None,
    wait: RateWait | None = None,
) -> bool:
    """The re-exec check at the start of a round (GH-736): when `current` names a stage this
    process is not running from (or it was started through the `current` link), replace it
    with that stage's poller. Order: decide, pre-checks (no side effect), flush, release the
    lock and say so (`hold.held`), `chdir` and `execve` -- the pid survives an exec, so a lock
    kept across it would look held by a live process that is no longer the poller. A failure
    anywhere says `reexec_failed` and the round goes on on the old code, the next round
    retries; after a failed exec the cwd and the lock are put back (the environment was
    never touched: the builders work on a copy). False only when a live holder refuses the
    lock back: this process holds nothing then and must end (exit 0), releasing and beating
    nothing. With `stop` set after the flush (GH-1500) the process is not replaced: True, with
    the lock still held."""
    try:
        sha = stage0.current()
        target = (stage0_paths.DEFAULT_ROOT / sha).resolve() if sha is not None else None
        due = reexec_due(
            Path(os.path.abspath(argv0)),
            Path(os.path.realpath(argv0)),
            target,
            stage0_paths.CHECKOUT,
        )
    except (OSError, ValueError) as exc:
        _reexec_failed(exc)
        return True
    if due is None:
        return True
    if reexec_blocked(due, os.environ.get(REEXEC_MARKER)):
        if due not in told:  # this process already came from there: a loop, said once
            told.add(due)
            _reexec_failed(f"already running from {due}")
        return True
    if (plan := _reexec_plan(cfg, due, interval_s, wait)) is None:
        return True
    exe, argv, env, cwd = plan
    _flush_before_exec()
    if _asked(stop):
        return True
    try:
        lock.release(pollmod.LOCK_KEY)
    except OSError as exc:
        _reexec_failed(f"the lock could not be released: {exc}")
        return True
    hold.held = False
    try:
        os.chdir(due)
        execve(exe, argv, env)
    except (OSError, ValueError) as exc:
        _reexec_failed(exc)
        try:
            os.chdir(cwd)
            _acquire(lock, pollmod.LOCK_KEY)
        except (CannotStart, OSError) as problem:
            print(
                f"agentic: poll: not holding the lock after a failed re-exec: {problem}", flush=True
            )
            return False
        hold.held = True
    return True


def _beats(
    heartbeats: Heartbeats | None, ports: Ports, interval_s: float, hold: _PollHold
) -> Callable[[Literal["start", "end", "stop"]], None]:
    """The poller's one way to write a heartbeat (GH-736): the key is built once, by
    `stage0_rotation.heartbeat_key`; a beat is written only while `hold.held`, with this
    stage0's checkout; a write that fails says one line and never ends the round. With no
    `heartbeats`, or no key, it writes nothing."""
    key = None
    if heartbeats is not None:
        key = heartbeat_key(product_name(ports), pollmod.LOCK_KEY)
        if key is None:
            print("agentic: poll: no heartbeats: the product name is not a slug", flush=True)

    def beat(phase: Literal["start", "end", "stop"]) -> None:
        if heartbeats is None or key is None or not hold.held:
            return
        try:
            heartbeats.write(key, stage0_paths.CHECKOUT, datetime.now(UTC), phase, interval_s)
        except (OSError, ValueError) as exc:
            print(f"agentic: poll: heartbeat {phase} not written: {exc}", flush=True)

    return beat


DRY_RUN_BANNER = (
    "dry-run: plan from reads only; effects of this round's own writes are not simulated"
)


def _dry_round(cfg: Configuration, ports: Ports, registry: RunRegistry, lock: RunLock) -> None:
    """One round of `agentic poll --dry-run --once` (GH-622): the banner, the round's lines, the
    `would ...` notes of every write the proxies swallowed and one `dry-run: unclassified` line per
    port member no table classifies. Exits 1 when any was refused, or when the tracker failed."""
    ro_ports, ro_registry, ro_lock, ro_launcher, log = read_only_ports(ports, registry, lock, None)
    print(DRY_RUN_BANNER, flush=True)
    failed = False
    try:
        upstream = ro_ports.workspace.upstream()
        for line in _fast_forward_notice(ro_ports, upstream, None)[1]:
            print(line, flush=True)
        for line in pollmod.run_once(
            cfg,
            ro_ports,
            ro_registry,
            ro_launcher,
            datetime.now(UTC),
            _self_executable(),
            lock=ro_lock,
            current_boot=liveness.current_boot_id(),
            eval_set=_round_eval_set(ro_ports, upstream),
            system_version=telemetry.fresh_system_version,
            dry_run=True,
            budget_carry=pollmod.BudgetCarry(),
        ):
            print(line, flush=True)
    except TrackerCallFailed as exc:
        print(f"agentic: poll: round ended early: {exc}", flush=True)
        failed = True
    except DryRunRefused:
        pass  # recorded in `log.refused`, said below
    finally:
        for note in log.writes:
            print(note, flush=True)
        for name in log.refused:
            print(f"dry-run: unclassified {name}", flush=True)
    if failed or log.refused:
        sys.exit(1)


async def _run(
    task: TaskInput,
    cfg: Configuration,
    ports: Ports,
    fresh: bool = False,
    checkpointer: Checkpointer | None = None,
    run_lock: RunLock | None = None,
    registry: RunRegistry | None = None,
    log_file: str | None = None,
    detach: bool = False,
    child_argv: list[str] | None = None,
    spawn: Spawner | None = None,
    stop: StopCause | None = None,
    assignment: ArmAssignment | None = None,
    experiment_id: str | None = None,
) -> None:
    lock = run_lock if run_lock is not None else _lock_for(cfg)
    registry = registry if registry is not None else _registry_for(cfg)
    config: RunnableConfig = {"configurable": _configurable(task["id"], log_file)}
    open_checkpointer = checkpointer or composition.checkpointer
    async with open_checkpointer(cfg, task["id"]) as saver:
        app = graph.compile(checkpointer=saver)
        if not fresh:
            await _refuse_a_started_task(app, config, task["id"], ports)
        if detach:
            _detach(lock, task["id"], child_argv or [], log_file or "", spawn)
            return
        _low_priority(ports)
        with (
            _locked(lock, task["id"], stop) as taken_over,
            _registered(registry, product_name(ports), task["id"]),
            _inhibited(f"{task['id']}: run"),
        ):
            _reap_dead_run(ports, task["id"], taken_over)
            # Read before the archive moves the document: a landing restart (GH-239) carries its
            # depth, its cost and the diagnoser's section into the run that replaces it.
            carried, diagnosis = _landing_carry(task["id"], ports) if fresh else (None, "")
            # A `--fresh` run keeps the arm only under the experiment still declared; under
            # any other id the task starts unassigned and leaves the old experiment's counts.
            if assignment is None and fresh:
                assignment = experiment.carried(
                    _previous_document(task["id"], ports), experiment_id
                )
            if diagnosis:
                task = {**task, "description": f"{task['description']}\n\n{diagnosis}"}
            # The one stacked-start decision of a launch, before the archive moves anything and
            # before any document is written: a `Wait` leaves the previous run exactly as it was.
            stack_patch = _stack_gate(task["id"], fresh, ports, cfg, registry)
            archive_failures = _archive_previous_run(task["id"], ports)
            # A thread keeps its channels: a new run over it would add to the old cost.
            await saver.adelete_thread(task["id"])
            # The thread just dropped: routing now resolves to the task's own file
            # (ADR-0003, addendum 2026-10-04), so an old task migrates off the shared
            # store the moment it is started over. A no-op in cost alone for a task
            # already on its own file.
            async with open_checkpointer(cfg, task["id"]) as migrated_saver:
                migrated_app = graph.compile(checkpointer=migrated_saver)
                # The one place `decided` is set (`rules.entering`): before any node
                # runs, so `--fresh`, the poller and `eval run` all reach it.
                entered = {
                    **rules.entering(task, cap=cfg.decided_cap, carried=carried),
                    **stack_patch,
                }
                if assignment is not None:
                    entered = {**entered, "assignment": assignment}
                if archive_failures:
                    # The archive notice that did not land (GH-389) enters through the state's
                    # reducer with the seed itself: no line edit, no second update on a new thread.
                    entered = {**entered, "tracker_failures": archive_failures}
                final = await _invoke(
                    migrated_app, entered, config, entered, ports, cfg, "run", stop=stop
                )
    _report(final, task["id"], ports)


def _stack_gate(
    task_id: str, fresh: bool, ports: Ports, cfg: Configuration, registry: RunRegistry
) -> dict[str, object]:
    """The document fragment a stacked start owes the run's first write (GH-858): empty when the
    launch has no parent to ask about -- the poller left no hint and, under `--fresh`, the
    previous document holds no legible `stack_parent` (which a task already stacked is followed
    by, without reading the switch). Otherwise `stacked_start.decide` and its patch, unchanged.
    A `Wait` ends the invocation here with `STACK_WAIT_EXIT` and one line: nothing was archived,
    written or spent, and nothing escalates."""
    previous = _previous_document(task_id, ports)
    record = stacking.parse_stack_parent(previous) if previous else stacking.Absent()
    number = issue_number(task_id)
    attempt = registry.launch_attempts(product_name(ports), number) if number else None
    parent = attempt.stack_hint.parent if attempt and attempt.stack_hint else None
    if parent is None and fresh and isinstance(record, dict):
        parent = record["issue"]
    if parent is None:
        return {}
    decision = stacked_start.decide(
        task_id,
        parent,
        record if isinstance(record, dict) else None,
        ports,
        datetime.now(UTC).isoformat(),
        cfg=cfg,
    )
    if isinstance(decision.ref, stacking.Wait):
        stacked_start.log_wait(task_id, parent, decision.ref.cause)
        sys.exit(STACK_WAIT_EXIT)
    return decision.patch


def _previous_document(task_id: str, ports: Ports) -> dict | None:
    """The document `--fresh` is about to archive, read before it moves; `None` when absent
    or unreadable."""
    try:
        return ports.documents.load(task_id)
    except (ValueError, OSError):
        return None


def _landing_carry(task_id: str, ports: Ports) -> tuple[Carried | None, str]:
    """What the document a `--fresh` run is about to archive carries for the run that
    replaces it (GH-239, ADR-0048, GH-297): `landing.carry_over` of the document, read
    never counted from issue comments, and the request's addition, the landing diagnoser's
    section as a `## ` section plus one `Already on master:` line when slices already
    landed. `(None, "")` for a task that carries nothing or whose document cannot be read.
    The `Human` section does not go into the addition: it travels as a section."""
    try:
        raw = ports.documents.load(task_id)
    except (ValueError, OSError):
        return None, ""
    if not raw:
        return None, ""
    carried = landing_rules.carry_over(raw)
    if carried is None:
        return None, ""
    parts = [f"## {LANDING_DIAGNOSER.name}\n\n{carried.diagnosis}"] if carried.diagnosis else []
    if carried.landed:
        units = ", ".join(unit for ref in carried.landed for unit in ref.units)
        requests = ", ".join(
            landing_rules.pull_request_label(ref.pull_request) for ref in carried.landed
        )
        parts.append(f"Already on master: {units} ({requests})")
    return carried, "\n\n".join(parts)


def _archive_previous_run(task_id: str, ports: Ports) -> list[TrackerFailureRecord]:
    """Archives what a previous run of `task_id` left before its thread is dropped
    (ADR-0011, sixth addendum): the first statement inside the lock, under the same
    exclusion as the rest of the invocation. A `GitError` becomes `CannotStart` so the
    thread survives -- archiving is idempotent by construction, so a later retry
    finishes what a cut-short rename left half done.

    The printed line and the issue's `needs-human` label are two separate facts:
    whether anything was archived (`result.prefix`) says nothing about whether the
    document the task paused on can even be read, and a document that cannot be read
    should not keep a restarted task in the escalated queue either.

    Both tracker writes are informative (GH-389): their failures come back as rows for
    `tracker_failures`, empty when both landed, and the run enters with them."""
    failures: list[TrackerFailure | None] = []
    try:
        result = archive.archive_previous_run(task_id, ports)
    except GitError as exc:
        raise CannotStart(str(exc)) from exc
    if result.prefix is not None:
        verb = (
            "archived previous run as" if result.written else "previous run was already archived as"
        )
        line = f"agentic: {verb} {result.prefix}"
        if not result.document_kept:
            line += " (archived without the document: none to commit, or the commit failed)"
        note = f"{archive.STARTED_OVER}previous run archived as {result.prefix}/"
        if reaped := release.summary(result.reaped):
            line += f"; {reaped}"
            note += f"; {reaped}"
        print(line)
        failures.append(ports.tracker.note(task_id, note))
    try:
        raw = ports.documents.load(task_id)
        unreadable = False
    except (ValueError, OSError):
        raw, unreadable = None, True
    if unreadable or (raw or {}).get("escalated"):
        failures.append(ports.tracker.drop_label(task_id, NEEDS_HUMAN))
    return [failure.record() for failure in failures if failure is not None]


def _detach(
    lock: RunLock, task_id: str, child_argv: list[str], log_file: str, spawn: Spawner | None
) -> None:
    """The parent's own half of `--detach`: refuse on this terminal if the task is
    already running (`_refuse_if_locked`, read-only), else re-exec and print the
    child's pid -- the pid that holds the lock, since the parent never acquires it
    (Tech Lead plan, subtask `--detach`)."""
    _refuse_if_locked(lock, task_id)
    pid = (spawn or _spawn_detached)(child_argv, log_file)
    print(f"agentic: detached, pid {pid}, log at {log_file}")


async def _refuse_a_started_task(app, config: RunnableConfig, task_id: str, ports: Ports) -> None:
    """A run over a task that already has a state would rewrite its document and reuse
    its branches under another plan (issue #21)."""
    snapshot = await app.aget_state(config)
    document = ports.documents.load(task_id)
    if snapshot.values:
        why = f"is paused: {snapshot.values.get('escalated')}"
        if not snapshot.next:
            why = f"already ran ({snapshot.values.get('status', 'open')})"
        elif not snapshot.interrupts:
            why = "stopped in the middle of a run"
    elif document is not None and document.get("escalated"):
        why = f"is paused, per its document: {document['escalated']}"
    else:
        return
    hint = "Start it over with --fresh."
    if (number := ports.inbox.issue_of(task_id)) is not None:
        hint = f"Resume it with `agentic resume --issue {number}`, or start it over with --fresh."
    raise CannotStart(f"{task_id} {why}. {hint}")


def _batch_members(text: str) -> tuple[int, ...]:
    """`--batch`: comma-separated positive issue numbers, none of them twice."""
    parts = text.split(",")
    if not all(re.fullmatch(r"[1-9][0-9]*", part) for part in parts):
        raise argparse.ArgumentTypeError(f"{text!r} is not a list of issue numbers such as 12,15")
    members = tuple(int(part) for part in parts)
    if len(set(members)) != len(members):
        raise argparse.ArgumentTypeError(f"{text!r} names an issue twice")
    return members


def _positive_usd(text: str) -> float:
    """An argparse type: a cost in USD above zero."""
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number") from None
    if not value > 0:
        raise argparse.ArgumentTypeError(f"{text!r} must be above zero")
    return value


async def _record_tracker_failures(
    app, config: RunnableConfig, failures: list[TrackerFailureRecord], as_node: str | None
) -> None:
    """The best-effort writes of the preparation that failed (GH-389), into the state of
    the run through the reducer `add_tracker_failures`: the second `aupdate_state` of an
    invocation, after the seed and before the graph runs. With no failure there is no
    call, so the happy path writes the same checkpoints as before."""
    if failures:
        await app.aupdate_state(config, {"tracker_failures": failures}, as_node=as_node)


def _reads_document_after_end(task_id: str, snapshot: StateSnapshot, ports: Ports) -> bool:
    """Whether a thread that ended is resumed from the document, because a pull-request task had
    its stage reopened under it since (`rules.reopened_under_pr`, GH-1555): the checkpoint stayed
    at its end and only the document says there is work. Says so when it is."""
    if snapshot.next:
        return False
    raw = ports.documents.load(task_id)
    if raw is None or not rules.reopened_under_pr(resuming.state_from(raw)):
        return False
    print(
        f"{task_id}: its run had ended ({snapshot.values.get('status', 'open')}) and its "
        "document was reopened under its pull request: resuming from the document"
    )
    return True


async def _resume(
    task_id: str,
    cfg: Configuration,
    ports: Ports,
    from_document: bool = False,
    dry_run: bool = False,
    yes: bool = False,
    checkpointer: Checkpointer | None = None,
    run_lock: RunLock | None = None,
    registry: RunRegistry | None = None,
    log_file: str | None = None,
    detach: bool = False,
    child_argv: list[str] | None = None,
    spawn: Spawner | None = None,
    stop: StopCause | None = None,
    estimate: float | None = None,
    by_poller: bool = False,
    drawing: tuple[str, ...] = (),
) -> None:
    lock = run_lock if run_lock is not None else _lock_for(cfg)
    registry = registry if registry is not None else _registry_for(cfg)
    config: RunnableConfig = {"configurable": _configurable(task_id, log_file)}
    open_checkpointer = checkpointer or composition.checkpointer
    async with open_checkpointer(cfg, task_id) as saver:
        app = graph.compile(checkpointer=saver)
        snapshot = await app.aget_state(config)
        try:
            if (
                from_document
                or not snapshot.values
                or _reads_document_after_end(task_id, snapshot, ports)
            ):
                seeded = resuming.seed_increment(task_id, cfg, ports)
                r = resuming.prepare(
                    task_id,
                    seeded.state,
                    "document",
                    cfg,
                    ports,
                    estimate=estimate,
                    increment=seeded.increment,
                    drawing_flags=drawing,
                    by_poller=by_poller,
                )
            elif not snapshot.next:
                status = snapshot.values.get("status", "open")
                raise CannotStart(f"{task_id} is not paused: its run ended ({status})")
            elif legacy_names.has_legacy_roles(snapshot.values):
                if not snapshot.interrupts:
                    # Crashed, not paused: nothing to reseed from safely.
                    raise CannotStart(_legacy_crashed_message(task_id, ports))
                # Paused: take the document branch exactly as `--from-document` does,
                # never `aupdate_state` with translated values on this existing thread.
                try:
                    seeded = resuming.seed_increment(task_id, cfg, ports)
                except ValueError as exc:
                    prefix = f"the document of {task_id} and git disagree:"
                    message = str(exc)
                    if message.startswith(prefix):
                        listed = message[len(prefix) :].lstrip("\n")
                        raise ValueError(f"{_LEGACY_DISAGREEMENT_CAUSE}\n{listed}") from exc
                    raise
                r = resuming.prepare(
                    task_id,
                    seeded.state,
                    "document",
                    cfg,
                    ports,
                    estimate=estimate,
                    increment=seeded.increment,
                    drawing_flags=drawing,
                    by_poller=by_poller,
                )
            elif not snapshot.interrupts and (
                rules.resume_source(snapshot.next, crashed=True) == "document"
            ):
                # A crash with the pipeline pending (GH-364): its branches leave no checkpoint
                # of their own, so the state is rebuilt from the document -- checked against
                # git as every document seed is -- and prepared as the crash it is.
                seeded = resuming.seed_increment(task_id, cfg, ports)
                r = resuming.prepare(
                    task_id,
                    seeded.state,
                    "document",
                    cfg,
                    ports,
                    (PIPELINE,),
                    estimate,
                    increment=seeded.increment,
                    drawing_flags=drawing,
                    by_poller=by_poller,
                )
            else:
                # No interrupt with nodes still to run: the run crashed rather than paused.
                pending = () if snapshot.interrupts else tuple(snapshot.next)
                paused = cast(TaskState, snapshot.values)
                r = resuming.prepare(
                    task_id,
                    paused,
                    "checkpoint",
                    cfg,
                    ports,
                    pending,
                    estimate,
                    drawing_flags=drawing,
                    by_poller=by_poller,
                )
        except resuming.WaitingOnHuman as exc:
            raise CannotStart(str(exc), code=1) from exc
        except ValueError as exc:
            raise CannotStart(str(exc)) from exc

        assigned = r.paused.get("assignment")
        if assigned and (differing := experiment.disagreements(cfg, assigned["switches"])):
            # A resume is never refused: the document's arm stays, whatever `.env` says now.
            print(
                f"agentic: {task_id}: the environment sets {', '.join(differing)} differently "
                f"from arm {assigned['arm']!r}; the document's arm is kept",
                file=sys.stderr,
            )
        print(resuming.summary(r, cfg, ports))
        if dry_run:
            _print_lock(lock, task_id)
            return
        if not yes and input("\nResume? [y/N] ").strip().lower() not in ("y", "yes"):
            raise CannotStart("not resumed", code=1)
        if detach:
            _detach(lock, task_id, child_argv or [], log_file or "", spawn)
            return

        _low_priority(ports)
        with (
            _locked(lock, task_id, stop) as taken_over,
            _registered(registry, product_name(ports), task_id),
            _inhibited(f"{task_id}: resume"),
        ):
            _reap_dead_run(ports, task_id, taken_over)
            if r.settled:
                # GH-620: a pull request paused on its tracker items needs the decision only.
                _report(resuming.settle(r, ports), task_id, ports)
                return
            if r.source == "document":
                # Seeded as if `escalate` had just run: the task pauses once more,
                # without telling the human again, and the answer below resumes it
                # like a checkpoint. The thread just dropped: routing now resolves to
                # the task's own file (ADR-0003, addendum 2026-10-04), so a task
                # resumed from its document migrates off the shared store. Seeding
                # happens before `resuming.announce` (today's order, unchanged): a
                # failure reopening the store -- the legacy lookup's own
                # `database is locked` risk among them -- must not unlabel
                # `needs-human` or post a "Resumed:" comment for a resume that never
                # actually seeded anything.
                await saver.adelete_thread(task_id)
                async with open_checkpointer(cfg, task_id) as migrated_saver:
                    migrated_app = graph.compile(checkpointer=migrated_saver)
                    # A crash seeds as the node it crashed in and runs on (GH-364); a pause
                    # seeds as if `escalate` had just run, as before.
                    seed = PIPELINE if r.interrupted else ESCALATE
                    await migrated_app.aupdate_state(config, r.paused, as_node=seed)
                    crashed = r.interrupted
                    command: Command | None = None if crashed else Command(resume=r.answer())
                    await _record_tracker_failures(
                        migrated_app, config, resuming.announce(r, ports, by_poller=by_poller), seed
                    )
                    final = await _invoke(
                        migrated_app,
                        command,
                        config,
                        r.paused,
                        ports,
                        cfg,
                        "resume",
                        r.decision,
                        stop=stop,
                    )
            else:
                crashed = r.interrupted
                command = None if crashed else Command(resume=r.answer())
                await _record_tracker_failures(
                    app, config, resuming.announce(r, ports, by_poller=by_poller), None
                )
                final = await _invoke(
                    app, command, config, r.paused, ports, cfg, "resume", r.decision, stop=stop
                )
    _report(final, task_id, ports)


CloseStatus = Literal[
    "closed",
    "still_open",
    "already_closed",
    "backfilled",
    "no_pull_request",
    "no_document",
    "tracker_error",
]


@dataclass(frozen=True)
class _ClosureOutcome:
    """What `_close_document` hands back instead of raising: a status from the closed
    set `CloseStatus` plus the message either caller prints (`--issue`'s wrapper turns
    every status but `"closed"` and `"backfilled"` into `CannotStart(message)`, byte-for-
    byte what `_close` used to raise inline; `--all`'s sweep prints one line per task and
    keeps going). The four figures are set only when `status == "closed"`, the path when
    a document was written (Tech Lead plan, subtask `close-all`)."""

    status: CloseStatus
    message: str
    outcome: delivery_metrics.DeliveryOutcome | None = None
    human_commits: int | None = None
    human_lines_changed: int | None = None
    time_to_merge: float | None = None
    path: Path | None = None


def _warn(message: str) -> None:
    print(message, file=sys.stderr)


def _read_lead_time(
    task_id: str,
    ports: Ports,
    pull_request: PullRequest,
    label_timeline: LabelTimeline | None,
) -> lead_time.LeadTime:
    """The lead time of a merged pull request (GH-599): the last addition of `agentic` to the
    task's issue and the pull request's own `mergedAt`. A task with no issue, no port or a read
    that gives nothing is `unreadable`; the read never fails a close."""
    issue = ports.inbox.issue_of(task_id)
    read = (
        label_timeline.label_added_at(issue, lead_time.START_LABEL)
        if label_timeline is not None and issue is not None
        else None
    )
    return lead_time.from_read(read, pull_request.merged_at)


def _close_document(
    task_id: str,
    cfg: Configuration,
    ports: Ports,
    scorer: LangfuseScores | None = None,
    *,
    label_timeline: LabelTimeline | None = None,
) -> _ClosureOutcome:
    """The closure of one task: read -> ask `gh` -> write, the body `_close` used to
    run inline and `_close_all`'s sweep now shares (Tech Lead plan, subtask
    `close-all`) -- one definition, so `--issue` and `--all` cannot drift on what
    "closed" means. Runs under the caller's own lock (`_close`'s and `_close_all`'s per-
    task `_locked`, never taken here): a second `close` over the same task cannot race
    this read -> write.

    Every refusal is independently reachable, in this order: a missing document, a
    missing `pull_request` value or an already-recorded closure, read off the document
    alone, before `gh` is ever asked anything; and a pull request `gh` cannot be read
    or is still open, last of all. No sample backs this verdict any more -- Tech Lead
    plan, subtask `close-verdict`: the metric endpoint that used to gate the write, and
    the ordering that made the write wait on a true flush, both had a sample as their
    subject, and a predicate with no subject is dead weight. `record_closure` now runs
    directly off the figures computed from the pull request, the same `gh` read a retry
    would repeat."""
    raw = ports.documents.load(task_id)
    if raw is None:
        return _ClosureOutcome("no_document", f"{task_id} has no document to close")
    reference = raw.get("pull_request")
    if not reference:
        return _ClosureOutcome("no_pull_request", f"{task_id} has no pull request to close")
    closed = bool(raw.get("closed_at"))
    if closed and not stack_signals.needs_merge_commit(raw):
        return _ClosureOutcome("already_closed", f"{task_id} already closed on {raw['closed_at']}")
    try:
        pull_request: PullRequest | None = ports.tracker.pull_request(reference)
    except (ValueError, OSError) as exc:
        return _ClosureOutcome("tracker_error", str(exc))
    if pull_request is None:
        return _ClosureOutcome(
            "tracker_error", f"{task_id}: could not read its pull request ({reference})"
        )
    if closed:
        return _backfill_merge_commit(task_id, raw, pull_request, ports, label_timeline)
    if pull_request.state == "OPEN":
        return _ClosureOutcome(
            "still_open", f"{task_id}: the pull request is still open; nothing to close"
        )

    author = cfg.git_author_email
    outcome = delivery_metrics.delivery_outcome(
        pull_request, author, auto_merge_head=raw.get("auto_merge_head")
    )
    human_commits = delivery_metrics.human_commits(pull_request, author)
    human_lines_changed = delivery_metrics.human_lines_changed(pull_request, author)
    time_to_merge = delivery_metrics.time_to_merge_seconds(pull_request)

    values = {
        "closed_at": _now_iso(),
        "delivery_outcome": outcome,
        "human_commits": str(human_commits),
        "human_lines_changed": str(human_lines_changed),
    }
    # Written only when the pull request merged: `time_to_merge` is `None` for one that
    # never did, and the key is omitted entirely rather than written empty (Tech Lead
    # plan, subtask `close-all`). Rounded to a whole second and quoted as a
    # string: `record_closure` writes every value through `_scalar_line`, which
    # yaml-dumps whatever it is given, and `document.parse` hands every frontmatter
    # scalar back as a string -- `evaluation.TaskDocument` types it `str` to match.
    if time_to_merge is not None:
        values["time_to_merge_seconds"] = str(int(time_to_merge))
    # Same rule: omitted, never empty, for a pull request that never merged (ADR-0038).
    if pull_request.merge_commit:
        values["merge_commit"] = pull_request.merge_commit
    # ADR-0054: the files the pull request changed, next to the estimate; a pull request that
    # never merged still has a count, and an unreadable one leaves the key out.
    patch: dict[str, object] = {**values, **files_patch(reference, ports, _warn)}
    # GH-599: the lead time, once. A key already on the document (any style) is never touched;
    # a pull request closed without merging has no end and says so without reading the port.
    if lead_time.LEAD_TIME_KEY not in raw:
        patch[lead_time.LEAD_TIME_KEY] = (
            _read_lead_time(task_id, ports, pull_request, label_timeline)
            if pull_request.state == "MERGED"
            else lead_time.NO_MERGE[lead_time.LEAD_TIME_KEY]
        )
    # GH-592: a pull request a person merged has no `actual_size` yet (the auto-merge records
    # it when it merges). The merge commit's first parent is the three-dot upstream there;
    # an unreadable diff leaves the key out, as `actual_files` does.
    if pull_request.merge_commit and size_budget.ACTUAL_KEY not in raw:
        merge = pull_request.merge_commit
        patch.update(size_patch(task_id, f"{merge}^1", merge, ports, _warn))
    path = ports.documents.record_closure(task_id, patch)
    _score_closed(task_id, ports, pull_request, scorer)
    return _ClosureOutcome(
        "closed",
        "",
        outcome=outcome,
        human_commits=human_commits,
        human_lines_changed=human_lines_changed,
        time_to_merge=time_to_merge,
        path=path,
    )


def _score_closed(
    task_id: str, ports: Ports, pull_request: PullRequest, scorer: LangfuseScores | None
) -> None:
    """The write at a close (GH-273): the finish write's scores plus `delivered` and
    `cycle_h`, under the same identity, so it upserts the one made at finish. One bounded
    issue read gives `cycle_h` its start; a failed read prints one line and leaves that one
    score out, and never fails the close."""
    scorer = scorer or composition.task_scorer(product_name(ports))
    if scorer is None:
        return
    issue_created_at: str | None = None
    try:
        issue_created_at = ports.tracker.issue_created_at(task_id)
    except (ValueError, OSError):
        print(f"agentic: scores: {task_id}: issue creation unreadable, cycle_h omitted", flush=True)
    _write_scores(
        scorer,
        task_id,
        ports,
        pr_created_at=pull_request.created_at,
        pr_merged_at=pull_request.merged_at,
        issue_created_at=issue_created_at,
    )


def _backfill_merge_commit(
    task_id: str,
    raw: Mapping[str, object],
    pull_request: PullRequest,
    ports: Ports,
    label_timeline: LabelTimeline | None = None,
) -> _ClosureOutcome:
    """A document closed as merged before `merge_commit` existed gets that one key and
    nothing else: `closed_at`, `delivery_outcome`, `human_commits`,
    `human_lines_changed` and `time_to_merge_seconds` are never rewritten (ADR-0038).
    When `gh` has no merge commit to give, nothing is written and the document reads as
    already closed. GH-599: the same write replaces a lead time of `{unknown: no_merge}` when
    the pull request is now merged, and no other stored value."""
    if not pull_request.merge_commit:
        return _ClosureOutcome(
            "already_closed",
            f"{task_id} already closed on {raw['closed_at']}; its pull request has no merge commit",
        )
    patch: dict[str, object] = {"merge_commit": pull_request.merge_commit}
    if pull_request.state == "MERGED" and lead_time.replaceable(raw.get(lead_time.LEAD_TIME_KEY)):
        patch[lead_time.LEAD_TIME_KEY] = _read_lead_time(
            task_id, ports, pull_request, label_timeline
        )
    path = ports.documents.record_closure(task_id, patch)
    return _ClosureOutcome(
        "backfilled",
        f"{task_id}: merge_commit backfilled ({pull_request.merge_commit})",
        path=path,
    )


def _upstream_eval_set(ports: Ports, upstream: Upstream) -> frozenset[int] | None:
    """The issues of the evaluation set as the upstream sha declares them (GH-178): their
    merge is the human's verdict, so `rules.auto_merge_decision` never merges one. No file
    there is an empty set; a file that does not parse, an upstream that fell back with a
    note, or none at all is `None`, which refuses every merge -- nothing then proves the
    issue is outside the set. `cli.py` is the one place that reads the declaration."""
    if upstream.sha is None or upstream.note:
        return None
    text = ports.workspace.show(upstream.sha, str(evaluation.DECLARATION_PATH))
    if text is None:
        return frozenset()
    try:
        return frozenset(evaluation.parse_eval_set(yaml.safe_load(text), "eval set").issues)
    except (ValueError, yaml.YAMLError):
        return None


def _round_eval_set(ports: Ports, upstream: Upstream) -> frozenset[int] | None:
    """What one poll round hands `poll.run_once`: read from the round's `upstream` only when
    some delivered task awaits a merge at all, the empty set otherwise, which nothing reads. It
    takes its own snapshot (GH-1499): the poll loop calls it outside `run_once`."""
    snapshot = ports.live.snapshot() if ports.live is not None else None
    if not pollmod.awaiting_merge(ports, snapshot=snapshot):
        return frozenset()
    return _upstream_eval_set(ports, upstream)


# What the poller last said about the product checkout's fast-forward (GH-420): the block it
# reported, the text of a git failure it reported, or None when it said nothing or recovered.
FastForwardMemory = rules.FastForwardBlock | str | None


def _fast_forward_notice(
    ports: Ports, upstream: Upstream, said: FastForwardMemory
) -> tuple[FastForwardMemory, list[str]]:
    """The lines one round says about the product checkout against the round's `upstream`
    (GH-420), and what to remember for the next: a line only when the state changes, since
    one every five minutes is noise nobody reads. A stale stack is read from that checkout
    whenever it cannot fast-forward. The note does not matter (a checkout with local commits
    always carries the left-out one, and that is the `diverged` case); what matters is a tip:
    with no sha, or `HEAD` itself as the ref (no remote, detached, a failed fetch with no
    tip), there is nothing to judge against, so nothing is said and the memory stays. Read
    only (ADR-0002): never a merge or a write."""
    if upstream.sha is None or upstream.ref == "HEAD":
        return said, []
    try:
        view = ports.workspace.fast_forward_view(upstream.sha)
    except GitError as exc:
        failure = f"agentic: poll: could not read the product checkout against the upstream: {exc}"
        return (failure, []) if said == failure else (failure, [failure])
    block = rules.fast_forward_blocked(view.ancestor, view.changed, view.dirty)
    if block is None:
        recovered = isinstance(said, rules.FastForwardBlock)
        line = "agentic: poll: product checkout can fast-forward again"
        return None, [line] if recovered else []
    if block == said:
        return said, []
    where = f": {', '.join(block.paths)}" if block.paths else ""
    cannot = f"cannot fast-forward to {upstream.sha[:7]} ({block.reason}){where}"
    return block, [f"agentic: poll: product checkout {cannot}"]


def _report_gh_budget(command: Literal["merge", "land"], gh_calls: GhCallLog) -> None:
    """The end of a `merge`/`land` child (GH-991): drains the process call log exactly once and
    sends the launches of `gh` it made as `agentic.gh.budget` under consumer `run`, then flushes
    within `_STOP_FLUSH_CAP_S`. A side channel: nothing here changes a result, an exit code or a
    printed line other than its own failure line, and nothing raises out. Runs after the lock and
    the registry entry were released, so a slow collector never holds either."""
    calls = gh_calls.drain()
    consumer: GhConsumer = "run"
    try:
        telemetry.gh_budget(consumer, calls, None, Unmeasured.UNMEASURED)
    except Exception as exc:
        with suppress(OSError):
            print(f"agentic: {command}: gh budget not exported: {type(exc).__name__}", flush=True)
    _bounded_flush(command)


async def _merge(
    task_id: str,
    issue: int,
    cfg: Configuration,
    ports: Ports,
    label_timeline: LabelTimeline | None = None,
    gh_calls: GhCallLog | None = None,
    *,
    batch: tuple[int, ...] | None = None,
) -> None:
    """`agentic merge --issue N` (GH-178, ADR-0045): the task's pull request merged when
    `rules.auto_merge_decision` says so, after the checks ran on its head merged with the
    upstream. Under the task's own run lock and registered like any run; spends no model
    money and opens no span, like `close`. The closure runs in this process once the pull
    request is merged. Whatever the outcome, the `gh` launches of the whole command are drained
    once and exported (`_report_gh_budget`); `gh_calls` is the log, the process one when left
    out. With `batch` (GH-1482) the members are merged instead (`_merge_batch_pull_requests`)."""
    log = gh_calls if gh_calls is not None else composition.process_call_log()
    try:
        if batch is None:
            await _merge_pull_request(task_id, issue, cfg, ports, label_timeline)
        else:
            _merge_batch_pull_requests(task_id, batch, cfg, ports, label_timeline)
    finally:
        _report_gh_budget("merge", log)


async def _merge_pull_request(
    task_id: str,
    issue: int,
    cfg: Configuration,
    ports: Ports,
    label_timeline: LabelTimeline | None,
) -> None:
    lock = _lock_for(cfg)
    _low_priority(ports)
    with (
        _locked(lock, task_id),
        _registered(_registry_for(cfg), product_name(ports), task_id, "merge"),
    ):
        raw = ports.documents.load(task_id)
        if raw is None or not raw.get("pull_request"):
            raise CannotStart(f"{task_id} has no pull request to merge")
        result, closed = _merge_locked(task_id, issue, cfg, ports, label_timeline)
    _print_merge(task_id, result, closed)


def _merge_batch_pull_requests(
    owner_id: str,
    members: tuple[int, ...],
    cfg: Configuration,
    ports: Ports,
    label_timeline: LabelTimeline | None,
) -> None:
    """`agentic merge --batch` (GH-1482): one registration, under the `--issue` task, for the
    whole command; each member under its own task's run lock, closure included."""
    lock = _lock_for(cfg)
    _low_priority(ports)

    def merge_member(number: int) -> MergeResult:
        task_id = ports.inbox.task_id(number)
        closed = None
        try:
            with _locked(lock, task_id):
                result, closed = _merge_locked(
                    task_id,
                    number,
                    cfg,
                    bind_task(ports, task_id),
                    label_timeline,
                    batch_only=True,
                )
        except CannotStart as exc:
            if not isinstance(exc.__cause__, LockHeld):
                raise
            result = MergeResult("stopped", MEMBER_BUSY)
        _print_merge(task_id, result, closed)
        return result

    with _registered(_registry_for(cfg), product_name(ports), owner_id, "merge"):
        merge_batch(members, merge_member)


def _merge_locked(
    task_id: str,
    issue: int,
    cfg: Configuration,
    ports: Ports,
    label_timeline: LabelTimeline | None,
    *,
    batch_only: bool = False,
) -> tuple[MergeResult, _ClosureOutcome | None]:
    """The merge and, when it merged, the closure of a task whose run lock the caller holds."""
    upstream = ports.workspace.upstream()
    result = merge_task(
        task_id,
        issue,
        cfg,
        ports,
        upstream,
        _upstream_eval_set(ports, upstream),
        lambda line: print(line, flush=True),
        registry=_registry_for(cfg),
        label_timeline=label_timeline,
        batch_only=batch_only,
    )
    closed = (
        _close_document(task_id, cfg, ports, label_timeline=label_timeline)
        if result.kind == "merged"
        else None
    )
    return result, closed


def _print_merge(task_id: str, result: MergeResult, closed: _ClosureOutcome | None) -> None:
    suffix = f": {result.reason}" if result.reason else ""
    print(f"agentic: merge: {task_id} -> {result.kind}{suffix}", flush=True)
    if closed is not None and closed.status != "closed":
        print(f"agentic: merge: {task_id}: not closed yet: {closed.message}", flush=True)


_ARCHIVE_PREFIX = re.compile(r"archive/run\d+-[0-9A-Za-z]+")


async def _stop(task_id: str, issue: int, cfg: Configuration, ports: Ports) -> None:
    """`agentic stop --issue N` (GH-466): marks the task's run as deliberately stopped and
    stops it (`stopmod.stop`). Takes no lock (it must reach a run that holds it), runs no
    role and opens no span. One line, exit 0 for every outcome; with no task document it says
    to remove the `agentic` label, the hold README.md describes."""
    outcome = await anyio.to_thread.run_sync(
        partial(stopmod.stop, task_id, ports, _lock_for(cfg), liveness.OsRunProcess())
    )
    if outcome == "no_document":
        print(
            f"agentic: #{issue} has no task document: nothing to stop; "
            "to hold it, remove the `agentic` label from the issue"
        )
        return
    print(f"stopped #{issue} ({outcome}); to continue: agentic resume --issue {issue}")


async def _restore(task_id: str, archive_prefix: str, cfg: Configuration, ports: Ports) -> None:
    """`agentic restore --issue N --from archive/run<N>-<sha>` (GH-406): the archived task's
    branches, document and pull request put back by `restore_task`, under the task's run lock
    (a held lock is the refusal `task_live`). Spends no model money, opens no span and touches
    no label. One line per step taken, then the outcome; a refusal exits like any other command
    that cannot start."""
    try:
        with _locked(_lock_for(cfg), task_id):
            result = restore_task(task_id, archive_prefix, ports, cfg.product_dir)
    except CannotStart as exc:
        raise CannotStart(f"restore: {task_id} refused: task_live ({exc})") from exc
    for step in result.steps:
        print(f"agentic: restore: {task_id}: {step}", flush=True)
    if result.refusal is not None:
        detail = f" ({result.detail})" if result.detail else ""
        raise CannotStart(f"restore: {task_id} refused: {result.refusal}{detail}")
    outcome = {
        "settled": f"settled {result.settled_rows} PM final row(s)",
        "none_owed": "nothing to settle",
        "no_pm_approval": "not settled: no_pm_approval",
        "not_settleable": "not settled: not_settleable",
    }.get(result.settlement or "", "")
    print(f"agentic: restore: {task_id} -> restored from {archive_prefix}: {outcome}", flush=True)


_RESUME_REASON_MAX = 300


def _last_line(path: str) -> str:
    """The last non-empty line of the file at `path`, cut at `_RESUME_REASON_MAX` characters;
    empty when it has none or cannot be read."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:_RESUME_REASON_MAX] if lines else ""


class _LandResume:
    """The resume a landing step that reopened the technical stage spawns: a detached
    `agentic resume --issue N --from-document` child, since the run that delivered ended and
    its thread holds nothing to resume. No `--detach`: `_spawn_child` already detaches, and a
    second level would leave this process holding the pid of a parent that ends at once. The
    `Popen` is kept, so the death of the child is seen (GH-1555). The child runs unbuffered:
    the reason it did not start is read as the last line of its log, and a buffered summary
    on stdout would reach the file after the refusal on stderr."""

    def __init__(self, cfg: Configuration) -> None:
        self._cfg = cfg
        self._executable = _self_executable()
        self._child: subprocess.Popen[bytes] | None = None
        self._log_path = ""

    def spawn(self, number: int) -> int:
        argv = [
            self._executable,
            "resume",
            "--issue",
            str(number),
            "--from-document",
            "--yes",
            "--product-dir",
            str(self._cfg.product_dir),
        ]
        self._log_path = _mint_log_path(self._cfg, _poll_child_label(argv))
        self._child = _spawn_child(argv, self._log_path, {"PYTHONUNBUFFERED": "1"})
        return self._child.pid

    def await_start(self, registry: RunRegistry, product: str, task_id: str) -> ResumeStart:
        """Waits for the `role` entry of the resume just spawned, in this product: the land's
        own entry stays registered through the wait, and no registry lock is held. An exit
        code 0 counts as registered: a resume that only settles can end between two looks."""
        child = self._child
        assert child is not None  # asked only after `spawn` answered a pid
        registered = await_registration(
            registry,
            task_id,
            REGISTER_WAIT_S,
            time.sleep,
            kind="role",
            product=product,
            gone=lambda: child.poll() is not None,
        )
        code = child.poll()
        if registered or code == 0:
            return ResumeStart("registered")
        if code is None:
            return ResumeStart("pending", f"pid {child.pid}, log {self._log_path}")
        return ResumeStart("exited", _last_line(self._log_path) or f"exit code {code}")


async def _land(
    task_id: str,
    cfg: Configuration,
    ports: Ports,
    run_kind: rules.RunKind = "land_model",
    gh_calls: GhCallLog | None = None,
    *,
    turn: Turn = "head",
) -> None:
    """`agentic land --issue N` (GH-239, ADR-0048): the step `landing_step` names for the
    refusal of the task's pull request, recorded under the task's run lock and then
    dispatched. Registered like any run; the kind
    it registers under is the one it was spawned with (`--run-kind`), fixed for its whole life
    and checked by `land` against the step it recomputes. Spends no model money itself and
    opens no span. Whatever the outcome, the `gh` launches of the whole command are drained once
    and exported (`_report_gh_budget`); `gh_calls` is the log, the process one when left out."""
    log = gh_calls if gh_calls is not None else composition.process_call_log()
    try:
        await _land_step(task_id, cfg, ports, run_kind, turn)
    finally:
        _report_gh_budget("land", log)


async def _land_step(
    task_id: str, cfg: Configuration, ports: Ports, run_kind: rules.RunKind, turn: Turn
) -> None:
    lock = _lock_for(cfg)
    registry = _registry_for(cfg)
    resumer = _LandResume(cfg)
    _low_priority(ports)

    with _registered(registry, product_name(ports), task_id, run_kind):
        upstream = ports.workspace.upstream()
        arm = delivery_metrics.arm_label(arm_input(cfg))
        product = product_name(ports)
        try:
            # In a worker thread: the diagnoser runs a role, and `asyncio.run` cannot nest in
            # this loop. The context (the trace) travels with it.
            result = await asyncio.to_thread(
                land,
                task_id,
                cfg,
                ports,
                lock,
                upstream,
                _upstream_eval_set(ports, upstream),
                lambda line: print(line, flush=True),
                resume=resumer.spawn,
                launcher=SpawnLauncher(cfg),
                argv0=_self_executable(),
                role_span=lambda role: telemetry.role_span(role.name, role.slug, product, arm=arm),
                run_kind=run_kind,
                await_resume=partial(resumer.await_start, registry, product),
                turn=turn,
            )
        except LockHeld as exc:
            raise CannotStart(f"{exc}: {LOCK_SCOPE}") from exc
    suffix = f": {result.reason}" if result.reason else ""
    print(f"agentic: land: {task_id} -> {result.kind}{suffix}", flush=True)


async def _close(
    task_id: str,
    cfg: Configuration,
    ports: Ports,
    label_timeline: LabelTimeline | None = None,
) -> None:
    """`agentic close --issue N`: the human's verdict on a task's pull request, read
    through `gh` and recorded once. Runs no role and opens no span (`preflight` never
    runs here either); the refusal it still checks before touching a document is the
    product's own name (`ports.stack.product()`) -- a call kept for its refusal alone
    (Tech Lead plan, subtask `close-verdict`: no sample carries the product name any
    more, so the value itself goes unused).

    A thin wrapper over `_close_document` (Tech Lead plan, subtask `close-all`): the
    same `FilesystemRunLock` as `run`/`resume`, through `_locked`, covers the whole of
    read -> write, and every non-`"closed"` status becomes `CannotStart` with
    that status's own message, byte-for-byte what this function raised inline before
    the body moved -- the existing assertions in `tests/test_cli.py` that pin them are
    the proof."""
    try:
        ports.stack.product()
    except (ValueError, OSError) as exc:
        raise CannotStart(str(exc)) from exc
    lock = _lock_for(cfg)
    with _locked(lock, task_id):
        result = _close_document(task_id, cfg, ports, label_timeline=label_timeline)
    if result.status == "backfilled":
        print(f"agentic: {result.message}")
        print(f"doc:                 {result.path}")
        print("agentic: document written, not committed")
        return
    if result.status != "closed":
        raise CannotStart(result.message)
    print(f"outcome:             {result.outcome}")
    print(f"human_commits:       {result.human_commits}")
    print(f"human_lines_changed: {result.human_lines_changed}")
    print(f"time_to_merge:       {result.time_to_merge}")
    print(f"doc:                 {result.path}")
    print("agentic: document written, not committed")


async def _close_all(
    cfg: Configuration, ports: Ports, label_timeline: LabelTimeline | None = None
) -> None:
    """`agentic close --all [--product-dir PATH]`: sweeps every task document with a
    `pull_request` and no `closed_at` -- exactly `_refuse_open_pull_request`'s own
    reading of "not yet closed", so the two commands agree -- and closes each one
    through the same `_close_document` `--issue` uses (Tech Lead plan, subtask
    `close-all`). Idempotent: a document `_close_document` already closed is never
    selected, so rerunning it finds nothing left to do.

    The sweep runs unconditionally (Tech Lead plan, subtask `close-verdict`): no sample
    backs the verdict any more, so the capability predicate that used to refuse the
    whole sweep before touching a document (`telemetry.metrics_configured`, GH-119) has
    no subject left to guard, and a predicate that always returns true is a dead gate.
    A machine with no `OTEL_EXPORTER_OTLP_ENDPOINT` can now close, which is strictly
    more capable. Each task still takes its own lock, one at a time, the way `_close`
    already does -- never the `"eval"` lock, which would block an evaluation run for the
    duration of this sweep.

    The stop-on-first-failure structure survives with its trigger changed from a false
    flush to a `gh` failure: `_close_document`'s own `"tracker_error"` status, raised
    when the pull request cannot be read at all. A task after the stopped one is never
    even asked `gh` about, so it prints as not attempted, never as a claim about a pull
    request state this sweep stopped reading. Non-zero exit only when not one document
    in the corpus could be read at all; a corpus with nothing left to close, or a sweep
    that stopped partway, both exit zero with what happened printed.

    One line per document, the five kinds the plan names: `closed`, `still open`
    (`gh` says so), `already closed` (nothing to do -- a previous `close --issue N` or
    sweep got there first), `no pull request` (nothing to do -- the task has none yet)
    and `locked, skipped` (another process holds this task right now). The last two
    read off the document alone, the same fact `_refuse_open_pull_request` already
    reads, so no `gh` call is spent on a document this sweep would not select anyway."""
    try:
        ports.stack.product()
    except (ValueError, OSError) as exc:
        raise CannotStart(str(exc)) from exc
    lock = _lock_for(cfg)
    task_ids = ports.documents.ids()
    readable = 0
    closed: list[str] = []
    backfilled: list[str] = []
    remaining: list[str] = []
    stopped = False
    for task_id in task_ids:
        try:
            raw = ports.documents.load(task_id)
        except (ValueError, OSError) as exc:
            print(f"agentic: {task_id}: could not be read: {exc}")
            continue
        readable += 1
        raw = raw or {}
        number = ports.inbox.issue_of(task_id)
        label = f"{task_id} (issue {number})" if number is not None else task_id
        reference = raw.get("pull_request")
        if not reference:
            print(f"agentic: {label}: no pull request")
            continue
        if raw.get("closed_at") and not stack_signals.needs_merge_commit(raw):
            print(f"agentic: {label}: already closed")
            continue
        if stopped:
            print(f"agentic: {label}: not attempted (sweep stopped on an earlier gh failure)")
            remaining.append(label)
            continue
        refusal = lock.refusal(task_id)
        if refusal is not None:
            print(f"agentic: {label}: locked, skipped ({refusal})")
            remaining.append(label)
            continue
        with _locked(lock, task_id):
            result = _close_document(task_id, cfg, ports, label_timeline=label_timeline)
        if result.status == "closed":
            print(f"agentic: {label}: closed ({result.outcome})")
            closed.append(label)
        elif result.status == "backfilled":
            print(f"agentic: {label}: {result.message.partition(': ')[2]}")
            backfilled.append(label)
        elif result.status == "still_open":
            print(f"agentic: {label}: still open")
            remaining.append(label)
        else:
            print(f"agentic: {label}: {result.message}")
            remaining.append(label)
            if result.status == "tracker_error":
                stopped = True
    if task_ids and readable == 0:
        raise CannotStart("no document could be read")
    for line in close_issues.sweep(ports):  # GH-344: an issue left open after its merge
        print(line)
    print(f"agentic: closed {len(closed)}: {', '.join(closed) or '(none)'}")
    if backfilled:
        print(f"agentic: backfilled {len(backfilled)}: {', '.join(backfilled)}")
    print(f"agentic: remaining {len(remaining)}: {', '.join(remaining) or '(none)'}")


def _landing_commit(product_dir: Path, relative: str) -> str:
    """The commit that brought `relative` to the main line, ADR-0038: the last commit to
    it on `HEAD`'s first-parent chain -- the landing merge in a repo that merges with
    `--no-ff`, the commit itself in a squash or fast-forward one. `HEAD` is passed
    explicitly and the walk is first-parent, never date order. `""` when the path was
    never committed there (a greenfield product's `.agentic/stack.yaml`, or a repo with
    no `BRIEF.md` yet)."""
    result = subprocess.run(
        ["git", "log", "--first-parent", "-1", "--format=%H", "HEAD", "--", relative],
        cwd=product_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip()


def _main_line_positions(product_dir: Path) -> dict[str, int]:
    """`sha -> 0-based position` over `HEAD`'s first-parent chain, oldest first: one
    read per invocation, linear in the length of the main line (ADR-0038). Empty when
    `HEAD` has no commit."""
    result = subprocess.run(
        ["git", "rev-list", "--first-parent", "--reverse", "HEAD"],
        cwd=product_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    return {sha: position for position, sha in enumerate(result.stdout.split())}


def _task_deliveries(ports: Ports, positions: Mapping[str, int]) -> list[tuple[int | None, str]]:
    """Every task document's `(position of its merge commit on the main line,
    delivery_outcome)`, off the product's own `.agentic/tasks/` corpus `ports.documents`
    already is (never the stack review's own `.agentic/stack-reviews/`, which this
    command is about to write to): the plain values `stack_signals.signals`'s own
    `deliveries` argument takes -- the pure module itself takes no port (ADR-0034). A
    document with no `merge_commit`, or one not on the main line, has no position and
    is not counted: the undercount ADR-0038 names."""
    deliveries: list[tuple[int | None, str]] = []
    for task_id in ports.documents.ids():
        raw = ports.documents.load(task_id) or {}
        position = positions.get(str(raw.get("merge_commit") or ""))
        deliveries.append((position, str(raw.get("delivery_outcome") or "")))
    return deliveries


def _stack_review_id() -> str:
    """`stack-<YYYY-MM-DD>` (ADR-0034): a same-day rerun overwrites its own document,
    and the shape is deliberately outside `^GH-(\\d+)$`, so every keyed `Tracker` verb
    -- `comment`, `label`, `pull_request` -- is a no-op against it. Never reused to open
    a pull request: `open_pull_request` is the one verb that does not guard on
    `issue_number` (Tech Lead plan, subtask `verb`)."""
    return f"stack-{datetime.now(UTC).strftime('%Y-%m-%d')}"


def _print_stack_dry_run(signals: stack_signals.Signals) -> None:
    """`--dry-run`'s own report: the anchor, every signal's own text and what the real
    run would open -- no `gh` call, no lock, no file (invariant)."""
    print(f"agentic: anchor: {signals.anchor or '(none, greenfield)'}")
    for line in stack_signals.description(signals).splitlines():
        print(f"agentic: {line}")
    if stack_signals.fired(signals):
        print(
            "agentic: would open: a proposal issue (or a [needs-info] issue, if the "
            "Brief is missing or the interview cannot decide)"
        )
    else:
        print("agentic: no signal fired; would open nothing")


def _open_needs_info_for_missing_brief(
    ports: Ports, review_id: str, signals: stack_signals.Signals
) -> str:
    """The spec's own item 1: no `BRIEF.md`, no decision (ADR-0025) -- a `[needs-info]`
    issue with the system's own template, the same text `no_brief` already prints on
    `run`, and no role runs at all."""
    verdict = (
        "the product has no `BRIEF.md`: a stack review needs it to decide against "
        "(ADR-0025). Write it at the product's root, and commit it:\n\n"
        + knowledge.DEFAULT_BRIEF_TEMPLATE.read_text(encoding="utf-8")
    )
    body = stack_review_texts.body(
        signals.anchor, stack_signals.description(signals), verdict, "", "", ""
    )
    if (refusal := stack_review_texts.body_refusal(body)) is not None:
        raise CannotStart(refusal)
    return ports.tracker.open_issue(f"[needs-info] Stack review {review_id}: no BRIEF.md", body)


def _window_summary(
    documents: Sequence[Mapping[str, Any]],
    playbooks: Mapping[str, Playbook],
    applied: Sequence[Delta],
    gained: int,
) -> tuple[str, list[Delta]]:
    """The summary every 10 reflected tasks (`measurement.playbook_window`), plus the
    retirements it proposes as deltas: the root is the one place that may join the
    process use case to the measurement window (ADR-0010)."""
    comparisons: list[playbook_window.Comparison] = []
    proposals: list[playbook_window.CheckProposal] = []
    retirements: list[Delta] = []
    for slug in sorted(playbooks):
        found = playbook_window.compare(documents, playbooks[slug])
        comparisons += found
        proposals += playbook_window.check_proposals(found, playbooks[slug])
        retirements += [
            Delta("retire", slug, item_id=item_id)
            for comparison in found
            if comparison.conclusive
            for item_id in comparison.retire
        ]
    text = playbook_window.summary_markdown(
        comparisons, proposals, [*applied, *retirements], items_gained=gained
    )
    return text, retirements


async def _reflect(
    cfg: Configuration,
    ports: Ports,
    task_id: str | None,
    since: str | None,
    run_lock: RunLock | None = None,
    system: reflect_run.SystemRepo | None = None,
    record: ReflectionRecord | None = None,
) -> None:
    """`agentic reflect --product-dir D [--issue N | --all] [--since YYYY-MM-DD]` (ADR-0043):
    the reflector over the closed tasks no earlier run reflected on, at most
    `reflect_max_tasks_per_run` of them, delivered as candidate playbook deltas on
    `agentic/playbook`. Under the run lock keyed `playbook`, so two invocations (the
    poller's and a person's) never reflect on the same task twice. It runs no task and
    writes to none: a reflection that fails is recorded in `reflected.yaml`, never raised
    into a task. Inside the lock, the failure notice (`reflect_notice`) counts the runs that
    fail in a row and keeps one issue in the product's tracker."""
    if ports.workspace.repository_at(cfg.product_dir) is None:
        raise CannotStart(f"{cfg.product_dir} is not a git repository, or git is not installed")
    lock = run_lock if run_lock is not None else _lock_for(cfg)
    streaks = record if record is not None else _reflection_record_for(cfg)
    product = reaping.product_key(str(cfg.product_dir.resolve()))

    async def run() -> reflect_run.Outcome:
        return await reflect_run.reflect(
            cfg,
            ports,
            now=_now_iso(),
            summarise=_window_summary,
            since=since,
            task_id=task_id,
            system=system
            if system is not None
            else composition.system_repo(
                composition.write_access(cfg, None, NullStopFlag()),
                composition.process_call_log(),
            ),
        )

    try:
        with _locked(lock, reflect_run.TASK_ID):
            outcome = await with_failure_notice(
                run(), streaks, ports.inbox, ports.tracker, product, _now_iso()
            )
    except (ValueError, GitError, OSError) as exc:
        raise CannotStart(f"reflect: {exc}") from exc
    print(f"reflected {outcome.reflected}, {outcome.left} left for the next run")
    if outcome.url:
        print(f"candidate:  {outcome.url}")


async def _stack_review(
    cfg: Configuration, ports: Ports, reason: str | None, dry_run: bool
) -> None:
    """`agentic stack review [--reason TEXT] [--dry-run]`: the Tech Lead in proactive
    mode over the product, with no task behind it at all (ADR-0034) -- no PjM, no issue
    it came from, no branch. Composes its own gate here instead of a flag on
    `preflight` (`preflight.py` stays byte-identical): `refuse_its_own_checkout` and
    the free per-role prompt render always; `declared_stack`/`ports.stack.product()`
    only when `.agentic/stack.yaml` is already declared at HEAD, since its absence is
    the one fact this verb exists to change and `preflight` would otherwise refuse on
    it (`knowledge_stack.NotDeclared` is the one exception this gate swallows; any
    other failure of a declared stack still propagates).

    Two refusals of the verb's own, both before anything is spent: `product_dir` not a
    git repository, or git not installed (`repository_at` answers the same `None` for
    both, so both halves are named), and an already-open proposal this path opened
    before (`Inbox.open_issues` + `domain.stack_review.open_proposal`), which refuses
    with that issue's URL and prints the anchor so a stale one reads as stale.
    `--dry-run` returns before either the `gh` read or the lock: it reports the
    signals, the anchor and what would be opened, and spends nothing."""
    if ports.workspace.repository_at(cfg.product_dir) is None:
        raise CannotStart(f"{cfg.product_dir} is not a git repository, or git is not installed")
    refuse_its_own_checkout(cfg, ports)
    vocabulary = ports.flags.load()
    for role in ROLES:
        load_prompt(role, cfg, ports, vocabulary, **PLACEHOLDERS)
    try:
        declared_stack(ports)
        ports.stack.product()
    except knowledge_stack.NotDeclared:
        pass

    positions = _main_line_positions(cfg.product_dir)
    anchor = _landing_commit(cfg.product_dir, str(knowledge_stack.OVERLAY))
    brief = _landing_commit(cfg.product_dir, "BRIEF.md")
    signals = stack_signals.signals(
        anchor=anchor,
        anchor_pos=positions.get(anchor),
        brief_pos=positions.get(brief),
        deliveries=_task_deliveries(ports, positions),
        reason=reason or "",
    )
    if dry_run:
        _print_stack_dry_run(signals)
        return

    open_issues = ports.inbox.open_issues()
    if (existing := stack_review_texts.open_proposal(open_issues)) is not None:
        raise CannotStart(
            f"a stack review proposal is already open: {existing} (anchor "
            f"{signals.anchor or '(none)'}); close it before this path opens another"
        )

    review_id = _stack_review_id()
    lock = _lock_for(cfg)
    if ports.knowledge.brief() is None:
        with _locked(lock, review_id):
            url = _open_needs_info_for_missing_brief(ports, review_id, signals)
        print(f"agentic: opened {url}")
        return
    if not stack_signals.fired(signals):
        for line in stack_signals.description(signals).splitlines():
            print(f"agentic: {line}")
        print("agentic: no signal fired; nothing to review")
        return

    stack_ports = replace(
        ports, documents=FilesystemTaskDocuments(cfg.product_dir, subdir=STACK_REVIEWS_SUBDIR)
    )
    description = stack_signals.description(signals)
    with _locked(lock, review_id):
        # A stack review's synthetic `TaskState` is capped by the flat ceiling, 250,
        # like any task (`rules.task_cap` through `run_role`; ADR-0004, 2026-10-05
        # addendum).
        result = await run_stack_review(review_id, description, signals.anchor, cfg, stack_ports)
    print(f"id:         {review_id}")
    print(f"needs_info: {result.needs_info}")
    print(f"issue:      {result.issue_url}")
    print(f"doc:        {result.document}")


def _now_iso() -> str:
    """ISO-8601 UTC, millisecond precision -- the same shape `closed_at`'s neighbours in
    the frontmatter already use (`run_role._now_iso`, not importable across layers from
    a driving adapter, so this is its own copy of the same one-liner)."""
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _spawn_eval_child(argv: list[str], env_overlay: dict[str, str]) -> subprocess.Popen[bytes]:
    """The default `EvalSpawn`: an `agentic run` child the driver waits for itself, never
    `start_new_session` and never `_spawn_detached` (the driver, not a session, owns it).
    `AGENTIC_LOG_FILE` is dropped from the child's environment: `_spawn_detached` sets it on
    a detached eval driver's own process, and `Configuration` treats it as a per-field
    override, so without the drop every child would log into the driver's own log file
    instead of minting its own."""
    env = {**os.environ, **env_overlay}
    env.pop(ENV_PREFIX + "LOG_FILE", None)
    return subprocess.Popen(argv, env=env)


async def _eval_run(
    cfg: Configuration,
    ports: Ports,
    set_path: str | None,
    experiment_id: str | None,
    budget: float,
    yes: bool,
    dry_run: bool,
    run_lock: RunLock | None = None,
    log_file: str | None = None,
    detach: bool = False,
    child_argv: list[str] | None = None,
    spawn: Spawner | None = None,
    registry: RunRegistry | None = None,
    roots: EvalRoots | None = None,
    eval_spawn: EvalSpawn | None = None,
) -> None:
    """`agentic eval run [--experiment ID]`: the driver (`eval_commands._eval_run`, GH-470)
    with its real collaborators -- the machine registry, the product's git roots and a
    waited `agentic run` child -- and the `"eval"` lock, keyed on the fixed string, one
    driver per product repo. `--dry-run` never acquires anything."""
    lock = run_lock if run_lock is not None else _lock_for(cfg)
    await eval_commands._eval_run(
        cfg,
        ports,
        registry if registry is not None else _registry_for(cfg),
        roots if roots is not None else GitEvalRoots(cfg.product_dir),
        eval_spawn or _spawn_eval_child,
        sys.argv[0],
        set_path,
        experiment_id,
        budget,
        yes,
        dry_run,
        locked=lambda: _locked(lock, "eval"),
        detach=(lambda: _detach(lock, "eval", child_argv or [], log_file or "", spawn))
        if detach
        else None,
    )


# Consecutive documents whose Langfuse write failed before the backfill stops: past it the
# instance is down, not the document, and every further line would be one more bounded wait.
BACKFILL_TRANSPORT_FAILURES = 3


class _Backfilled(NamedTuple):
    """What `_backfill_one` decided for one document. `stage_row` is last and never `None`."""

    outcome: str
    identity: task_scores.Identity | None
    scores: list[task_scores.Score]
    moment: task_scores.TaskTime | None
    dimensions: task_scores.Dimensions | None
    stage_row: stage_report.StageRow


def _backfill_one(
    product: str, task_id: str, document: Mapping[str, Any], items: Mapping[int, ListedIssue]
) -> _Backfilled:
    """The outcome of one document and, when it has scores, what to write: `("scored" |
    "partial:<names>" | "skipped:<reason>", identity, scores, task time, dimensions, stage
    row)`. The same `task_time`, `identity`, `dimensions` and `task_scores` the live path
    calls. A document the listing has no usable item for is `Unread("gh_failed")`, never
    unknown."""
    if not (task_scores.scoreable(document) or document.get("closed_at")):
        unread = stage_report.StageRow(task_id, stage_report.Unread("not_finished"), None)
        return _Backfilled("skipped:not_finished", None, [], None, None, unread)
    reference = document.get("pull_request")
    times = times_for(items, task_id, str(reference) if reference else None)
    failed = isinstance(times, Missing)
    created = None if isinstance(times, Missing) else times.issue_created_at
    pr_created = None if isinstance(times, Missing) else times.pr_created_at
    pr_merged = None if isinstance(times, Missing) else times.pr_merged_at
    moment = task_scores.task_time(document, pr_created, created)
    if moment is None:
        unread = stage_report.StageRow(task_id, stage_report.Unread("no_time"), None)
        return _Backfilled("skipped:no_time", None, [], None, None, unread)
    ids = task_scores.identity(product, task_id, moment.start)
    scores = task_scores.task_scores(
        document,
        task_time=moment,
        pr_merged_at=pr_merged,
        issue_created_at=created,
        pr_created_at=pr_created,
        identity=ids,
    )
    omitted: list[str] = []
    if failed:
        if "cycle_h" not in {score.name for score in scores}:
            omitted.append("cycle_h")
        if task_scores.task_time(document, None, None) is None:
            omitted.append("time")
    outcome = f"partial:{','.join(omitted)}" if omitted else "scored"
    row = (
        stage_report.StageRow(task_id, stage_report.Unread("gh_failed"), None)
        if failed
        else task_scores.stage_row(
            task_id,
            document,
            issue_created_at=created,
            pr_created_at=pr_created,
            pr_merged_at=pr_merged,
        )
    )
    return _Backfilled(outcome, ids, scores, moment, task_scores.dimensions(document), row)


def _needs_github(loaded: Sequence[tuple[str, Mapping[str, Any] | None]]) -> bool:
    """Whether a finished document has a `GH-N` id or a pull request to look up."""
    return any(
        document is not None
        and (task_scores.scoreable(document) or document.get("closed_at"))
        and (issue_number(task_id) is not None or document.get("pull_request"))
        for task_id, document in loaded
    )


RETIRE_TIMEOUT = "skipped:retire_timeout"
"""The outcome of a document whose merge-dated scores could not be retired in time: nothing of
it is written, it counts as partial and the exit is 1."""


def _retire_merge_dated(scorer: LangfuseScores, scores: Sequence[task_scores.Score]) -> bool:
    """Deletes the merge-dated scores of a document before the backfill writes them again
    (GH-819): Langfuse keeps the first timestamp of an id, so a score first written at the
    task's end would stay on that day. `True` when there was nothing to retire or all are gone."""
    ids = [score.id for score in scores if task_scores.merge_dated(score.name)]
    return scorer.retire(ids) if ids else True


def _needed_by(loaded: Sequence[tuple[str, Mapping[str, Any] | None]]) -> frozenset[int]:
    """The issue and pull request numbers the finished documents look up in the listing."""
    return needed_numbers(
        (task_id, str(document["pull_request"]) if document.get("pull_request") else None)
        for task_id, document in loaded
        if document is not None and (task_scores.scoreable(document) or document.get("closed_at"))
    )


def _stop_line(stopped: Stopped, cached: bool) -> str:
    """The line a stopped read prints; with a read cache it also says what the next run keeps."""
    line = f"agentic: stopped reading GitHub: {stopped.cause}; "
    if not cached:
        return line + "rerun later"
    if stopped.cause == "refused":
        return line + f"rerun later; {stopped.cached} pages cached"
    return line + f"{stopped.cached} pages cached, the next run resumes"


async def _scores_backfill(cfg: Configuration, ports: Ports, dry_run: bool) -> None:
    """`agentic scores backfill [--product-dir PATH] [--dry-run]` (GH-273): every finished
    task document of the product (`ready_for_review`, `discarded` or closed) is scored on
    its own carrier trace, read-only over the documents. Ids are derived, so a rerun sends
    the same ones and fills gaps without duplicating (ADR-0037, addendum). Langfuse keeps the
    first timestamp of an id, so the merge-dated scores of a document are retired (deleted,
    then awaited) before they are written again at the merge; a retire that runs out of time
    prints `skipped:retire_timeout`, writes nothing of that document, counts as partial.
    One line per
    document, then a count by outcome; exit 1 when any document was partial or failed.
    After `BACKFILL_TRANSPORT_FAILURES` consecutive failed writes it stops and says so.
    `--dry-run` reads everything (`gh` included) and writes nothing to Langfuse. GitHub is
    read once, as one paginated listing and only when a finished document needs it, the core
    quota read before each page; a quota at or under the reserve, an unreadable quota or an
    unreadable page (CAUSE: `reserve`, `quota_unreadable`, `rate_limited`, `timed_out`,
    `unreachable`, `transient`, `refused`) stops the run before any line or score:
    `agentic: stopped reading GitHub: CAUSE; rerun later`, exit 75 (1 when the cause is
    `refused`). The cost line `agentic: github reads for PRODUCT: N calls (P core points),
    core remaining R` follows the stop line and otherwise precedes the summary line. With a read
    cache (GH-803) the pages read are kept per repository: the stop line ends `K pages cached,
    the next run resumes` (`refused`: `rerun later; K pages cached`) and the cost line `, C pages
    from cache`."""
    try:
        product = ports.stack.product()
    except (ValueError, OSError) as exc:
        raise CannotStart(str(exc)) from exc
    scorer: LangfuseScores | None = composition.task_scorer(product)
    if scorer is None and not dry_run:
        raise CannotStart(
            "no Langfuse configured: set AGENTIC_LANGFUSE_HOST, AGENTIC_LANGFUSE_PUBLIC_KEY "
            "and AGENTIC_LANGFUSE_SECRET_KEY, or pass --dry-run"
        )
    loaded: list[tuple[str, Mapping[str, Any] | None]] = []
    for task_id in ports.documents.ids():
        try:
            loaded.append((task_id, ports.documents.load(task_id)))
        except (ValueError, OSError):
            loaded.append((task_id, None))
    items: dict[int, ListedIssue] = {}
    reads: tuple[Spend, int | None] = (NO_READS, None)
    from_cache: int | None = None
    if _needs_github(loaded):
        listing_port, cache = composition.backfill_listing(cfg.product_dir)
        cached = not isinstance(cache, NoCache)
        listing = read_listing(
            listing_port, cache, composition.backfill_clock(), _needed_by(loaded)
        )
        reads = (listing.spend, listing.remaining)
        if isinstance(listing, Stopped):
            print(_stop_line(listing, cached))
            print(cost_line(product, reads[0].calls, reads[0].points, reads[1]))
            sys.exit(1 if listing.cause == "refused" else 75)
        items = listing.items
        from_cache = listing.from_cache if cached else None
    counts: dict[str, int] = {}
    rows: list[stage_report.StageRow] = []
    consecutive_failures = 0
    for task_id, document in loaded:
        if document is None:
            outcome, ids, scores, moment, dims = "skipped:unreadable", None, [], None, None
            row = stage_report.StageRow(task_id, stage_report.Unread("unreadable"), None)
        else:
            outcome, ids, scores, moment, dims, row = _backfill_one(
                product, task_id, document, items
            )
        rows.append(row)
        if (
            ids is not None
            and not dry_run
            and scorer is not None
            and document is not None
            and moment is not None
            and dims is not None
        ):
            retired = _retire_merge_dated(scorer, scores)
            if not retired:
                outcome = RETIRE_TIMEOUT
            elif scorer.write(product, task_id, document, scores, moment, dims):
                consecutive_failures = 0
            else:
                outcome = "failed"
                consecutive_failures += 1
        print(f"agentic: {task_id}: {outcome}")
        key = "partial" if outcome.startswith("partial") or outcome == RETIRE_TIMEOUT else outcome
        counts[key] = counts.get(key, 0) + 1
        if consecutive_failures >= BACKFILL_TRANSPORT_FAILURES:
            print(f"agentic: stopped after {consecutive_failures} consecutive failed writes")
            break
    for line in stage_report.stage_lines(rows):
        print(line)
    spent_line = cost_line(product, reads[0].calls, reads[0].points, reads[1])
    print(spent_line if from_cache is None else f"{spent_line}, {from_cache} pages from cache")
    scored, partial, failed = (counts.pop(k, 0) for k in ("scored", "partial", "failed"))
    skipped = ", ".join(f"{name} {n}" for name, n in sorted(counts.items()))
    print(f"scored {scored}, partial {partial}, {skipped + ', ' if skipped else ''}failed {failed}")
    if partial or failed:
        sys.exit(1)


async def _dashboards_apply(ports: Ports, dry_run: bool, verify: bool) -> None:
    """`agentic dashboards apply [--product-dir PATH] [--dry-run] [--verify]` (GH-274,
    ADR-0051): the one dashboard, the same from either product's directory, written
    into Langfuse's Postgres and read back. One line per create, update and delete, then a
    count. `--verify` adds
    `<dashboard>/<widget>: <n> rows` per widget. Exit 1 on a read-back mismatch or a widget
    that reads nothing; exit 2 before touching anything when a variable is missing or the
    tables are not the recorded ones. The adapters (and `psycopg`) load here and nowhere
    else, through the composition root."""
    missing = composition.missing_dashboard_variables(verify=verify)
    if missing:
        raise CannotStart(f"no Langfuse database configured: set {', '.join(missing)}")
    store = composition.dashboard_store()
    if store is None:
        raise CannotStart("no Langfuse database configured")
    try:
        data = composition.widget_data(store.project_id()) if verify else None
        report = dashboards_app.apply_dashboards(store, dry_run=dry_run, data=data)
    except (
        dashboards_app.ColumnDrift,
        dashboards_app.UnknownProject,
        dashboards_app.StoreUnavailable,
        OSError,  # ClickHouse unreachable: urllib's errors are OSErrors
    ) as exc:
        raise CannotStart(str(exc)) from exc
    changes = report.changes
    for verb, rows in (("update", changes.upserts), ("delete", changes.deletes)):
        for row in rows:
            what = "create" if verb == "update" and row.id in report.created else verb
            print(f"agentic: dashboards: {what} {row.name} ({row.id})")
    updated = len(changes.upserts) - len(report.created)
    print(
        f"{'would ' if dry_run else ''}created {len(report.created)}, updated {updated}, "
        f"deleted {len(changes.deletes)}, unchanged {len(changes.unchanged)}"
    )
    for dashboard, widget, rows_read in report.counts:
        print(f"{dashboard}/{widget}: {rows_read} rows")
    for problem in report.problems:
        print(f"agentic: dashboards: {problem}", file=sys.stderr)
    if not report.ok:
        sys.exit(1)


async def _eval_compare(
    cfg: Configuration,
    ports: Ports,
    frm: str | None,
    to: str | None,
    system_repo: str | None,
    experiment: str | None = None,
) -> None:
    """`agentic eval compare <from> <to>`: the comparison itself is
    `eval_commands._eval_compare`; this wrapper owns the one thing that needs git, which
    checkout resolves a document's `system_commit` into a baseline tag (`--system-repo`,
    else the pinned stage0 checkout). Looked up through `telemetry` at call time, so a
    test patching it still takes effect."""
    repo = Path(system_repo) if system_repo else telemetry.REPO

    def resolve(sha: str | None) -> str:
        return telemetry.resolve_baseline(sha, repo)

    if experiment is not None:
        await eval_commands._eval_compare_experiment(cfg, ports, experiment, resolve)
        return
    assert frm is not None and to is not None  # main() refused anything else
    await eval_commands._eval_compare(cfg, ports, frm, to, resolve)


def _task_documents(cfg: Configuration) -> list[TaskState]:
    """The product's task documents, each with its `id` from the file name, in file order.
    A document that cannot be read is counted and named in one line, and left out."""
    tasks_dir = cfg.product_dir / task_document.TASKS_SUBDIR
    documents: list[TaskState] = []
    unreadable = 0
    for path in sorted(tasks_dir.glob("*.md")) if tasks_dir.is_dir() else []:
        try:
            raw = task_document.parse(path.read_text(encoding="utf-8"), path)
        except (ValueError, OSError, yaml.YAMLError):
            unreadable += 1
            continue
        documents.append(cast(TaskState, {"id": path.stem, **raw}))
    if unreadable:
        print(f"agentic: {unreadable} document(s) could not be read; excluded")
    return documents


async def _eval_findings(cfg: Configuration, ports: Ports, since: date, until: date) -> None:
    """`agentic eval findings --since --until`: `findings_report` over the product's task
    documents closed in the window, as Markdown. Reads documents only: no lock, no `gh`, no
    network, and the window is explicit, so the figure does not move with the day it runs."""
    try:
        product = ports.stack.product()
    except (ValueError, OSError) as exc:
        raise CannotStart(str(exc)) from exc
    documents = cast(list[findings_report.FindingsDocument], _task_documents(cfg))
    print(
        findings_report.render(
            findings_report.build(documents, since, until), product, since, until
        )
    )


async def _eval_shadow(cfg: Configuration, ports: Ports) -> None:
    """`agentic eval shadow`: `shadow_report` over every task document with shadow reviews,
    as text. Reads documents only: no lock, no `gh`, no network."""
    print(shadow_report.render(shadow_report.build(_task_documents(cfg))))


async def _invoke(
    app,
    graph_input,
    config: RunnableConfig,
    task: TaskInput,
    ports: Ports,
    cfg: Configuration,
    kind: InvocationKind = "run",
    decision: str | None = None,
    scorer: LangfuseScores | None = None,
    stop: StopCause | None = None,
    gh_calls: GhCallLog | None = None,
) -> TaskState:
    # The state as this invocation entered: `_run`'s fresh `TaskInput` (no prior cost),
    # or `_resume`'s paused state. `finish_invocation` diffs it against the state the
    # invocation leaves with, so a resume reports only what it spent (README.md, 14).
    entering = cast(TaskState, task)
    # The arm's switches win over the environment's, as they do in every node
    # (`graph.configuration_from`): the task span carries the arm the roles run under.
    if assigned := entering.get("assignment"):
        cfg = experiment.with_switches(cfg, assigned["switches"])
    # The live arm of this invocation's own `Configuration` (ADR-0030): `cli.py` is the
    # composition root, so it calls `metrics.arm_label` directly, the same function
    # `composition._arm_for` closes over for the graph's own per-node role spans.
    arm = delivery_metrics.arm_label(arm_input(cfg))
    log = gh_calls if gh_calls is not None else composition.process_call_log()
    try:
        with telemetry.task_span(task["id"], task["title"], product_name(ports), arm=arm) as run:
            try:
                final = await app.ainvoke(graph_input, config=config)
            except stacked_start.StackWait as wait:
                # A branch that could not be started at its recorded head: not a crash, and
                # nothing escalates -- no branch was made, so the next start tries again.
                stacked_start.log_wait(task["id"], wait.parent, wait.cause)
                sys.exit(STACK_WAIT_EXIT)
            except Exception:
                # The one drain of this exit (GH-991): the launches up to the crash.
                calls = log.drain()
                # The run broke outside any use case; the task span still closes with a
                # status, so the trace carries it (`crashed` is telemetry-only, never state).
                # `stop.crashed` is what `_locked` reads to keep the lock marked: only here,
                # never for a raise outside `app.ainvoke`.
                if stop is not None:
                    stop.crashed = True
                crashed = cast(TaskState, {**task, "status": "crashed"})
                run.finish(crashed)
                run.finish_invocation(entering, crashed, kind, decision, calls=calls)
                raise
            calls = log.drain()  # the one drain of this exit: up to the end of the graph run
            run.finish(final)
            run.finish_invocation(entering, final, kind, decision, calls=calls)
        # After the span closed, so the write's wait is never part of the task's trace; a
        # crashed invocation raised above and never gets here.
        _write_scores(scorer, task["id"], ports, finished_only=True)
    finally:
        telemetry.flush()
    return final


def _write_scores(
    scorer: LangfuseScores | None,
    task_id: str,
    ports: Ports,
    *,
    finished_only: bool = False,
    pr_created_at: str | None = None,
    pr_merged_at: str | None = None,
    issue_created_at: str | None = None,
) -> None:
    """Writes the task's scores from its saved document (GH-273, ADR-0037 addendum): a
    side channel, so nothing here changes a result, an exit code or a printed line other
    than its own failure line, and nothing raises out. With no scorer, no document or no
    recorded time, it writes nothing; the time is the task's own, never the moment of
    writing. A failure line names the exception's class, never its message, which a
    transport may fill with what it must not print.

    `finished_only` is the write at the finish of an invocation: only a document that is
    finished (`ready_for_review` or `discarded`) is scored, a paused one leaves nothing."""
    product = product_name(ports)
    scorer = scorer or composition.task_scorer(product)
    if scorer is None:
        return
    try:
        document = ports.documents.load(task_id)
        if document is None or (finished_only and not task_scores.scoreable(document)):
            return
        span = task_scores.task_time(document, pr_created_at, issue_created_at)
        if span is None:
            return
        scores = task_scores.task_scores(
            document,
            task_time=span,
            pr_merged_at=pr_merged_at,
            issue_created_at=issue_created_at,
            pr_created_at=pr_created_at,
            identity=task_scores.identity(product, task_id, span.start),
        )
        scorer.write(product, task_id, document, scores, span, task_scores.dimensions(document))
    except Exception as exc:
        print(f"agentic: scores: {task_id}: not written ({type(exc).__name__})", flush=True)


def _report(final: TaskState, task_id: str, ports: Ports) -> None:
    print(f"\nid:        {task_id}")
    print(f"type:      {final.get('type')}")
    print(f"status:    {final.get('status', 'open')}")
    print(f"roles:     {', '.join(final.get('sections', {}))}")
    print(f"returns:   {final.get('returns', {})}")
    print(f"failures:  {len(final.get('failures', []))}")
    if refusals := delivery_metrics.refusals_by_rule(
        final.get("failures", []), final.get("runs", [])
    ):
        items = (
            f"{rule}={n['refused']} (repaired {n['repaired']})"
            for rule, n in sorted(refusals.items())
        )
        print(f"refusals:  {' '.join(items)}")
    if final.get("escalated"):
        print(f"escalated: {final['escalated']}")
    for question in final.get("questions_for_human", []):
        print(f"question:  {question}")
    if final.get("branch"):
        print(f"branch:    {final['branch']}")
    if final.get("pull_request"):
        print(f"pr:        {final['pull_request']}")
    print(f"cost:      ${final.get('cost_usd', 0):.4f}")
    print(f"doc:       {ports.documents.path_for(task_id)}")
    if final.get("escalated"):
        if (number := ports.inbox.issue_of(task_id)) is not None:
            print(f"resume:    agentic resume --issue {number}")
        sys.exit(1)
