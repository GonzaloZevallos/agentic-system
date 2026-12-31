"""In-memory ports. The use cases run against these; no graph, no SDK, no disk."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import threading
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from agentic.core.knowledge.adapters.filesystem.knowledge import FilesystemKnowledge
from agentic.core.knowledge.domain import design_direction, knowledge
from agentic.core.process.adapters.github.tracker import pull_request_number
from agentic.core.process.adapters.shell import NullStopFlag, ShellCommands, ShellReaper
from agentic.core.process.application.limits import RunLimits
from agentic.core.process.application.ports import (
    REMERGE_DIFF_MIN_GIT,
    Activity,
    ActivityPage,
    ActivityRow,
    AddedAdr,
    AddedLine,
    BatchGit,
    Board,
    BoardSent,
    BoardWritten,
    BranchPullRequest,
    Checkout,
    CheckoutCorrupt,
    CheckRequest,
    CheckResults,
    CheckScheduler,
    CiLogs,
    CommandResult,
    Commands,
    CpuPlacement,
    DesignDirectionJudge,
    DesignDirectionReader,
    DesignDirectionUnreadable,
    DirectionDecision,
    DirectionOutcome,
    ExperimentFile,
    FastForwardView,
    FlagVocabulary,
    FormatFiler,
    FormatFixReads,
    FreeSpace,
    GhCallLog,
    GitError,
    GithubBudget,
    Grant,
    Inbox,
    InternalPaths,
    IssueComment,
    IssueReadCache,
    IssueRow,
    IssueState,
    LaunchAttempt,
    ListedPullRequest,
    LiveTasks,
    LoadReader,
    Mail,
    MasterHealthStore,
    MergeCallFailed,
    MergeConflict,
    MergeFailed,
    Notified,
    Notifier,
    NotifyFailed,
    NotifySettings,
    NullGhCallLog,
    OpenPullRequests,
    OwnerRuleEntry,
    PendingPaths,
    PerfLock,
    PerfRunner,
    Ports,
    Presence,
    ProcessReaper,
    ProductKnowledge,
    ProductStack,
    Prompts,
    QueueEntry,
    RawResult,
    RemergeDiffUnsupported,
    RepoOrigin,
    RiskArea,
    RoleRunner,
    RunLimitStore,
    RunRegistration,
    RunStopped,
    SampleApp,
    SampleAppHandle,
    Scratch,
    SentMemory,
    SpecReader,
    SpecUnreadable,
    SpecValidator,
    StackHint,
    StopFlag,
    StoredLimits,
    TaskDocuments,
    Tracker,
    Upstream,
    UpstreamMerge,
    Workspace,
)
from agentic.core.process.domain import check_results as check_results_domain
from agentic.core.process.domain import etag_cache, exempt_queue, rules
from agentic.core.process.domain import scratch as scratch_domain
from agentic.core.process.domain.board import FieldWrite
from agentic.core.process.domain.ci import (
    CiReport,
    CiUnreadable,
    Containment,
    DispatchedRun,
    JobLog,
)
from agentic.core.process.domain.design import Design, NotReady, PrototypeListing
from agentic.core.process.domain.docs import Ancestry, Docs
from agentic.core.process.domain.etag_cache import CacheEntry
from agentic.core.process.domain.exempt_queue import ExemptAttempt, ExemptCandidate, ExemptWait
from agentic.core.process.domain.gh_calls import GhCaller
from agentic.core.process.domain.git_objects import HealReport
from agentic.core.process.domain.landing import IssueRef
from agentic.core.process.domain.merge_probe import MergeProbe
from agentic.core.process.domain.notify import NotifiedRecord
from agentic.core.process.domain.performance import Run, Scenario
from agentic.core.process.domain.playbook import Playbook
from agentic.core.process.domain.playbook_land import LandAttempt
from agentic.core.process.domain.presubmit import (
    ApiBreakLine,
    CheckResult,
    CiCover,
    CiDispatch,
    RerunForm,
)
from agentic.core.process.domain.reaping import ReapedProcess
from agentic.core.process.domain.reflection_health import ReflectionHealth
from agentic.core.process.domain.roles import PROMPTS_DIR, ROLES, Role
from agentic.core.process.domain.rules import MergeFailure
from agentic.core.process.domain.run_check import Verification
from agentic.core.process.domain.run_limit import AutomaticLimit, ManualLimit
from agentic.core.process.domain.scratch import OwnerKind, SpaceReading
from agentic.core.process.domain.security_surface import SecurityArea
from agentic.core.process.domain.size_budget import NumstatRow
from agentic.core.process.domain.spec_brief import SPEC_BLOCKS, STANDALONE_BLOCKS, block_name_ok
from agentic.core.process.domain.spec_delivery import SpecCause, SpecContract
from agentic.core.process.domain.stall import ChildActivity
from agentic.core.process.domain.suppressions import Forbidden
from agentic.core.process.domain.task import (
    DependencyState,
    DirectionVerdict,
    Failure,
    FlakeRecord,
    FormatIssueRecord,
    MergeOutcome,
    OwnerRuleElsewhere,
    PullRequest,
    TaskInput,
    TaskState,
    TrackerFailure,
    TrackerFailureRecord,
)
from agentic.shared.configuration import Configuration

# What `MemoryWorkspace.merge_base` answers for a pair a test did not script (GH-334).
MERGE_BASE = "e" * 40
VOCAB = {"touches_ui": "UI", "touches_copy": "copy"}

# A guard against a hang, not an assertion about speed: under `-n 12` with the machine loaded
# (GH-979) a run that takes 6 s alone took past the 20 s and 30 s these waits used to carry.
HANG_GUARD_S = 120


class ScriptedRunner:
    """Answers `run_once` from per-role queues and records every call it saw.
    A queued exception is raised instead of returned. A presubmit is asked before the
    result is handed back, as the harness does when the model delivers, and again after
    each refusal, as a model that fixes and delivers again; `refused` keeps the reasons.

    A queue named `<slug>__<subtask>` answers only that subtask's branch and wins over
    the plain `<slug>` one. Branches of the fan-out run concurrently, so which of two
    reviews pops first is the event loop's business: a test that cares which subtask
    was returned scripts it by name, not by position."""

    def __init__(self, **queues: list[RawResult | Exception]):
        self.queues = {k: list(v) for k, v in queues.items()}
        self.calls: list[dict[str, Any]] = []
        self.refused: list[str] = []

    async def run_once(self, role: Role, prompt: str, **kwargs: Any) -> RawResult:
        self.calls.append({"slug": role.slug, "prompt": prompt, "role": role, **kwargs})
        if (presubmit := kwargs.get("presubmit")) is not None:
            while (reason := presubmit()) is not None:
                self.refused.append(reason)
        key = f"{role.slug}__{_subtask_of(kwargs.get('cwd'))}"
        queue = self.queues.get(key) or self.queues.get(role.slug)
        if not queue:
            raise AssertionError(f"no scripted result left for {role.slug} ({key})")
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def prompts(self, slug: str) -> list[str]:
        return [c["prompt"] for c in self.calls if c["slug"] == slug]

    @property
    def slugs(self) -> list[str]:
        return [c["slug"] for c in self.calls]

    def ran(self, slug: str) -> list[str]:
        """Which subtask each run of `slug` worked on, in order: the shape of a wave
        without depending on how two concurrent branches interleaved."""
        return [_subtask_of(c.get("cwd")) for c in self.calls if c["slug"] == slug]


class BlockingRunner(ScriptedRunner):
    """A `ScriptedRunner` whose roles can wait on an `asyncio.Event` per `<slug>__<subtask>`
    key (the subtask of the checkout the role runs in, empty for the task's own), so a test
    decides which role of which subtask is still running while the others go on (GH-364).

    `hold(key)` makes every run of that key wait until `release(key)`; `started(key)` returns
    once a run of that key has begun; `began` and `finished` are the keys in order; `peak` is
    the most subtask roles (those whose key names a subtask) that were running at once."""

    def __init__(self, **queues: list[RawResult | Exception]):
        super().__init__(**queues)
        self._held: dict[str, asyncio.Event] = {}
        self._began: dict[str, asyncio.Event] = {}
        self.began: list[str] = []
        self.finished: list[str] = []
        self.on_call: Callable[[str], None] | None = None
        self.running = 0
        self.peak = 0

    def hold(self, *keys: str) -> None:
        for key in keys:
            self._held.setdefault(key, asyncio.Event())

    def release(self, *keys: str) -> None:
        for key in keys:
            self._held.setdefault(key, asyncio.Event()).set()

    async def started(self, key: str, timeout: float = HANG_GUARD_S) -> None:
        await asyncio.wait_for(self._began.setdefault(key, asyncio.Event()).wait(), timeout)

    async def run_once(self, role: Role, prompt: str, **kwargs: Any) -> RawResult:
        subtask = _subtask_of(kwargs.get("cwd"))
        key = f"{role.slug}__{subtask}"
        self.began.append(key)
        self._began.setdefault(key, asyncio.Event()).set()
        if self.on_call is not None:
            self.on_call(key)
        counted = bool(subtask)
        if counted:
            self.running += 1
            self.peak = max(self.peak, self.running)
        try:
            if key in self._held:
                await asyncio.wait_for(self._held[key].wait(), HANG_GUARD_S)
            else:
                await asyncio.sleep(0.01)
            result = await super().run_once(role, prompt, **kwargs)
            self.finished.append(key)
            return result
        finally:
            if counted:
                self.running -= 1


def _subtask_of(cwd: Path | str | None) -> str:
    """The subtask a checkout belongs to: `.../GH-1.api` is `api`, the task's own
    checkout (the integration, or a lone subtask) is the empty string."""
    name = Path(cwd).name if cwd else ""
    return name.split(".", 1)[1] if "." in name else ""


class MemoryDocuments:
    def __init__(self) -> None:
        self.saved: list[TaskState] = []
        self.written_into: list[tuple[str, Path]] = []
        # task_id -> the closure values recorded for it, folded over successive calls
        # the way the filesystem adapter's line-level replace-or-append does.
        self.closures: dict[str, dict[str, object]] = {}
        # Task ids whose document `ids_touched_since` does not name: unwritten for a long time.
        self.untouched: set[str] = set()

    def save(self, state: TaskState) -> Path:
        self.saved.append(state)
        # A save rewrites the whole document, so it replaces the closure values of every key
        # it carries, as the filesystem adapter does; only keys it does not carry survive.
        closed = self.closures.get(state["id"])
        if closed:
            for key in [k for k in closed if k in state]:
                del closed[key]
        return self.path_for(state["id"])

    def path_for(self, task_id: str) -> Path:
        return Path(f"/memory/.agentic/tasks/{task_id}.md")

    def ids(self) -> list[str]:
        return sorted({state["id"] for state in self.saved})

    def ids_touched_since(self, since: datetime) -> list[str]:
        return [i for i in self.ids() if i not in self.untouched]

    def flakes_since(self, cutoff: datetime) -> dict[str, list[FlakeRecord]]:
        """The flakes of each task's latest saved state: this fake has no mtime, so every
        saved document counts as touched, as `ids_touched_since` does."""
        found: dict[str, list[FlakeRecord]] = {}
        for task_id in self.ids():
            loaded = self.load(task_id)
            raw = (loaded or {}).get("flakes")
            if isinstance(raw, list) and raw:
                found[task_id] = list(raw)
        return found

    def status(self, task_id: str) -> str | None:
        """Over `load`, so a double whose `load` raises answers None as the adapter does."""
        try:
            status = (self.load(task_id) or {}).get("status")
        except (OSError, ValueError):
            return None
        return status if isinstance(status, str) else None

    def load(self, task_id: str) -> dict[str, object] | None:
        mine = [s for s in self.saved if s["id"] == task_id]
        if not mine:
            return None
        return {**mine[-1], **self.closures.get(task_id, {})}

    def record_closure(self, task_id: str, values: Mapping[str, object]) -> Path:
        if self.load(task_id) is None:
            raise FileNotFoundError(task_id)
        self.closures[task_id] = {**self.closures.get(task_id, {}), **values}
        return self.path_for(task_id)

    def text(self, task_id: str) -> str | None:
        if self.load(task_id) is None:
            return None
        return f"---\nid: {task_id}\n---\n"

    def write_into(self, task_id: str, root: Path) -> Path | None:
        self.written_into.append((task_id, root))
        if self.load(task_id) is None:
            return None
        return root / ".agentic" / "tasks" / f"{task_id}.md"

    @property
    def last(self) -> TaskState:
        return self.saved[-1]


class MemoryKnowledge:
    """Keeps what a consolidation would write. The checks are the real ones: the
    process tests care that a bad approval fails, not how the file is named."""

    def __init__(
        self,
        text: str = "",
        standards: str = "## Engineering standards\n\nHex.",
        brief: str | None = None,
        standards_index: str | None = None,
        design: str = "",
        writing: str = "",
    ) -> None:
        self.text = text
        self.design_text = design
        self.writing_text = writing
        # What `standards(whole=False)` returns when a test pins the two shapes apart; None
        # keeps one text for both, as every test written before the index did.
        self.standards_index_text = standards_index
        self.index: dict[str, str] = {}
        self.standards_text = standards
        self.brief_text = brief
        self.definitions: dict[str, str] = {}
        self.terms: dict[str, dict[str, str]] = {}

    def read(self, root: Path | None = None) -> str:
        self.read_from = root
        return self.text

    def index_files(self, root: Path | None, families: Collection[str]) -> dict[str, str]:
        self.index_families = tuple(families)
        return dict(self.index)

    def design(self, root: Path | None = None, direction: str | None = None) -> str:
        if direction is None:
            return self.design_text
        return knowledge.design_block(self.design_text or None, direction)

    def writing(self, root: Path | None = None) -> str:
        return self.writing_text

    def criteria_files(self) -> tuple[str, ...]:
        return (knowledge.STANDARDS, knowledge.DESIGN_STANDARDS)

    def over_cap(self, texts: dict[str, str]) -> list[str]:
        return knowledge.criteria_over_cap(texts)

    def owner_files(self) -> tuple[str, ...]:
        return knowledge.OWNER_DECISIONS

    def owner_over_cap(self, texts: dict[str, str]) -> list[str]:
        return knowledge.owner_over_cap(texts)

    def owner_parse(
        self, comments: Sequence[IssueComment], owner: str
    ) -> tuple[list[OwnerRuleEntry], list[OwnerRuleElsewhere]]:
        return FilesystemKnowledge(Path(".")).owner_parse(comments, owner)

    def owner_append(self, text: str, entries: Sequence[OwnerRuleEntry]) -> str:
        return FilesystemKnowledge(Path(".")).owner_append(text, entries)

    @property
    def direction_path(self) -> str:
        return FilesystemKnowledge(Path(".")).direction_path

    def direction_decisions(
        self, text: str | None, entries: Sequence[DirectionDecision]
    ) -> DirectionOutcome:
        return FilesystemKnowledge(Path(".")).direction_decisions(text, entries)

    def regressions(self, base_texts: dict[str, str], head_texts: dict[str, str]) -> list[str]:
        return knowledge.criteria_regressions(base_texts, head_texts)

    def standards(self, root: Path | None = None, whole: bool = True) -> str:
        self.standards_from = root
        self.standards_whole = whole
        if not whole and self.standards_index_text is not None:
            return self.standards_index_text
        return self.standards_text

    def brief(self, root: Path | None = None) -> str | None:
        return self.brief_text

    def approval_check(self, task_type: str) -> Callable[[dict[str, object]], None]:
        return knowledge.approval_check(task_type)

    def clarification_check(self) -> Callable[[dict[str, object]], None]:
        return knowledge.clarification_check()

    def consolidate(self, verdict: dict[str, object], root: Path | None = None) -> list[Path]:
        definitions, terms = knowledge.consolidation(verdict)
        self.definitions.update(definitions)
        self.terms.update(terms)
        self.consolidated_in = root
        base = root or Path("/memory")
        return [base / "docs" / "product" / f"{slug}.md" for slug in definitions]


class MemoryPrompts:
    """The system's own prompt files, with optional overrides by slug.

    What comes from disk is a snapshot, as in `FilesystemPrompts` (GH-409): read when the
    double is built, a read error kept and raised by `raw` for that role. `overrides` is
    not: it is consulted on every `raw`, so a test can change a prompt mid-run.

    `blocks` are the Spec blocks by name: a text is served, an exception is raised. They are
    read live on every `spec_block`, on purpose, so a test can change one mid-run; the
    snapshot is `FilesystemPrompts`'s own and its adapter test shows it. Every requested name
    lands in `block_calls`, so a test can assert that no call happened. Built with no `blocks`,
    the double serves an empty block for any valid name the shipped table names, so a run with a
    spec keeps the system prompt it would have without one; a test about the blocks passes its
    own `blocks`, and a name that table does not hold is refused as in the adapter."""

    def __init__(
        self,
        *,
        system_dir: Path = PROMPTS_DIR,
        blocks: dict[str, str | OSError | ValueError] | None = None,
        **overrides: str,
    ):
        self.overrides = overrides
        self.blocks: dict[str, str | OSError | ValueError] = {} if blocks is None else blocks
        self._shipped = (
            frozenset({*SPEC_BLOCKS.values(), *STANDALONE_BLOCKS})
            if blocks is None
            else frozenset()
        )
        self.block_calls: list[str] = []
        self._read: dict[str, tuple[str, Path] | OSError | UnicodeDecodeError] = {}
        for slug in {role.slug for role in ROLES}:
            path = system_dir / f"{slug}.md"
            try:
                self._read[slug] = (path.read_text(encoding="utf-8"), path)
            except (OSError, UnicodeDecodeError) as error:
                self._read[slug] = error
        # Seeded by slug; a role with none has an empty playbook.
        self.playbooks: dict[str, Playbook] = {}

    def playbook(self, role: Role) -> Playbook:
        return self.playbooks.get(role.slug, Playbook(slug=role.slug))

    def spec_block(self, name: str) -> str:
        self.block_calls.append(name)
        if not block_name_ok(name):
            raise ValueError(f"{name!r} is not a valid spec block name")
        if name not in self.blocks:
            if name in self._shipped:
                return ""
            raise ValueError(f"no spec block {name!r}")
        held = self.blocks[name]
        if isinstance(held, (OSError, ValueError)):
            raise held
        return held

    def spec_block_names(self) -> tuple[str, ...]:
        return tuple(sorted(self.blocks))

    def raw(self, role: Role) -> tuple[str, Path]:
        if role.slug in self.overrides:
            return self.overrides[role.slug], Path(f"/memory/{role.slug}.md")
        found = self._read[role.slug]
        if isinstance(found, (OSError, UnicodeDecodeError)):
            raise found
        return found


class MemoryFlags:
    def __init__(self, vocabulary: dict[str, str] | None = None):
        self.vocabulary = VOCAB if vocabulary is None else vocabulary

    def load(self) -> dict[str, str]:
        return self.vocabulary


class FakeFootprintStack:
    """The four stack keys footprint admission reads (GH-1290), at any revision. `error` makes
    every read raise it; `revisions` is each revision asked, of any key. Importable from here so
    the admission's seam tests share one fake."""

    def __init__(
        self,
        hotspots: tuple[str, ...] = (),
        footprint_ignore: tuple[str, ...] = (),
        generated: tuple[str, ...] = (),
        admission: bool = True,
        error: Exception | None = None,
        docs: Docs | None = None,
    ) -> None:
        self._docs = docs
        self._hotspots = hotspots
        self._ignore = footprint_ignore
        self._generated = generated
        self._admission = admission
        self.error = error
        self.revisions: list[str] = []

    def _asked(self, revision: str) -> None:
        self.revisions.append(revision)
        if self.error is not None:
            raise self.error

    def hotspots(self, revision: str) -> tuple[str, ...]:
        self._asked(revision)
        return self._hotspots

    def footprint_ignore(self, revision: str) -> tuple[str, ...]:
        self._asked(revision)
        return self._ignore

    def footprint_admission(self, revision: str) -> bool:
        self._asked(revision)
        return self._admission

    def generated(self, revision: str) -> tuple[str, ...]:
        self._asked(revision)
        return self._generated

    def docs(self, revision: str) -> Docs | None:
        self._asked(revision)
        return self._docs


class MemoryStack:
    """The product's declared stack, whatever the revision; `revisions` says which were
    asked, of either key."""

    def __init__(
        self,
        checks: dict[str, str] | None = None,
        setup: dict[str, str] | None = None,
        product: str | None = "product",
        witness: str | None = None,
        forbidden: list[Forbidden] | None = None,
        design: Design | None = None,
        parallel_checks: bool = False,
        ci: dict[str, tuple[str, ...]] | tuple[str, ...] | None = None,
        affected_checks: dict[str, str] | None = None,
        affected_fallback: tuple[str, ...] = (),
        performance: dict[str, Scenario] | None = None,
        delivery_checks: tuple[str, ...] = (),
        full_on_ci: tuple[str, ...] = (),
        rerun_checks: dict[str, RerunForm] | None = None,
        merge_inert: tuple[str, ...] = (),
        check_budgets: dict[str, float] | None = None,
        docs: Docs | None = None,
        verifications: dict[str, Verification] | None = None,
        check_timeouts: dict[str, float] | None = None,
        not_ready_exit: dict[str, int] | None = None,
        risk_areas: tuple[RiskArea, ...] = (),
        adr_naming: Literal["numbered", "dated"] = "numbered",
        stacking: bool = False,
        merge_disjoint: bool = False,
        merge_batch: bool = False,
        prototype: PrototypeListing | None = None,
    ) -> None:
        self.declared = {"tests": "pytest"} if checks is None else checks
        self.declared_setup = {} if setup is None else setup
        # None is a product that declares no name, which `preflight` refuses.
        self.declared_product = product
        # None is a product that declares no checkout witness (glossary: Testigo del
        # checkout), which is every product but this repo's own future tasks.
        self.declared_witness = witness
        # Empty is a product that forbids no suppression (issue #38), which is every
        # product but this repo's own future tasks -- the same legitimate absence
        # `witness` has.
        self.declared_forbidden = [] if forbidden is None else forbidden
        # None is a product that declares no design block (ADR-0040), the same
        # legitimate absence `witness` has: every product but the one a design task
        # prepares for.
        self.declared_design = design
        # Unreadable by default: a test that wants short drawing paths resolved injects a listing.
        self.declared_prototype = prototype or PrototypeListing((), "unreadable")
        # None is a product that declares no `docs` block: no generated docs, today's gate.
        self.declared_docs = docs
        # Empty is a product that declares no `generated` globs: only the lockfiles and `docs`.
        self.declared_generated: tuple[str, ...] = ()
        # False is a product that does not opt in to concurrent checks (ADR-0044), which
        # is every product until its own file says otherwise.
        self.declared_parallel_checks = parallel_checks
        # GH-216: the declared CI check names per revision; a revision with none is a
        # product that declares no `ci`, the local-check path of today. A test sets
        # entries on this mapping, or `ci_error` to make the read raise `ValueError` the
        # way a malformed key does. `ci_revisions` is each revision asked.
        # A bare tuple declares the same names at every revision, which is what the
        # merge and review tests need; a dict declares them per revision.
        self.declared_ci: dict[str, tuple[str, ...]] = {}
        self.declared_ci_all: tuple[str, ...] = ()
        if isinstance(ci, tuple):
            self.declared_ci_all = ci
        elif ci is not None:
            self.declared_ci = ci
        self.ci_error: str | None = None
        self.ci_revisions: list[str] = []
        # Empty is a product with no affected-only form (ADR-0046), every product until
        # its own file says otherwise.
        self.declared_affected_checks = {} if affected_checks is None else affected_checks
        self.declared_affected_fallback = affected_fallback
        # Empty is a product with no tiers: every delivery runs all of `checks`.
        self.declared_delivery_checks = delivery_checks
        # Empty is a product that declares no `full_on_ci`.
        self.declared_full_on_ci = full_on_ci
        # Empty is a product with no failed-tests-only form (ADR-0066), the gate of today.
        self.declared_rerun_checks = {} if rerun_checks is None else rerun_checks
        # Empty is a product with no `ci_covers` (GH-453): nothing is ever deferred. A test
        # sets entries on this mapping.
        self.declared_ci_covers: dict[str, CiCover] = {}
        # None is a product with no `ci_dispatch` (GH-462): an untrusted head runs locally. A
        # test sets it.
        self.declared_ci_dispatch: CiDispatch | None = None
        # None is a product with no `api_break_line` (GH-610): no body is touched.
        self.declared_api_break_line: ApiBreakLine | None = None
        # GH-531: the declaration at one revision wins over the one above, and a revision in
        # `stack_error_at` makes `ci` and `ci_dispatch` raise `ValueError` with that text, the
        # way a malformed key at that commit does. The names per revision are `declared_ci`.
        self.declared_ci_dispatch_at: dict[str, CiDispatch] = {}
        self.stack_error_at: dict[str, str] = {}
        # Empty is a product with no check budget (GH-365): every verdict of today.
        self.declared_check_budgets = {} if check_budgets is None else check_budgets
        # Empty is a product that declares no verification, wall or not-ready exit code
        # (ADR-0065 addendum, GH-451): every run of today.
        self.declared_verifications = {} if verifications is None else verifications
        self.declared_check_timeouts = {} if check_timeouts is None else check_timeouts
        self.declared_not_ready_exit = {} if not_ready_exit is None else not_ready_exit
        # Empty is a product that declares no `merge_inert`: the merge gate of today.
        self.declared_merge_inert = merge_inert
        # A text that makes `merge_inert` raise it as a `ValueError`, the way a broken key does.
        self.merge_inert_error: str | None = None
        # Empty is a product that declares no `risk_areas`: PjM sees the built-in menu only. A
        # text makes `risk_areas` raise it as a `ValueError`, the way a broken key does.
        self.declared_risk_areas = risk_areas
        self.risk_areas_error: str | None = None
        # Both lists empty is a product that declares no `internal_paths`. A text makes
        # `internal_paths` raise it as a `ValueError`, the way a broken key does.
        self.declared_internal_paths = InternalPaths((), ())
        self.internal_paths_error: str | None = None
        # GH-1585: the product's `security_paths`, none by default; `security_paths_at` overrides
        # it for one revision and `security_paths_error` is raised as given.
        self.declared_security_paths: Mapping[SecurityArea, tuple[str, ...]] = {}
        self.security_paths_at: dict[str, Mapping[SecurityArea, tuple[str, ...]]] = {}
        self.security_paths_error: Exception | None = None
        # GH-611: how the product names its ADRs, by revision (`adr_naming_at` overrides the
        # default for one), and each revision asked: a test counts the reads.
        self.declared_adr_naming = adr_naming
        self.declared_stacking = stacking
        self.declared_merge_disjoint = merge_disjoint
        self.declared_merge_batch = merge_batch
        self.adr_naming_at: dict[str, Literal["numbered", "dated"]] = {}
        self.adr_naming_reads: list[str] = []
        # Empty is a product with no performance budget (GH-318), every product until its own
        # file declares one.
        self.declared_performance = {} if performance is None else performance
        self.revisions: list[str] = []

    def checks(self, revision: str) -> dict[str, str]:
        self.revisions.append(revision)
        return self.declared

    def setup(self, revision: str) -> dict[str, str]:
        self.revisions.append(revision)
        return self.declared_setup

    def witness(self, revision: str) -> str | None:
        # Not tracked in `revisions`, the same as `product`: existing tests count that
        # list to prove exactly `checks` and `setup` are asked (issue #22, 7), and a
        # witness read must not silently grow that count out from under them.
        return self.declared_witness

    def parallel_checks(self, revision: str) -> bool:
        # Not tracked in `revisions` either, `witness`'s own reason.
        return self.declared_parallel_checks

    def affected_checks(self, revision: str) -> dict[str, str]:
        # Not tracked in `revisions` either, `witness`'s own reason.
        return self.declared_affected_checks

    def performance(self, revision: str) -> dict[str, Scenario]:
        # Not tracked in `revisions` either, `witness`'s own reason.
        return self.declared_performance

    def affected_fallback(self, revision: str) -> tuple[str, ...]:
        # Not tracked in `revisions` either, `witness`'s own reason.
        return self.declared_affected_fallback

    def delivery_checks(self, revision: str) -> tuple[str, ...]:
        # Not tracked in `revisions` either, `witness`'s own reason.
        return self.declared_delivery_checks

    def full_on_ci(self, revision: str) -> tuple[str, ...]:
        # Not tracked in `revisions` either, `witness`'s own reason.
        return self.declared_full_on_ci

    def rerun_checks(self, revision: str) -> dict[str, RerunForm]:
        # Not tracked in `revisions` either, `witness`'s own reason.
        return self.declared_rerun_checks

    def ci_covers(self, revision: str) -> dict[str, CiCover]:
        # Not tracked in `revisions` either, `witness`'s own reason.
        return self.declared_ci_covers

    def ci_dispatch(self, revision: str) -> CiDispatch | None:
        # Not tracked in `revisions` either, `witness`'s own reason.
        if revision in self.stack_error_at:
            raise ValueError(self.stack_error_at[revision])
        return self.declared_ci_dispatch_at.get(revision, self.declared_ci_dispatch)

    def check_budgets(self, revision: str) -> dict[str, float]:
        # Not tracked in `revisions` either, `witness`'s own reason.
        return self.declared_check_budgets

    def verifications(self, revision: str) -> dict[str, Verification]:
        # Not tracked in `revisions` either, `witness`'s own reason.
        return self.declared_verifications

    def check_timeouts(self, revision: str) -> dict[str, float]:
        # Not tracked in `revisions` either, `witness`'s own reason.
        return self.declared_check_timeouts

    def not_ready_exit(self, revision: str) -> dict[str, int]:
        # Not tracked in `revisions` either, `witness`'s own reason.
        return self.declared_not_ready_exit

    def merge_inert(self, revision: str) -> tuple[str, ...]:
        # Not tracked in `revisions` either, `witness`'s own reason.
        if self.merge_inert_error is not None:
            raise ValueError(self.merge_inert_error)
        return self.declared_merge_inert

    def adr_naming(self, revision: str) -> Literal["numbered", "dated"]:
        self.adr_naming_reads.append(revision)
        return self.adr_naming_at.get(revision, self.declared_adr_naming)

    def stacking(self, revision: str) -> bool:
        # Not tracked in `revisions` either, `witness`'s own reason.
        return self.declared_stacking

    def hotspots(self, revision: str) -> tuple[str, ...]:
        # Not tracked in `revisions` either, `witness`'s own reason.
        return ()

    def footprint_ignore(self, revision: str) -> tuple[str, ...]:
        # Not tracked in `revisions` either, `witness`'s own reason.
        return ()

    def footprint_admission(self, revision: str) -> bool:
        # Not tracked in `revisions` either, `witness`'s own reason.
        return True

    def merge_disjoint(self, revision: str) -> bool:
        # Not tracked in `revisions` either, `witness`'s own reason.
        return self.declared_merge_disjoint

    def merge_batch(self, revision: str) -> bool:
        # Not tracked in `revisions` either, `witness`'s own reason.
        return self.declared_merge_batch

    def security_paths(self, revision: str) -> Mapping[SecurityArea, tuple[str, ...]]:
        # Not tracked in `revisions` either, `witness`'s own reason.
        if self.security_paths_error is not None:
            raise self.security_paths_error
        return self.security_paths_at.get(revision, self.declared_security_paths)

    def risk_areas(self, revision: str) -> tuple[RiskArea, ...]:
        # Not tracked in `revisions` either, `witness`'s own reason.
        if self.risk_areas_error is not None:
            raise ValueError(self.risk_areas_error)
        return self.declared_risk_areas

    def internal_paths(self, revision: str) -> InternalPaths:
        # Not tracked in `revisions` either, `witness`'s own reason.
        if self.internal_paths_error is not None:
            raise ValueError(self.internal_paths_error)
        return self.declared_internal_paths

    def forbidden(self, revision: str) -> list[Forbidden]:
        # Not tracked in `revisions` either, `witness`'s own reason.
        return self.declared_forbidden

    def api_break_line(self, revision: str) -> ApiBreakLine | None:
        # Not tracked in `revisions` either, `witness`'s own reason.
        if self.ci_error is not None:
            raise ValueError(self.ci_error)
        return self.declared_api_break_line

    def ci(self, revision: str) -> tuple[str, ...]:
        # Not tracked in `revisions` either, `witness`'s own reason.
        self.ci_revisions.append(revision)
        if revision in self.stack_error_at:
            raise ValueError(self.stack_error_at[revision])
        if self.ci_error is not None:
            raise ValueError(self.ci_error)
        return self.declared_ci.get(revision, self.declared_ci_all)

    def product(self, revision: str = "HEAD") -> str:
        if self.declared_product is None:
            raise ValueError("expected `product`, the name this product goes by")
        return self.declared_product

    def design(self, revision: str) -> Design | None:
        # Not tracked in `revisions` either, `witness`'s own reason.
        return self.declared_design

    def prototype_files(self, revision: str, design: Design) -> PrototypeListing:
        # Not tracked in `revisions` either; `listed` is what a test injects.
        return self.declared_prototype

    def docs(self, revision: str) -> Docs | None:
        # Not tracked in `revisions` either, `witness`'s own reason.
        return self.declared_docs

    def docs_pathspecs(self, block: Docs) -> tuple[str, ...]:
        # The real spelling, `core.knowledge`'s own: the fake agrees with the adapter.
        return tuple(f":(glob){path}" for path in block.paths)

    def generated(self, revision: str) -> tuple[str, ...]:
        return self.declared_generated


class MemoryCommands:
    """Answers each command from its queue, green when the queue is empty or missing;
    `ran` keeps (cwd, command).

    Safe to call from several threads (the parallel gate does): a lock guards `ran` and
    the queues. `in_flight` counts the calls inside `run` now and `high_water` the most
    there ever were at once. `holds` maps a command to a `threading.Event`: that call
    waits inside `run` until the test sets it (never a `sleep` as a proof). `raises`
    lists commands whose call raises `RuntimeError`. `completed` keeps every command
    whose call has left `run`, raised or not, in the order they left. With none of these
    options the behaviour is the plain one."""

    HOLD_LIMIT_S = 10.0  # a test that forgets to release must fail, not hang the suite

    def __init__(
        self,
        *,
        holds: dict[str, threading.Event] | None = None,
        raises: set[str] | None = None,
        **queues: list[CommandResult],
    ) -> None:
        self.queues = {k: list(v) for k, v in queues.items()}
        self.ran: list[tuple[Path, str]] = []
        # The `env` each run received, parallel to `ran`: None when the caller passed none.
        self.envs: list[Mapping[str, str] | None] = []
        self.holds = holds or {}
        self.raises = raises or set()
        self.in_flight = 0
        self.high_water = 0
        self.completed: list[str] = []
        self._changed = threading.Condition()

    def wait_until(self, predicate: Callable[[], bool], timeout_s: float = 5.0) -> bool:
        """Block until `predicate` holds over this fake's state; False on timeout."""
        with self._changed:
            return self._changed.wait_for(predicate, timeout_s)

    def run(
        self,
        cwd: Path,
        command: str,
        timeout_s: float,
        *,
        env: Mapping[str, str] | None = None,
    ) -> CommandResult:
        with self._changed:
            self.ran.append((cwd, command))
            self.envs.append(env)
            self.in_flight += 1
            self.high_water = max(self.high_water, self.in_flight)
            self._changed.notify_all()
        try:
            if (hold := self.holds.get(command)) is not None:
                hold.wait(self.HOLD_LIMIT_S)
            if command in self.raises:
                raise RuntimeError(f"{command} blew up")
            with self._changed:
                queue = self.queues.get(command)
                return queue.pop(0) if queue else CommandResult(0, "ok")
        finally:
            with self._changed:
                self.in_flight -= 1
                self.completed.append(command)
                self._changed.notify_all()


class MemorySampleApp:
    """PM's early final validation's own sample app (ADR-0040), without a real process:
    `result` is handed back from `start` as scripted, a handle by default -- a test that
    wants a refusal passes a `str`. `stopped` keeps every handle `stop` was called with,
    in order, so a test can tell the app never outlived the node."""

    def __init__(self, result: SampleAppHandle | NotReady | str | None = None) -> None:
        default = SampleAppHandle(lines=("Listening on http://localhost:4242",), token=None)
        self.result = result or default
        self.started: list[tuple[str, Path]] = []
        self.stopped: list[SampleAppHandle] = []

    def start(self, command: str, cwd: Path) -> SampleAppHandle | NotReady | str:
        self.started.append((command, cwd))
        return self.result

    def stop(self, handle: SampleAppHandle) -> None:
        self.stopped.append(handle)


class MemoryInbox:
    def __init__(
        self,
        *,
        open_issues: list[tuple[str, str]] | None = None,
        task_errors: set[int] | None = None,
        unseeded_body: str | None = None,
        **issues: TaskInput,
    ) -> None:
        self.issues = issues
        # GH-1104: with a string, `task` of a number no scenario seeded answers an issue with this
        # body (the current body a delivery reads); with `None` it raises `KeyError` as ever.
        self.unseeded_body = unseeded_body
        # `(url, body)` pairs `open_issues()` hands back: a stack review's own read
        # seam, never filtered here -- the caller matches the marker (ADR-0034).
        self._open_issues = open_issues or []
        # GH-142: a number here makes `task` raise `ValueError` (the shape a `gh`
        # failure or an unreadable body takes), the same pattern `MemoryTracker.
        # state_errors` already uses for `issue_state` -- a declared rejected input,
        # never an accidental `KeyError` off an inbox a scenario forgot to seed.
        self.task_errors = task_errors or set()
        # GH-809: a number here makes `task` raise this very exception (a sentinel message, an
        # `OSError`), and `task_calls` counts the reads, as `refs_calls` does for the listing.
        self.task_exceptions: dict[int, Exception] = {}
        self.task_calls = 0
        # GH-464: the flake path's own read. `refs` seeds it with titled issues, `refs_error`
        # makes it raise, `refs_calls` counts how often a path listed (none below the threshold).
        self.refs: list[IssueRef] | None = None
        self.refs_error: Exception | None = None
        self.refs_calls = 0

    def task(self, number: int) -> TaskInput:
        self.task_calls += 1
        if number in self.task_exceptions:
            raise self.task_exceptions[number]
        if number in self.task_errors:
            raise ValueError(f"issue #{number} has no body; the roles need a description")
        if self.unseeded_body is not None and str(number) not in self.issues:
            return {"id": f"GH-{number}", "title": "", "description": self.unseeded_body}
        return self.issues[str(number)]

    def task_id(self, number: int) -> str:
        return f"GH-{number}"

    def issue_of(self, task_id: str) -> int | None:
        return int(task_id[3:]) if task_id.startswith("GH-") else None

    def open_issues(self) -> list[tuple[str, str]]:
        return self._open_issues

    def open_issue_bodies(self) -> list[tuple[str, str]]:
        return self._open_issues

    def open_issue_refs(self) -> list[IssueRef]:
        """What `GhInbox.open_issue_refs` hands back: `refs` when a test seeds them, else the
        `(url, body)` pairs with no title. `refs_error` makes it raise, the shape a saturated
        list or a `gh` failure takes."""
        self.refs_calls += 1
        if self.refs_error is not None:
            raise self.refs_error
        if self.refs is not None:
            return list(self.refs)
        return [IssueRef(url, "", body) for url, body in self._open_issues]


@dataclasses.dataclass(frozen=True)
class BranchCommit:
    """A non-merge commit of the branch in `MemoryWorkspace.branch_commits`: the paths it
    `adds`, the `(path, text)` lines it added and the master sha whose tree it was made
    on (the one it last merged)."""

    sha: str
    adds: tuple[str, ...]
    lines: tuple[tuple[str, str], ...]
    master: str
    # The paths it deleted (a renumber commit moves a file: the old path is gone from its
    # tree, as git has it).
    removes: tuple[str, ...] = ()


class MemoryWorkspace:
    """Branches and worktrees as names. A Developer's commit is simulated by adding
    its checkout path to `moved` before the run: `head` then differs from the base.
    A path in `dirty` has untracked files and one in `uncommitted` has changes to
    tracked ones; only the second makes a version `+dirty`. `existing_branches` maps an
    existing branch to (head, base) for the checks of a resume and for `branches`,
    `rename_branch`; `checkouts` are the worktrees on disk."""

    ROOT = Path("/memory/worktrees")
    # GH-315: when a test sets it, every removal appends `kind:name` to a list shared with a
    # `FakeReaper`, so the order of reap and removal is observable.
    journal: list[str] | None = None

    def __init__(self) -> None:
        # Path -> the repository it belongs to; a path outside it is in none.
        self.repositories: dict[Path, Path] = {}
        self.moved: set[Path] = set()
        # Checkout path -> the index files last written into it (`write_index`).
        self.indexes: dict[Path, dict[str, str]] = {}
        self.dirty: set[Path] = set()
        self.uncommitted: set[Path] = set()
        # Paths with no `.git` (`is_checkout` is True for every other one, GH-824).
        self.not_checkouts: set[Path] = set()
        # Paths whose HEAD is on no ref (`head_on_a_ref` is True for every other one).
        self.off_refs: set[Path] = set()
        # What `checkout_size` answers per path, 0 for every other one.
        self.checkout_sizes: dict[Path, int] = {}
        # ADR-0065: the tree a checkout holds (scripted per path; `tree:<path>` otherwise),
        # the setup-tree records `record_setup_tree` made and each call in order.
        self.trees: dict[Path, str] = {}
        self.setup_trees: dict[Path, str] = {}
        self.setup_records: list[Path] = []
        # What `tree_changes` answers between the setup tree and the head, and each call.
        self.tree_paths: tuple[str, ...] = ()
        self.tree_reads: list[tuple[Path, str, str]] = []
        # GH-358: what `differs_outside` answers, and each call; `restore_clean` calls.
        self.outside_differs = False
        self.outside_reads: list[tuple[Path, str, str, str]] = []
        self.restored: list[Path] = []
        self.resets: list[tuple[Path, str]] = []
        self.commits: list[tuple[Path, str]] = []
        self.merges: list[tuple[Path, str]] = []
        # GH-463: the `message` of every `merge`, in order, and the sha each
        # `refs/agentic-ci-dispatch/` ref holds on the fake remote.
        self.merge_messages: list[str | None] = []
        self.dispatch_refs: dict[str, str] = {}
        # Branches whose merge does not apply, as a real conflict would.
        self.conflicts: set[str] = set()
        # GH-492: branches `merge` refuses without any unmerged path (`MergeFailed`).
        self.failed_merges: set[str] = set()
        # The text git gave for a branch in `failed_merges`; `refused: <branch>` by default.
        self.failed_merge_reasons: dict[str, str] = {}
        # `merge_keeping_conflicts` calls, and the paths a scripted conflict leaves
        # (`x.py` when a branch is in `conflicts` but not given here). A branch in
        # `refused_branches` conflicts with nothing to resolve: a refusal with no
        # conflicted path at all, the `unmergeable`-immediately case.
        self.kept_merges: list[tuple[Path, str]] = []
        # GH-239: `merge_upstream_into`'s answer per upstream sha, its `GitError` text and
        # each call.
        self.upstream_merges: dict[str, UpstreamMerge] = {}
        self.upstream_merge_error: str | None = None
        self.upstream_merge_calls: list[tuple[Path, str]] = []
        # GH-267: a clean `merge_upstream_into` leaves `upstream_sha` an ancestor of the
        # head (as git does); a test sets this to script a merge that brings nothing in.
        self.merge_brings_nothing = False
        # GH-267: the MERGE_HEAD a checkout holds (a scripted conflict sets it, as git
        # does; a test may preset one), and each `abort_merge` call in `events` order.
        self.merge_heads: dict[Path, str] = {}
        self.merge_head_error: str | None = None
        self.abort_error: str | None = None
        # GH-392: the checkouts a test declares mid-merge (or conflicted) for `merge_in_progress`,
        # each ask in order, and a text that makes it raise `GitError` instead of answering.
        self.merges_in_progress: set[Path] = set()
        self.merge_in_progress_asks: list[Path] = []
        self.merge_in_progress_error: str | None = None
        self.commit_all_error: str | None = None
        # The documents `commit_archived_document` put on an archived ref, `(ref, path) -> text`,
        # each commit made `(ref, path, message)`, and a text that makes it raise `GitError`.
        self.archived_documents: dict[tuple[str, str], str] = {}
        self.archived_document_commits: list[tuple[str, str, str]] = []
        self.archived_document_error: str | None = None
        self.aborted: list[Path] = []
        self.conflict_paths: dict[str, tuple[str, ...]] = {}
        self.refused_branches: set[str] = set()
        # `dependency_state` calls, and the states scripted per branch, one queue each:
        # successive calls pop the next scripted state, the last one repeating once the
        # queue is down to it (a branch's pre-run call and its post-delivery scan often
        # need to answer differently). A branch with none reads as not yet landed and
        # nothing in progress, so the fake's default is "attempt the merge", the same
        # thing every dependency does today.
        self.dependency_state_calls: list[tuple[Path, str, tuple[str, ...]]] = []
        self.dependency_states: dict[str, list[DependencyState]] = {}
        self.pushed: list[str] = []
        # GH-229: the pushes that went through, `(branch, lease)`, in order; `leases`
        # above also holds the ones a stale lease refused.
        self.pushes: list[tuple[str, str | None]] = []
        # GH-229: master as a tree a test moves with `advance_master`, `master_trees` being
        # every file master held at each of its shas; the branch's own non-merge commits,
        # which `added_adrs`, `added_lines` and `tree_names` answer from, and each ask.
        self.master_sha = "master0"
        # GH-229: when True, `commit_paths` is also a commit of the branch -- what the
        # worktree holds at each path it names becomes `show`'s text at the new head, and
        # `full_head` answers that head -- so a renumber is visible to the reads after it.
        self.track_commits = False
        # The instant each commit was made, by ref: what `commit_date` answers.
        self.commit_dates: dict[str, str] = {}
        # GH-229: branch commits get 40-hex ids when True, the form the merge decision
        # requires of a pull request head (`full_commit_id`).
        self.full_shas = False
        self.master_trees: dict[str, tuple[str, ...]] = {"master0": ()}
        self.branch_commits: list[BranchCommit] = []
        self.added_adrs_calls: list[tuple[str, str]] = []
        # GH-611: `adr_first_date`'s answer per path (absent is `None`) and each ask.
        self.first_dates: dict[str, date] = {}
        self.first_date_calls: list[tuple[str, str]] = []
        self.added_lines_calls: list[tuple[str, str, tuple[str, ...]]] = []
        self.paths_naming_calls: list[tuple[str, str]] = []
        self.commit_texts: dict[str, str] = {}  # GH-579: a tracked commit's message, by sha
        self.tree_names_calls: list[tuple[str, str]] = []
        # GH-262: each `base_of` ask (a `git config --get` on the real adapter), in order.
        self.base_of_calls: list[str] = []
        # GH-216: `contains`'s answer per `(head, master)` -- absent is `unknown`, which
        # the caller counts as stale -- and each ask, in order.
        self.containment: dict[tuple[str, str], Containment] = {}
        # What every pair not in `containment` answers: the merge tests script one answer.
        self.contains_answer: Containment = "unknown"
        self.contains_calls: list[tuple[str, str]] = []
        # GH-255: `merge_conflicts`'s answer per `(head, master)` -- an unscripted pair is
        # `None`, unread -- and each ask, in order. (`conflicts` is the merge-refusal set.)
        self.conflict_answers: dict[tuple[str, str], bool | None] = {}
        self.conflict_probes: list[tuple[str, str]] = []
        # GH-1229: the conflicting paths the probe of a pair reads, when it conflicts.
        self.conflict_probe_paths: dict[tuple[str, str], tuple[str, ...]] = {}
        # GH-334: `merge_base`'s answer per `(left, right)` -- an unscripted pair answers
        # `MERGE_BASE` -- and each ask; `merge_base_error` makes it raise `GitError`.
        self.merge_bases: dict[tuple[str, str], str] = {}
        self.merge_base_asks: list[tuple[str, str]] = []
        self.merge_base_error: str | None = None
        # GH-603: `owned_drift`'s answer per `(head, master_sha)` (nothing when unscripted),
        # its asks `(head, master_sha, pathspecs)`, and a text that makes it raise `GitError`.
        self.owned_drifts: dict[tuple[str, str], tuple[str, ...]] = {}
        self.owned_drift_asks: list[tuple[str, str, tuple[str, ...]]] = []
        self.owned_drift_error: str | None = None
        # GH-603: each `restore_owned` call `(path, source, paths, message)`, the head it
        # answers, and a text that makes it raise `GitError`.
        self.restore_owned_calls: list[tuple[Path, str, tuple[str, ...], str]] = []
        self.restored_head = "restored"
        self.restore_owned_error: str | None = None
        # GH-603: each `settle_owned` call `(path, paths, source)` and its `GitError` text.
        self.settle_owned_calls: list[tuple[Path, tuple[str, ...], str]] = []
        self.settle_owned_error: str | None = None
        # GH-603: each `merge_settling` call `(path, branch, paths, source)` and the refusal
        # scripted per branch (a clean merge when absent).
        self.merge_settling_calls: list[tuple[Path, str, tuple[str, ...], str]] = []
        self.settling_refusals: dict[str, MergeConflict | MergeFailed] = {}
        # GH-603: `ancestry`'s answer per `(ours, theirs)` (`diverged` when unscripted), its
        # asks, and a text that makes it raise `GitError`.
        self.ancestries: dict[tuple[str, str], Ancestry] = {}
        self.ancestry_asks: list[tuple[str, str]] = []
        self.ancestry_error: str | None = None
        # The `lease` every `push` received, in order (the failed ones too); `remote_tips`
        # is what `remote_tip` answers per branch (absent is `None`, the remote has none),
        # `remote_tip_error` makes it raise `GitError`, and `remote_tip_calls` is each ask.
        self.leases: list[str | None] = []
        self.remote_tips: dict[str, str] = {}
        self.remote_tip_error: str | None = None
        self.remote_tip_calls: list[tuple[Path, str]] = []
        # The `bounded` flag of each `remote_tip` ask, in the same order as `remote_tip_calls`.
        self.remote_tip_bounded: list[bool] = []
        # GH-376: `ci_refs` is the sha each `agentic-ci/` ref holds on the fake remote;
        # `ci_ref_calls` is every `publish_ci_ref` / `remote_refs` / `delete_remote_ref`
        # as `(verb, argument)`, and `ci_ref_error` makes each of them raise `GitError`.
        self.ci_refs: dict[str, str] = {}
        self.ci_ref_calls: list[tuple[str, str]] = []
        self.ci_ref_error: str | None = None
        # `(path, relatives, message)` of every `commit_paths`, and `events`: that call and
        # every `push`, in order, so a test says which came first (GH-203).
        self.path_commits: list[tuple[Path, tuple[str, ...], str]] = []
        self.events: list[str] = []
        # Raises `GitError` from `push` for its first N calls / always from `commit_paths`
        # and `cleanup` when set: the failures a delivery must name or swallow.
        self.push_failures = 0
        self.commit_paths_error: str | None = None
        self.cleanup_error: str | None = None
        # `(ref, relative)` -> the text `show` answers; absent is `None`.
        self.files: dict[tuple[str, str], str] = {}
        self.cleaned: list[str] = []
        self._looks: dict[Path, int] = {}
        self.existing_branches: dict[str, tuple[str, str]] = {}
        # `rename_branch` calls, oldest first.
        self.renamed: list[tuple[str, str]] = []
        # `create_branch` calls `(name, sha)`, oldest first, the refused ones included.
        self.created: list[tuple[str, str]] = []
        # Paths (as `is_ignored`'s own `relative` argument) a test declares ignored by
        # the product's `.gitignore`; empty is a product that ignores nothing.
        self.ignored: set[str] = set()
        self.ignored_checks: list[tuple[Path, str]] = []
        # `sha`s a test declares already landed; `is_ancestor` answers True for those
        # alone. Every call is kept too (GH-137's own blocker/launch predicates).
        self.ancestors: set[str] = set()
        self.ancestor_checks: list[tuple[Path, str, str]] = []
        # GH-204: `ref` -> the shas `is_ancestor` answers True for against that ref alone,
        # consulted before `ancestors` (a remote tip inside an archive but not inside HEAD).
        self.ancestors_by_ref: dict[str, set[str]] = {}
        # GH-137 blocking finding: a `sha` here makes `is_ancestor` raise `GitError`
        # instead of answering, the real-git-failure case a stale/unknown object must
        # not be confused with ("ante la duda, no lanza" needs a rejected-input test
        # for this, not only for the known-false case `ancestors` already covers).
        self.ancestor_errors: set[str] = set()
        # Revs `full_sha` cannot resolve.
        self.unresolvable: set[str] = set()
        # GH-681: a `ref` here makes `is_ancestor` raise `GitError` for that ref alone, whatever
        # the sha (`ancestor_errors` keys on the sha, so it cannot tell two heads apart).
        self.ancestor_ref_errors: set[str] = set()
        # GH-408: the first-parent line `first_parent_commits` answers, oldest first (whatever
        # the range asked), the asks it got, and a message that makes it raise `GitError`.
        self.first_parent_line: tuple[rules.Commit, ...] = ()
        self.first_parent_asks: list[tuple[str, str]] = []
        self.first_parent_error: str | None = None
        self.first_parent_since_answer: tuple[str, ...] | None = None
        self.first_parent_since_asks: list[tuple[str, str, int]] = []
        # GH-589: what `merge_resolution` answers per merge sha (`""` for one with no entry:
        # it needed no resolution), the merges asked, and what `git_version` answers. A
        # version below `REMERGE_DIFF_MIN_GIT` or `None` makes `merge_resolution` raise
        # `RemergeDiffUnsupported`, as the real one; `merge_resolution_error` makes it raise
        # `GitError` instead, per merge sha.
        self.merge_resolutions: dict[str, str] = {}
        self.merge_resolution_asks: list[str] = []
        self.merge_resolution_errors: dict[str, str] = {}
        self.git_version_answer: tuple[int, int] | None = (2, 43)
        # What `upstream()` answers (the poller's blocker tip, GH-180) and how many times
        # it was asked: the real one fetches, so "once per round, and only when a blocker
        # needs it" is a count.
        self.upstream_answer = Upstream("HEAD", "a" * 40, None)
        self.upstream_calls = 0
        # GH-1296: what `heal_objects` answers or raises, and the calls it got, in order with
        # nothing else: a test reads that it is asked before any other workspace call.
        self.heal_answer = HealReport("none", 0, "")
        self.heal_error: CheckoutCorrupt | None = None
        self.journal_heal: list[str] = []
        # GH-420: what `fast_forward_view` answers (a clean checkout by default), the shas it
        # was asked about, and a message that makes it raise `GitError`.
        self.fast_forward_answer = FastForwardView(True, frozenset(), frozenset())
        self.fast_forward_asks: list[str] = []
        self.fast_forward_error: str | None = None
        self.checkouts: list[Path] = []
        # GH-297: `build_slice`'s and `integration_paths`'s scripts and their calls.
        self.slice_conflicts: set[str] = set()
        self.slice_head = "5" * 40
        self.slice_builds: list[tuple[Path, str, tuple[str, ...], str]] = []
        self.integration_work: frozenset[str] = frozenset()
        self.integration_conflicts = False
        self.integration_reads: list[tuple[Path, tuple[str, ...], str, str | None]] = []
        # The worktrees this fake has made, as a real one has them on disk.
        self.on_disk: set[Path] = set()
        self.discarded: list[Path] = []
        # Every checkout asked for, in order: real ones take a lock on the same `.git`,
        # so who asks and when is what the fan-in exists to keep serial.
        self.checkouts_made: list[str] = []
        self.pruned = 0
        self.fetched_commits: list[str] = []
        # Shas `fetch_commit` cannot bring in, and where each stacked branch started (GH-858).
        self.unfetchable: set[str] = set()
        self.fetch_error: str | None = None  # GH-1296: a message that makes `fetch_commit` raise
        self.started: dict[str, str] = {}
        self.diff_reads: list[tuple[str, str]] = []
        self.diff_paths: tuple[str, ...] = ()
        # GH-1290: `changed_paths`'s answer per head (wins over `diff_paths`), and the heads
        # for which it raises `GitError`.
        self.diff_paths_by_head: dict[str, tuple[str, ...]] = {}
        self.diff_error_heads: set[str] = set()
        # GH-591: what `touched_paths` answers (renames as both paths, deletions included), the
        # text that makes it raise `GitError`, and each call.
        self.touched: tuple[str, ...] = ()
        # GH-681: `touched_paths`'s answer per `(base, head)`, consulted before `touched`.
        self.touched_by: dict[tuple[str, str], tuple[str, ...]] = {}
        # GH-681: a `head` here makes `touched_paths` raise `GitError` for that head alone.
        self.touched_head_errors: set[str] = set()
        self.touched_error: str | None = None
        self.touched_reads: list[tuple[str, str]] = []
        # GH-473: what `changed_lines` answers, and each call.
        self.diff_lines = 0
        self.line_reads: list[tuple[str, str]] = []
        self.numstat_rows: tuple[NumstatRow, ...] = ()
        self.numstat_reads: list[tuple[str, str]] = []
        # GH-420: what `introduced_paths` answers (or raises as a `GitError`), each ask as
        # (base, head, against), and the sha `fetched_upstream` reads (None: no upstream).
        self.introduced: tuple[str, ...] = ()
        self.introduced_error: str | None = None
        self.introduced_reads: list[tuple[str, str, str | None]] = []
        self.fetched_upstream_sha: str | None = "upstream-tip"
        # `gain_paths`: what master gained per (older, newer), and every pair asked in order.
        # A pair with no entry raises `GitError`, the way an unknown sha does; an entry may
        # also be an exception to raise.
        self.gains: dict[tuple[str, str], tuple[str, ...] | Exception] = {}
        self.gain_reads: list[tuple[str, str]] = []
        self.detached: list[str] = []
        # GH-318: the names `checkout_names(prefix)` answers (the `perf-*` a hard kill left), and
        # a text that makes `detached_checkout` raise it as a `GitError`.
        self.stale_checkouts: list[str] = []
        self.checkout_error: str | None = None
        self.removed_checkouts: list[str] = []
        # GH-318: each `overlay` call as (checkout, sha, paths).
        self.overlays: list[tuple[Path, str, tuple[str, ...]]] = []

    def repository_at(self, path: Path) -> Path | None:
        return self.repositories.get(Path(path))

    def task_checkout(self, task_id: str, start: Callable[[], str] | None = None) -> Checkout:
        branch = rules.task_branch(task_id)
        path = self.ROOT / task_id
        # As the real one: the start is asked only for a branch not made yet, and its sha is
        # the base. Without one, the default base.
        if start is not None and branch not in self.checkouts_made:
            self.started[branch] = start()
            return self._made(branch, path, self.started[branch])
        if branch in self.started:
            return self._made(branch, path, self.started[branch])
        return self._made(branch, path, "base0")

    def subtask_checkout(self, task_id: str, subtask_id: str) -> Checkout:
        branch = rules.subtask_branch(task_id, subtask_id)
        return self._made(branch, self.ROOT / f"{task_id}.{subtask_id}", "base1")

    def _made(self, branch: str, path: Path, base: str) -> Checkout:
        # As the real one: only the ask that made the worktree says so, so the setup
        # runs once, and a discarded one is made again.
        created = path not in self.on_disk
        self.checkouts_made.append(branch)
        self.on_disk.add(path)
        return Checkout(branch, path, base, created=created)

    def discard(self, path: Path) -> None:
        self._noted("discard", path.name)
        self.discarded.append(path)
        self.on_disk.discard(path)

    def write_index(self, path: Path, files: dict[str, str]) -> None:
        self.indexes[path] = dict(files)

    def head(self, path: Path) -> str:
        # A path in `moved` advances on every look, as a branch someone commits to.
        if path not in self.moved:
            return "base"
        self._looks[path] = self._looks.get(path, 0) + 1
        return f"head{self._looks[path]}"

    def full_sha(self, path: Path, rev: str) -> str:
        """A distinct, deterministic 40-hex sha per `rev`, so a test compares values; a rev in
        `unresolvable` raises `GitError` like a rev git cannot resolve."""
        if rev in self.unresolvable:
            raise GitError(f"git rev-parse --verify {rev} failed: scripted")
        return hashlib.sha1(rev.encode()).hexdigest()

    def full_head(self, path: Path) -> str:
        """A look like `head`: on a moved path each call to either verb advances the same
        counter; production reads are side-effect free. With `track_commits`, the last
        commit of the branch."""
        if self.track_commits and self.branch_commits:
            return self.branch_commits[-1].sha
        return self.head(path)

    def tree(self, path: Path) -> str:
        return self.trees.get(path, f"tree:{path}")

    def record_setup_tree(self, path: Path) -> None:
        self.setup_records.append(path)
        self.setup_trees[path] = self.tree(path)

    def setup_tree(self, path: Path) -> str | None:
        return self.setup_trees.get(path)

    def tree_changes(self, path: Path, old: str, new: str) -> tuple[str, ...]:
        self.tree_reads.append((path, old, new))
        return self.tree_paths

    def is_clean(self, path: Path) -> bool:
        return path not in self.dirty and path not in self.uncommitted

    def differs_outside(self, path: Path, verified: str, head: str, excluded: str) -> bool:
        self.outside_reads.append((path, verified, head, excluded))
        return self.outside_differs

    def restore_clean(self, path: Path) -> None:
        self.restored.append(path)
        self.dirty.discard(path)
        self.uncommitted.discard(path)

    def reset_hard(self, path: Path, sha: str) -> None:
        """GH-544: with `track_commits`, the branch loses every commit after `sha`."""
        self.resets.append((path, sha))
        if self.track_commits:
            known = [commit.sha for commit in self.branch_commits]
            if sha in known:
                del self.branch_commits[known.index(sha) + 1 :]

    def is_committed(self, path: Path) -> bool:
        return path not in self.uncommitted

    def head_on_a_ref(self, path: Path) -> bool:
        return path not in self.off_refs

    def merge(
        self, path: Path, branch: str, message: str | None = None
    ) -> MergeConflict | MergeFailed | None:
        """A branch in `conflicts` merges with a content conflict (`MergeConflict`, paths
        from `conflict_paths`, `x.py` by default); one in `failed_merges` is refused with
        no unmerged path (`MergeFailed`, GH-492)."""
        self.merges.append((path, branch))
        self.merge_messages.append(message)
        if branch in self.failed_merges:
            return MergeFailed(self.failed_merge_reasons.get(branch, f"refused: {branch}"))
        if branch in self.conflicts:
            return MergeConflict(
                self.conflict_paths.get(branch, ("x.py",)), f"CONFLICT in {branch}"
            )
        return None

    def build_slice(self, path: Path, master: str, heads: Sequence[str], branch: str) -> str | None:
        """GH-297: a head in `slice_conflicts` makes the build answer `None`, a clean one
        the sha in `slice_head` (a fixed one by default). Every call is in `slice_builds`."""
        self.slice_builds.append((path, master, tuple(heads), branch))
        if any(head in self.slice_conflicts for head in heads):
            return None
        return self.slice_head

    def integration_paths(
        self, path: Path, heads: Sequence[str], task_head: str, *, master: str | None = None
    ) -> frozenset[str] | None:
        """GH-297: what `integration_work` holds, `None` when `integration_conflicts` is set."""
        self.integration_reads.append((path, tuple(heads), task_head, master))
        return None if self.integration_conflicts else self.integration_work

    def merge_upstream_into(self, checkout: Path, upstream_sha: str) -> UpstreamMerge:
        """GH-239: a scripted answer per `upstream_sha` in `upstream_merges`, a clean merge
        otherwise; `upstream_merge_error` makes it raise `GitError` the way a refusal that
        is not a conflict does. Every call is in `upstream_merge_calls`."""
        self.upstream_merge_calls.append((checkout, upstream_sha))
        if self.upstream_merge_error is not None:
            raise GitError(self.upstream_merge_error)
        scripted = self.upstream_merges.get(upstream_sha)
        if scripted is not None:
            if not scripted.clean:
                self.merge_heads[checkout] = upstream_sha
            elif not self.merge_brings_nothing:
                self.ancestors.add(upstream_sha)
            return scripted
        if not self.merge_brings_nothing:
            self.ancestors.add(upstream_sha)
        return UpstreamMerge(clean=True, conflicted=(), head=self.full_head(checkout))

    def merge_keeping_conflicts(self, path: Path, branch: str) -> MergeOutcome:
        self.kept_merges.append((path, branch))
        if branch in self.refused_branches:
            return MergeOutcome(reason=f"refused: {branch}")
        if branch in self.conflicts:
            paths = self.conflict_paths.get(branch, ("x.py",))
            return MergeOutcome(reason=f"CONFLICT in {branch}", conflicted_paths=paths)
        return MergeOutcome(reason=None)

    def owned_drift(
        self, path: Path, head: str, master_sha: str, pathspecs: Sequence[str]
    ) -> tuple[str, ...]:
        self.owned_drift_asks.append((head, master_sha, tuple(pathspecs)))
        if self.owned_drift_error is not None:
            raise GitError(self.owned_drift_error)
        return self.owned_drifts.get((head, master_sha), ())

    def restore_owned(self, path: Path, source: str, paths: Sequence[str], message: str) -> str:
        self.restore_owned_calls.append((path, source, tuple(paths), message))
        if self.restore_owned_error is not None:
            raise GitError(self.restore_owned_error)
        return self.restored_head

    def settle_owned(self, path: Path, paths: Sequence[str], source: str) -> None:
        self.settle_owned_calls.append((path, tuple(paths), source))
        if self.settle_owned_error is not None:
            raise GitError(self.settle_owned_error)

    def merge_settling(
        self, path: Path, branch: str, paths: Sequence[str], source: str
    ) -> MergeConflict | MergeFailed | None:
        self.merge_settling_calls.append((path, branch, tuple(paths), source))
        return self.settling_refusals.get(branch)

    def ancestry(self, path: Path, ours: str, theirs: str) -> Ancestry:
        self.ancestry_asks.append((ours, theirs))
        if self.ancestry_error is not None:
            raise GitError(self.ancestry_error)
        return self.ancestries.get((ours, theirs), "diverged")

    def merge_in_progress(self, path: Path) -> bool:
        self.merge_in_progress_asks.append(path)
        if self.merge_in_progress_error is not None:
            raise GitError(self.merge_in_progress_error)
        return path in self.merges_in_progress or path in self.merge_heads

    def merge_head(self, path: Path) -> str | None:
        if self.merge_head_error is not None:
            raise GitError(self.merge_head_error)
        return self.merge_heads.get(path)

    def abort_merge(self, path: Path) -> None:
        if self.merge_heads.get(path) is None:
            return
        self.events.append("abort_merge")
        self.aborted.append(path)
        if self.abort_error is not None:
            raise GitError(self.abort_error)
        del self.merge_heads[path]

    def dependency_state(self, path: Path, branch: str, paths: Sequence[str]) -> DependencyState:
        self.dependency_state_calls.append((path, branch, tuple(paths)))
        queue = self.dependency_states.get(branch)
        if not queue:
            return DependencyState(False, False, ())
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def commit_all(self, path: Path, message: str) -> str | None:
        if self.commit_all_error is not None:
            raise GitError(self.commit_all_error)
        self.commits.append((path, message))
        return "c1"

    def commit_archived_document(
        self, ref: str, relative: str, text: str, message: str
    ) -> str | None:
        """As the adapter: refuses a ref outside `archive/`, is idempotent on the same text,
        and fails with `archived_document_error` when a test sets it."""
        self.events.append("commit_archived_document")
        if self.archived_document_error is not None:
            raise GitError(self.archived_document_error)
        if not ref.removeprefix("refs/heads/").startswith("archive/"):
            raise GitError(f"{ref} is not an archived ref")
        if self.archived_documents.get((ref, relative)) == text:
            return None
        self.archived_documents[(ref, relative)] = text
        self.archived_document_commits.append((ref, relative, message))
        return "c3"

    def commit_paths(self, path: Path, relatives: Sequence[str], message: str) -> str | None:
        self.events.append("commit_paths")
        if self.commit_paths_error is not None:
            raise GitError(self.commit_paths_error)
        self.path_commits.append((path, tuple(relatives), message))
        if self.track_commits:
            sha = self._commit_branch(path, relatives)
            self.commit_texts[sha] = message
            return sha
        return "c2"

    def commit_messages(self, base: str, head: str) -> str:
        """GH-579: the messages of the tracked commits after `base` up to `head`, oldest first."""
        shas = [commit.sha for commit in self.branch_commits]
        start = shas.index(base) + 1 if base in shas else 0
        end = shas.index(head) + 1 if head in shas else len(shas)
        return "\n".join(self.commit_texts.get(sha, "") + "\n" for sha in shas[start:end])

    def _branch_sha(self) -> str:
        count = len(self.branch_commits)
        return f"{0xB000 + count:040x}" if self.full_shas else f"branch{count}"

    def _commit_branch(self, path: Path, relatives: Sequence[str]) -> str:
        """GH-229: the branch's next commit from what the worktree holds at `relatives`."""
        previous = self.branch_commits[-1].sha if self.branch_commits else ""
        adds: list[str] = []
        removes: list[str] = []
        lines: list[tuple[str, str]] = []
        texts: dict[str, str] = {}
        for relative in relatives:
            target = path / relative
            before = self.show(previous, relative)
            if not target.exists():
                removes.append(relative)
                continue
            text = target.read_text(encoding="utf-8")
            texts[relative] = text
            if before is None:
                adds.append(relative)
            known = set((before or "").splitlines())
            lines.extend((relative, line) for line in text.splitlines() if line not in known)
        sha = self._branch_sha()
        self.branch_commits.append(
            BranchCommit(sha, tuple(adds), tuple(lines), self.master_sha, tuple(removes))
        )
        for relative, text in texts.items():
            self.files[(sha, relative)] = text
        return sha

    def push(self, branch: str, *, lease: str | None = None) -> None:
        self.events.append("push")
        self.leases.append(lease)
        # The fake leaves `remote_tips` to the test, which moves the tip by hand.
        if lease is not None and self.remote_tips.get(branch) != lease:
            raise GitError("git push -u origin failed: stale info (lease)")
        if self.push_failures > 0:
            self.push_failures -= 1
            raise GitError("git push -u origin failed: scripted")
        self.pushed.append(branch)
        self.pushes.append((branch, lease))

    def remote_tip(self, path: Path, branch: str, *, bounded: bool = False) -> str | None:
        self.remote_tip_calls.append((path, branch))
        self.remote_tip_bounded.append(bounded)
        if self.remote_tip_error is not None:
            raise GitError(self.remote_tip_error)
        return self.remote_tips.get(branch)

    def publish_ci_ref(self, path: Path, ref: str) -> None:
        self.ci_ref_calls.append(("publish", ref))
        if self.ci_ref_error is not None:
            raise GitError(self.ci_ref_error)
        self.ci_refs[ref] = self.head(path)

    def delete_ci_ref(self, path: Path, ref: str) -> None:
        self.ci_ref_calls.append(("delete_ci", ref))
        if self.ci_ref_error is not None:
            raise GitError(self.ci_ref_error)
        self.ci_refs.pop(ref, None)

    def publish_dispatch_ref(self, path: Path, ref: str) -> None:
        self.ci_ref_calls.append(("publish_dispatch", ref))
        if self.ci_ref_error is not None:
            raise GitError(self.ci_ref_error)
        self.dispatch_refs[ref] = self.head(path)

    def delete_dispatch_ref(self, ref: str) -> None:
        self.ci_ref_calls.append(("delete_dispatch", ref))
        if self.ci_ref_error is not None:
            raise GitError(self.ci_ref_error)
        if ref not in self.dispatch_refs:
            raise GitError(f"git push origin --delete {ref} failed: no such ref")
        del self.dispatch_refs[ref]

    def remote_dispatch_refs(self) -> tuple[str, ...]:
        self.ci_ref_calls.append(("list_dispatch", ""))
        if self.ci_ref_error is not None:
            raise GitError(self.ci_ref_error)
        return tuple(self.dispatch_refs)

    def remote_refs(self, prefix: str) -> tuple[str, ...]:
        self.ci_ref_calls.append(("list", prefix))
        if self.ci_ref_error is not None:
            raise GitError(self.ci_ref_error)
        return tuple(ref for ref in self.ci_refs if ref.startswith(prefix))

    def delete_remote_ref(self, ref: str) -> None:
        self.ci_ref_calls.append(("delete", ref))
        if self.ci_ref_error is not None:
            raise GitError(self.ci_ref_error)
        if ref not in self.ci_refs:
            raise GitError(f"git push origin --delete {ref} failed: no such ref")
        del self.ci_refs[ref]

    def show(self, ref: str, relative: str) -> str | None:
        if (ref, relative) in self.files or not self.track_commits:
            return self.files.get((ref, relative))
        # GH-229: a path a commit did not touch is what the commit before it held.
        for index, commit in enumerate(self.branch_commits):
            if commit.sha == ref:
                if relative in commit.removes:
                    return None
                if index == 0:
                    return None
                return self.show(self.branch_commits[index - 1].sha, relative)
        return None

    def paths_naming(self, revision: str, needle: str) -> list[str]:
        self.paths_naming_calls.append((revision, needle))
        return sorted(
            path for (ref, path), text in self.files.items() if ref == revision and needle in text
        )

    def commit_date(self, ref: str) -> str | None:
        return self.commit_dates.get(ref)

    def cleanup(self, task_id: str) -> None:
        self._noted("cleanup", task_id)
        if self.cleanup_error is not None:
            raise GitError(self.cleanup_error)
        self.cleaned.append(task_id)

    def branch_head(self, branch: str) -> str | None:
        if branch in self.started:
            return self.started[branch]
        return self.existing_branches[branch][0] if branch in self.existing_branches else None

    def base_of(self, branch: str) -> str | None:
        self.base_of_calls.append(branch)
        return self.existing_branches[branch][1] if branch in self.existing_branches else None

    def worktrees(self, task_id: str) -> list[Path]:
        return list(self.checkouts)

    def prune(self) -> None:
        self.pruned += 1

    # GH-178's merge verb: the pull request's head is always reachable, its diff is
    # `diff_paths`, and every worktree it asks for or removes is kept by name.
    def fetch_commit(self, sha: str) -> bool:
        self.fetched_commits.append(sha)
        if self.fetch_error is not None:
            raise GitError(self.fetch_error)
        return sha not in self.unfetchable

    # GH-229: the two-phase reads of a branch's own ADRs, over `branch_commits`.
    def advance_master(self, *files: str) -> str:
        """Master takes a commit that adds `files` (full paths): its new sha."""
        sha = f"master{len(self.master_trees)}"
        self.master_trees[sha] = (*self.master_trees[self.master_sha], *files)
        self.master_sha = sha
        return sha

    def add_branch_commit(
        self,
        *,
        adds: tuple[str, ...] = (),
        lines: tuple[tuple[str, str], ...] = (),
        master: str | None = None,
    ) -> str:
        """The branch commits `adds` and `lines`, on `master`'s tree (now by default)."""
        sha = self._branch_sha()
        on = self.master_sha if master is None else master
        self.branch_commits.append(BranchCommit(sha, adds, lines, on))
        return sha

    def added_adrs(self, master: str, head: str) -> tuple[AddedAdr, ...]:
        self.added_adrs_calls.append((master, head))
        return tuple(
            AddedAdr(path, commit.sha)
            for commit in self.branch_commits
            for path in commit.adds
            if path.startswith("docs/adr/")
        )

    def adr_first_date(self, head: str, path: str) -> date | None:
        self.first_date_calls.append((head, path))
        return self.first_dates.get(path)

    def added_lines(self, master: str, head: str, numbers: Sequence[str]) -> tuple[AddedLine, ...]:
        for number in numbers:
            if not (len(number) == 4 and number.isascii() and number.isdigit()):
                raise ValueError(f"an ADR number is exactly four digits, not {number!r}")
        self.added_lines_calls.append((master, head, tuple(numbers)))
        return tuple(
            AddedLine(path, commit.sha, text)
            for commit in self.branch_commits
            for path, text in commit.lines
            if any(number in text for number in numbers)
        )

    def tree_names(self, ref: str, directory: str) -> tuple[str, ...]:
        self.tree_names_calls.append((ref, directory))
        if ref in self.master_trees:
            held = list(self.master_trees[ref])
        else:
            held = []
            for commit in self.branch_commits:
                if commit.sha == ref:
                    held = [*self.master_trees[commit.master]]
                    for earlier in self.branch_commits:
                        held.extend(earlier.adds)
                        held = [p for p in held if p not in earlier.removes]
                        if earlier.sha == ref:
                            break
                    break
            else:
                raise GitError(f"git ls-tree failed: not a valid object name {ref}")
        names = (path.rpartition("/") for path in held)
        return tuple(sorted(name for parent, _, name in names if parent == directory))

    def changed_paths(self, base: str, head: str) -> tuple[str, ...]:
        self.diff_reads.append((base, head))
        if head in self.diff_error_heads:
            raise GitError(f"git diff {base}...{head} failed: scripted")
        return self.diff_paths_by_head.get(head, self.diff_paths)

    def touched_paths(self, base: str, head: str) -> tuple[str, ...]:
        self.touched_reads.append((base, head))
        if self.touched_error is not None or head in self.touched_head_errors:
            raise GitError(self.touched_error or f"git diff {base}...{head} failed: scripted")
        # The three-dot reading the git contract test fixes: what `head` changed since it left
        # `base`, so a scripted pair answers on its own and `touched` is the fallback.
        return self.touched_by.get((base, head), self.touched)

    def numstat(self, upstream: str, head: str) -> tuple[NumstatRow, ...]:
        self.numstat_reads.append((upstream, head))
        return self.numstat_rows

    def changed_lines(self, base: str, head: str) -> int:
        self.line_reads.append((base, head))
        return self.diff_lines

    def introduced_paths(
        self, path: Path, base: str, head: str, against: str | None
    ) -> tuple[str, ...]:
        self.introduced_reads.append((base, head, against))
        if self.introduced_error is not None:
            raise GitError(self.introduced_error)
        return self.introduced

    def fetched_upstream(self) -> str | None:
        return self.fetched_upstream_sha

    def gain_paths(self, older: str, newer: str) -> tuple[str, ...]:
        self.gain_reads.append((older, newer))
        gain = self.gains.get((older, newer))
        if gain is None:
            raise GitError(f"git diff {older}..{newer} failed: no gain scripted")
        if isinstance(gain, Exception):
            raise gain
        return gain

    def checkout_path(self, name: str) -> Path:
        return self.ROOT / name

    def _noted(self, kind: str, name: str) -> None:
        if self.journal is not None:
            self.journal.append(f"{kind}:{name}")

    def detached_checkout(self, name: str, sha: str) -> Path:
        if self.checkout_error is not None:
            raise GitError(self.checkout_error)
        self.detached.append(name)
        return self.checkout_path(name)

    def overlay(self, checkout: Path, sha: str, paths: Sequence[str]) -> None:
        self.overlays.append((checkout, sha, tuple(paths)))

    def checkout_names(self, prefix: str) -> list[str]:
        return sorted(name for name in self.stale_checkouts if name.startswith(prefix))

    def is_checkout(self, path: Path) -> bool:
        return path not in self.not_checkouts

    def checkout_size(self, path: Path) -> int:
        return self.checkout_sizes.get(path, 0)

    def remove_checkout(self, name: str) -> None:
        self._noted("remove", name)
        self.removed_checkouts.append(name)

    def branches(self, prefix: str) -> list[str]:
        return [name for name in self.existing_branches if name.startswith(prefix)]

    def rename_branch(self, old: str, new: str) -> None:
        self.renamed.append((old, new))
        if old in self.existing_branches:
            self.existing_branches[new] = self.existing_branches.pop(old)

    def create_branch(self, name: str, sha: str) -> None:
        """`git branch name sha`, as the adapter: recorded, a no-op at the same head,
        `GitError` when `name` points elsewhere (never moved). The base is the product
        head, `"base"`, as `head` answers for an unmoved path."""
        self.created.append((name, sha))
        if name in self.existing_branches:
            if self.existing_branches[name][0] != sha:
                raise GitError(f"git branch {name} {sha} failed: {name} already points elsewhere")
            return
        self.existing_branches[name] = (sha, "base")

    def is_ignored(self, root: Path, relative: str) -> bool:
        self.ignored_checks.append((root, relative))
        return relative in self.ignored

    def first_parent_commits(self, older: str, newer: str) -> tuple[rules.Commit, ...]:
        self.first_parent_asks.append((older, newer))
        if self.first_parent_error is not None:
            raise GitError(self.first_parent_error)
        return self.first_parent_line

    def first_parent_since(self, last_green: str, tip: str, limit: int) -> tuple[str, ...] | None:
        self.first_parent_since_asks.append((last_green, tip, limit))
        return self.first_parent_since_answer

    def git_version(self) -> tuple[int, int] | None:
        return self.git_version_answer

    def merge_resolution(self, merge: str) -> str:
        self.merge_resolution_asks.append(merge)
        version = self.git_version_answer
        if version is None or version < REMERGE_DIFF_MIN_GIT:
            raise RemergeDiffUnsupported(f"git {version} has no --remerge-diff")
        if merge in self.merge_resolution_errors:
            raise GitError(self.merge_resolution_errors[merge])
        return self.merge_resolutions.get(merge, "")

    def is_ancestor(self, path: Path, sha: str, ref: str = "HEAD") -> bool:
        self.ancestor_checks.append((path, sha, ref))
        if sha in self.ancestor_errors or ref in self.ancestor_ref_errors:
            raise GitError(f"git merge-base --is-ancestor {sha} {ref} failed: scripted")
        if ref in self.ancestors_by_ref:
            return sha in self.ancestors_by_ref[ref]
        return sha in self.ancestors

    def contains(self, head: str, master: str) -> Containment:
        self.contains_calls.append((head, master))
        return self.containment.get((head, master), self.contains_answer)

    def merge_base(self, left: str, right: str) -> str:
        self.merge_base_asks.append((left, right))
        if self.merge_base_error is not None:
            raise GitError(self.merge_base_error)
        return self.merge_bases.get((left, right), MERGE_BASE)

    def merge_conflicts(self, head: str, master: str) -> MergeProbe | None:
        self.conflict_probes.append((head, master))
        answer = self.conflict_answers.get((head, master))
        if answer is None:
            return None
        return MergeProbe(answer, self.conflict_probe_paths.get((head, master)))

    def upstream(self) -> Upstream:
        self.upstream_calls += 1
        return self.upstream_answer

    def heal_objects(self) -> HealReport:
        self.journal_heal.append("heal_objects")
        if self.heal_error is not None:
            raise self.heal_error
        return self.heal_answer

    def fast_forward_view(self, sha: str) -> FastForwardView:
        self.fast_forward_asks.append(sha)
        if self.fast_forward_error is not None:
            raise GitError(self.fast_forward_error)
        return self.fast_forward_answer


POSTED_AT = "2026-01-01T00:00:00+00:00"


class CallerLog(NullGhCallLog):
    """A `GhCallLog` that only remembers the innermost open `caller` scope (`other` when none),
    so a fake tracker can say which caller asked each read (GH-1322)."""

    def __init__(self) -> None:
        self.scopes: list[GhCaller] = []

    @property
    def current(self) -> GhCaller:
        return self.scopes[-1] if self.scopes else "other"

    @contextmanager
    def caller(self, c: GhCaller) -> Iterator[None]:
        self.scopes.append(c)
        try:
            yield
        finally:
            self.scopes.pop()


class MemoryTracker:
    def __init__(self, url: str = "https://github.com/o/r/pull/7") -> None:
        self.url = url
        # GH-1322: with a `CallerLog` here (the same one the ports carry), `pull_request` and
        # `open_pull_requests` log `(verb, caller)`; `after_listing` runs once the listing
        # answered, so a test can move a pull request between the listing and the next read.
        self.caller_log: CallerLog | None = None
        self.read_log: list[tuple[str, GhCaller]] = []
        self.after_listing: Callable[[], None] | None = None
        # `changed_files`: the count it answers per reference (default 12), the references it
        # was asked for, and an error to raise instead (ADR-0054).
        self.changed_files_count = 12
        self.changed_files_asked: list[str] = []
        self.changed_files_error: str | None = None
        self.pull_requests: list[tuple[str, str, str]] = []
        # Whether each `open_pull_request` call (failed ones counted) asked to close the issue.
        self.closes_issue_calls: list[bool] = []
        self.comments: list[tuple[str, str]] = []
        self.labels: list[tuple[str, str]] = []
        self.unlabeled: list[tuple[str, str]] = []
        # GH-294: the labels the repository has, the ones `ensure_label` created, and the
        # `ValueError` text that makes it fail the way `gh` does (nothing is created).
        self.existing_labels: set[str] = set()
        self.created_labels: list[str] = []
        self.ensure_label_error: str | None = None
        # Bodies of the issue's comments before the run, oldest first.
        self.earlier: list[str] = []
        # `(title, body)` of every issue `open_issue` opened, in order.
        self.opened_issues: list[tuple[str, str]] = []
        self.open_issue_calls = 0
        self.open_issue_fails_on: set[int] = set()
        self.issue_numbers_from: int | None = None
        # GH-239: the `label` of each of them (None: unlabelled), the `(reference, head)` of
        # every `rerun_failed_ci` and the run links it answers, its `ValueError` text and
        # every reference `close_pull_request` closed.
        self.opened_labels: list[str | None] = []
        # The merged `label` + `labels` of each call, in order and without repeats.
        self.opened_label_sets: list[tuple[str, ...]] = []
        # `(reference, text)` of every `comment_on_issue` that succeeded, and the calls
        # (0-based, failed ones counted) that raise `ValueError` instead.
        self.commented_issues: list[tuple[str, str]] = []
        self.comment_on_issue_calls = 0
        self.comment_on_issue_fails_on: set[int] = set()
        self.rerun_calls: list[tuple[str, str]] = []
        self.failed_runs: list[str] = []
        self.rerun_error: str | None = None
        # GH-463: every run id `rerun_ci_run` was asked for, and the refusal it answers.
        self.run_reruns: list[str] = []
        self.rerun_run_error: CiUnreadable | None = None
        self.closed_pull_requests: list[str] = []
        # The restoring verb: every number `reopen_pull_request` reopened (an open one is
        # not recorded twice) and the `ValueError` text that makes it refuse instead.
        self.reopened_pull_requests: list[int] = []
        self.reopen_error: str | None = None
        # GH-137: the poller's own candidate pool, and the structured facts per issue
        # number a test scripts with `states`.
        self._queue: list[int] = []
        # GH-1212: the `updatedAt` stamp `queue_entries` gives each queued number (absent: "").
        self.queue_updated: dict[int, str] = {}
        # GH-1277: the label names `queue_entries` gives each queued number (absent: `None`,
        # GitHub did not say).
        self.queue_labels: dict[int, tuple[str, ...] | None] = {}
        # GH-344: the task ids `close_issue` closed, and the exceptions it raises first.
        self.closed_issues: list[str] = []
        # GH-619: the comment each `close_issue` carried, by task id (absent when none).
        self.close_comments: dict[str, str] = {}
        self.close_issue_failures: list[Exception] = []
        self.queue_error: Exception | None = None
        # GH-839: the issues `held_issues` answers, and the error it raises instead.
        self.held: set[int] = set()
        self.held_issues_error: Exception | None = None
        self.states: dict[int, IssueState] = {}
        # GH-137 blocking finding: a number here makes `issue_state` raise `ValueError`
        # (`gh`'s own failure shape, `GhTracker._gh`) instead of answering, so a
        # blocker predicate's "an error of `gh` counts as unresolved" has a rejected
        # input to reject, not only the happy structured answer `states` gives.
        self.state_errors: set[int] = set()
        # GH-898: how many times `issue_state` was asked for each issue number, failed ones
        # counted, so a test says how many reads a window made of one parent.
        self.issue_state_calls: Counter[int] = Counter()
        # `timestamped_comments`'s own answer, keyed by task id -- separate from
        # `earlier`/`issue_comments`, which stay bodies-only, and from `self.comments`
        # above, which is every comment *this fake posted*, not the issue's own.
        self.timestamped: dict[str, list[IssueComment]] = {}
        # `issue_created_at`'s own answer, keyed by task id (none when absent), and the ids
        # whose read raises `ValueError`, `gh`'s own failure shape.
        self.issue_created: dict[str, str] = {}
        self.issue_created_errors: set[str] = set()
        # The playbook delivery's reads and writes: every PR `pull_requests` lists, and
        # `(number, body)` of each body update.
        self.listed: list[ListedPullRequest] = []
        self.open_pull_requests_result: OpenPullRequests | None = None
        self.updated_bodies: list[tuple[int, str]] = []
        # GH-619: the issue numbers whose `update_issue_body` raises, and the inbox it
        # writes through to (none: it only records).
        self.body_errors: set[int] = set()
        self.inbox: MemoryInbox | None = None
        # GH-610: the body `pull_request_body` answers per reference (an edit writes it), and
        # the `ValueError` text that makes the read fail.
        self.bodies: dict[str, str] = {}
        self.body_error: str | None = None
        # GH-178: `pull_request`'s canned answers by reference (the URL the document
        # stores); `head_oid`, when set, is what every answered pull request reports as
        # its head, so a test moves the head without rebuilding the pull request.
        self.prs: dict[str, PullRequest | None] = {}
        self.head_oid: str | None = None
        # `merge`'s own record: `(reference, head_sha)` of every call, the method it answers,
        # and `merge_error`, which makes it raise `ValueError` the way a refused `gh pr
        # merge` does. GH-196: `merge_failure` makes that error a `MergeCallFailed` of that
        # class, the adapter's own shape; with it unset the error stays a plain `ValueError`.
        # `events` is every `pull_request`, `merge` and `comment` call in order.
        self.merge_calls: list[tuple[str, str]] = []
        self.merge_methods: list[str | None] = []  # the `method` of each entry of `merge_calls`
        self.merge_method = "squash"
        self.merge_error: str | None = None
        self.merge_failure: MergeFailure | None = None
        self.merge_sent = True  # GH-1518: `False` is the adapter's `repo view` 5xx
        self.events: list[str] = []
        # GH-203: `open_pull_request` raises `ValueError` (`gh`'s own failure shape) for its
        # first N calls, and `comment` raises it for as many as it is told to.
        self.open_failures = 0
        # The body of every `open_pull_request` call, the failed ones too.
        self.attempted_bodies: list[str] = []
        self.open_error = "gh pr create failed: Body is too long"
        # The class `open_pull_request` raises (a `TrackerCallFailed` is a transport failure).
        self.open_error_type: type[ValueError] = ValueError
        self.comment_failures = 0
        # `drop_label` returns a refused failure instead of unlabelling, this many times (GH-389).
        self.drop_label_failures = 0
        self.label_failures = 0
        # `pull_requests_on`: the pull requests scripted per head branch, `lookup_error`
        # to make it raise `ValueError` (`gh`'s own failure shape), and each branch asked.
        self.on_branch: dict[str, list[BranchPullRequest]] = {}
        self.lookup_error: str | None = None
        self.lookups: list[str] = []
        # Called with the branch after the lookup answers, so a test can move the remote
        # between the read and the push.
        self.on_lookup: Callable[[str], None] | None = None
        # GH-216: `ci_report`'s answer per reference (the PR URL) and `branch_ci`'s per
        # branch. A key that is absent answers `CiUnreadable("gh_unreadable")`, never a
        # green report; `ci_reads` and `branch_reads` are each ask, in order.
        # A list is the answer per round instead: each ask pops the first, the last one
        # stays, and an empty list is unreadable.
        self.ci_answers: dict[str, CiReport | CiUnreadable] | list[CiReport | CiUnreadable] = {}
        self.branch_reports: dict[str, CiReport | CiUnreadable] = {}
        self.ci_reads: list[str] = []
        self.branch_reads: list[str] = []
        # GH-601: `watched_branch_ci`'s answer per branch (absent is unreadable) and each ask.
        self.watched_reports: dict[str, CiReport | CiUnreadable] = {}
        self.watched_reads: list[str] = []
        # GH-462: `dispatch_ci` answers `dispatch_result` (None is accepted) and records each
        # call; `dispatched_ci` answers the scripted listings in order, the last one for good
        # (an empty list is no run), and records each ask.
        self.dispatch_result: CiUnreadable | None = None
        self.dispatch_calls: list[tuple[str, str, dict[str, str]]] = []
        self.dispatched: list[tuple[DispatchedRun, ...] | CiUnreadable] = []
        self.dispatched_reads: list[tuple[str, str]] = []

    def ci_report(self, reference: str) -> CiReport | CiUnreadable:
        self.ci_reads.append(reference)
        if isinstance(self.ci_answers, list):
            if not self.ci_answers:
                return CiUnreadable("gh_unreadable")
            return self.ci_answers.pop(0) if len(self.ci_answers) > 1 else self.ci_answers[0]
        return self.ci_answers.get(reference, CiUnreadable("gh_unreadable"))

    def ci_reports(self, references: Sequence[str]) -> Mapping[str, CiReport | CiUnreadable]:
        """Per requested reference its programmed answer (`ci_answers`, as `ci_report` reads
        it), else unreadable: no dedup, no reorder and no fallback. Reads do not pop a list."""
        answers = self.ci_answers if isinstance(self.ci_answers, dict) else {}
        return {ref: answers.get(ref, CiUnreadable("gh_unreadable")) for ref in references}

    def branch_ci(self, branch: str) -> CiReport | CiUnreadable:
        self.branch_reads.append(branch)
        return self.branch_reports.get(branch, CiUnreadable("gh_unreadable"))

    def watched_branch_ci(self, branch: str) -> CiReport | CiUnreadable:
        self.watched_reads.append(branch)
        if branch in self.watched_reports:
            return self.watched_reports[branch]
        # GH-601 part 2: the node reads this port, so a test that scripts `branch_ci` (or a
        # subclass that overrides it) is answered by it, with nothing queued.
        return self.branch_ci(branch)

    def dispatch_ci(
        self, workflow: str, ref: str, inputs: Mapping[str, str]
    ) -> CiUnreadable | None:
        self.dispatch_calls.append((workflow, ref, dict(inputs)))
        return self.dispatch_result

    def dispatched_ci(self, workflow: str, since: str) -> tuple[DispatchedRun, ...] | CiUnreadable:
        self.dispatched_reads.append((workflow, since))
        if not self.dispatched:
            return ()
        return self.dispatched.pop(0) if len(self.dispatched) > 1 else self.dispatched[0]

    def pull_request(self, reference: str) -> PullRequest | None:
        pull_request_number(reference)  # the adapter's own strictness: a bad reference raises
        self.events.append("pull_request")
        if self.caller_log is not None:
            self.read_log.append(("pull_request", self.caller_log.current))
        pr = self.prs.get(reference)
        if pr is not None and self.head_oid is not None:
            return dataclasses.replace(pr, head_oid=self.head_oid)
        return pr

    def merge(
        self, reference: str, head_sha: str, *, method: Literal["merge"] | None = None
    ) -> str:
        pull_request_number(reference)  # rejected before anything is recorded, as the adapter does
        self.events.append("merge")
        self.merge_calls.append((reference, head_sha))
        self.merge_methods.append(method)
        if self.merge_error is not None:
            if self.merge_failure is not None:
                raise MergeCallFailed(
                    self.merge_failure, self.merge_error, merge_sent=self.merge_sent
                )
            raise ValueError(self.merge_error)
        return self.merge_method

    def open_pull_request(
        self, task_id: str, branch: str, title: str, body: str, *, closes_issue: bool = True
    ) -> str:
        self.attempted_bodies.append(body)
        self.closes_issue_calls.append(closes_issue)
        if self.open_failures > 0:
            self.open_failures -= 1
            raise self.open_error_type(self.open_error)
        self.pull_requests.append((branch, title, body))
        return self.url

    def open_issue(
        self,
        title: str,
        body: str,
        *,
        label: str | None = None,
        labels: Sequence[str] = (),
    ) -> str:
        """`open_issue_fails_on` lists the calls (0-based, failed ones counted) that raise
        `ValueError`, `gh`'s own failure shape; `issue_numbers_from` makes each opened issue
        answer its own URL, numbered in order, instead of the shared one (ADR-0054)."""
        call = self.open_issue_calls
        self.open_issue_calls += 1
        if call in self.open_issue_fails_on:
            raise ValueError("gh: could not create the issue")
        self.opened_issues.append((title, body))
        self.opened_labels.append(label)
        self.opened_label_sets.append(tuple(dict.fromkeys(n for n in (label, *labels) if n)))
        if self.issue_numbers_from is None:
            return self.url
        return (
            f"https://github.com/o/r/issues/{self.issue_numbers_from + len(self.opened_issues) - 1}"
        )

    def comment_on_issue(self, reference: str, text: str) -> None:
        """Records `(reference, text)` of each comment on an issue by its reference.
        `comment_on_issue_fails_on` lists the calls (0-based, failed ones counted) that
        raise `ValueError`, `gh`'s own failure shape; a failed call records nothing."""
        call = self.comment_on_issue_calls
        self.comment_on_issue_calls += 1
        if call in self.comment_on_issue_fails_on:
            raise ValueError("gh issue comment failed: scripted")
        self.commented_issues.append((reference, text))

    def rerun_failed_ci(self, reference: str, head: str) -> list[str]:
        """GH-239: the runs of `head` that failed, rerun. Scripted by `failed_runs`; a bad
        reference raises before anything is recorded, as the adapter does, and
        `rerun_error` makes it raise `ValueError` (`gh`'s own failure shape)."""
        pull_request_number(reference)
        self.events.append("rerun_failed_ci")
        self.rerun_calls.append((reference, head))
        if self.rerun_error is not None:
            raise ValueError(self.rerun_error)
        return list(self.failed_runs)

    def rerun_ci_run(self, run_id: str) -> CiUnreadable | None:
        """GH-463: the run ids asked to rerun, in `run_reruns`; `rerun_run_error` is the
        refusal answered (None: accepted)."""
        self.events.append("rerun_ci_run")
        self.run_reruns.append(run_id)
        return self.rerun_run_error

    def close_pull_request(self, reference: str) -> None:
        pull_request_number(reference)
        self.events.append("close_pull_request")
        self.closed_pull_requests.append(reference)

    def reopen_pull_request(self, number: int) -> None:
        """The restoring verb. `reopen_error` makes it raise `ValueError` (a merged pull
        request, a deleted base), recording nothing; reopening twice is the no-op the
        adapter's `gh` answers, so the number is recorded once."""
        self.events.append("reopen_pull_request")
        if self.reopen_error is not None:
            raise ValueError(self.reopen_error)
        if number not in self.reopened_pull_requests:
            self.reopened_pull_requests.append(number)

    def changed_files(self, pull_request: str) -> int:
        pull_request_number(pull_request)
        self.changed_files_asked.append(pull_request)
        if self.changed_files_error is not None:
            raise ValueError(self.changed_files_error)
        return self.changed_files_count

    def comment(self, task_id: str, text: str) -> None:
        self.events.append("comment")
        if self.comment_failures > 0:
            self.comment_failures -= 1
            raise ValueError("gh issue failed: scripted")
        self.comments.append((task_id, text))

    def label(self, task_id: str, label: str) -> None:
        if self.label_failures > 0:
            self.label_failures -= 1
            raise ValueError("gh issue edit failed: scripted")
        self.events.append("label")
        self.labels.append((task_id, label))

    def unlabel(self, task_id: str, label: str) -> None:
        self.unlabeled.append((task_id, label))

    def note(self, task_id: str, text: str) -> TrackerFailure | None:
        """`comment`, best effort: a scripted `ValueError` is a refused call, returned."""
        try:
            self.comment(task_id, text)
        except ValueError:
            return TrackerFailure(target="comment", cls="refused", at="2026-10-28T00:00:00Z")
        return None

    def drop_label(self, task_id: str, label: str) -> TrackerFailure | None:
        if self.drop_label_failures > 0:
            self.drop_label_failures -= 1
            return TrackerFailure(target="label", cls="transient", at="2026-10-28T00:00:00Z")
        self.unlabel(task_id, label)
        return None

    def put_label(self, task_id: str, label: str) -> TrackerFailure | None:
        """`label`, best effort: a scripted `ValueError` (`label_failures`) is a refused call,
        returned as a failure of the `label` target."""
        try:
            self.label(task_id, label)
        except ValueError:
            return TrackerFailure(target="label", cls="refused", at="2026-10-28T00:00:00Z")
        return None

    def ensure_label(self, name: str) -> None:
        if self.ensure_label_error is not None:
            raise ValueError(self.ensure_label_error)
        if name not in self.existing_labels:
            self.existing_labels.add(name)
            self.created_labels.append(name)

    def list_pull_requests(self) -> list[ListedPullRequest]:
        return list(self.listed)

    def open_pull_requests(self) -> OpenPullRequests | None:
        if self.caller_log is not None:
            self.read_log.append(("open_pull_requests", self.caller_log.current))
        answer = self.open_pull_requests_result
        if self.after_listing is not None:
            self.after_listing()
        return answer

    def pull_requests_on(self, branch: str) -> list[BranchPullRequest]:
        self.lookups.append(branch)
        if self.lookup_error is not None:
            raise ValueError(self.lookup_error)
        if self.on_lookup is not None:
            self.on_lookup(branch)
        return list(self.on_branch.get(branch, []))

    def update_issue_body(self, number: int, body: str) -> None:
        """GH-619: a number in `body_errors` raises `ValueError`, `gh`'s own failure shape,
        recording nothing. Otherwise `(number, body)` joins `updated_bodies` (shared with
        `update_pull_request_body`; the `events` entry tells them apart) and, when `inbox`
        is wired, the issue's description, its `open_issue_refs` entry and its
        `open_issues` pair all answer the new body."""
        if number in self.body_errors:
            raise ValueError(f"gh issue edit failed: scripted for #{number}")
        self.events.append("update_issue_body")
        self.updated_bodies.append((number, body))
        inbox = self.inbox
        if inbox is None:
            return
        suffix = f"/{number}"
        if str(number) in inbox.issues:
            inbox.issues[str(number)]["description"] = body
        if inbox.refs is not None:
            inbox.refs = [
                IssueRef(ref.url, ref.title, body) if ref.url.endswith(suffix) else ref
                for ref in inbox.refs
            ]
        inbox._open_issues = [
            (url, body) if url.endswith(suffix) else (url, text) for url, text in inbox._open_issues
        ]

    def update_pull_request_body(self, number: int, body: str) -> None:
        self.events.append("update_pull_request_body")
        self.updated_bodies.append((number, body))
        self.bodies[self.url_of(number)] = body

    def url_of(self, number: int) -> str:
        return self.url.rsplit("/", 1)[0] + f"/{number}"

    def pull_request_body(self, reference: str) -> str:
        pull_request_number(reference)  # the adapter's own strictness
        self.events.append("pull_request_body")
        if self.body_error is not None:
            raise ValueError(self.body_error)
        return self.bodies.get(reference, "")

    def issue_comments(self, task_id: str) -> list[str]:
        return [*self.earlier, *(text for _, text in self.comments)]

    def timestamped_comments(self, task_id: str) -> list[IssueComment]:
        """The scripted comments, then the merge's own refusal and landing notes posted through
        the double, with the instant of the scripted past: the merge reads its once-per-head
        lookups off this one list (GH-784), and a double that lost what the system itself
        commented would make them see an empty issue. Nothing else posted is added."""
        posted = [
            IssueComment(body, POSTED_AT)
            for body in self.issue_comments(task_id)
            if body.startswith(("Auto-merge refused: ", "Landing: ", "Format hold: "))
        ]
        return [*self.timestamped.get(task_id, []), *posted]

    def issue_created_at(self, task_id: str) -> str | None:
        if task_id in self.issue_created_errors:
            raise ValueError(f"gh issue view {task_id} failed: scripted")
        return self.issue_created.get(task_id)

    def queue(self) -> list[int]:
        return [e.number for e in self.queue_entries()]

    def queue_entries(self) -> list[QueueEntry]:
        if self.queue_error is not None:
            raise self.queue_error
        return [
            QueueEntry(n, self.queue_updated.get(n, ""), self.queue_labels.get(n))
            for n in sorted(self._queue)
        ]

    def held_issues(self) -> frozenset[int]:
        if self.held_issues_error is not None:
            raise self.held_issues_error
        return frozenset(self.held)

    def close_issue(self, task_id: str, *, comment: str | None = None) -> None:
        if self.close_issue_failures:
            raise self.close_issue_failures.pop(0)
        self.closed_issues.append(task_id)
        if comment is not None:
            self.close_comments[task_id] = comment

    def issue_state(self, number: int) -> IssueState:
        self.issue_state_calls[number] += 1
        # An issue nobody scripted reads like one `gh` could not read: a `ValueError`, the
        # real adapter's failure, not a `KeyError` no caller catches.
        if number in self.state_errors or number not in self.states:
            raise ValueError(f"gh issue view {number} failed: scripted")
        # GH-588: the landing order reads the labels of every delivered task's issue; one a
        # test did not script is open and carries none.
        return self.states.get(number, IssueState("OPEN", "", None, None, ()))


class MemoryCheckResults:
    """ADR-0065: the store as a dict. It keeps the rule the real one keeps -- only a pass is
    stored, an entry older than `MAX_AGE_S` is a miss -- and records every call, so a test
    reads what the gate looked up and what it wrote."""

    def __init__(self) -> None:
        self.entries: dict[str, tuple[CheckResult, float]] = {}
        self.gets: list[tuple[str, float]] = []
        self.puts: list[tuple[str, CheckResult, float]] = []

    def get(self, key: str, now: float) -> CheckResult | None:
        self.gets.append((key, now))
        found = self.entries.get(key)
        if found is None or not check_results_domain.is_fresh(found[1], now):
            return None
        return found[0].copy()

    def put(self, key: str, row: CheckResult, now: float) -> None:
        self.puts.append((key, row, now))
        if row["passed"]:
            self.entries[key] = (row, now)


class MemoryGithubCache:
    """GH-1071: the GitHub response store as a dict. It keeps the rule the real one keeps
    (an unstorable entry is not stored, an entry unread for `READ_TTL_S` is a miss, a read
    renews it) and records every call."""

    def __init__(self) -> None:
        self.entries: dict[str, tuple[CacheEntry, float]] = {}
        self.gets: list[tuple[str, float]] = []
        self.puts: list[tuple[CacheEntry, float]] = []

    def get(self, key: str, now: float) -> CacheEntry | None:
        self.gets.append((key, now))
        found = self.entries.get(key)
        if found is None or etag_cache.expired(found[1], now):
            return None
        self.entries[key] = (found[0], now)
        return found[0]

    def put(self, entry: CacheEntry, now: float) -> None:
        self.puts.append((entry, now))
        if etag_cache.storable(entry):
            self.entries[entry.key] = (entry, now)


class MemoryRunLimitStore:
    """GH-1636: the run limits in memory. A test presets the automatic value, which the port
    cannot write, and the notes a damaged file would give."""

    def __init__(
        self, *, automatic: AutomaticLimit | None = None, notes: tuple[str, ...] = ()
    ) -> None:
        self.manual: ManualLimit | None = None
        self.automatic = automatic
        self.notes = notes

    def read(self) -> StoredLimits:
        return StoredLimits(self.manual, self.automatic, self.notes)

    def set_manual(self, limit: ManualLimit) -> None:
        self.manual = limit

    def clear_manual(self) -> None:
        self.manual = None


class MemoryRunRegistry:
    """GH-137: no real pid, no real file. `live` answers whatever a test pre-loads in
    `entries`, since this fake never actually forks a second process to be alive."""

    def __init__(self, entries: list[RunRegistration] | None = None) -> None:
        self.entries: list[RunRegistration] = list(entries or [])
        self.registered: list[tuple[str, str]] = []
        self.registered_kinds: list[rules.RunKind] = []
        self.unregistered = 0
        self.exclusive_entries = 0
        self.flake_lock_acquired = True
        self.flake_lock_open = False
        self.flake_locks: list[str] = []
        self.attempts: dict[tuple[str, int], LaunchAttempt] = {}
        self.cleared: list[tuple[str, int]] = []
        # GH-177: what each root published, and every call, so a test can assert none
        # happened (pacing off) or read what a round handed over.
        self.published: dict[Path, list[rules.SpendRun]] = {}
        self.publish_calls: list[tuple[Path, str, list[rules.SpendRun], datetime]] = []
        self.spend_calls: list[datetime] = []
        self.spend_notes: list[str] = []
        # GH-362: the published land waits by resolved root, and every call made.
        self.land_wait_records: dict[Path, tuple[str, datetime, datetime, tuple[int, ...]]] = {}
        self.land_wait_notes: list[str] = []
        self.land_wait_publishes: list[tuple[Path, str, tuple[int, ...], datetime | None]] = []
        # GH-500: the attempt records by `(product, issue, kind)`, the published exempt waits
        # by resolved root, and every publish made (`None` is a removal).
        self.exempt_records: dict[tuple[str, int, exempt_queue.ExemptKind], ExemptAttempt] = {}
        self.exempt_wait_records: dict[Path, tuple[datetime, ExemptCandidate]] = {}
        self.exempt_wait_notes: list[str] = []
        self.exempt_wait_publishes: list[tuple[Path, str, ExemptCandidate | None]] = []

    def register(self, product: str, task_id: str, kind: rules.RunKind = "role") -> None:
        self.registered.append((product, task_id))
        self.registered_kinds.append(kind)

    def unregister(self) -> None:
        self.unregistered += 1

    def live(self) -> list[RunRegistration]:
        return list(self.entries)

    @contextlib.contextmanager
    def exclusive(self) -> Iterator[None]:
        self.exclusive_entries += 1
        yield

    @contextlib.contextmanager
    def flake_lock(self, product: str) -> Iterator[bool]:
        """GH-464: no file. `flake_lock_acquired = False` is a lock that could not be taken;
        `flake_locks` lists the products it was asked for, `flake_lock_open` is true inside."""
        self.flake_locks.append(product)
        self.flake_lock_open = self.flake_lock_acquired
        try:
            yield self.flake_lock_acquired
        finally:
            self.flake_lock_open = False

    def launch_attempts(self, product: str, issue: int) -> LaunchAttempt | None:
        return self.attempts.get((product, issue))

    def record_launch(
        self,
        product: str,
        issue: int,
        when: datetime,
        arm: str | None = None,
        stack_hint: StackHint | None = None,
    ) -> None:
        existing = self.attempts.get((product, issue))
        prior = existing.prior if existing is not None else 0
        kept = arm if arm is not None else (existing.arm if existing is not None else None)
        self.attempts[(product, issue)] = LaunchAttempt(when, prior + 1, kept, stack_hint)

    def clear_launch(self, product: str, issue: int) -> None:
        self.attempts.pop((product, issue), None)
        self.cleared.append((product, issue))

    def publish_spend(
        self, root: Path, product: str, runs: Sequence[rules.SpendRun], now: datetime
    ) -> list[str]:
        self.publish_calls.append((root, product, list(runs), now))
        self.published[root] = rules.merged_spend(self.published.get(root, []), runs, now)
        return []

    def spend(self, since: datetime) -> tuple[list[rules.SpendRun], list[str]]:
        self.spend_calls.append(since)
        runs = [r for mine in self.published.values() for r in mine if r.ended_at >= since]
        return runs, list(self.spend_notes)

    def publish_land_wait(
        self,
        root: Path,
        product: str,
        issues: Sequence[int],
        since: datetime | None,
        now: datetime,
    ) -> None:
        root = root.resolve()
        self.land_wait_publishes.append((root, product, tuple(issues), since))
        if not issues:
            self.land_wait_records.pop(root, None)
            return
        began = now if since is None else since
        self.land_wait_records[root] = (product, now, began, tuple(sorted(issues)))

    def land_waits(self, now: datetime) -> tuple[list[rules.LandWait], list[str]]:
        waits = [
            rules.LandWait(product, rules.root_key(str(root)), written_at, since, issues)
            for root, (product, written_at, since, issues) in self.land_wait_records.items()
            if now - written_at <= rules.LAND_WAIT_TTL
        ]
        return waits, list(self.land_wait_notes)

    def exempt_attempts(
        self, product: str
    ) -> dict[tuple[int, exempt_queue.ExemptKind], ExemptAttempt]:
        return {
            (issue, kind): attempt
            for (owner, issue, kind), attempt in self.exempt_records.items()
            if owner == product
        }

    def record_exempt_seen(
        self, product: str, issue: int, kind: exempt_queue.ExemptKind, now: datetime
    ) -> None:
        existing = self.exempt_records.get((product, issue, kind)) or ExemptAttempt()
        if existing.first_seen is None:
            self.exempt_records[(product, issue, kind)] = dataclasses.replace(
                existing, first_seen=now
            )

    def record_exempt_attempt(
        self, product: str, issue: int, kind: exempt_queue.ExemptKind, now: datetime
    ) -> None:
        existing = self.exempt_records.get((product, issue, kind)) or ExemptAttempt()
        self.exempt_records[(product, issue, kind)] = ExemptAttempt(
            existing.first_seen or now, now, False
        )

    def mark_exempt_starved(self, product: str, issue: int, kind: exempt_queue.ExemptKind) -> None:
        existing = self.exempt_records.get((product, issue, kind))
        if existing is not None:
            self.exempt_records[(product, issue, kind)] = dataclasses.replace(
                existing, starved_reported=True
            )

    def clear_exempt_attempt(self, product: str, issue: int, kind: exempt_queue.ExemptKind) -> None:
        self.exempt_records.pop((product, issue, kind), None)

    def exempt_waits(self, now: datetime) -> tuple[list[ExemptWait], list[str]]:
        waits = [
            ExemptWait(
                candidate.product,
                rules.root_key(str(root)),
                written_at,
                exempt_queue.rank(candidate).since,
            )
            for root, (written_at, candidate) in self.exempt_wait_records.items()
            if now - written_at <= exempt_queue.EXEMPT_WAIT_TTL
        ]
        return waits, list(self.exempt_wait_notes)

    def publish_exempt_wait(
        self, root: Path, product: str, candidate: ExemptCandidate | None, now: datetime
    ) -> None:
        root = root.resolve()
        self.exempt_wait_publishes.append((root, product, candidate))
        if candidate is None:
            self.exempt_wait_records.pop(root, None)
        else:
            self.exempt_wait_records[root] = (now, candidate)


class FakeLoadReader:
    """The machine's load, scripted: each `one_minute` hands back the next figure of `readings`
    (the last one repeats), so a test says what the load was before and after a command."""

    def __init__(self, *readings: float | None) -> None:
        self.readings = list(readings) or [0.0]
        self.reads = 0

    def one_minute(self) -> float | None:
        index = min(self.reads, len(self.readings) - 1)
        self.reads += 1
        return self.readings[index]


class FakePerfRunner:
    """GH-318: records each `run` as `(checkout, command, extra_env, timeout_s)` and answers
    the next `Run` of `script`, or a clean empty one; never starts a process. With a `stop` flag
    that is set it raises `RunStopped` and records nothing, as the real runner does (GH-385)."""

    def __init__(self, script: Sequence[Run] = (), stop: StopFlag | None = None) -> None:
        self.script = list(script)
        self.stop = stop
        self.calls: list[tuple[Path, str, dict[str, str], float]] = []

    def run(
        self, checkout: Path, command: str, extra_env: Mapping[str, str], timeout_s: float
    ) -> Run:
        if self.stop is not None and self.stop.is_set():
            raise RunStopped
        self.calls.append((checkout, command, dict(extra_env), timeout_s))
        return self.script.pop(0) if self.script else Run(None, 0, False, None, None)


class FakeStopFlag:
    """GH-355: the run's stop flag, marked by `set()` and read by `is_set()`."""

    def __init__(self) -> None:
        self.marked = False

    def is_set(self) -> bool:
        return self.marked

    def set(self) -> None:
        self.marked = True


class FakeFormatFixReads:
    """GH-1067: the reads that release a format hold, answering from `issues` (by URL) and
    `commits` (by sha) and recording each call; what it does not know is `None`."""

    def __init__(
        self,
        issues: Mapping[str, IssueState] | None = None,
        commits: Mapping[str, bool] | None = None,
    ) -> None:
        self.issues = dict(issues or {})
        self.commits = dict(commits or {})
        self.calls: list[tuple[str, str]] = []

    def closing(self, issue_url: str) -> IssueState | None:
        self.calls.append(("closing", issue_url))
        return self.issues.get(issue_url)

    def contains(self, sha: str) -> bool | None:
        self.calls.append(("contains", sha))
        return self.commits.get(sha)


class FakeFormatFiler:
    """GH-1030: the format-refusal filing, recording each call and answering `answer`."""

    def __init__(
        self, answer: tuple[FormatIssueRecord | None, list[TrackerFailureRecord]] = (None, [])
    ) -> None:
        self.answer = answer
        self.calls: list[dict[str, object]] = []

    def file(
        self,
        *,
        task_id: str,
        issue_number: int,
        product: str,
        role: str,
        failures: Sequence[Failure],
        existing: Sequence[FormatIssueRecord],
    ) -> tuple[FormatIssueRecord | None, list[TrackerFailureRecord]]:
        self.calls.append(
            {
                "task_id": task_id,
                "issue_number": issue_number,
                "product": product,
                "role": role,
                "failures": list(failures),
                "existing": list(existing),
            }
        )
        return self.answer


class FakePerfLock:
    """GH-318: `acquire` answers `available` and counts; `release` counts. With a `stop` flag
    that is set, `acquire` raises `RunStopped` and takes nothing (GH-385)."""

    def __init__(self, available: bool = True, stop: StopFlag | None = None) -> None:
        self.available = available
        self.stop = stop
        self.acquired: list[float] = []
        self.released = 0

    def acquire(self, wait_s: float) -> bool:
        if self.stop is not None and self.stop.is_set():
            raise RunStopped
        self.acquired.append(wait_s)
        return self.available

    def release(self) -> None:
        self.released += 1


class FakeCheckScheduler:
    """GH-361: grants at once and never waits. `share` is what every grant holds; `overdue`
    and `wait_s` are what it reports. `requests` and `released` record, in order, every
    `acquire` and every `release`. The grant keeps the request's first `enqueued_at` and
    token, so a gate that passes them back is seen to do so."""

    def __init__(self, share: int = 4, *, overdue: bool = False, wait_s: float = 0.0) -> None:
        self.share = share
        self.overdue = overdue
        self.wait_s = wait_s
        self.requests: list[CheckRequest] = []
        self.released: list[Grant] = []

    def acquire(self, request: CheckRequest) -> Grant:
        self.requests.append(request)
        enqueued_at = 0.0 if request.enqueued_at is None else request.enqueued_at
        token = request.token or f"fake-{len(self.requests)}"
        return Grant(self.share, self.wait_s, 0, self.overdue, enqueued_at, token)

    def release(self, grant: Grant) -> None:
        self.released.append(grant)


class MemoryScratch:
    """GH-391: `open` hands out the path `scratch.path_for` names under `root` (the evidence
    folder under `product_dir`) without touching a disk, and records who opened it (`opened`,
    as `(task, kind, token, slug)`), which directories are open now (`live`) and which task
    folders were asked for (`kept`). The directory is "removed" when the block ends, however
    it ends."""

    def __init__(
        self,
        root: Path = Path("/scratch-root"),
        product_key: str = "memorykey000",
        product_dir: Path = Path("/product"),
    ) -> None:
        self.root = root
        self.product_key = product_key
        self.product_dir = product_dir
        self.opened: list[tuple[str | None, str, str, str]] = []
        self.live: set[Path] = set()
        self.kept: list[Path] = []
        # What a sweep sees on the "disk", and every decision it was asked to carry out.
        self.tasks: list[str] = []
        self.owners: list[scratch_domain.OwnerEntry] = []
        self.kept_on_disk: list[tuple[str, datetime]] = []
        self.swept: list[scratch_domain.SweepDecision] = []
        # Other products' partitions and leftovers on the "disk" (GH-397).
        self.other_partitions: list[scratch_domain.PartitionFolder] = []
        self.leftovers: list[scratch_domain.Leftover] = []

    @contextmanager
    def open(self, task_key: str | None, kind: OwnerKind, token: str, slug: str) -> Iterator[Path]:
        owner = scratch_domain.owner(kind, token)
        directory = self.root / scratch_domain.path_for(self.product_key, task_key, owner)
        self.opened.append((task_key, kind, token, slug))
        self.live.add(directory)
        try:
            yield directory
        finally:
            self.live.discard(directory)

    def ensure_kept(self, task_key: str | None) -> Path:
        kept = self.product_dir / scratch_domain.kept_path_for(task_key)
        self.kept.append(kept)
        return kept

    def listing(self) -> scratch_domain.ScratchListing:
        """The `tasks` and `owners` a test put on the "disk" (no disk is read)."""
        return scratch_domain.ScratchListing(tuple(self.tasks), tuple(self.owners))

    def partitions(self) -> scratch_domain.PartitionListing:
        """The `other_partitions` and `leftovers` a test put on the "disk"."""
        return scratch_domain.PartitionListing(tuple(self.other_partitions), tuple(self.leftovers))

    def kept_folders(self) -> list[tuple[str, datetime]]:
        return list(self.kept_on_disk)

    def sweep(self, decision: scratch_domain.SweepDecision) -> None:
        """Records the decision and takes what it names off the "disk", as the adapter does."""
        self.swept.append(decision)
        self.tasks = [t for t in self.tasks if t not in decision.tasks]
        self.owners = [o for o in self.owners if o.task not in decision.tasks]
        gone = {(r.task, r.name) for r in decision.owners if r.directory and r.record}
        self.owners = [o for o in self.owners if (o.task, o.name) not in gone]
        self.kept_on_disk = [k for k in self.kept_on_disk if k[0] not in decision.kept]
        self.other_partitions = [
            p for p in self.other_partitions if p.name not in decision.partitions
        ]
        self.leftovers = [x for x in self.leftovers if x.name not in decision.leftovers]


class FakeCiLogs:
    """GH-449: no test reads a real CI log. `failed_job_logs` answers `logs` and records the
    `(reference, head)` it was asked for."""

    def __init__(
        self,
        logs: list[JobLog] | None = None,
        *,
        successive: Sequence[list[JobLog]] = (),
        raises: Exception | None = None,
    ) -> None:
        """GH-790: `successive` answers one list per call (the last one for good), and `raises`
        is what every `failed_job_logs` call raises instead."""
        self.logs = list(logs or [])
        self.successive = [list(answer) for answer in successive]
        self.raises = raises
        self.asked: list[tuple[str, str]] = []
        self.blocks: list[tuple[str, list[str]]] | CiUnreadable | None = None
        self.flake_asked: list[tuple[str, str, tuple[str, ...]]] = []
        # GH-1420: `job_log_tail` answers per link; a link absent from `tails` is `unreadable`.
        self.tails: dict[str, JobLog] = {}
        self.tail_raises: dict[str, Exception] = {}
        self.tail_asked: list[tuple[str, str]] = []
        # What each tail read costs, in the seconds an injected clock moves by (no sleep).
        self.tail_cost: Callable[[], None] = lambda: None

    def job_log_tail(self, job: str, link: str) -> JobLog:
        """GH-1420: records `(job, link)`, spends `tail_cost`, then raises `tail_raises[link]`
        or answers `tails[link]` (default an `unreadable` log)."""
        self.tail_asked.append((job, link))
        self.tail_cost()
        if link in self.tail_raises:
            raise self.tail_raises[link]
        return self.tails.get(link, JobLog(job, link, "", 0, "unreadable", 0))

    def failed_job_logs(self, reference: str, head: str) -> list[JobLog]:
        self.asked.append((reference, head))
        if self.raises is not None:
            raise self.raises
        if self.successive:
            return list(self.successive.pop(0) if len(self.successive) > 1 else self.successive[0])
        return list(self.logs)

    def flake_block(
        self, reference: str, head: str, jobs: Sequence[str]
    ) -> list[tuple[str, list[str]]] | CiUnreadable:
        """GH-464: answers `blocks` (default: every job read, no block) and records the
        `(reference, head, jobs)` it was asked for."""
        self.flake_asked.append((reference, head, tuple(jobs)))
        if self.blocks is not None:
            return self.blocks
        return [(job, []) for job in jobs]


class FakeExperimentFile:
    """GH-470: no test reads a real `.agentic/experiment.yaml`. `read` answers `data` (`None`
    declares no experiment) or raises `error` as the adapter does for an unreadable file, and
    counts the reads."""

    def __init__(self, data: object | None = None, error: str | None = None) -> None:
        self.data = data
        self.error = error
        self.reads = 0

    def read(self) -> object | None:
        self.reads += 1
        if self.error is not None:
            raise ValueError(self.error)
        return self.data


class FakeSpecReader:
    """GH-594: no test reads a real repo through the port. `read` answers the text mapped to
    `(commit, path)` and otherwise raises `SpecUnreadable("missing")`. It does no confinement:
    its concrete reason has no authority, only that it raises `SpecUnreadable`."""

    def __init__(self, texts: Mapping[tuple[str, str], str]) -> None:
        self.texts = dict(texts)
        self.calls: list[tuple[str, str]] = []

    def read(self, commit: str, path: str) -> str:
        self.calls.append((commit, path))
        try:
            return self.texts[(commit, path)]
        except KeyError:
            raise SpecUnreadable("missing") from None


class FakeDesignDirectionReader:
    """No test reads a real repo through the port. `read` answers what is mapped to the commit
    in `found` (a test sets or changes an entry to move the tip), then `default` when there is
    one, and otherwise raises `DesignDirectionUnreadable("commit")`; it does no confinement."""

    def __init__(
        self,
        found: Mapping[str, tuple[str | None, tuple[str, ...]]],
        default: tuple[str | None, tuple[str, ...]] | None = None,
    ) -> None:
        self.found = dict(found)
        self.default = default
        self.calls: list[str] = []

    def read(self, commit: str) -> tuple[str | None, tuple[str, ...]]:
        self.calls.append(commit)
        if commit in self.found:
            return self.found[commit]
        if self.default is not None:
            return self.default
        raise DesignDirectionUnreadable("commit")


READY_DIRECTION_TEXT = "## Concepto\nready direction"


class FakeDesignDirectionJudge:
    """The design direction gate's judge without Knowledge: `judge` answers what is scripted for
    the text in `verdicts`, and `default` (ready) for any other. `reference_keys` answers what
    `keys` holds for the text (empty otherwise) and `key_of` what `key_map` holds for the
    reference (None otherwise); neither normalises anything. Every call is recorded: `calls`
    for `judge`, `reference_keys_calls`, `key_of_calls` and `cited_calls`. `cited` is
    `design_direction.cited` itself."""

    def __init__(
        self,
        verdicts: Mapping[str | None, DirectionVerdict] | None = None,
        default: DirectionVerdict = DirectionVerdict("ready", ()),
        keys: Mapping[str | None, frozenset[str]] | None = None,
        key_map: Mapping[str, str] | None = None,
    ) -> None:
        self.verdicts = dict(verdicts or {})
        self.default = default
        self.keys = dict(keys or {})
        self.key_map = dict(key_map or {})
        self.calls: list[tuple[str | None, tuple[str, ...]]] = []
        self.reference_keys_calls: list[tuple[str | None, tuple[str, ...]]] = []
        self.key_of_calls: list[tuple[str, tuple[str, ...]]] = []
        self.cited_calls: list[tuple[str | None, str, frozenset[str]]] = []

    def judge(self, text: str | None, moodboard: tuple[str, ...]) -> DirectionVerdict:
        self.calls.append((text, moodboard))
        return self.verdicts.get(text, self.default)

    def reference_keys(self, text: str | None, moodboard: tuple[str, ...]) -> frozenset[str]:
        self.reference_keys_calls.append((text, moodboard))
        return self.keys.get(text, frozenset())

    def key_of(self, ref: str, moodboard: tuple[str, ...]) -> str | None:
        self.key_of_calls.append((ref, moodboard))
        return self.key_map.get(ref)

    def cited(self, text: str | None, line: str, tokens: Collection[str]) -> bool:
        """Knowledge's rule itself, never a copy of it; recorded in `cited_calls`."""
        self.cited_calls.append((text, line, frozenset(tokens)))
        return design_direction.cited(text, line, tokens)


class FakeSpecValidator:
    """GH-594: no test decides on a real spec through the port. `validate` answers `result` for
    every text and records each call as the tuple of its arguments, in `calls`."""

    def __init__(self, result: SpecContract | SpecCause = "spec_invalid") -> None:
        self.result = result
        self.calls: list[tuple[str, str, str, str | None, str | None]] = []

    def validate(
        self, text: str, path: str, commit: str, slice_id: str | None, owner_login: str | None
    ) -> SpecContract | SpecCause:
        self.calls.append((text, path, commit, slice_id, owner_login))
        return self.result


class FakeDraftSpecValidator(FakeSpecValidator):
    """GH-594 part 5c-1: answers `result` (`spec_unapproved`) for a draft text and `preview` for an
    approved one, and records every call as `FakeSpecValidator` does. `preview` is a contract
    unless a test sets another answer."""

    PREVIEW: SpecContract = {
        "path": "docs/specs/draft.md",
        "slice": "x",
        "commit": "a" * 40,
        "sha256": "b" * 64,
        "criteria": [],
        "screens": [],
        "risks": [],
        "touches_ui": False,
        "touches_copy": False,
    }

    def __init__(
        self,
        draft: SpecContract | SpecCause = "spec_unapproved",
        preview: SpecContract | SpecCause = PREVIEW,
    ) -> None:
        super().__init__(draft)
        self.preview = preview

    def validate(
        self, text: str, path: str, commit: str, slice_id: str | None, owner_login: str | None
    ) -> SpecContract | SpecCause:
        super().validate(text, path, commit, slice_id, owner_login)
        return self.result if "status: draft" in text else self.preview


class CommittingWorkspace(MemoryWorkspace):
    """GH-594 part 5c-1: a workspace whose commits hold what the checkout has, so a draft Spec
    can be read back at the commit that wrote it. Each `commit_all` makes a new full sha
    (`full_head`) and snapshots every `docs/specs/*.md` of the checkout at it, so `show` answers
    the text as it was at that commit. With `pinned_head` set, nothing is committed (`commit_all`
    answers `None`, as git does with nothing to commit) and `full_head` is that sha: what `show`
    knows of it is whatever the test put in `files`."""

    def __init__(self, pinned_head: str | None = None) -> None:
        super().__init__()
        self.pinned_head = pinned_head

    def commit_all(self, path: Path, message: str) -> str | None:
        super().commit_all(path, message)
        if self.pinned_head is not None:
            return None
        sha = self.full_head(path)
        for entry in sorted((path / "docs/specs").glob("*.md")):
            if not entry.is_file():
                continue
            text = entry.read_text(encoding="utf-8")
            self.files[(sha, f"docs/specs/{entry.name}")] = text
        return sha

    def full_head(self, path: Path) -> str:
        return self.pinned_head or f"{len(self.commits):040x}"


class FakeFreeSpace:
    """GH-391, invariant 7: no test reads the real volume. `read` answers `reading` for
    every path, ample by default (a terabyte and ten million inodes), or the reading of
    the longest path in `by_path` that contains the one asked, and records what was asked."""

    AMPLE = SpaceReading(free_bytes=10**12, free_inodes=10**7)

    def __init__(
        self, reading: SpaceReading = AMPLE, by_path: Mapping[Path, SpaceReading] | None = None
    ) -> None:
        self.reading = reading
        self.by_path = dict(by_path or {})
        self.asked: list[Path] = []

    def read(self, path: Path) -> SpaceReading:
        self.asked.append(path)
        containing = [p for p in self.by_path if path == p or p in path.parents]
        if not containing:
            return self.reading
        return self.by_path[max(containing, key=lambda p: len(p.parts))]


class FakePresenceReader:
    """A `PresenceReader` that answers the reading it was given."""

    def __init__(self, presence: Presence) -> None:
        self.presence = presence

    def read(self) -> Presence:
        return self.presence


class NoCpuPlacement:
    """A `CpuPlacement` that changes nothing and answers placed."""

    def lower(self) -> str | None:
        return None


class FakeReaper:
    """GH-282: records every reap it was asked for, as `(scope, task_id, run, token)`, and
    answers the tuple it was configured with, the same for every scope, never touching a
    process. `reaped` is the answer of `reap_task`, `reaped_runs` of `reap_run` and
    `reaped_attempts` of `reap_attempt`; each defaults to nothing reaped."""

    def __init__(
        self,
        reaped: tuple[ReapedProcess, ...] = (),
        *,
        reaped_runs: tuple[ReapedProcess, ...] = (),
        reaped_attempts: tuple[ReapedProcess, ...] = (),
        activity: ChildActivity | None = ChildActivity(cpu_ticks=0, running=False),
    ) -> None:
        self.reaped = reaped
        self.reaped_runs = reaped_runs
        self.reaped_attempts = reaped_attempts
        # What `child_activity` answers (GH-299); `None` is a scan that could not read.
        self.activity = activity
        self.scans = 0
        self.calls: list[tuple[str, str, int | None, str | None]] = []
        # GH-315: what `reap_within` answers, and the paths of each call.
        self.reaped_within: tuple[ReapedProcess, ...] = ()
        self.within_calls: list[tuple[Path, ...]] = []
        self.journal: list[str] | None = None

    def reap_within(self, paths: Sequence[Path]) -> tuple[ReapedProcess, ...]:
        self.within_calls.append(tuple(paths))
        if self.journal is not None:
            self.journal.extend(f"reap:{path.name}" for path in paths)
        return self.reaped_within

    def reap_task(self, task_id: str) -> tuple[ReapedProcess, ...]:
        self.calls.append(("task", task_id, None, None))
        return self.reaped

    def reap_run(self, task_id: str, run: int) -> tuple[ReapedProcess, ...]:
        self.calls.append(("run", task_id, run, None))
        return self.reaped_runs

    def reap_attempt(self, task_id: str, run: int, token: str) -> tuple[ReapedProcess, ...]:
        self.calls.append(("attempt", task_id, run, token))
        return self.reaped_attempts

    def child_activity(
        self, task_id: str, run: int, token: str, parent_pid: int
    ) -> ChildActivity | None:
        self.scans += 1
        return self.activity


class FakeLauncher:
    """GH-137: records every `argv` a poller would have spawned, in order, instead of
    ever calling `_spawn_detached`. `fails`, when given, is the set of 0-based call
    indices (counting every `spawn`, including the ones that fail) that raise
    `FileNotFoundError` instead of returning a pid -- `poll.execute`'s own `except
    OSError` seam (GH-140), never added to `spawned` since a real `Popen` never got the
    chance to run either."""

    def __init__(self, pid: int = 4242, fails: set[int] | None = None) -> None:
        self.pid = pid
        self.spawned: list[list[str]] = []
        self._fails = fails or set()
        self._calls = 0

    def spawn(self, argv: list[str]) -> int:
        index = self._calls
        self._calls += 1
        if index in self._fails:
            raise FileNotFoundError(2, "No such file or directory")
        self.spawned.append(list(argv))
        return self.pid


class FakeBoard:
    """GH-375: the Project board, in memory. Records every call as `(name, argument)`.
    `open` and `closed` are the issues it reads; `fail` (an exception) is raised by every
    method named in `fail_on` (all of them when empty); `unwritten` are issues `write`
    leaves out of the set it returns, as a partially failed batch would; `complete` is the
    flag of the `BoardWritten` it returns (False: a transport cause cut the round short)."""

    def __init__(
        self,
        open: Sequence[IssueRow] = (),
        closed: Sequence[IssueRow] = (),
        *,
        project: str = "PVT_1",
        fail: Exception | None = None,
        fail_on: Collection[str] = (),
        unwritten: Collection[int] = (),
        limit_reached: bool = False,
        complete: bool = True,
    ) -> None:
        self.complete = complete
        self.open = list(open)
        self.closed = list(closed)
        self.project = project
        self.fail = fail
        self.fail_on = set(fail_on)
        self.unwritten = set(unwritten)
        self.limit_reached = limit_reached
        self.calls: list[tuple[str, object]] = []
        self.written: list[FieldWrite] = []

    def _enter(self, name: str, argument: object = None) -> None:
        self.calls.append((name, argument))
        if self.fail is not None and (not self.fail_on or name in self.fail_on):
            raise self.fail

    def project_id(self) -> str:
        self._enter("project_id")
        return self.project

    def open_issues(self) -> list[IssueRow]:
        self._enter("open_issues")
        return list(self.open)

    def all_issues(self) -> tuple[list[IssueRow], bool]:
        self._enter("all_issues")
        return [*self.open, *self.closed], self.limit_reached

    def issue(self, number: int) -> IssueRow:
        self._enter("issue", number)
        for row in [*self.open, *self.closed]:
            if row.number == number:
                return row
        raise ValueError(f"no issue #{number}")

    def write(self, writes: Sequence[FieldWrite]) -> BoardWritten:
        self._enter("write", list(writes))
        self.written.extend(writes)
        return BoardWritten(frozenset(w.issue for w in writes) - self.unwritten, self.complete)


class FakeLabelTimeline:
    """GH-599: the `LabelTimeline` port with a canned answer, and the calls it was asked."""

    def __init__(self, read: str | None = "2026-10-05T12:00:00Z") -> None:
        self.read = read
        self.calls: list[tuple[int, str]] = []

    def label_added_at(self, issue: int, label: str) -> str | None:
        self.calls.append((issue, label))
        return self.read


class FakeBoardSent:
    """GH-375: the mirror's memory, in memory. `saved` keeps every memory it was given."""

    def __init__(self, memory: SentMemory | None = None) -> None:
        self.memory = memory if memory is not None else SentMemory()
        self.saved: list[SentMemory] = []

    def load(self) -> SentMemory:
        return self.memory

    def save(self, memory: SentMemory) -> None:
        self.saved.append(memory)
        self.memory = memory


class FakeLandRecord:
    """The playbook landing record, in memory: one attempt per product, `saved` keeps every
    attempt it was given."""

    def __init__(self, attempts: dict[str, LandAttempt] | None = None) -> None:
        self.attempts: dict[str, LandAttempt] = dict(attempts or {})
        self.saved: list[tuple[str, LandAttempt]] = []

    def load(self, product: str) -> LandAttempt | None:
        return self.attempts.get(product)

    def save(self, product: str, attempt: LandAttempt) -> None:
        self.saved.append((product, attempt))
        self.attempts[product] = attempt


class FakeReflectionRecord:
    """The reflection health record, in memory: one per product, `saved` keeps every record it
    was given. With `load_error`, `load` raises it. With `save_error`, `save` raises it and
    keeps nothing, from the save number `failing_save` (the first is 1) on."""

    def __init__(
        self,
        records: dict[str, ReflectionHealth] | None = None,
        *,
        save_error: OSError | None = None,
        load_error: Exception | None = None,
        failing_save: int = 1,
    ) -> None:
        self.records: dict[str, ReflectionHealth] = dict(records or {})
        self.saved: list[tuple[str, ReflectionHealth]] = []
        self.save_error = save_error
        self.load_error = load_error
        self.failing_save = failing_save

    def load(self, product: str) -> ReflectionHealth | None:
        if self.load_error is not None:
            raise self.load_error
        return self.records.get(product)

    def save(self, product: str, health: ReflectionHealth) -> None:
        if self.save_error is not None and len(self.saved) + 1 >= self.failing_save:
            raise self.save_error
        self.saved.append((product, health))
        self.records[product] = health


_INSTANTS = ("at", "started_at", "ended_at")


def unstamped(value: Any) -> Any:
    """`value` without the instants a node stamps (`at`, `started_at`, `ended_at`), at any depth:
    what a test compares when the stamp is not what it is about (`test_pause_stamps` and the
    run_role instants tests are)."""
    if isinstance(value, dict):
        return {k: unstamped(v) for k, v in value.items() if k not in _INSTANTS}
    if isinstance(value, list):
        return [unstamped(v) for v in value]
    return value


def stepping_now(
    start: str = "2026-11-06T12:00:00+00:00", step_s: float = 1.0
) -> Callable[[], str]:
    """A `Ports.now` that advances `step_s` seconds on every read, so the instants a node
    stamps are ordered and a test can tell which read made which."""
    moment = datetime.fromisoformat(start).astimezone(UTC)

    def now() -> str:
        nonlocal moment
        moment += timedelta(seconds=step_s)
        return moment.isoformat(timespec="milliseconds")

    return now


class FakeNotifier:
    """Keeps every `Mail` sent; `fail` makes the next `send` calls raise `NotifyFailed`."""

    def __init__(self) -> None:
        self.sent: list[Mail] = []
        self.calls = 0
        self.fail = 0

    def send(self, mail: Mail) -> None:
        self.calls += 1
        if self.fail:
            self.fail -= 1
            raise NotifyFailed("OSError")
        self.sent.append(mail)


class FakeNotified:
    """The record in memory; `save_fails` lists the 1-based save calls that raise."""

    def __init__(self, record: NotifiedRecord | None = None) -> None:
        self.record = record or NotifiedRecord(None, None, None, {})
        self.saves: list[NotifiedRecord] = []
        self.calls = 0
        self.save_fails: set[int] = set()

    def load(self) -> NotifiedRecord:
        return self.record

    def save(self, record: NotifiedRecord) -> None:
        self.calls += 1
        if self.calls in self.save_fails:
            raise OSError("disk full: secret-path")
        self.saves.append(record)
        self.record = record


class FakeActivity:
    """Rows seeded per read, answered as the real one does: after `since`, oldest first, cut at
    `limit`. `error` raises on every read; `reads` records `(kind, since)`."""

    def __init__(
        self, *, closed: Sequence[ActivityRow] = (), merged: Sequence[ActivityRow] = ()
    ) -> None:
        self.closed = list(closed)
        self.merged = list(merged)
        self.error: Exception | None = None
        self.reads: list[tuple[str, datetime]] = []

    def _read(
        self, kind: str, rows: list[ActivityRow], since: datetime, limit: int
    ) -> ActivityPage:
        self.reads.append((kind, since))
        if self.error is not None:
            raise self.error
        later = [r for r in rows if r.instant.tzinfo is None or r.instant > since]
        ordered = sorted(later, key=lambda r: (r.instant, r.number))
        cut_at = ordered[limit].instant if len(ordered) > limit else None
        return ActivityPage(tuple(ordered[:limit]), cut_at)

    def merged_prs(self, since: datetime, limit: int) -> ActivityPage:
        return self._read("merged", self.merged, since, limit)

    def closed_issues(self, since: datetime, limit: int) -> ActivityPage:
        return self._read("closed", self.closed, since, limit)


class FakeOrigin:
    """A `RepoOrigin` that answers `remote` (or `None`), raises `error` when set, and counts its
    reads in `calls`."""

    def __init__(self, remote: str | None = "https://github.com/acme/shop") -> None:
        self.remote = remote
        self.error: Exception | None = None
        self.calls = 0

    def url(self) -> str | None:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.remote


def memory_ports(
    runner: RoleRunner | None = None,
    *,
    documents: TaskDocuments | None = None,
    knowledge: ProductKnowledge | None = None,
    prompts: Prompts | None = None,
    flags: FlagVocabulary | None = None,
    inbox: Inbox | None = None,
    workspace: Workspace | None = None,
    tracker: Tracker | None = None,
    stack: ProductStack | None = None,
    commands: Commands | None = None,
    sample_app: SampleApp | None = None,
    reaper: ProcessReaper | None = None,
    check_scheduler: CheckScheduler | None = None,
    limits: RunLimits | None = None,
    perf_runner: PerfRunner | None = None,
    perf_lock: PerfLock | None = None,
    check_results: CheckResults | None = None,
    board: Board | None = None,
    board_sent: BoardSent | None = None,
    scratch: Scratch | None = None,
    free_space: FreeSpace | None = None,
    ci_logs: CiLogs | None = None,
    load_reader: LoadReader | None = None,
    experiment: ExperimentFile | None = None,
    spec_reader: SpecReader | None = None,
    design_direction_reader: DesignDirectionReader | None = None,
    design_direction_judge: DesignDirectionJudge | None = None,
    spec_validator: SpecValidator | None = None,
    now: Callable[[], str] | None = None,
    format_filing: FormatFiler | None = None,
    format_fixes: FormatFixReads | None = None,
    pending_paths: PendingPaths | None = None,
    notifier: Notifier | None = None,
    notified: Notified | None = None,
    issue_cache: IssueReadCache | None = None,
    master_health: MasterHealthStore | None = None,
    master_ci_logs: CiLogs | None = None,
    activity: Activity | None = None,
    notify_settings: NotifySettings | None = None,
    origin: RepoOrigin | None = None,
    gh_calls: GhCallLog | None = None,
    github_budget: GithubBudget | None = None,
    live: LiveTasks | None = None,
    batch_git: BatchGit | None = None,
    cpu_placement: CpuPlacement | None = None,
    run_limits_store: RunLimitStore | None = None,
) -> Ports:
    return Ports(
        runner=runner if runner is not None else ScriptedRunner(),
        documents=documents if documents is not None else MemoryDocuments(),
        knowledge=knowledge if knowledge is not None else MemoryKnowledge(),
        prompts=prompts if prompts is not None else MemoryPrompts(),
        flags=flags if flags is not None else MemoryFlags(),
        inbox=inbox if inbox is not None else MemoryInbox(unseeded_body="Issue body."),
        workspace=workspace if workspace is not None else MemoryWorkspace(),
        tracker=tracker if tracker is not None else MemoryTracker(),
        stack=stack if stack is not None else MemoryStack(),
        commands=commands if commands is not None else MemoryCommands(),
        sample_app=sample_app if sample_app is not None else MemorySampleApp(),
        reaper=reaper if reaper is not None else FakeReaper(),
        check_scheduler=check_scheduler if check_scheduler is not None else FakeCheckScheduler(),
        gh_calls=gh_calls if gh_calls is not None else NullGhCallLog(),
        cpu_placement=cpu_placement if cpu_placement is not None else NoCpuPlacement(),
        run_limits_store=(
            run_limits_store if run_limits_store is not None else MemoryRunLimitStore()
        ),
        limits=limits if limits is not None else RunLimits(),
        now=now if now is not None else stepping_now(),
        perf_runner=perf_runner,
        perf_lock=perf_lock,
        check_results=check_results,
        board=board,
        board_sent=board_sent,
        scratch=scratch,
        free_space=free_space,
        ci_logs=ci_logs,
        load_reader=load_reader,
        experiment=experiment,
        spec_reader=spec_reader,
        design_direction_reader=(
            design_direction_reader
            if design_direction_reader is not None
            else FakeDesignDirectionReader({}, default=(READY_DIRECTION_TEXT, ()))
        ),
        design_direction_judge=(
            design_direction_judge
            if design_direction_judge is not None
            else FakeDesignDirectionJudge()
        ),
        spec_validator=spec_validator,
        format_filing=format_filing,
        format_fixes=format_fixes,
        pending_paths=pending_paths,
        notifier=notifier,
        notified=notified,
        issue_cache=issue_cache,
        master_health=master_health,
        master_ci_logs=master_ci_logs,
        activity=activity,
        notify_settings=notify_settings,
        origin=origin,
        github_budget=github_budget,
        live=live,
        batch_git=batch_git,
    )


# Recorded role outputs, as the harness would hand them back.

# A capability file as PM must return it: it opens with the jobs it serves.
REPORTS = "# Reports\n\n## Jobs\n\n- When I audit, I want CSV, so I can file it.\n\nCSV export."


def questions(
    n: int = 1,
    done: bool = False,
    cost: float = 0.05,
    session: str = "q",
    invariants: Sequence[object] = (),
) -> RawResult:
    text = "### Closing\n\nDecided." if done else f"❓ **Q{n}** - **Scope**: which?\n\n➡️ a"
    return RawResult(
        {"markdown": text, "done": done, "invariants": list(invariants)}, cost, 2, session
    )


def answers(
    n: int = 1,
    for_human: Sequence[object] = (),
    withdrawn: Sequence[object] = (),
    cost: float = 0.1,
    session: str = "a",
) -> RawResult:
    return RawResult(
        {
            "markdown": f"**Q{n}**: accepted",
            "questions_for_human": list(for_human),
            "withdrawn": list(withdrawn),
        },
        cost,
        1,
        session,
    )


def tech_answers(
    n: int = 1, for_pm: Sequence[object] = (), cost: float = 0.1, session: str = "t"
) -> RawResult:
    return RawResult(
        {"markdown": f"**Q{n}**: accepted", "questions_for_pm": list(for_pm)}, cost, 1, session
    )


def consulted(
    n: int = 1,
    for_human: Sequence[object] = (),
    withdrawn: Sequence[object] = (),
    definitions: Sequence[object] | None = None,
    glossary: Sequence[object] | None = None,
    cost: float = 0.15,
    session: str = "pm",
) -> RawResult:
    return RawResult(
        {
            "markdown": f"**Q{n}**: the stored date",
            "questions_for_human": list(for_human),
            "withdrawn": list(withdrawn),
            "definitions": definitions or [],
            "glossary": glossary or [],
        },
        cost,
        1,
        session,
    )


def planned(
    *subtasks: dict[str, object],
    cost: float = 0.3,
    session: str = "tl",
    invariants: Sequence[object] = (),
    integration: str = "",
    estimated_cost_usd: float = 20.0,
    estimated_files: int = 5,
    tracker_items: Sequence[dict[str, str]] = (),
    hand_files: int = 1,
    hand_lines: int = 10,
    test_lines: int = 10,
) -> RawResult:
    items: list[dict[str, object]] = [
        {"id": "api", "title": "API", "brief": "Build it.", "seams": ["GET /x"]},
        *subtasks,
    ]
    markdown = "### Solution\n\nHex.\n\n### Subtasks\n\n" + "\n\n".join(
        f"#### {i['id']}\n\n{i['brief']}" for i in items
    )
    return RawResult(
        {
            "markdown": markdown,
            "subtasks": items,
            "invariants": list(invariants),
            "integration": integration,
            "estimated_cost_usd": estimated_cost_usd,
            "estimated_files": estimated_files,
            "hand_files": hand_files,
            "hand_lines": hand_lines,
            "test_lines": test_lines,
            "ci_required": [],
            "ci_none_reason": "The issue requires no external check.",
            "security_surfaces": [],
            **({"tracker_items": [dict(i) for i in tracker_items]} if tracker_items else {}),
        },
        cost,
        2,
        session,
    )


def planned_tracker_only(
    items: Sequence[dict[str, str]],
    *,
    cost: float = 0.3,
    session: str = "tl",
    estimated_cost_usd: float = 2.0,
) -> RawResult:
    """A Tech Lead plan whose only work is on the issue tracker (GH-336): typed items, no
    subtasks, no parts and no file. Its `items` are the typed `human` tracker items (GH-663)."""
    return RawResult(
        {
            "markdown": "### Solution\n\nThe work is on the tracker.",
            "subtasks": [],
            "invariants": [],
            "integration": "",
            "estimated_cost_usd": estimated_cost_usd,
            "estimated_files": 0,
            "hand_files": 0,
            "hand_lines": 0,
            "test_lines": 0,
            "ci_required": [],
            "ci_none_reason": "The work is on the tracker.",
            "security_surfaces": [],
            "tracker_items": [dict(i) for i in items],
        },
        cost,
        2,
        session,
    )


# What every part declares besides its title, body and dependencies (GH-592).
PART_DEFAULTS: dict[str, object] = {
    "hand_files": 1,
    "hand_lines": 10,
    "test_lines": 10,
    "kind": "change",
    "guard": "",
}


def _reasons_for(part: dict[str, object]) -> dict[str, object]:
    """One reason per edge a fake part declares (GH-837), unless the test wrote its own."""
    edges = part.get("depends_on") or []
    assert isinstance(edges, list)
    return {"depends_on_reasons": [f"needs what part {dep} creates" for dep in edges]}


def planned_parts(
    *parts: dict[str, object],
    cost: float = 0.3,
    session: str = "tl",
    invariants: Sequence[object] = ("Every part ships alone.",),
    estimated_cost_usd: float = 400.0,
    estimated_files: int = 90,
    hand_files: int = 1,
    hand_lines: int = 10,
    test_lines: int = 10,
) -> RawResult:
    """A Tech Lead plan that does not fit (ADR-0054): parts and no subtasks. With no part
    given, two, the second needing the first."""
    given = list(parts) or [
        {"title": "Catalogue", "body": "Extract the strings.", "depends_on": []},
        {"title": "Screens", "body": "Translate the screens.", "depends_on": [1]},
    ]
    items: list[dict[str, object]] = [
        {**PART_DEFAULTS, **_reasons_for(item), **item} for item in given
    ]
    markdown = "### Solution\n\nCut it.\n\n### Parts\n\n" + "\n\n".join(
        f"#### {i['title']}\n\n{i['body']}" for i in items
    )
    return RawResult(
        {
            "markdown": markdown,
            "subtasks": [],
            "parts": items,
            "invariants": list(invariants),
            "integration": "",
            "estimated_cost_usd": estimated_cost_usd,
            "estimated_files": estimated_files,
            "hand_files": hand_files,
            "hand_lines": hand_lines,
            "test_lines": test_lines,
            "ci_required": [],
            "ci_none_reason": "The issue requires no external check.",
            "security_surfaces": [],
        },
        cost,
        2,
        session,
    )


def delivered(summary: str = "done", cost: float = 0.5, session: str = "dev") -> RawResult:
    return RawResult(
        {"markdown": "### Changes\n\nx.py", "summary": summary, "assumptions": []},
        cost,
        10,
        session,
    )


def finding(
    severity: str = "blocking",
    category: str = "spec-behaviour",
    claim: str = "wrong",
    scope: str = "subtask",
) -> dict[str, str]:
    return {
        "location": "x.py:1",
        "claim": claim,
        "evidence": "$ pytest tests/test_x.py\nFAILED",
        "severity": severity,
        "scope": scope,
        "category": category,
    }


def reviewed(
    kind: str = "approved",
    reason: str = "fine",
    cost: float = 0.2,
    category: str = "spec-behaviour",
    findings: list[dict[str, str]] | None = None,
    settled: Sequence[object] = (),
    security_findings: list[dict[str, str]] | None = None,
) -> RawResult:
    """The verdict is derived: a return is a review with a blocking finding. `security_findings`
    is what a review of a change with a security surface also answers; absent by default."""
    if findings is None:
        findings = [finding(category=category, claim=reason)] if kind == "returned" else []
    return RawResult(
        {
            "markdown": "### Findings\n\nNone.",
            "reason": reason,
            "findings": findings,
            "settled": list(settled),
            **({} if security_findings is None else {"security_findings": security_findings}),
        },
        cost,
        3,
        "rv",
    )


def classified(type_: str = "feature", confidence: str = "high", cost: float = 0.01) -> RawResult:
    return RawResult(
        {"markdown": "Clear.", "type": type_, "confidence": confidence, "reason": "r"}, cost
    )


def defined(n: int = 1, cost: float = 0.1) -> RawResult:
    return RawResult(
        {
            "markdown": f"### Behaviour\n\nv{n}\n\n### For the next role\n\nDefinition v{n}.",
            "flags": {"touches_ui": False, "touches_copy": True},
        },
        cost,
    )


def verdict(
    kind: str,
    reason: str = "r",
    definitions: Sequence[object] | None = None,
    glossary: Sequence[object] | None = None,
    cost: float = 0.2,
    flags: dict[str, bool] | None = None,
) -> RawResult:
    if definitions is None:
        definitions = [{"capability": "reports", "content": REPORTS}] if kind == "approved" else []
    return RawResult(
        {
            "markdown": f"### Verdict\n\n{kind}\n\n### For the next role\n\n{reason}",
            "verdict": kind,
            "reason": reason,
            "flags": {"touches_ui": False, "touches_copy": False} if flags is None else flags,
            "definitions": definitions,
            "glossary": glossary or [],
        },
        cost,
    )


# The design branch's own roles (ADR-0040): UX Designer/UI Designer write a plain
# `DesignDraft` (nothing but `markdown`); UX Lead/UI Lead write a `DesignReview`
# (a verdict plus every finding); PM's consolidation writes a `Consolidation` (a
# verdict, the questions UX's blocking findings become, and the rest as observations).


def design_draft(markdown: str = "### Flow\n\nUnchanged.", cost: float = 0.1) -> RawResult:
    return RawResult({"markdown": markdown}, cost)


def design_findings(
    kind: str, reason: str = "r", items: Sequence[object] | None = None, cost: float = 0.1
) -> RawResult:
    return RawResult(
        {
            "markdown": f"### Walk\n\nOk.\n\n### Verdict\n\n{kind}\n\n{reason}",
            "verdict": kind,
            "reason": reason,
            "items": items or [],
            # The final leads' `FinalDesignReview` requires both; the design branch ignores them.
            "drawing_checks": [],
            "departures": [],
        },
        cost,
    )


def final_validation(
    kind: str = "approved",
    reason: str = "r",
    blocking: Sequence[object] | None = None,
    cost: float = 0.2,
    definitions: Sequence[object] | None = None,
) -> RawResult:
    """PM's early, UI-only final validation (ADR-0040): same `verdict`/`reason` shape,
    `blocking` -- one-line claims the integration review must settle, empty on `approved` --
    and the close-time `definitions` (capability files), empty when none changed."""
    return RawResult(
        {
            "markdown": f"### Verdict\n\n{kind}\n\n{reason}",
            "verdict": kind,
            "reason": reason,
            "blocking": list(blocking or []),
            "definitions": list(definitions or []),
        },
        cost,
    )


def consolidation(
    kind: str = "approved",
    reason: str = "r",
    questions: Sequence[object] | None = None,
    observations: Sequence[object] | None = None,
    cost: float = 0.2,
) -> RawResult:
    return RawResult(
        {
            "markdown": f"### Verdict\n\n{kind}\n\n{reason}\n\n### PRD\n\nConsolidated.",
            "verdict": kind,
            "reason": reason,
            "questions_for_human": list(questions or []),
            "observations": observations or [],
        },
        cost,
    )


# The stack review path (ADR-0034, issue #40): the author's own proposal.


def stack_proposal(
    verdict_text: str = "keep the stack",
    stack_diff: str = "- a diff",
    standards: str = "## Engineering standards\n\nHex.",
    adr_draft: str = "an ADR draft",
    cost: float = 0.3,
    session: str = "stack",
) -> RawResult:
    return RawResult(
        {
            "markdown": "### Verdict\n\nDecided.",
            "verdict": verdict_text,
            "stack_diff": stack_diff,
            "standards": standards,
            "adr_draft": adr_draft,
        },
        cost,
        2,
        session,
    )


# The bug path (issue #65): the Product Analyst's diagnosis and PM's ruling on it.


def diagnosed(
    ruling: str = "bug",
    capability: str = "dashboard",
    for_pm: Sequence[object] = (),
    cost: float = 0.1,
) -> RawResult:
    return RawResult(
        {
            "markdown": f"### Reproduction\n\nRan it.\n\n### Ruling\n\n{ruling}",
            "ruling": ruling,
            "capability": capability,
            "questions_for_pm": list(for_pm),
        },
        cost,
        3,
        "pa",
    )


def ruled(
    kind: str = "approved",
    ruling: str = "bug",
    reason: str = "r",
    definitions: Sequence[object] | None = None,
    glossary: Sequence[object] | None = None,
    cost: float = 0.2,
) -> RawResult:
    return RawResult(
        {
            "markdown": f"### Verdict\n\n{kind}: {ruling}\n\n### For the next role\n\n{reason}",
            "verdict": kind,
            "ruling": ruling,
            "reason": reason,
            "definitions": definitions or [],
            "glossary": glossary or [],
        },
        cost,
    )


def real_commands() -> ShellCommands:
    """`ShellCommands` over real bash with a real reaper whose worktrees root reaches
    nothing: each check reaps its own mark, and no cwd reap can match."""
    return ShellCommands(
        "tests", ShellReaper("tests", Path("/nonexistent/worktrees")), NullStopFlag()
    )


# The texts (README.md, 4): Tech Writer writes a plain `CopyDraft`, its review a `CopyReview`.


def copy_draft(markdown: str = "### Texts\n\n- `Export` button: Export report.") -> RawResult:
    return RawResult({"markdown": markdown}, 0.1)


def copy_finding(
    location: str = "src/x.py:12",
    claim: str = "The error says `failed`, the criteria ask for what to do next",
    severity: str = "important",
    scope: str = "subtask",
    category: str = "copy-criteria-written",
    proposed: str = "Could not export. Try again.",
    evidence: str = "Errors say what to do next.",
) -> dict[str, str]:
    return {
        "location": location,
        "claim": claim,
        "evidence": evidence,
        "proposed": proposed,
        "severity": severity,
        "scope": scope,
        "category": category,
    }


def copy_reviewed(
    findings: Sequence[dict[str, str]] = (),
    settled: Sequence[str] = (),
    proposed_standards: str = "",
    cost: float = 0.2,
) -> RawResult:
    return RawResult(
        {
            "markdown": "### Review\n\nChecked the diff.",
            "findings": list(findings),
            "settled": list(settled),
            "proposed_standards": proposed_standards,
        },
        cost,
    )


class BadGatewayComments(MemoryTracker):
    """A `MemoryTracker` whose `comment` and `note` run through a real `GhTracker` over a
    fake `gh` that answers 502 every time, under the run/resume retry policy with an
    injected sleep (GH-389). `gh_calls` keeps every argv, `slept` every wait; nothing sleeps."""

    BAD_GATEWAY = "non-200 OK status code: 502 Bad Gateway body: <html>"

    def __init__(self) -> None:
        super().__init__()
        import subprocess

        from agentic.core.process.adapters.github.run import GhRetry
        from agentic.core.process.adapters.github.tracker import GhTracker

        self.gh_calls: list[Any] = []
        self.slept: list[float] = []

        def gh(args: Any, cwd: Any, capture_output: Any, text: Any, check: Any) -> Any:
            self.gh_calls.append(args)
            raise subprocess.CalledProcessError(1, args, stderr=self.BAD_GATEWAY)

        self._gh = GhTracker(
            Path("/p"),
            gh,
            log=lambda _line: None,
            retry=GhRetry(max_wait_s=900, sleep=self.slept.append),
            now=lambda: "2026-10-28T00:00:00Z",
        )

    def comment(self, task_id: str, text: str) -> None:
        self._gh.comment(task_id, text)

    def note(self, task_id: str, text: str) -> TrackerFailure | None:
        return self._gh.note(task_id, text)


async def full_checks_in_task_checkout(
    state: TaskState, cfg: Configuration, ports: Ports, **more: Any
) -> TaskState:
    """`full_checks` on the task checkout the way `verifiers.verify` hands it in (GH-469): the
    checkout is resolved here, with the product's setup, and the use case only judges it."""
    from agentic.core.process.application.checkouts import task_checkout
    from agentic.core.process.application.full_checks import full_checks

    return await full_checks(state, cfg, ports, checkout=task_checkout(state, cfg, ports), **more)


def eval_set_yaml(*issues: int, smoke: int | None = None, extra: str = "") -> str:
    """The text of an `.agentic/eval-set.yaml` freezing `issues` at one base (GH-470),
    `smoke` defaulting to the first. `extra` is appended verbatim, for a malformed one."""
    lines = ["entries:"]
    for number in issues:
        lines += [
            f"  - issue: {number}",
            f"    base: {'a' * 40}",
            f"    title: Issue {number}",
            f"    body: Body of issue {number}",
        ]
    lines.append(f"smoke: {issues[0] if smoke is None else smoke}")
    return "\n".join(lines) + "\n" + extra


def measured(state: Mapping[str, Any]) -> dict[str, Any]:
    """`state` with the early size check already answered (`fits`): the one place the seed row is
    written, so a test that is not about the early check never runs the definition sizer."""
    row = {"verdict": "go", "cause": "fits", "at": "2026-01-01T00:00:00+00:00"}
    return {**state, "early_split": [row]}


class Measured:
    """A compiled graph whose runs on a task start with the early size check answered
    (`measured`), so a test that is not about it never runs the definition sizer. Anything else
    is the graph's own."""

    def __init__(self, graph: Any):
        self._graph = graph

    async def ainvoke(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
        if isinstance(input, Mapping):
            await self._graph.aupdate_state(config, measured({}), as_node="classify")
        return await self._graph.ainvoke(input, config=config, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._graph, name)


class MeasuredBuilder:
    """The graph builder `cli._run` compiles itself: what it compiles is a `Measured` graph."""

    def __init__(self, builder: Any):
        self._builder = builder

    def compile(self, *args: Any, **kwargs: Any) -> Measured:
        return Measured(self._builder.compile(*args, **kwargs))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._builder, name)


def early_sized(
    hand_files: int = 1,
    hand_lines: int = 10,
    test_lines: int = 10,
    parts: Sequence[dict[str, object]] = (),
    cost: float = 0.05,
) -> RawResult:
    """What the definition sizer answers: the declared size of the whole task and, when it cuts
    it, the parts (each with the edges' reasons and the default size of a part)."""
    items = [{**PART_DEFAULTS, **_reasons_for(p), **p} for p in parts]
    return RawResult(
        {
            "markdown": "Bucket read; cut.",
            "estimated_cost_usd": 5.0,
            "estimated_files": 5,
            "hand_files": hand_files,
            "hand_lines": hand_lines,
            "test_lines": test_lines,
            "parts": items,
        },
        cost,
    )


def heal_arguments(product: Path) -> dict[str, Any]:
    """What a real `GitWorkspace` needs to answer `heal_objects` (GH-1296: every checkout request
    now asks it first): a quarantine beside the product, never inside it, ample fake space and a
    floor. For a test that builds the real workspace and goes through `task_checkout`."""
    return {
        "quarantine": product.parent / f"{product.name}-quarantine",
        "free_space": FakeFreeSpace(),
        "floor_bytes": 1024,
    }
