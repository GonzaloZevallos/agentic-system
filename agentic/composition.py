"""Composition root: the one place that knows every module and adapter (ADR-0007,
ADR-0010).

`default_ports` builds the real ports for a configuration. The graph calls it once
per node, because `product_dir` can arrive with the run's `configurable` and not at
import time; the CLI calls it once. `graph` is the wired, uncompiled graph that
`langgraph.json` exports for `langgraph dev`; the CLI compiles it with `checkpointer`,
the SQLite file in the product where a paused task waits (ADR-0003). Tracing comes
from `core.measurement` and is handed to the process adapters here, so
`core.process` never imports it.
"""

from __future__ import annotations

import functools
import os
import re
import sqlite3
import subprocess
import sys
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AbstractContextManager, asynccontextmanager, nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import yaml
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from .core.knowledge.adapters.design_direction_judge import DomainDesignDirectionJudge
from .core.knowledge.adapters.filesystem import FilesystemFlags, FilesystemKnowledge
from .core.knowledge.adapters.git import GitStack
from .core.knowledge.adapters.git.design_direction_reader import GitDesignDirectionReader
from .core.knowledge.adapters.git.spec_reader import GitSpecReader
from .core.knowledge.adapters.spec_validator import DomainSpecValidator
from .core.knowledge.domain.stack import StackUnreadable
from .core.measurement.adapters.filesystem.read_cache import FilesystemReadCache
from .core.measurement.adapters.github.issue_listing import GhIssueListing
from .core.measurement.adapters.langfuse.scores import LangfuseScores
from .core.measurement.adapters.otel import telemetry
from .core.measurement.application.ports import GhRead, IssueListing, NoCache, ReadCache
from .core.measurement.domain import evaluation
from .core.measurement.domain.issue_listing import repo_key
from .core.measurement.domain.metrics import arm_label
from .core.process.adapters.claude_sdk import ClaudeSdkRunner
from .core.process.adapters.evaluation import (
    ClosedInbox,
    EvaluationStack,
    EvaluationTracker,
    EvaluationWorkspace,
)
from .core.process.adapters.filesystem import FilesystemPrompts, FilesystemTaskDocuments
from .core.process.adapters.filesystem.board_sent import FilesystemBoardSent
from .core.process.adapters.filesystem.budget_store import FilesystemBudgetStore
from .core.process.adapters.filesystem.check_ledger import FilesystemCheckLedger
from .core.process.adapters.filesystem.check_results import FilesystemCheckResults
from .core.process.adapters.filesystem.experiment_file import FilesystemExperimentFile
from .core.process.adapters.filesystem.file_inbox import FileInbox, frozen_input_path
from .core.process.adapters.filesystem.free_space import StatvfsFreeSpace
from .core.process.adapters.filesystem.heartbeats import FilesystemHeartbeats
from .core.process.adapters.filesystem.installed_products import SystemdUnitInstalledProducts
from .core.process.adapters.filesystem.issue_cache import FilesystemIssueReadCache
from .core.process.adapters.filesystem.master_health import FilesystemMasterHealth
from .core.process.adapters.filesystem.notified import FilesystemNotified
from .core.process.adapters.filesystem.perf_lock import FilesystemPerfLock
from .core.process.adapters.filesystem.run_limit_store import FilesystemRunLimitStore
from .core.process.adapters.filesystem.scratch import FilesystemScratch
from .core.process.adapters.filesystem.stage0_store import FilesystemStage0Store
from .core.process.adapters.filesystem.stage0_users import ProcStage0Users
from .core.process.adapters.filesystem.write_gate import WRITE_TURN_FILE, FilesystemWriteGate
from .core.process.adapters.git import GitWorkspace
from .core.process.adapters.git.ancestry import GitAncestry
from .core.process.adapters.git.batch_git import GitBatch
from .core.process.adapters.git.master_window import MIRROR, GitMasterWindow
from .core.process.adapters.git.workspace import WORKTREES, GitRepoOrigin
from .core.process.adapters.github import GhInbox, GhLabelTimeline, GhTracker, account
from .core.process.adapters.github.account import AccountBudget, AccountKeys
from .core.process.adapters.github.activity import GhActivity
from .core.process.adapters.github.board import (
    BOARD_WRITE_ATTEMPTS,
    BOARD_WRITE_BACKOFF_S,
    BOARD_WRITE_WAIT_MAX_S,
    GhBoard,
)
from .core.process.adapters.github.board_schema import GhBoardSchema
from .core.process.adapters.github.ci_logs import GhCiLogs
from .core.process.adapters.github.commit_ci import GhCommitCi
from .core.process.adapters.github.format_fix_reads import GhFormatFixReads, GhRepoSlug
from .core.process.adapters.github.gh_call_log import InProcessGhCallLog
from .core.process.adapters.github.rate_limit_watch import GhRateLimitWatch
from .core.process.adapters.github.run import (
    GH_EXEMPT_WAIT_MAX_S,
    GH_RATE_WAIT_MAX_S,
    GhRetry,
    RateLimitLatch,
    Run,
    bounded_run,
    read_rate_limit_document,
    run_gh,
)
from .core.process.adapters.github.tracker import pull_request_number
from .core.process.adapters.langgraph.graph import build_graph
from .core.process.adapters.offline import NoGithub
from .core.process.adapters.shell import (
    NullStopFlag,
    ShellCommands,
    ShellLoadReader,
    ShellReaper,
    ShellSampleApp,
)
from .core.process.adapters.shell.cpu_placement import SystemdCpuPlacement
from .core.process.adapters.shell.perf_runner import PerfShellRunner
from .core.process.adapters.shell.stage0_candidate import ShellStage0Candidate
from .core.process.adapters.smtp import config as smtp_config
from .core.process.adapters.smtp.notifier import SmtpNotifier
from .core.process.application.format_issue import FormatFiling
from .core.process.application.master_health import MASTER_COVER_READ_S
from .core.process.application.ports import (
    BoardSchema,
    FailurePolicy,
    GhCallLog,
    Heartbeats,
    Inbox,
    InstalledProducts,
    LabelTimeline,
    Notified,
    Notifier,
    NotifySettings,
    Ports,
    ProductStack,
    RateLimitWatch,
    RunLimitStore,
    Stage0Store,
    Stage0Users,
    StopFlag,
    utc_now,
)
from .core.process.application.ports import (
    Stage0Escalation as Stage0EscalationPort,
)
from .core.process.application.preflight import (
    refuse_its_own_checkout,
    refuse_scratch_in_a_repository,
)
from .core.process.application.reflect_run import SystemRepo
from .core.process.application.stage0_escalation import Stage0Escalation
from .core.process.application.stage0_failure import SmokeFailurePolicy
from .core.process.application.stage0_prune import make_prune
from .core.process.application.stage0_rotate import Prune
from .core.process.domain import reaping
from .core.process.domain.check_schedule import Limits
from .core.process.domain.ci import CiReport, CiUnreadable
from .core.process.domain.gh_calls import GH_CALL_KINDS, DrainedCalls, GhCaller, GhCallKind
from .core.process.domain.github_access import BudgetObserver, GithubAccess
from .core.process.domain.issue_cache import ISSUE_CACHE_VERSION, IssueCacheEntry
from .core.process.domain.merge_trust import MasterHealth
from .core.process.domain.poller_units import unit_dir
from .core.process.domain.presubmit import ApiBreakLine
from .core.process.domain.stage0_rotation import StackReadCause, Unreadable
from .shared import stage0
from .shared.configuration import (
    STATE_FILE,
    Configuration,
    _default_cache_root,
    arm_input,
    state_file_for,
)
from .shared.environment import own_configuration_unset

if TYPE_CHECKING:
    from .core.measurement.adapters.langfuse.dashboards import PostgresDashboards
    from .core.measurement.adapters.langfuse.widget_data import ClickHouseWidgetData

LANGFUSE_VARIABLES = (
    "AGENTIC_LANGFUSE_HOST",
    "AGENTIC_LANGFUSE_PUBLIC_KEY",
    "AGENTIC_LANGFUSE_SECRET_KEY",
)
DASHBOARD_VARIABLES = (
    "AGENTIC_LANGFUSE_DATABASE_URL",
    "AGENTIC_LANGFUSE_CLICKHOUSE_URL",
    "AGENTIC_LANGFUSE_CLICKHOUSE_USER",
    "AGENTIC_LANGFUSE_CLICKHOUSE_PASSWORD",
)


def task_scorer(product: str) -> LangfuseScores | None:
    """The writer of a finished task's Langfuse scores, or `None` when any of its three
    variables is unset or empty (GH-273, ADR-0037 addendum).

    Read from `os.environ` here and handed to the adapter alone: the key pair is
    deliberately not a `Configuration` field, so it never reaches a role's or a check's
    environment. The `AGENTIC_` prefix is what keeps it out of both
    (`own_configuration_unset`, `without_own_configuration`). The writer is bound to
    `product`, the declared name, and refuses to write any other (GH-283)."""
    host, public_key, secret_key = (os.environ.get(name) for name in LANGFUSE_VARIABLES)
    if not (host and public_key and secret_key):
        return None
    return LangfuseScores(host, public_key, secret_key, product=product)


def missing_dashboard_variables(*, verify: bool) -> list[str]:
    """The `AGENTIC_LANGFUSE_*` variables `agentic dashboards apply` needs and does not
    find: the database URL and the public key, plus the three ClickHouse ones with
    `--verify`."""
    needed = (DASHBOARD_VARIABLES[0], LANGFUSE_VARIABLES[1])
    if verify:
        needed = (*needed, *DASHBOARD_VARIABLES[1:])
    return [name for name in needed if not os.environ.get(name)]


def dashboard_store() -> PostgresDashboards | None:
    """The writer of the Langfuse dashboards (GH-274, ADR-0051), or `None` when the database
    URL or the public key is unset or empty. The adapter is imported here, not at the top:
    `psycopg` is loaded by `agentic dashboards apply` and by nothing else. The credentials are
    read from `os.environ` here and handed to the adapter alone, never `Configuration`
    fields, so they never reach a role's or a check's environment."""
    from .core.measurement.adapters.langfuse.dashboards import PostgresDashboards

    url = os.environ.get(DASHBOARD_VARIABLES[0])
    public_key = os.environ.get(LANGFUSE_VARIABLES[1])
    if not (url and public_key):
        return None
    return PostgresDashboards(url, public_key)


def widget_data(project_id: str) -> ClickHouseWidgetData | None:
    """The counter of what each widget reads, from ClickHouse, for the project the store
    resolved; `None` when the URL, the user or the password is unset or empty."""
    from .core.measurement.adapters.langfuse.widget_data import ClickHouseWidgetData

    url, user, password = (os.environ.get(name) for name in DASHBOARD_VARIABLES[1:])
    if not (url and user and password):
        return None
    return ClickHouseWidgetData(url, user, password, project_id)


# Who may retry a `gh` call (GH-389, ADR-0050 addendum): the process that owns a task.
# "run" is `run`/`resume`, whose retry waits are cut by their stop flag; "exempt" is the
# `merge`/`land` children, which hold a lane the runs exempt from the cap share.
GhWait = Literal["run", "exempt"]
_GH_WAIT_CAPS: dict[GhWait, float] = {"run": GH_RATE_WAIT_MAX_S, "exempt": GH_EXEMPT_WAIT_MAX_S}


def write_access(
    cfg: Configuration,
    gh_retry: GhWait | None,
    stop: StopFlag,
    *,
    budget: BudgetObserver | None = None,
) -> GithubAccess:
    """The one way to GitHub for every writer of a process (GH-1083, ADR-0107): its gate is the
    file `WRITE_TURN_FILE` under `cfg.github_dir`, so the writes of the whole machine are spaced
    through one file, and its wait is capped at 60 s in the `merge`/`land` children and 900 s
    elsewhere. The only place that names the gate's path. `budget` is the observer the access
    hands every `gh api -i` response's headers to (GH-1085); none for a caller that observes
    nothing."""
    gate = FilesystemWriteGate(
        cfg.github_dir / WRITE_TURN_FILE, cap_s=_GH_WAIT_CAPS[gh_retry or "run"], stop=stop
    )
    return GithubAccess(gate=gate, budget=budget)


@functools.cache
def process_call_log() -> GhCallLog:
    """The one `GhCallLog` of this process (GH-990): every `gh` adapter the composition builds
    counts into it. The only place `InProcessGhCallLog` is constructed outside tests."""
    return InProcessGhCallLog()


BUDGET_READ_TIMEOUT_S = 5


class _UncountedGhCalls:
    """The `GhCallLog` the budget read counts into: it counts nothing, so the read of the
    account's budget never shows up in a real log (GH-939). Private: only `budget_read`
    builds it."""

    def record(self, kind: GhCallKind) -> None:
        return None

    def caller(self, c: GhCaller) -> AbstractContextManager[None]:
        return nullcontext()

    def drain(self) -> Mapping[GhCallKind, int]:
        return dict.fromkeys(GH_CALL_KINDS, 0)

    def drain_all(self) -> DrainedCalls:
        return DrainedCalls(totals=self.drain(), by_caller={})


def budget_read(cwd: Path) -> Callable[[], object | None]:
    """The poller's zero-argument read of `gh api rate_limit` (GH-939): bounded at
    `BUDGET_READ_TIMEOUT_S` seconds (plus the drain `bounded_run` allows a killed child) and
    counted in no real `GhCallLog`, so the figure it reads does not include itself. The
    document, or `None` when `gh` failed or printed no JSON."""
    run = functools.partial(bounded_run, timeout_s=BUDGET_READ_TIMEOUT_S)
    return lambda: account.read_rate_limit(run, cwd, calls=_UncountedGhCalls())


def run_limit_directory(cfg: Configuration) -> Path:
    """Where this machine's run limits live, one directory for every product."""
    return cfg.run_registry_dir / "limit"


def run_limit_store(cfg: Configuration) -> RunLimitStore:
    """The run limits of this machine, one store for every product; needs no other port."""
    return FilesystemRunLimitStore(run_limit_directory(cfg))


def default_ports(
    cfg: Configuration,
    stop_flag: StopFlag | None = None,
    *,
    gh_retry: GhWait | None = None,
    calls: GhCallLog | None = None,
    latch: RateLimitLatch | None = None,
    run: Run = bounded_run,
) -> Ports:
    """The ports of a product. `stop_flag` is the one flag `run`/`resume` can mark when a
    signal stops them (GH-355); every other caller leaves it out and gets one that is never
    set, so no other verb can have a command raise `RunStopped`. `gh_retry` is the wait cap
    of the tracker's retry policy; left out, the tracker never retries (the poller, `inbox`,
    `close` and every other verb, ADR-0050). `calls` is where every `gh` adapter counts its
    launches; left out, it is `process_call_log()`, so the ports of every node of a process
    share one log (GH-990). `latch` is the rate-limit latch the product's tracker, inbox and
    board share, and `run` the `gh` runner they use (GH-1157); left out, each keeps its own
    latch and the runner it always had."""
    flag = stop_flag if stop_flag is not None else NullStopFlag()
    ports = _ports(
        cfg,
        flag,
        gh_retry,
        calls=calls if calls is not None else process_call_log(),
        latch=latch,
        run=run,
    )
    # GH-470: the root alone decides that a process is wired as an evaluation.
    if evaluation.is_evaluation_root(cfg.product_dir):
        frozen = frozen_input_path(cfg.product_dir)
        ports = evaluation_ports(ports, FileInbox(frozen) if frozen.is_file() else ClosedInbox())
    # Here and not only in `preflight`, which is the CLI's: `langgraph dev`, Studio and
    # the LangGraph API import the wired graph and never see the CLI, and this is the
    # door all of them share. The refusal is the application's; the root only asks
    # (issue #44).
    refuse_its_own_checkout(cfg, ports)
    refuse_scratch_in_a_repository(cfg, ports)
    return ports


def poll_wiring(
    cfg: Configuration, stop_flag: StopFlag | None = None, *, run: Run = bounded_run
) -> tuple[Ports, RateLimitWatch]:
    """The poller's ports and its rate-limit watch (GH-1157). One latch is shared by the
    product's tracker, inbox and board and by the watch, so the watch's `take` sees a rate
    limit any of them ended on. The watch reads through its own `GhTracker`, a concrete one on
    that latch, never one the ports wrap (`evaluation_ports`, `read_only_ports`): its read is
    `rate_limit`, which never marks. `default_ports` is called once."""
    latch = RateLimitLatch()
    calls = process_call_log()
    ports = default_ports(cfg, stop_flag, calls=calls, latch=latch, run=run)
    # GH-1239: the issue-read cache is the poller's alone; no other wiring sets it.
    ports = replace(ports, issue_cache=_ProductIssueCache(cfg, ports.stack))
    # GH-1344: the master-red flake cover reads the watched branch's logs through a GhCiLogs of
    # its own, with a short wait per read; land, merge and resume keep `None`.
    stack = ports.stack
    ports = replace(
        ports,
        master_ci_logs=GhCiLogs(
            cfg.product_dir,
            ports.tracker.watched_branch_ci,
            declared=lambda: tuple(stack.ci("HEAD")),
            calls=calls,
            timeout_s=MASTER_COVER_READ_S,
        ),
    )
    reader = GhTracker(cfg.product_dir, latch=latch, calls=calls, run=run)
    return ports, GhRateLimitWatch(latch, reader)


def board_schema(cfg: Configuration, *, run: Run = bounded_run) -> BoardSchema:
    """The Project's schema for `agentic board migrate` (GH-1166): the only place that builds
    `GhBoardSchema`. It has the access and the runner of the board `_ports` builds, and
    `poll_wiring` never holds it."""
    project = cfg.board_owner_and_number
    if project is None:
        raise ValueError("AGENTIC_BOARD_PROJECT is not set")
    budget = github_budget_for(cfg.github_budget_dir, cfg.product_dir)
    return GhBoardSchema(
        cfg.product_dir,
        *project,
        run=None if run is bounded_run else run,
        access=write_access(cfg, None, NullStopFlag(), budget=budget),
        calls=process_call_log(),
    )


class _ProductIssueCache:
    """The poller's `IssueReadCache`, at `<registry parent>/issue-cache/<product>.v<N>.json` with
    `N` the `ISSUE_CACHE_VERSION`; an older version's file is left where it is, never read nor
    deleted (GH-1320). The product's name is read from the repository at the first use, in the
    round, not when the ports are wired: a checkout with no stack declaration yet must not fail
    at wiring."""

    def __init__(self, cfg: Configuration, stack: ProductStack) -> None:
        self._cfg = cfg
        self._stack = stack
        self._cache: FilesystemIssueReadCache | None = None

    def _store(self) -> FilesystemIssueReadCache:
        if self._cache is None:
            name = f"{_file_name(self._stack.product())}.v{ISSUE_CACHE_VERSION}.json"
            self._cache = FilesystemIssueReadCache(
                self._cfg.run_registry_dir.parent / "issue-cache" / name
            )
        return self._cache

    def load(self) -> dict[int, IssueCacheEntry]:
        return self._store().load()

    def save(self, entries: Mapping[int, IssueCacheEntry]) -> None:
        self._store().save(entries)


class _ProductMasterHealth:
    """The `MasterHealthStore` of the product, at `<run registry>/master_health/<product>.json`.
    Like `_ProductIssueCache`, the product's name is read from the repository at the first use,
    not when the ports are wired: a checkout with no stack declaration yet must not fail at
    wiring. `store()` is the one `FilesystemMasterHealth` it delegates to."""

    def __init__(self, cfg: Configuration, stack: ProductStack) -> None:
        self._cfg = cfg
        self._stack = stack
        self._store: FilesystemMasterHealth | None = None

    def store(self) -> FilesystemMasterHealth:
        if self._store is None:
            name = f"{_file_name(self._stack.product())}.json"
            self._store = FilesystemMasterHealth(
                self._cfg.run_registry_dir / "master_health" / name
            )
        return self._store

    def load(self) -> MasterHealth | None:
        return self.store().load()

    def save(self, health: MasterHealth) -> None:
        self.store().save(health)


def label_timeline(cfg: Configuration) -> LabelTimeline:
    """The one reader of when a label was last added (GH-599). Built apart from `Ports` and
    handed only to the close and the system merge, the two that record a lead time."""
    return GhLabelTimeline(cfg.product_dir)


def ci_reader(tracker: GhTracker) -> Callable[[str], CiReport | CiUnreadable]:
    """The CI report `GhCiLogs` reads logs for: a pull-request URL goes to `ci_report`, any
    other reference is a branch (the `agentic-ci/<id>` ref `full_checks` publishes, GH-464) and
    goes to `branch_ci`, which `ci_report` would refuse as unreadable."""

    def read(reference: str) -> CiReport | CiUnreadable:
        try:
            pull_request_number(reference)
        except ValueError:
            return tracker.branch_ci(reference)
        return tracker.ci_report(reference)

    return read


def stage0_master_window(
    root: Path,
    remote_url: str,
    product_dir: Path,
    stack_ci: Callable[[str], tuple[str, ...]],
    access: GithubAccess,
    calls: GhCallLog,
    warn: Callable[[str], None] = lambda _line: None,
    classify: Callable[[BaseException], StackReadCause] = lambda _error: "other",
) -> GitMasterWindow:
    """The stage0 rotation's view of master (GH-632, part 2c): a mirror under `root` of
    `remote_url`, each commit's CI read by sha through `gh` run in `product_dir`. Nothing calls it
    until `stage0_rotation` (part 2d, #697) builds it.

    The tracker has no `GhRetry`: one `gh api graphql` call per commit, ten per window, in series,
    no cache and no failed-step lookup. A `gh` that hangs on every call costs up to ten times
    `GH_TIMEOUT_S` (60 s) a window; the cache and a deadline for the whole window are 2d's.
    `remote_url` (the mirror) and the repository `gh` resolves from `product_dir` are assumed to be
    the same one: neither is derived from the other here, 2d checks it."""
    return GitMasterWindow(
        root,
        remote_url,
        ci=GhCommitCi(GhTracker(product_dir, access=access, calls=calls)),
        stack_ci=stack_ci,
        warn=warn,
        classify=classify,
    )


def stack_read_cause(error: BaseException) -> StackReadCause:
    """Why a commit's stack read failed, from the exception's type alone, never its message:
    `StackUnreadable` (and so `NotDeclared`) is `unreadable`, any other `ValueError` is
    `invalid`, anything else is `other`. Here, not in Process, which does not import Knowledge."""
    if isinstance(error, StackUnreadable):
        return "unreadable"
    if isinstance(error, ValueError):
        return "invalid"
    return "other"


_GITHUB_URL = re.compile(r"(https://github\.com/|git@github\.com:)[\w.-]+/[\w.-]+?(\.git)?")


@dataclass(frozen=True)
class Stage0Rotation:
    """Everything `agentic stage0 rotate` hands to `rotate`."""

    store: Stage0Store
    users: Stage0Users
    window: GitMasterWindow
    candidate: ShellStage0Candidate
    failure_policy: FailurePolicy
    escalation: Stage0EscalationPort
    prune: Prune
    products: tuple[Path, ...]
    heartbeats: Heartbeats
    root: Path
    """The resolved root the store and the heartbeats were built with."""


def _origin_of(checkout: Path) -> str | None:
    """The `origin` of `checkout` when it is a GitHub URL, else None. The one place the
    rotation learns a URL: the mirror, every clone and `gh` all use it."""
    try:
        done = subprocess.run(
            ["git", "config", "--get", "remote.origin.url"],
            cwd=checkout,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    url = done.stdout.strip()
    return url if done.returncode == 0 and _GITHUB_URL.fullmatch(url) else None


def stage0_sha8() -> str:
    """The first 8 hex characters of the commit the stage0 checkout is at, or `unknown` when
    git cannot say. Never `+dirty` and never the product's: it names the system that is reading."""
    try:
        done = subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=stage0.CHECKOUT,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    sha = done.stdout.strip()
    return sha[:8] if done.returncode == 0 and re.fullmatch(r"[0-9a-f]{40,64}", sha) else "unknown"


def stack_warn() -> Callable[[str], None]:
    """The `warn` of every `GitStack` this composition builds: the line to stderr, with the
    short sha of the running stage0 read once, here, so the reader says who ignored the key."""
    sha = stage0_sha8()

    def warn(line: str) -> None:
        print(f"{line} (stage0 {sha})", file=sys.stderr)

    return warn


def stage0_rotation(
    root: Path, environ: Mapping[str, str], products: InstalledProducts | None = None
) -> Stage0Rotation | Unreadable:
    """The pieces of one rotation over `root` (GH-632, part 2d), or `Unreadable` when the
    origin of the stage0 checkout is not a GitHub URL or the installed products cannot be read
    (GH-726): both checked before anything is built. The one place that reads `products`, once
    per rotation, so the candidate, rerun and control smokes use the same tuple. With `None`
    they come from the user's `agentic-poll*.service` units under `unit_dir(environ)`."""
    origin = _origin_of(stage0.CHECKOUT)
    if origin is None:
        return Unreadable()
    if products is None:
        units = unit_dir(environ)
        if isinstance(units, Unreadable):
            return Unreadable()
        products = SystemdUnitInstalledProducts(units)
    installed = products.read()
    if isinstance(installed, Unreadable):
        return Unreadable()
    # The rotation has no product: the configuration is read only for the scratch directory.
    cfg = Configuration.from_sources({"product_dir": str(stage0.CHECKOUT)}, environ)
    root = root.resolve()
    store = FilesystemStage0Store(root)
    warn = stack_warn()
    stack = GitStack(root / MIRROR, warn)
    access = write_access(cfg, None, NullStopFlag())
    calls = process_call_log()
    window = stage0_master_window(
        root, origin, stage0.CHECKOUT, stack.ci, access, calls, warn, stack_read_cause
    )
    scratch = FilesystemScratch(cfg.scratch_dir, "stage0", stage0.CHECKOUT)
    candidate = ShellStage0Candidate(root, scratch, installed, origin, out=print)
    repo = system_repo(access, calls)
    return Stage0Rotation(
        store=store,
        users=ProcStage0Users(root),
        window=window,
        candidate=candidate,
        failure_policy=SmokeFailurePolicy(store, candidate),
        escalation=Stage0Escalation(repo.tracker, repo.inbox, store, print),
        prune=make_prune(root),
        products=installed,
        heartbeats=FilesystemHeartbeats(root),
        root=root,
    )


def offline_ports(cfg: Configuration) -> Ports:
    """The ports `agentic stage0 smoke` runs over (GH-1152): the ones `poll` is built with, but
    the tracker, the inbox and the board raise on any use, so nothing in the smoke can reach
    GitHub. Everything else (the stack, the prompts, the workspace) is the product's own."""
    return replace(
        default_ports(cfg),
        tracker=NoGithub("tracker"),
        inbox=NoGithub("inbox"),
        board=NoGithub("board"),
        # GH-1058: a smoke sends no mail and reads no activity, whatever the environment says.
        notifier=None,
        notified=None,
        activity=None,
        origin=None,
        notify_settings=None,
    )


def evaluation_ports(ports: Ports, inbox: Inbox) -> Ports:
    """`ports` as an evaluation root runs them (GH-470): the tracker and the workspace lose
    what writes, the stack declares no `ci:`, the task comes from the frozen entry and the
    Project board is not mirrored. The one place that wraps; no use case asks."""
    return replace(
        ports,
        tracker=EvaluationTracker(ports.tracker),
        workspace=EvaluationWorkspace(ports.workspace),
        stack=EvaluationStack(ports.stack),
        inbox=inbox,
        board=None,
        board_sent=None,
        format_filing=None,
        format_fixes=None,
        # GH-1056, GH-1058: an evaluation sends no mail and reads no activity.
        notifier=None,
        notified=None,
        activity=None,
        origin=None,
        notify_settings=None,
    )


def bind_task(ports: Ports, task_key: str) -> Ports:
    """`ports` with the checks and setup it runs filed under `task_key`'s scratch directory
    (`<scratch_dir>/<product key>/<task>/`, GH-391, GH-397) instead of `_untasked`: the one
    place that says which task a check belongs to, called by whoever knows the root task -- the
    graph per node (its thread id) and the CLI's verbs that run checks. Ports whose commands
    are not the shell's own (a double) come back unchanged."""
    if not isinstance(ports.commands, ShellCommands):
        return ports
    return replace(ports, commands=ports.commands.for_task(task_key))


def perf_runner(cfg: Configuration, ports: Ports) -> PerfShellRunner:
    """`agentic perf`'s runner (GH-318): its processes carry the product's own key, so the
    reaper the ports hold finds them. The verb has no run to stop, so its flag never sets."""
    return PerfShellRunner(
        reaping.product_key(str(cfg.product_dir.resolve())), ports.reaper, NullStopFlag()
    )


def perf_lock(cfg: Configuration) -> FilesystemPerfLock:
    return FilesystemPerfLock(cfg.perf_lock_path, NullStopFlag())


def system_repo(access: GithubAccess, calls: GhCallLog) -> SystemRepo:
    """The system's own repo, for the one thing the `reflect` verb writes there: an issue
    with `needs-triage` for a lesson about the system (ADR-0056, ADR-0002). The stage0
    checkout `gh` resolves the repo from is `telemetry.REPO`, never the product's."""
    return SystemRepo(
        GhTracker(telemetry.REPO, access=access, calls=calls),
        GhInbox(telemetry.REPO, calls=calls),
    )


def _aware_now() -> datetime:
    return datetime.now(UTC)


# One budget per budget directory and per process (GH-1085): every node's access and `Ports`
# share it, so there is one store handle and one account-key memo for the process.
_GITHUB_BUDGETS: dict[Path, AccountBudget] = {}


def github_budget_for(budget_dir: Path, cwd: Path) -> AccountBudget:
    """The process's `AccountBudget` over `budget_dir`, built on the first call and returned
    as it is on every later one."""
    found = _GITHUB_BUDGETS.get(budget_dir)
    if found is None:
        keys = AccountKeys(bounded_run, cwd, os.environ, _aware_now, calls=_UncountedGhCalls())
        found = AccountBudget(
            FilesystemBudgetStore(budget_dir),
            keys,
            bounded_run,
            cwd,
            _aware_now,
            calls=_UncountedGhCalls(),
        )
        _GITHUB_BUDGETS[budget_dir] = found
    return found


def reset_github_budgets() -> None:
    """Forgets every budget built so far; for tests, so one does not see another's."""
    _GITHUB_BUDGETS.clear()


def _ports(
    cfg: Configuration,
    stop_flag: StopFlag,
    gh_retry: GhWait | None = None,
    *,
    calls: GhCallLog,
    latch: RateLimitLatch | None = None,
    run: Run = bounded_run,
) -> Ports:
    # Append mode, line buffered: up to `max_concurrent_roles` nodes hold their own
    # handle on the same path, and whole lines are what makes that safe to interleave
    # (README.md, 14). `None` with no `log_file` -- the `langgraph dev` door -- opens
    # nothing, byte-for-byte the runner this composed before this task (issue #33).
    stream = open(cfg.log_file, "a", buffering=1) if cfg.log_file is not None else None
    # One reaper and one key for the runner (which marks and reaps each attempt) and for
    # `Ports` (which reaps on release): a mark is only found by the key it was built with.
    product_key = reaping.product_key(str(cfg.product_dir.resolve()))
    reaper = ShellReaper(product_key, cfg.product_dir / WORKTREES)
    project = cfg.board_owner_and_number
    stack = GitStack(cfg.product_dir, stack_warn())
    load_reader = ShellLoadReader()
    limits = Limits(
        cores=cfg.check_cores,
        share_min=cfg.check_share_min,
        share_max=cfg.check_share_max,
        share_max_subtask=cfg.check_share_max_subtask,
        wait_max_s=cfg.check_wait_max_s,
    )
    # One scratch and one reader of free space for the runner (which gives each attempt its
    # directory) and for `Ports` (GH-391).
    scratch = FilesystemScratch(cfg.scratch_dir, product_key, cfg.product_dir)
    free_space = StatvfsFreeSpace()

    def declared_api_break() -> ApiBreakLine | None:
        # GH-610: read when a check is red, at HEAD; a stack that cannot be read declares none
        # here and fails loudly where it is read for a decision.
        try:
            return stack.api_break_line("HEAD")
        except (ValueError, yaml.YAMLError):
            return None

    # GH-1091: one access, so one gate, for every tracker and the board of this node (GH-1083).
    # Its budget (GH-1085) is the one `Ports.github_budget` carries, so what a response's
    # headers say is what the port reads.
    budget = github_budget_for(cfg.github_budget_dir, cfg.product_dir)
    access = write_access(cfg, gh_retry, stop_flag, budget=budget)
    tracker = (
        GhTracker(
            cfg.product_dir,
            run=run,
            api_break_line=declared_api_break,
            latch=latch,
            access=access,
            calls=calls,
        )
        if gh_retry is None
        else GhTracker(
            cfg.product_dir,
            run=run,
            retry=GhRetry(max_wait_s=_GH_WAIT_CAPS[gh_retry], stop=stop_flag),
            api_break_line=declared_api_break,
            latch=latch,
            access=access,
            calls=calls,
        )
    )
    git_workspace = _git_workspace(cfg, product_key)
    # `stack.product()` reads the repository's HEAD, so the record's path is built only when the
    # notifier is on; off, nothing is read and `notify_members` ignores the placeholder.
    notify_path = (
        cfg.run_registry_dir.parent / "notify" / f"{_file_name(stack.product())}.json"
        if smtp_config.settings(os.environ) is not None
        else Path(os.devnull)
    )
    notifier, notified, notify_settings = notify_members(os.environ, notify_path)
    # GH-1058: the Activity read exists only where the notifier does, from the same decision.
    activity = (
        None
        if notifier is None
        else GhActivity(
            cfg.product_dir,
            retry=GhRetry(
                max_wait_s=BOARD_WRITE_WAIT_MAX_S,
                attempts=BOARD_WRITE_ATTEMPTS,
                backoff_s=BOARD_WRITE_BACKOFF_S,
                stop=stop_flag,
            ),
            access=access,
            calls=calls,
        )
    )
    # GH-1205: the origin read, over the same checkout, exists where the notifier does too.
    origin = None if notifier is None else GitRepoOrigin(cfg.product_dir)
    documents = FilesystemTaskDocuments(
        cfg.product_dir,
        system_version=telemetry.system_version,
        system_baseline=telemetry.system_baseline,
    )
    return Ports(
        # The roles get the configuration the run decided, never the one the human's
        # shell carries: the `AGENTIC_*` of this process are unset for them, which only
        # the composition root can do because only it sees the real environment.
        runner=ClaudeSdkRunner(
            verbose=cfg.verbose,
            stream=stream,
            telemetry=telemetry,
            env={**cfg.role_env, **own_configuration_unset(os.environ)},
            reaper=reaper,
            product_key=product_key,
            stall_timeout_s=cfg.stall_timeout_s,
            check_results_dir=cfg.check_results_dir,
            scratch=scratch,
            free_space=free_space,
            # GH-1622: a flag that nothing can set is not worth waiting for.
            stop_flag=None if isinstance(stop_flag, NullStopFlag) else stop_flag,
        ),
        documents=documents,
        # The same instance: one adapter answers both.
        live=documents,
        batch_git=GitBatch(cfg.product_dir, cfg.git_identity),
        knowledge=FilesystemKnowledge(cfg.product_dir),
        prompts=FilesystemPrompts(cfg.product_dir),
        flags=FilesystemFlags(cfg.product_dir),
        inbox=GhInbox(cfg.product_dir, run=run, latch=latch, calls=calls),
        workspace=git_workspace,
        # The same instance: one adapter answers both, read-only for the second.
        pending_paths=git_workspace,
        github_budget=budget,
        tracker=tracker,
        # GH-449: the failed jobs' logs for the Landing Diagnoser, behind its own narrow port.
        ci_logs=GhCiLogs(
            cfg.product_dir,
            ci_reader(tracker),
            declared=lambda: tuple(stack.ci("HEAD")),
            calls=calls,
        ),
        # GH-470: the product's experiment declaration, read once per poller round.
        experiment=FilesystemExperimentFile(cfg.product_dir),
        stack=stack,
        # No task yet: a port is built per node, before a task is known, so the scratch of
        # a check is filed under `_untasked` until `bind_task` names the task.
        commands=ShellCommands(product_key, reaper, stop_flag, scratch=scratch),
        sample_app=ShellSampleApp(load_reader),
        reaper=reaper,
        check_scheduler=FilesystemCheckLedger(cfg.check_ledger_dir, product_key, reaper, limits),
        gh_calls=calls,
        cpu_placement=SystemdCpuPlacement(),
        run_limits_store=run_limit_store(cfg),
        perf_runner=PerfShellRunner(product_key, reaper, stop_flag, load_reader),
        load_reader=load_reader,
        perf_lock=FilesystemPerfLock(cfg.perf_lock_path, stop_flag),
        check_results=FilesystemCheckResults(cfg.check_results_dir),
        # GH-375: the Project mirror exists only when a project is configured; its memory
        # sits beside the run registry, one file per product.
        # GH-438: only its writes retry, under their own short policy and deadline.
        board=None
        if project is None
        else GhBoard(
            cfg.product_dir,
            *project,
            # The board's own default runner has a 30 s bound, not `bounded_run`'s 60 s.
            run=None if run is bounded_run else run,
            retry=GhRetry(
                max_wait_s=BOARD_WRITE_WAIT_MAX_S,
                attempts=BOARD_WRITE_ATTEMPTS,
                backoff_s=BOARD_WRITE_BACKOFF_S,
                stop=stop_flag,
            ),
            latch=latch,
            access=access,
            calls=calls,
        ),
        board_sent=None
        if project is None
        else FilesystemBoardSent(
            cfg.run_registry_dir.parent / "board" / f"{_file_name(stack.product())}.json"
        ),
        notifier=notifier,
        notified=notified,
        activity=activity,
        master_health=_ProductMasterHealth(cfg, stack),
        origin=origin,
        notify_settings=notify_settings,
        scratch=scratch,
        free_space=free_space,
        # GH-594, part 4b-4: a `Spec:` line in an issue body routes the task. The reader reads
        # the product's own repo, the validator is the pure Knowledge one; `honoured` needs both.
        spec_reader=GitSpecReader(cfg.product_dir),
        design_direction_reader=GitDesignDirectionReader(cfg.product_dir),
        design_direction_judge=DomainDesignDirectionJudge(),
        spec_validator=DomainSpecValidator(),
        # GH-1030: one filing per run, so its locks and filed pairs are the run's; it writes to
        # the system's own repo (`system_repo`), never the product's.
        format_filing=FormatFiling(system_repo(access, calls), print, utc_now),
        # GH-1067: the reads that release a format hold, on the system's own repo and the
        # stage0 checkout it runs (`telemetry.REPO`), never the product's.
        format_fixes=GhFormatFixReads(
            GhTracker(telemetry.REPO, access=access, calls=calls),
            GhRepoSlug(telemetry.REPO, calls=calls),
            GitAncestry(telemetry.REPO).contains,
            calls=calls,
        ),
    )


def backfill_gh_read(product_dir: Path, run: Run = bounded_run) -> GhRead:
    """The `gh` call of the scores backfill (GH-802): one attempt per page, no wait, a timeout
    included, and no line printed. Only the root builds it, so no read is ever repeated. Its
    access carries no budget, so it observes nothing and is never fenced."""
    access = GithubAccess()

    def read(args: tuple[str, ...]) -> str:
        return run_gh(
            run,
            args,
            cwd=product_dir,
            not_installed="gh is not installed; the scores backfill needs the gh CLI",
            failed=lambda stderr: f"gh {' '.join(args[:2])} failed: {stderr}",
            log=lambda _line: None,
            latch=RateLimitLatch(),
            retry=GhRetry(max_wait_s=0, attempts=1),
            retry_timeouts=True,
            access=access,
        )

    return read


def backfill_cache_root() -> Path:
    """Where the backfill keeps its read caches: `$XDG_CACHE_HOME` when set and not empty,
    else `~/.cache`, plus `agentic/scores-reads`. Read from the environment, no setting."""
    return _default_cache_root() / "agentic" / "scores-reads"


def backfill_clock() -> Callable[[], datetime]:
    """The backfill's clock: the current time, UTC, for the age of a cached page."""
    return lambda: datetime.now(UTC)


def backfill_listing(product_dir: Path) -> tuple[IssueListing, ReadCache]:
    """The repository's issues listing for the backfill, over `backfill_gh_read`, and its read
    cache. The repository key is built once from the checkout's `origin` and names both the
    page path and the cache file; with no key (no GitHub origin) the listing keeps `gh`'s
    placeholders and nothing is cached."""
    # `_origin_of` serves the rotation; the backfill reuses it as is.
    key = repo_key(_origin_of(product_dir))
    listing = GhIssueListing(
        backfill_gh_read(product_dir),
        key,
        # The quota read is the one `read_rate_limit_document`: no policy, no latch, uncounted.
        lambda: read_rate_limit_document(bounded_run, product_dir, calls=None),
    )
    if key is None:
        return listing, NoCache()
    return listing, FilesystemReadCache(backfill_cache_root(), key)


def notify_members(
    environ: Mapping[str, str], notified_path: Path
) -> tuple[Notifier | None, Notified | None, NotifySettings | None]:
    """The email notifier's three `Ports` members (GH-1057): all `None` while the recipient is
    unset or blank. Pure: it builds objects and touches no disk, `FilesystemNotified.save`
    creates the directory."""
    s = smtp_config.settings(environ)
    if s is None:
        return None, None, None
    return (
        SmtpNotifier(s),
        FilesystemNotified(notified_path),
        NotifySettings(s.digest_hour, s.events),
    )


def _git_workspace(cfg: Configuration, product_key: str) -> GitWorkspace:
    """The one construction of `GitWorkspace`: with the quarantine of this product's
    partition (the scratch's key), the reader of free space and the floor the heal's refetch
    must leave free."""
    return GitWorkspace(
        cfg.product_dir,
        cfg.git_identity,
        quarantine=cfg.quarantine_dir / product_key,
        free_space=StatvfsFreeSpace(),
        floor_bytes=cfg.scratch_floor_bytes,
    )


def _file_name(product: str) -> str:
    """A product name as a file name: nothing but letters, digits, `-`, `_` and `.`."""
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in product)


def exclude_system_files(cfg: Configuration) -> None:
    """Hide what the system writes in the product from its `git status`; nothing outside a
    repository. For every process that may write there, with or without a checkpointer."""
    _git_workspace(cfg, reaping.product_key(str(cfg.product_dir.resolve()))).exclude_system_files()


@asynccontextmanager
async def checkpointer(cfg: Configuration, task_id: str) -> AsyncIterator[BaseCheckpointSaver]:
    """The async saver: the CLI runs the graph under anyio, and the sync `SqliteSaver`
    does not implement the async reads `ainvoke` makes. The ONLY place that opens a
    connection to the checkpoint store or builds an `AsyncSqliteSaver` (ADR-0003,
    addendum 2026-10-04): a task gets its own file unless it already has rows in the
    legacy shared one, `_route`'s own three cases."""
    exclude_system_files(cfg)
    path = _route(cfg, task_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    async with AsyncSqliteSaver.from_conn_string(str(path)) as saver:
        yield saver


def _route(cfg: Configuration, task_id: str) -> Path:
    """Which file `task_id` lives in: its own, if it has one already; else the legacy
    shared file, if that already carries its rows; else its own, fresh."""
    own = cfg.product_dir / state_file_for(task_id)
    if own.is_file():
        return own
    if _legacy_has_rows_for(cfg, task_id):
        return cfg.product_dir / STATE_FILE
    return own


def _legacy_has_rows_for(cfg: Configuration, task_id: str) -> bool:
    """Whether the legacy shared store already carries a checkpoint for `task_id`, read
    without ever creating or writing it: a product that never had one must not grow
    `.agentic/state.sqlite` just by being asked. The URI is built with `Path.as_uri()`
    on the resolved path, never an f-string, so a product directory holding `#` or `%`
    still resolves correctly -- `as_uri()` percent-encodes both. `no such table` reads
    as no rows (a legacy file from before any checkpoint was ever written); any other
    `OperationalError` -- a `database is locked` among them -- propagates, since it
    surfaces before any role runs and before anything is spent."""
    legacy = (cfg.product_dir / STATE_FILE).resolve()
    if not legacy.is_file():
        return False
    conn = sqlite3.connect(legacy.as_uri() + "?mode=ro", uri=True)
    try:
        cursor = conn.execute("SELECT 1 FROM checkpoints WHERE thread_id = ? LIMIT 1", (task_id,))
        return cursor.fetchone() is not None
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return False
        raise
    finally:
        conn.close()


def _arm_for(cfg: Configuration) -> str:
    """The live arm of a node's own `Configuration` (ADR-0030): the one place besides
    `cli.py` that calls `metrics.arm_label`, so `core.process.adapters.langgraph.graph`
    -- restricted to importing `shared` alone (`tests/test_architecture.py`) -- never
    imports `core.measurement` to get it."""
    return arm_label(arm_input(cfg))


graph = build_graph(default_ports, telemetry, arm_for=_arm_for, for_task=bind_task)
