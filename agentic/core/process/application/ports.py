"""What the use cases need from the outside, as protocols (ADR-0007).

Each port has one implementation today, over the product directory or the Claude
Agent SDK. They exist to keep the rules of the process out of the disk and the
harness, not as the product adapter: that one is now extractable, because the
second product arrived and it is this repo (README.md, 8; ADR-0017).
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, Protocol

from ..domain import document
from ..domain.board import Field, FieldWrite
from ..domain.board_schema import FieldNode, Step
from ..domain.check_schedule import CheckPriority
from ..domain.ci import CiReport, CiUnreadable, Containment, DispatchedRun, JobLog
from ..domain.design import Design, NotReady, PrototypeListing
from ..domain.docs import Ancestry, Docs
from ..domain.etag_cache import CacheEntry
from ..domain.exempt_queue import ExemptAttempt, ExemptCandidate, ExemptKind, ExemptWait
from ..domain.gh_calls import GH_CALL_KINDS, DrainedCalls, GhCaller, GhCallKind
from ..domain.git_objects import HealNote
from ..domain.git_objects import HealReport as HealReport  # re-exported: dry_run builds one
from ..domain.github_access import Turn as Turn
from ..domain.github_access import WriteGate as WriteGate
from ..domain.github_budget import Budget
from ..domain.issue_cache import IssueCacheEntry
from ..domain.landing import IssueRef
from ..domain.merge_probe import MergeProbe
from ..domain.merge_trust import MasterHealth
from ..domain.notify import NotifiedRecord
from ..domain.performance import Run, Scenario
from ..domain.playbook import Playbook
from ..domain.playbook_land import LandAttempt
from ..domain.presubmit import ApiBreakLine, CheckResult, CiCover, CiDispatch, RerunForm
from ..domain.rate_limit_wait import RateLimitReading
from ..domain.reaping import ReapedProcess
from ..domain.reflection_health import ReflectionHealth
from ..domain.roles import Role
from ..domain.rules import Commit, LandWait, MergeFailure, RunKind, SpendRun, motive
from ..domain.run_check import Verification
from ..domain.run_limit import AutomaticLimit, ManualLimit, Unknown
from ..domain.scratch import (
    OwnerKind,
    PartitionListing,
    ScratchListing,
    SpaceReading,
    SweepDecision,
)
from ..domain.security_surface import SecurityArea
from ..domain.size_budget import NumstatRow
from ..domain.spec_delivery import SpecCause, SpecContract, SpecReadCause, SpecReadRefusal
from ..domain.stage0_rotation import (
    Green,
    Heartbeat,
    Prepared,
    Proceed,
    Red,
    Stop,
    SwitchRecord,
    Unavailable,
    Unreadable,
    WindowEntry,
)
from ..domain.stall import ChildActivity, Stall
from ..domain.suppressions import Forbidden
from ..domain.task import (
    CheckRun,
    DependencyState,
    DirectionVerdict,
    Failure,
    FailureReason,
    FlakeRecord,
    FormatIssueRecord,
    MergeOutcome,
    OwnerRuleElsewhere,
    PullRequest,
    RefusalRepair,
    RefusalRule,
    TaskInput,
    TaskState,
    TrackerFailure,
    TrackerFailureClass,
    TrackerFailureRecord,
)
from .limits import RunLimits


@dataclass(frozen=True)
class CheckRuns:
    """What the Developer's Bash hooks recorded in one attempt (GH-467): the last rows of its
    own check runs, how many older ones were dropped past the cap, and how many hook errors
    were swallowed recording them. Travels on `RawResult` and `AttemptFailed`; `run_role`
    writes it on the `RoleRun` of the attempt that delivered or on the `Failure` of the one
    that failed, never both."""

    rows: list[CheckRun] = field(default_factory=list)
    dropped: int = 0
    errors: int = 0


@dataclass(frozen=True)
class RawResult:
    """One attempt of a role, as the harness saw it end. Validation is the use case's."""

    structured_output: Any
    cost_usd: float = 0.0
    turns: int = 0
    # Claude Code session of the attempt: `claude -r <id>` reopens it.
    session_id: str = ""
    # `cost_usd` split by model: the parent's and its sub-agents' (ADR-0013, addendum).
    cost_by_model: dict[str, float] = field(default_factory=dict)
    # Token usage of the delivering `ResultMessage`, normalised to the closed `kind`
    # set `agentic.role.tokens` groups by (`input`, `output`, `cache_read`,
    # `cache_write`) off the SDK's own `input_tokens`, `output_tokens`,
    # `cache_read_input_tokens`, `cache_creation_input_tokens`. Scoped to this one
    # `query()` call, never the Claude Code session's cumulative total across an
    # earlier call it resumed: a probe that resumed a session across two separate
    # `query()` calls showed the second call's `usage` carrying only what it itself
    # spent, not the first call's added in (observability/README.md, 14), so a retry's
    # or a cross-node resume's first round needs no baseline subtracted from it. Zeroed
    # (all four kinds present, at 0), never omitted, when the SDK reports none.
    usage: dict[str, int] = field(default_factory=dict)
    # Calls to the model in this run: one per `AssistantMessage` message the runner saw
    # before the delivery — the SDK does not otherwise distinguish a "call" from a
    # "turn" (`num_turns`, which counts turns, not calls, and the two differ on a run
    # with sub-agents in the foreground).
    calls: int = 0
    # `tool_use` blocks of this run, by tool name, counted the same way; a name outside
    # the known set (Bash, Read, Edit, Write, Grep, Glob, Agent, Skill,
    # StructuredOutput) counts as `other`.
    tool_calls: dict[str, int] = field(default_factory=dict)
    # Write attempts the SDK's permission layer denied during this run, for a role that
    # does not execute (glossary: Negación; `claude_sdk.runner._deny_writes`). `0` for a
    # role that executes, which never gets the callback wired at all.
    denials: int = 0
    # Whether the live turn-budget notice (`domain/turn_notice.py`; ADR-0004, seventh
    # addendum) fired during this run: the `PostToolUse` hook `hooks_for` wires for a
    # role `turn_notice.margin_for` covers crossed its close-out margin. `False` for
    # every other role, which never gets that hook wired at all (the same shape
    # `denials` has for a role that executes).
    turn_notice: bool = False
    # How many times the notice fired during this run (`domain/turn_notice.py`; ADR-0004,
    # seventh addendum, revised by its 2026-09-22 addendum): a fact beside `turn_notice`,
    # never replacing it (ADR-0008: added, never renamed). `0` for every run `turn_notice`
    # is `False` for, and for every run recorded before this field existed.
    turn_notice_firings: int = 0
    # `tool_calls[DELIVERY_TOOL]` (glossary: Emisión de entrega), exposed as its own
    # field because an attempt that never delivers still needs the number: `tool_calls`
    # itself is only returned on the happy path, while this travels through
    # `AttemptFailed` too (`ClaudeSdkRunner.run_once`'s own local counter, read before
    # every one of its six raise sites). `0` means this attempt saw no call to the
    # delivery tool at all, never "unknown".
    deliveries: int = 0
    # Denials the presubmit itself issued during this run (glossary: Puerta de
    # entrega), off the same closure shape `denials` has for `_deny_writes`
    # (`hooks._presubmit`'s own `on_denied`). A different fact from `deliveries`: a
    # presubmit denial is the gate working as designed, never a re-emission of an
    # invalid shape, and a different fact from `denials`, which is the SDK's own
    # permission layer denying a role that does not execute. `0` for every run whose
    # presubmit never refused, which is every run with no presubmit wired at all.
    presubmit_denials: int = 0
    # `TurnCount.value` at the end of the attempt (`domain/turn_notice.py`'s own counted
    # quantity, ADR-0031, issue #117): the main-thread `AssistantMessage` count the
    # notice's positions are stated in. `0` for a role the notice does not cover, since
    # the runner never wires the counter for one. Written on every attempt, cut as well
    # as delivering (`ClaudeSdkRunner.run_once`'s six raise sites read the same
    # `turns.value` this field carries), because a cut is the population that can
    # refute the assumption `domain/turn_notice.py`'s docstring states: an attempt cut
    # by `max_turns` whose recorded `main_thread_turns` sits below the cap that same attempt
    # ran with (`Failure.max_turns`, `rules.retry_turns`; `role.max_turns` only for a record
    # without the field) refutes "count >= consumed turns".
    main_thread_turns: int = 0
    # The processes the reaper stopped when this attempt's session ended (GH-282,
    # ADR-0052): what a role left running in the background. Empty when there were none,
    # which is nearly every attempt, and a cancelled attempt has no result to carry it.
    reaped: list[ReapedProcess] = field(default_factory=list)
    # The Developer's own check runs in this attempt (`CheckRuns`); empty for every other role.
    check_runs: CheckRuns = field(default_factory=CheckRuns)


class AttemptFailed(Exception):
    """The attempt broke in the harness: an exception, `max_turns` exhausted, the money
    cap hit, no result. The use case decides whether to retry (README.md, 3), and it
    resumes `session_id` when the attempt left one: what the model read and did is
    still there (ADR-0004, addendum).

    `reason`, from the closed set `FailureReason`, is the raise site's own call, never
    guessed later by parsing `error`: it is what `agentic.role.failures` groups by.

    `error` passes through `rules.motive` before it becomes the exception's own message
    (`str(exc)`, what `run_with_retry` records as the attempt's `Failure.error` and what
    a second failure's `RoleFailure` carries verbatim): the choke point every raise site
    inherits instead of building the guarantee itself (issue #66) — a motive here never
    has an empty or tautological diagnostic part, whatever the site interpolated."""

    def __init__(
        self,
        error: str,
        cost_usd: float = 0.0,
        session_id: str = "",
        reason: FailureReason = "other",
        denials: int = 0,
        turn_notice: bool = False,
        turn_notice_firings: int = 0,
        deliveries: int = 0,
        presubmit_denials: int = 0,
        main_thread_turns: int = 0,
        reaped: Sequence[ReapedProcess] = (),
        space: SpaceReading | None = None,
        enospc: bool = False,
        check_runs: CheckRuns | None = None,
        rule: RefusalRule | None = None,
        field: str = "",
        value: str | None = None,
        detail: str = "",
        repairs: Sequence[RefusalRepair] = (),
        value_len: int | None = None,
        stall: Stall | None = None,
    ):
        super().__init__(motive(error, reason))
        self.cost_usd = cost_usd
        self.session_id = session_id
        self.reason = reason
        # Write attempts the SDK denied before this attempt broke (glossary: Negación);
        # `0` when the raise site had none to report, which is every site but the
        # runner's own (`RawResult.denials`' own docstring).
        self.denials = denials
        # Whether the live turn-budget notice fired before this attempt broke
        # (`RawResult.turn_notice`'s own docstring); `False` at every raise site but
        # the runner's own.
        self.turn_notice = turn_notice
        # How many times the notice fired before this attempt broke (`RawResult.
        # turn_notice_firings`'s own docstring); `0` at every raise site but the
        # runner's own.
        self.turn_notice_firings = turn_notice_firings
        # Calls to the delivery tool this attempt saw before it broke
        # (`RawResult.deliveries`' own docstring); `0` means none were seen, never
        # "unknown" -- every one of the runner's six raise sites sets it from the same
        # local counter, so no site defaults it by omission.
        self.deliveries = deliveries
        # Presubmit denials this attempt saw before it broke (`RawResult.presubmit_
        # denials`'s own docstring); `0` at every raise site but the runner's own.
        self.presubmit_denials = presubmit_denials
        # `TurnCount.value` at the point this attempt broke (`RawResult.main_thread_
        # turns`'s own docstring); `0` for a role the notice does not cover, and at
        # every raise site but the runner's own. Set at every one of the runner's six
        # raise sites, not only the successful return, because a cut is the population
        # that can refute the counted-quantity assumption `domain/turn_notice.py`
        # states.
        self.main_thread_turns = main_thread_turns
        # What the reaper stopped when this attempt's session ended (`RawResult.reaped`'s
        # own docstring); empty at every raise site but the runner's own.
        self.reaped = list(reaped)
        # What the volumes had left when this attempt broke (GH-391): the lower of the
        # scratch volume's and `/tmp`'s free bytes and free inodes, read after the
        # attempt's processes were reaped and before its scratch was removed. `None` at
        # every raise site but the runner's own, and when it had no scratch to measure.
        # Stamped here, never classified: a measurement is not a verdict.
        self.space = space
        # Whether an `OSError` with `errno.ENOSPC` was raised in the system's own process
        # during this attempt (a hook, a stream write, the presubmit), caught as the
        # structured error it is and never by reading text.
        self.enospc = enospc
        # The Developer's own check runs before this attempt broke (`RawResult.check_runs`);
        # empty at every raise site but the runner's own and `run_role._attempt`'s.
        self.check_runs = check_runs if check_runs is not None else CheckRuns()
        # The refusal rule and the schema field it names (GH-1011), decided at the raise
        # site in `run_role._attempt` and nowhere else; `None` and `""` at every other site.
        self.rule = rule
        self.field = field
        # What the role wrote in `field` and the refusal's own motive, both already cleaned by
        # `refusal_retry` (GH-1017), for the retry message; `None` and `""` at every other site.
        self.value = value
        self.detail = detail
        # The refusals this attempt repaired before the one that failed it (GH-1016): its own
        # record, never another attempt's; empty at every other site.
        self.repairs = list(repairs)
        # How the stall was told (GH-978): the silence, the last event's kind and whether a
        # hook was in flight, set only where `reason` is `stall` (the runner's watchdog);
        # `None` at every other site.
        self.stall = stall
        # The size of the refused value, measured by `run_role._refused` on the raw structured
        # output before `refusal_retry.clean_value` cut it (`format_issue.value_len`); `None`
        # at every other site and when the size is unknown.
        self.value_len = value_len


class Presubmit(Protocol):
    """Asked when a role hands back its delivery, before the delivery counts: a reason
    refuses it, and the model gets the reason and delivers again (glossary: Puerta de
    entrega). Blocking: it may run the product's checks, within `timeout_s`, after waiting
    at most `wait_max_s` for a share of the machine's cores (GH-361)."""

    timeout_s: float
    wait_max_s: float

    def __call__(self) -> str | None: ...


class CheckTool(Protocol):
    """The Developer's `run_check` tool (ADR-0065, GH-359): given the name the model chose,
    runs that declared check through the system and answers with the text the model reads.
    Blocking, within `timeout_s` for one call; the harness runs it off the event loop.
    `names` are the declared checks, all of them. A tool of a product that declares
    verifications (ADR-0065 addendum, GH-451) also has `verification_names`, which the
    harness reads, when it is there, for the tool's description."""

    names: tuple[str, ...]
    timeout_s: float

    def __call__(self, name: str) -> str: ...


class SchemaGuard(Protocol):
    """Asked with the model's own `tool_input` before its structured-output call even
    reaches the CLI's own rejection (glossary: Guarda de esquema; ADR-0011, fifth
    addendum: a `PreToolUse` on that tool sees the exact same input the CLI's schema
    check and, downstream, `schemas.validate` would). Denies with `schemas.validate`'s
    own reason -- the only source of validity in the whole mechanism, never a second
    opinion this decides on its own -- so the model reads the missing keys inside the
    same turn instead of the CLI's generic message or nothing at all.

    Not `Presubmit`: that door is commit, clean tree, product checks, and this one
    never looks at any of it. `refusals` is the instance's own count, capped by the
    implementation (`RoleSchemaGuard`, `domain.schema_guard.REFUSALS`) the same way
    `CheckoutPresubmit.refusals` caps the Puerta de entrega's."""

    refusals: int

    def __call__(self, tool_input: dict[str, Any]) -> str | None: ...


class RoleRunner(Protocol):
    """Runs one attempt of a role and hands back what the model produced, raw.

    What the role may do (tools, permission rules, skills, whether it executes) is
    read off the `Role` itself. `resume` continues an earlier session of the same
    role: an interview is one session per participant (ADR-0014). `max_budget_usd`
    caps the money of this one run; `None` is no cap. `presubmit`, when given, is asked
    each time the model hands back its delivery, and refuses it with a reason. `guard`,
    when given, is asked with that same call's own `tool_input` before the presubmit,
    and may deny it first (`SchemaGuard`'s own docstring). `forbidden`, when given, is
    the product's own declared suppressions (issue #38): an Edit or a Write that adds
    one of them is denied with that rule's own `reason`, never the system's words.
    `None` or empty is the explicit no-op -- the cage is installed and denies nothing,
    the same shape `presubmit`/`guard` absent already have. `check_tool`, when given,
    is the `run_check` tool the Developer and its integrator may call (ADR-0065); every
    other role runs with no tool beyond its built-ins. `max_turns` is the cap of this one
    attempt (`rules.retry_turns`, GH-449): `None` is `role.max_turns`. `declared_checks`
    are the product's checks by name (a rerun or affected form under `<name>#<form>`): with
    them, a role that executes has its own Bash calls that run one noted as `check_runs`
    (GH-467); `now` stamps each one's start (without it nothing is recorded).

    `owner_task` is the parent task's id, never a subtask's (GH-282, ADR-0052): the mark
    every process of this attempt carries, so its leftovers can be found and stopped when
    the session ends."""

    async def run_once(
        self,
        role: Role,
        prompt: str,
        *,
        system_prompt: str,
        model: str,
        json_schema: dict[str, Any],
        cwd: Path,
        owner_task: str,
        resume: str | None = None,
        max_budget_usd: float | None = None,
        presubmit: Presubmit | None = None,
        guard: SchemaGuard | None = None,
        forbidden: Sequence[Forbidden] | None = None,
        check_tool: CheckTool | None = None,
        max_turns: int | None = None,
        declared_checks: Mapping[str, str] | None = None,
        now: Callable[[], str] | None = None,
        refuse: Callable[[str], str | None] | None = None,
    ) -> RawResult: ...


class LandRecord(Protocol):
    """The last landing attempt of a product's playbook PR, kept outside every checkout so it
    survives a stage0 rotation. A record that is missing, unreadable or of another version
    loads as `None`."""

    def load(self, product: str) -> LandAttempt | None: ...

    def save(self, product: str, attempt: LandAttempt) -> None: ...


class ReflectionRecord(Protocol):
    """The reflection health of a product, kept outside every checkout so it survives a stage0
    rotation. A record that is missing, unreadable or of another version loads as `None`; a
    save that cannot write raises `OSError`."""

    def load(self, product: str) -> ReflectionHealth | None: ...

    def save(self, product: str, health: ReflectionHealth) -> None: ...


@dataclass(frozen=True)
class LiveDocument:
    """One document of a `LiveSnapshot`. `error` is why it could not be summarized."""

    task_id: str
    summary: document.Summary
    error: Exception | None = None


@dataclass(frozen=True)
class LiveSnapshot:
    """One view of the task corpus, sorted by task id. A document that could not be
    summarized is live and has every key; it raises only from `assignments`."""

    documents: tuple[LiveDocument, ...]

    def live_ids(self) -> tuple[str, ...]:
        """The ids of the documents that are not closed."""
        return tuple(d.task_id for d in self.documents if not d.summary.closed)

    def ids_with(self, key: str) -> tuple[str, ...]:
        """A superset of the ids whose frontmatter has `key`, by its raw name, non-empty,
        closed documents included."""
        return tuple(d.task_id for d in self.documents if d.summary.opaque or key in d.summary.keys)

    def assignments(self, experiment_id: str) -> dict[str, dict[str, Any]]:
        """A copy of the `assignment` of each document under `experiment_id` by task id, closed
        ones included. Raises the failure of the first document that could not be summarized."""
        for found in self.documents:
            if found.error is not None:
                raise found.error
        return {
            d.task_id: copy.deepcopy(dict(given))
            for d in self.documents
            if (given := d.summary.assignment) is not None
            and given.get("experiment") == experiment_id
        }


class LiveTasks(Protocol):
    """What a poll round asks about the whole corpus, without loading each document."""

    def snapshot(self) -> LiveSnapshot:
        """The corpus as it is now. Does not raise for a bad document."""
        ...


class TaskDocuments(Protocol):
    """The single per-task document (ADR-0001), stored in the product repo."""

    def save(self, state: TaskState) -> Path: ...

    def path_for(self, task_id: str) -> Path: ...

    def ids(self) -> list[str]:
        """Every task id with a document on disk, sorted -- so two sweeps over one
        corpus print the same order (Tech Lead plan, subtask `close-all`). `close
        --all` reads this instead of globbing `.agentic/tasks/` itself: the adapter
        already owns `document.relative_path`, and a glob in the composition root
        would put the document layout in two modules."""
        ...

    def ids_touched_since(self, since: datetime) -> list[str]:
        """The ids of the documents modified at or after `since` (file `mtime`, read
        before anything is parsed), sorted: what a poller reads to learn the recent
        spend without parsing the whole corpus (GH-177). Inside this port's own
        documents directory only."""
        ...

    def flakes_since(self, cutoff: datetime) -> dict[str, list[FlakeRecord]]:
        """The `flakes` of the documents on disk modified at or after `cutoff` (file `mtime`,
        read before anything is parsed), by task id: what the flake threshold counts
        (GH-464). A document that cannot be read, or whose `flakes` is not a list of records,
        contributes nothing, and so does a task without flakes. Only what is on disk now: an
        archived run's flakes are not here (ADR-0078), so the count is a lower bound."""
        ...

    def status(self, task_id: str) -> str | None:
        """The status of the task's document. None when the document is missing, unreadable
        or unparseable, or when the status is not a string."""
        ...

    def load(self, task_id: str) -> dict | None:
        """The document as its frontmatter and sections say, raw: what the system records
        beyond the state (plugins, system commit) comes along. None when there is none."""
        ...

    def write_into(self, task_id: str, root: Path) -> Path | None:
        """Write the task's document into the checkout at `root`, without touching
        wherever `save` itself keeps it (ADR-0011, sixth addendum: archiving commits
        the document on the archived task branch, never the product's main checkout).
        The path it wrote, or None when the task has no document to write."""
        ...

    def text(self, task_id: str) -> str | None:
        """The document exactly as it is on disk, or None when the task has none: what archiving
        commits onto the archived ref, since it never writes into a checkout."""
        ...

    def record_closure(self, task_id: str, values: Mapping[str, object]) -> Path:
        """Line-level edit of the closure's own top-level frontmatter keys
        (`document.record_closure`'s own docstring) into the document already on disk.
        Never goes through `save`, which re-renders `system_commit` from today's sha
        and `plugins` from today's submodule and would falsify the provenance of a
        finished Corrida (ADR-0001). Does not commit anything."""
        ...


class ProductKnowledge(Protocol):
    """The consolidated knowledge of the product (ADR-0006), stored with the human docs.

    What the knowledge must look like (capability names, what an approval carries)
    is `core.knowledge`'s rule, so it arrives through the port: `approval_check`
    is the check PM's output must pass, `consolidate` writes what an approved verdict
    leaves (ADR-0010)."""

    def read(self, root: Path | None = None) -> str:
        """The knowledge as found under `root`: the task's checkout, where the interview
        may already have edited the glossary (ADR-0014). The product root by default.
        What always goes whole, plus the area index (ADR-0001 of the knowledge module);
        the files that index points at are `index_files`. Side-effect free."""
        ...

    def index_files(self, root: Path | None, families: Collection[str]) -> dict[str, str]:
        """The files the index of `read` points at, for the criteria families given:
        path relative to `root` -> text, all under `.agentic/index/`. Pure;
        `Workspace.write_index` is who puts them on disk."""
        ...

    def design(self, root: Path | None = None, direction: str | None = None) -> str:
        """The product's design standards (ADR-0055), whole under their heading, or "" when
        the product has no `DESIGN_STANDARDS.md`. There is no default. A `direction` is
        composed after the standards (and alone under the heading when there are none); it is
        never read from disk, and without it the block is what it was."""
        ...

    def writing(self, root: Path | None = None) -> str:
        """The product's writing standards, whole under their heading, or "" when the product
        has no `WRITING_STANDARDS.md`. There is no default."""
        ...

    def criteria_files(self) -> tuple[str, ...]:
        """The names of the criteria documents the product owns, at its root, that the
        line cap measures. The process side asks and never spells them (ADR-0010)."""
        ...

    def over_cap(self, texts: dict[str, str]) -> list[str]:
        """One message per criteria document past the line cap. `texts` is file name ->
        text and holds only files the product has."""
        ...

    def owner_files(self) -> tuple[str, ...]:
        """The names of the owner-decisions files, relative to the product's root, that the
        live-line cap measures (GH-431). The process side asks and never spells them."""
        ...

    def owner_over_cap(self, texts: dict[str, str]) -> list[str]:
        """One message per owner-decisions file with more lines in force than the cap.
        `texts` is file name -> text and holds only files the product has."""
        ...

    def owner_parse(
        self, comments: Sequence[IssueComment], owner: str
    ) -> tuple[list[OwnerRuleEntry], list[OwnerRuleElsewhere]]:
        """The rules `owner` marked in `comments` (`Owner's rule:`) and the marked text that
        cannot be written, each with its closed class (GH-431). A comment of anyone else, and
        every comment when `owner` is empty, yields nothing (invariant 3)."""
        ...

    def owner_append(self, text: str, entries: Sequence[OwnerRuleEntry]) -> str:
        """`text`, a decisions file, with each entry not in it yet appended at the end and the
        entry it replaces struck through; `text` itself when nothing is new (GH-431)."""
        ...

    @property
    def direction_path(self) -> str:
        """The design direction file, relative to the product's root: where the owner's design
        picks are logged. The process side asks and never spells it."""
        ...

    def direction_decisions(
        self, text: str | None, entries: Sequence[DirectionDecision]
    ) -> DirectionOutcome:
        """The direction file's `text` (`None` when the product has none) with the picks of
        `entries` written in its `## Decisiones`: `written` (the new, or the same, text),
        `heading` (no single section to write under) or `over_cap` (the file would pass the line
        cap, `lines` is what it would have). Nothing is written by this call."""
        ...

    def regressions(self, base_texts: dict[str, str], head_texts: dict[str, str]) -> list[str]:
        """One message per criteria document over the line cap at the head and longer than
        at the base (GH-334). Both are file name -> text and hold only files that exist
        there; a file absent at the base counts 0."""
        ...

    def standards(self, root: Path | None = None, whole: bool = True) -> str:
        """The engineering standards (ADR-0012). `whole` is the caller's choice: every
        verifier reads them whole, the Developer and the integrator through the index
        (`index_files` carries the files that index points at)."""
        ...

    def brief(self, root: Path | None = None) -> str | None:
        """The product's `BRIEF.md`, or None when it has not written one yet
        (ADR-0025). Text only -- no verdict crosses this port; `cli.py` is the one
        module that joins this with `core.knowledge.domain.knowledge.brief_refusal`."""
        ...

    def approval_check(self, task_type: str) -> Callable[[dict], None]: ...

    def clarification_check(self) -> Callable[[dict], None]: ...

    def consolidate(self, verdict: dict, root: Path | None = None) -> list[Path]: ...


class Prompts(Protocol):
    """A role's prompt, raw, and where it came from: overlay or default (ADR-0005).

    The texts are a snapshot: `raw` serves what was on disk when the port was built, never
    what is there now. The graph builds the ports on every node and keeps the first
    `prompts` it built for each run (`_PortsPerRun`), so a run renders every role from one
    version of the prompts (GH-409). A file that could not be read does not stop the
    construction: `raw` for that role raises the error. The playbook is not part of the
    snapshot."""

    def raw(self, role: Role) -> tuple[str, Path]: ...

    def playbook(self, role: Role) -> Playbook:
        """The role's playbook (ADR-0043): empty for a role the table does not name or a
        product that has none. An invalid item is skipped and reported; a file that is not a
        playbook raises `ValueError`."""
        ...

    def spec_block(self, name: str) -> str:
        """The constant Spec block `name` (ADR-0096), from the snapshot taken when the port
        was built. A name that fails `spec_brief.block_name_ok`, a name the snapshot does not
        hold, and a file that could not be read all raise (`ValueError` or the read error)."""
        ...

    def spec_block_names(self) -> tuple[str, ...]:
        """The names the snapshot holds, sorted, the invalid and the unreadable ones
        included: preflight reads each and refuses the ones it cannot serve."""
        ...


class FlagVocabulary(Protocol):
    def load(self) -> dict[str, str]: ...


@dataclass(frozen=True)
class RiskArea:
    """An area of risk the product declares under `risk_areas` (`core.knowledge`, glossary:
    Área de riesgo): its slug, a one-line description and the globs it covers, which the risk
    net matches against each subtask's diff."""

    id: str
    description: str
    paths: tuple[str, ...]


@dataclass(frozen=True)
class InternalPaths:
    """The globs of the paths a task on the internal path may touch (`internal_paths`)."""

    tests: tuple[str, ...]
    other: tuple[str, ...]


class ProductStack(Protocol):
    """How the product declares its code is built and verified (`core.knowledge`), as of
    one of its commits: the task's base, never the branch's. Its name is the exception,
    read at HEAD, because it says who the repository is and not what held at a commit."""

    def checks(self, revision: str) -> dict[str, str]:
        """Check name -> command, as the product's commit `revision` declares them."""
        ...

    def setup(self, revision: str) -> dict[str, str]:
        """Setup step -> command, run once to prepare a fresh checkout. Empty when the
        product declares none, which is a product that prepares nothing."""
        ...

    def witness(self, revision: str) -> str | None:
        """The command with which the product says where the code its checks just
        measured lives (`core.knowledge`, glossary: Testigo del checkout), run by the
        presubmit before them. Optional: `None` when the product declares none, which
        is the presubmit of today, byte for byte unchanged."""
        ...

    def parallel_checks(self, revision: str) -> bool:
        """Whether the product lets the presubmit run its declared checks concurrently
        (`core.knowledge`, ADR-0044). Opt-in: `False` when the product declares nothing,
        which is the serial presubmit of today."""
        ...

    def affected_checks(self, revision: str) -> dict[str, str]:
        """Check name -> its affected-only command (`core.knowledge`, ADR-0046), carrying
        the literal `{base}` token. Empty when the product declares none, which is the
        gate of today, byte for byte. Never read by the merge."""
        ...

    def affected_fallback(self, revision: str) -> tuple[str, ...]:
        """The globs whose change forces the full form of every check (ADR-0046). Empty
        when the product declares none."""
        ...

    def delivery_checks(self, revision: str) -> tuple[str, ...]:
        """The names of the checks the delivery gate runs, the fast tier, in the file's
        order (`core.knowledge`), as the commit `revision` declares them. Empty when the
        product declares no tiers, which is the gate of today, byte for byte."""
        ...

    def full_on_ci(self, revision: str) -> tuple[str, ...]:
        """The checks whose full form CI runs, on the integrated head (`core.knowledge`), as the
        commit `revision` declares them, in declared order. Empty when the product declares
        none. Raises `ValueError` when the key is malformed, or declared by a product with no
        `ci`."""
        ...

    def rerun_checks(self, revision: str) -> dict[str, RerunForm]:
        """Check name -> its failed-tests-only form (`core.knowledge`, ADR-0066), as the
        commit `revision` declares them. Empty when the product declares none, which is the
        gate of today. Raises `ValueError` when the key is malformed, or declared by a
        product with no `delivery_checks`."""
        ...

    def ci_covers(self, revision: str) -> Mapping[str, CiCover]:
        """Check name -> the CI job that runs the same suite and the pattern of a failed line
        (`core.knowledge`, GH-453), as the commit `revision` declares them, read-only. Empty
        when the product declares none: nothing is ever deferred. Raises `ValueError` when
        the key is malformed."""
        ...

    def ci_dispatch(self, revision: str) -> CiDispatch | None:
        """The workflow of the base branch to dispatch for a head its own workflow cannot judge
        (it touches `.github/`, GH-462, or its pushes get no run, GH-531), and the input that
        carries the head sha (`core.knowledge`), as the commit `revision` declares them.
        `None` when the product declares none: a head that touches `.github/` runs the local
        suite and a head with no run escalates. Raises `ValueError` when the key is malformed
        or declared without `ci`."""
        ...

    def api_break_line(self, revision: str) -> ApiBreakLine | None:
        """The line a pull request body carries for an approved API break, the CI check that
        fails without it and that check's step (`core.knowledge`, GH-610), as the commit
        `revision` declares them. `None` when the product declares none: no body is touched and
        no landing step is added. Raises `ValueError` when the key is malformed."""
        ...

    def check_budgets(self, revision: str) -> dict[str, float]:
        """Check name -> the seconds it may take on the `full_checks` run (`core.knowledge`,
        GH-365), as the commit `revision` declares them. Empty when the product declares none,
        which is every verdict of today. Raises `ValueError` when the key is malformed, or
        declared by a product with no `delivery_checks`."""
        ...

    def verifications(self, revision: str) -> dict[str, Verification]:
        """Verification name -> its command and wall (`core.knowledge`, ADR-0065 addendum,
        GH-451), as the commit `revision` declares them. Empty when the product declares none,
        which is every run of today. Raises `ValueError` when the key is malformed."""
        ...

    def check_timeouts(self, revision: str) -> dict[str, float]:
        """Check name -> the wall, in seconds, its product gives it (`core.knowledge`), as the
        commit `revision` declares them. Empty when the product declares none."""
        ...

    def not_ready_exit(self, revision: str) -> dict[str, int]:
        """Check or verification name -> the exit code that says the environment was not
        ready (`core.knowledge`), as the commit `revision` declares them. Empty when the
        product declares none."""
        ...

    def merge_inert(self, revision: str) -> tuple[str, ...]:
        """The globs of the paths the product promises none of its checks reads
        (`core.knowledge`, ADR-0045 amendment), as the commit `revision` declares them: what
        master may gain without a recorded check pass going stale. Empty when the key is
        absent -- the merge gate of today -- and also when the revision cannot be read (not
        fetched, no file, YAML that does not parse): it never raises for those and never
        falls back to another revision's list. Raises `ValueError` when the key is there but
        broken, or a glob is refused by `master_gain.glob_refusal`."""
        ...

    def adr_naming(self, revision: str) -> Literal["numbered", "dated"]:
        """How the product names its ADRs (`core.knowledge`, GH-611), as the commit `revision`
        declares it: `dated` renames a branch's numbered ADR to `yyyymmdd-slug.md` at landing,
        `numbered` renumbers it. Opt-in: `numbered` when the key is absent -- the landing of
        today byte for byte -- and also when the revision cannot be read (not fetched, no file,
        YAML that does not parse): it never raises for those and never infers the answer from
        file names. Raises `ValueError` when the key is there with any other value."""
        ...

    def stacking(self, revision: str) -> bool:
        """Whether the product lets a part start on its Ready same-split parent's branch
        (`core.knowledge`, GH-858, ADR-0103), as the commit `revision` declares it. Opt-in:
        `False` when the key is absent, the launch of today byte for byte. Raises `ValueError`
        when the key is there but not a boolean."""
        ...

    def hotspots(self, revision: str) -> tuple[str, ...]:
        """The globs that group paths for the footprint comparison (`core.knowledge`, GH-1230),
        as the commit `revision` declares them, in file order. Empty when the key is absent.
        Nothing reads it yet. Raises `ValueError` when the key is there but broken."""
        ...

    def footprint_ignore(self, revision: str) -> tuple[str, ...]:
        """The globs of the paths that never enter a task's footprint (`core.knowledge`,
        GH-1230), as the commit `revision` declares them, in file order. Empty when the key is
        absent. Nothing reads it yet. Raises `ValueError` when the key is there but broken."""
        ...

    def footprint_admission(self, revision: str) -> bool:
        """The switch of footprint-aware admission (`core.knowledge`, GH-1230), as the commit
        `revision` declares it: `True` when the key is absent, which holds only while nothing
        reads it. Raises `ValueError` when the key is there but not a boolean."""
        ...

    def merge_disjoint(self, revision: str) -> bool:
        """Whether a merge may rely on the pull request's green checks when master's delta is
        disjoint (`core.knowledge`), as the commit `revision` declares it. Opt-in: `False` when
        the key is absent, the merge of today byte for byte. Raises `ValueError` when the key is
        there but not a boolean."""
        ...

    def merge_batch(self, revision: str) -> bool:
        """Whether several approved pull requests may land on one shared CI run
        (`core.knowledge`), as the commit `revision` declares it. Opt-in: `False` when the key is
        absent. The merge verb's batch cover reads it, and the poller round to compose a batch.
        Raises `ValueError` when the key is there but not a boolean."""
        ...

    def security_paths(self, revision: str) -> Mapping[SecurityArea, tuple[str, ...]]:
        """The globs `security_paths` adds to each security area at `revision`, `{}` where the
        key is absent. Raises `ValueError` for a declaration that cannot be read."""
        ...

    def risk_areas(self, revision: str) -> tuple[RiskArea, ...]:
        """The areas of risk the product declares for classification (`core.knowledge`), as the
        commit `revision` declares them, in file order. Empty when the key is absent. Raises
        `ValueError` when the declaration is invalid, like its siblings."""
        ...

    def internal_paths(self, revision: str) -> InternalPaths:
        """The paths the product lets the internal task path touch (`core.knowledge`, GH-1457),
        as the commit `revision` declares them. A permission, so it fails closed, with both lists
        empty: when the key is absent, when the revision cannot be read (not fetched, no file,
        YAML that does not parse, not a mapping) and when the stack declares a top-level key this
        system does not know. Raises `ValueError` when the key is there but invalid."""
        ...

    def forbidden(self, revision: str) -> Sequence[Forbidden]:
        """The suppressions this product forbids a Developer's Edit or Write from
        adding (`core.knowledge`, issue #38), in file order: first declared rule wins.
        Empty when the product declares none, which is legitimate -- a Go product, or
        one that genuinely forbids nothing -- and not an error, the same shape
        `setup`'s absence already has."""
        ...

    def ci(self, revision: str) -> tuple[str, ...]:
        """The check-run names the product declares as its GitHub CI merge gate
        (`core.knowledge`, GH-216, ADR-0045), as the commit `revision` declares them.
        Opt-in: empty when the key is absent, which is the local-check path of today
        byte for byte. Raises `ValueError` when the key is malformed."""
        ...

    def product(self, revision: str = "HEAD") -> str:
        """The name the product goes by, the label every span and metric of a run over it
        carries (issue #47)."""
        ...

    def design(self, revision: str) -> Design | None:
        """The optional `design` block (ADR-0040, `core.knowledge`, glossary: Diseño
        del producto): the static prototype, its entry screen, and the optional
        `sample_app`/`compare` commands a design role reaches instead of a browser or
        an arbitrary URL. `None` when the product declares none, which is every
        product that has not handed the human a prototype yet -- never an error."""
        ...

    def prototype_files(self, revision: str, design: Design) -> PrototypeListing:
        """The files under `design.prototype` as the commit `revision` holds them, sorted.
        Never raises: a whole-repo prototype, one over the cap or one git cannot read comes
        back as a closed `cause` of the listing, never as git's text."""
        ...

    def docs(self, revision: str) -> Docs | None:
        """The optional `docs` block (`core.knowledge`): the
        command that regenerates every generated doc artifact and the paths it owns, as the
        commit `revision` declares them. `None` when the product declares none, which is
        every product until it adopts generated docs -- never an error. Its reserved
        check is already in `checks`; this is the block itself, for the prompts."""
        ...

    def docs_pathspecs(self, block: Docs) -> tuple[str, ...]:
        """The owned paths of `block` as git `:(glob)` pathspecs (`core.knowledge`'s
        `docs_pathspecs`, GH-603): the one place that spells them, so a git read the
        application makes over `docs.paths` agrees with the matcher `domain.docs.owned`."""
        ...

    def generated(self, revision: str) -> tuple[str, ...]:
        """The globs of the paths the product generates (`core.knowledge`, GH-592), as the
        commit `revision` declares them: besides its lockfiles and `docs.paths`, what never
        counts against a task's size budget. Empty when the key is absent. Raises `ValueError`
        when the key is there but broken."""
        ...

    def performance(self, revision: str) -> dict[str, Scenario]:
        """Scenario name -> its `seed`, `measure`, volume and limits (`core.knowledge`,
        GH-318, ADR-0059), as the commit `revision` declares them, in file order. Empty when
        the key is absent, which is every product that has not declared a budget. Read only
        by `agentic perf`: never part of the checks, the presubmit or the merge gate. Raises
        `ValueError` when the key is malformed."""
        ...


@dataclass(frozen=True)
class CommandResult:
    exit_code: int
    # stdout and stderr, interleaved as the command wrote them.
    output: str
    timed_out: bool = False
    # True when `output` is known not to be all of what the command wrote: the adapter could
    # not drain the pipe after killing a timed-out command (GH-453). A truncated output is
    # never read as proof that no test failed.
    truncated: bool = False

    @property
    def passed(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


class RunStopped(BaseException):
    """The run was told to stop (SIGTERM or SIGHUP) while a product command was running or
    about to run, or while a role's SDK session broke (GH-1622). Not an `Exception`: nothing
    in between may swallow it -- the delivery gate,
    the flake rerun, the thread pools of the presubmit, the `except Exception` of a graph
    node -- the same reason `PerfInterrupted` is not one. It is never a `CommandResult`, a
    rejection, a flake or a line of the task document: the stop is not a verdict on the work."""


class CheckAbandoned(BaseException):
    """The attempt that asked for a share or a check was abandoned (a stall, or any exit of
    the attempt). Not an `Exception`, for the reason `RunStopped` is not one. It is never a
    verdict: no row, no flake, no refusal and no stored pass comes of it."""


class StopFlag(Protocol):
    """Whether the run was told to stop. Only `run` and `resume` own one that can be set;
    every other verb gets one that never is."""

    def is_set(self) -> bool: ...

    def set(self) -> None: ...


class GhCallLog(Protocol):
    """How many times the system launched `gh`, by kind (GH-990).

    `record` counts one attempted launch: once per attempt, before the process starts, so a
    missing `gh` counts too. It is not a GitHub request: a launch may make none, or several
    (a GraphQL call, a paginated read).

    `record` charges the current caller: the innermost open `caller` scope, `other` when
    none is open. `caller` is a synchronous scope only: it follows the context of the code
    that runs inside the `with` (including `asyncio.to_thread`), not a thread another
    executor starts.

    `drain_all` returns the counts since the last drain, every kind present and zeros
    included, with the non-zero counts per (kind, caller), and resets them; `drain` returns
    only the totals and resets as well. Exactly one consumer drains per log (the poller
    round, or the merge, land and run children): a second would take counts the first
    never sees.

    The log is per process: it does not see the `gh` another process launches."""

    def record(self, kind: GhCallKind) -> None: ...

    def caller(self, c: GhCaller) -> AbstractContextManager[None]: ...

    def drain(self) -> Mapping[GhCallKind, int]: ...

    def drain_all(self) -> DrainedCalls: ...


class NullGhCallLog:
    """The `GhCallLog` of ports that launch no `gh`: it counts nothing and drains zeros."""

    def record(self, kind: GhCallKind) -> None:
        return None

    def caller(self, c: GhCaller) -> AbstractContextManager[None]:
        return nullcontext()

    def drain(self) -> Mapping[GhCallKind, int]:
        return dict.fromkeys(GH_CALL_KINDS, 0)

    def drain_all(self) -> DrainedCalls:
        return DrainedCalls(totals=self.drain(), by_caller={})


class RateLimitWatch(Protocol):
    """What the poller may ask about the GitHub rate limit (GH-1157), apart from the `Tracker`.

    `take` returns whether a `gh` call, or a board request, ended rate-limited since the last
    `take`, and clears the mark in the same atomic step: two threads never both see it, and a
    mark set meanwhile is never lost. Until a consumer exists (all of this part) nobody takes,
    so the mark stays set for the life of the process; the next part is the one that consumes
    it.

    `reading` asks `gh api rate_limit` and returns what it says, `None` when that failed. It
    never marks: the read of the rate limit is not a rate-limited call."""

    def take(self) -> bool: ...

    def reading(self) -> RateLimitReading | None: ...


class Commands(Protocol):
    """Runs a product's command in a checkout, as a shell would, for the system itself:
    the presubmit. Never fails for a non-zero exit; that is the result.

    With the run's stop flag set, `run` raises `RunStopped` instead -- before it launches
    anything, or after the command it launched has ended -- and never returns a
    `CommandResult` for a command the stop killed."""

    def run(
        self,
        cwd: Path,
        command: str,
        timeout_s: float,
        *,
        env: Mapping[str, str] | None = None,
    ) -> CommandResult:
        """`env` is laid over the check's environment (GH-361: the worker count of the
        gate's share); the system's own marks always win over it."""
        ...


class Inbox(Protocol):
    """Where tasks come from: the product's GitHub issues (README.md, 5)."""

    def task(self, number: int) -> TaskInput: ...

    def task_id(self, number: int) -> str:
        """The id of the task issue `number` becomes, without reading the issue."""
        ...

    def issue_of(self, task_id: str) -> int | None:
        """The issue a task came from; None for a task that did not come from one."""
        ...

    def open_issues(self) -> list[tuple[str, str]]:
        """Every open issue of the product repo, as `(url, body)` (ADR-0034): the read
        side of the stack review's own suppression, over a bounded `gh issue list`.
        Never filtered by a marker on the way in -- `domain.stack_review.open_proposal`
        does that locally, as a plain substring, because GitHub's own `--search` index
        is eventually consistent and does not treat the marker's punctuation as
        literal."""
        ...

    def open_issue_bodies(self) -> list[tuple[str, str]]:
        """Every open issue as `(url, body)` (GH-239): the landing's own name for the read
        `open_issues` makes, kept apart so the deduplication of its follow-up and flake
        issues does not depend on the stack review's verb. The caller matches its marker
        locally, as a plain substring."""
        ...

    def open_issue_refs(self) -> list[IssueRef]:
        """Every open issue as an `IssueRef` (url, title, body) (GH-464), for the flake path,
        which matches an issue by its marker or its exact title (`landing.flake_issue_for`).
        One call with no label and no search filter, so a titled issue whose body lost its
        marker is still found. Raises `ListMayBeCut` (a `ValueError`) when the list is as long as
        the limit it asked for -- the issue could be past it -- or `ValueError` when the
        tracker fails."""
        ...


@dataclass(frozen=True)
class SampleAppHandle:
    """What `SampleApp.start` hands back on success (ADR-0040): the first non-empty
    lines the command printed within `design.SAMPLE_APP_READY_S`, for UX Lead's final
    walk to read verbatim, and a `token` opaque to everyone but the adapter that must
    stop it -- the domain never inspects it, only ever passes it back to `stop`."""

    lines: tuple[str, ...]
    token: Any


class SampleApp(Protocol):
    """The product's `sample_app` command (ADR-0040, glossary: App de muestra), as a
    long-lived process the system owns for the length of one `final_validation` node,
    never a role: no role gets a browser, a server or a network tool (§8). The shell
    adapter starts its own process group and collects output for up to
    `design.SAMPLE_APP_READY_S`; a fake stands in for tests."""

    def start(self, command: str, cwd: Path) -> SampleAppHandle | NotReady | str:
        """A handle to walk, a refusal (the last lines of output of a command that exited),
        or `NotReady` when the command was still running but had printed nothing before the
        deadline: the wait lapsed, the command did not fail (GH-451). Not a role failure --
        the node writes either into the lead's own section instead."""
        ...

    def stop(self, handle: SampleAppHandle) -> None:
        """Ends the process group `start` began. Called from a `finally`: the app must
        not outlive the node, whatever PM's verdict was."""
        ...


@dataclass(frozen=True)
class Checkout:
    """A branch of the product checked out somewhere the roles can work (ADR-0011)."""

    branch: str
    path: Path
    # Commit the checkout started from: what a review diffs against.
    base: str
    # True only for the call that brought it into being, so the product's setup runs
    # once, when the checkout is born (ADR-0011, third addendum).
    created: bool = False


class MergeCallFailed(ValueError):
    """`Tracker.merge` failed (GH-196). `failure` is the closed class the adapter decided at
    the step that raised: the adapter alone classifies, reading of the CLI's text only the
    HTTP status, through `http_status`, and callers never read it. `str()` is the raw error,
    for the merge verb's log lines and nowhere else. `merge_sent=False` means the failure
    came from the read before the merge, so nothing was sent; `True` is only the default and
    is not proof that the merge was sent (`no_merge_method` and an unreadable `repo view`
    keep it)."""

    def __init__(self, failure: MergeFailure, message: str, *, merge_sent: bool = True):
        super().__init__(message)
        self.failure = failure
        self.merge_sent = merge_sent


class ListMayBeCut(ValueError):
    """`Inbox.open_issue_refs` returned as many rows as the limit it asked for, so the list
    may be cut and an issue could be past it. A `ValueError`, so every handler that already
    treats an unreadable read as harmless absorbs it unchanged; a caller that must tell a cut
    list from a failed read (the carve-out's dedupe) catches it first."""


class TrackerCallFailed(ValueError):
    """A `gh` call failed for a reason about the transport, not about the question (GH-266,
    GH-290): the base of `TrackerTimedOut` and `TrackerUnreachable`, so a catcher that ends
    one poll round names one class and cannot forget a subtype. A `ValueError`, so every
    handler that already treats an unreadable read as harmless absorbs it unchanged.

    `status` is the HTTP status `gh` printed on the last failed attempt (GH-438), `None` when
    it printed none or the call never got an answer."""

    def __init__(self, *args: object, status: int | None = None):
        super().__init__(*args)
        self.status = status


class HeldListMayBeCut(TrackerCallFailed):
    """`Tracker.held_issues` returned a page of exactly `HELD_LIMIT` held issues, so the list
    may be cut and a held issue could be past it (GH-839). Not a transport failure: it does not
    clear on a retry, only when holds are released or `HELD_LIMIT` is raised. A
    `TrackerCallFailed`, so a round that ends on one names the one class."""


class TrackerTimedOut(TrackerCallFailed):
    """A `gh` call ran out of time (GH-266). Declared here so `application/` and `cli.py`
    can name it without importing an adapter. The message names the call and the bound,
    never stderr or issue content."""


class TrackerUnreachable(TrackerCallFailed):
    """A `gh` call could not reach GitHub (GH-290). For a read, no request is known to have
    reached GitHub; for a write the response may have been lost after the change was made,
    so a write stays ambiguous. The message names the call and the marker `run_gh`
    recognised, never stderr."""


class TrackerTransient(TrackerCallFailed):
    """A `gh` call kept failing with a transient GitHub error (a 502, a reset) until the
    retries a `GhRetry` allows ran out (GH-389). A write may have been applied after all: a
    response can be lost after the change. The message names the call and the bound, never
    stderr."""


class TrackerTurnRefused(TrackerTransient):
    """A write's turn was refused (its wait was over the bound) or its wait was stopped, so
    `gh` never launched and nothing reached GitHub. A `TrackerTransient`, so a caller that
    treats a transient failure as a call to retry later absorbs it unchanged. The message
    names the call and the bound, never stderr."""


class TrackerRateLimited(TrackerCallFailed):
    """GitHub's rate limit held a `gh` call after its retries, or the wait for the reset it
    stated is longer than the policy's cap (GH-389). The message names the call and the
    bound, never stderr.

    `resets_at` is the aware UTC instant `gh api rate_limit` stated (GH-1031): set when the
    reset was over the cap or the attempts ran out after a reset was read, `None` when no
    reset was read or the wait was stopped."""

    def __init__(self, *args: object, status: int | None = None, resets_at: datetime | None = None):
        super().__init__(*args, status=status)
        self.resets_at = resets_at


class TrackerRefused(ValueError):
    """`gh` ran and exited non-zero with an answer no retry changes (GH-389): the failure a
    caller's own wording describes. A `ValueError`, so every handler that already treats a
    failed call as one is unchanged; not a `TrackerCallFailed`, which is the transport's.
    A missing `gh` is none of these: it stays a plain `ValueError`. `status` is the HTTP
    status `gh` printed (GH-438), `None` when it printed none."""

    def __init__(self, *args: object, status: int | None = None):
        super().__init__(*args)
        self.status = status


class GitError(RuntimeError):
    """A real git failure -- not a question `Workspace`'s own contract answers some
    other way, like `is_ancestor`'s `False` for an object this checkout does not have
    (GH-137: a stale local checkout, not a broken one). Defined here, in the port
    `application` layer owns, rather than in the adapter that raises it, because the
    poller's launch predicate (`application/poll.py`, which may not import adapters at
    all -- the architecture test) must catch it: "ante la duda, no lanza" covers a git
    failure the same as an unknown object or a `gh` error. The adapter module still
    exposes the same name, imported from here, so existing call sites and tests that
    import it from `adapters.git.workspace` keep working unchanged.

    `stderr` is what git itself printed (GH-487), `""` when the error did not come from a
    git process: the CI path's retry reads it to tell a network blip from a refusal."""

    def __init__(self, *args: object, stderr: str = ""):
        super().__init__(*args)
        self.stderr = stderr


REMERGE_DIFF_MIN_GIT = (2, 36)
"""The git version that has `git show --remerge-diff` (GH-589, ADR-0089)."""


class RemergeDiffUnsupported(GitError):
    """`Workspace.merge_resolution` was asked on a git older than `REMERGE_DIFF_MIN_GIT`, or
    whose version could not be read. Raised before any command runs. A `GitError`, so a
    caller that already reads a git failure as "cannot tell" reads this one the same way;
    one that wants the cause (`no_remerge_diff`) catches it first."""


class UnstageablePath(GitError):
    """A path under `rules.UNSTAGEABLE` was asked to be staged, or was found staged: the task
    documents, run records, logs and worktrees stay on the machine and are never committed on
    a delivery branch. A `GitError`, so a caller that already ends a delivery on a failed git
    call ends it on this one. `paths` are the offending paths."""

    def __init__(self, paths: Sequence[str]):
        self.paths = tuple(paths)
        super().__init__(f"paths the system never stages: {', '.join(self.paths)}")


class CheckoutCorrupt(RuntimeError):
    """`Workspace.heal_objects` could not heal the checkout (GH-1295): a person has to look.
    Carries exactly what may leave the adapter -- the repository's `common_dir`, the capped
    `fsck_tail` (never a quarantine path) and the `cause` -- and `str()` spells those three
    and nothing else."""

    def __init__(self, common_dir: Path, fsck_tail: str, cause: HealNote):
        super().__init__(f"checkout corrupt at {common_dir} ({cause}): {fsck_tail}")
        self.common_dir = common_dir
        self.fsck_tail = fsck_tail
        self.cause = cause


@dataclass(frozen=True)
class Upstream:
    """Where new work starts from and what the poller judges a merge against (GH-180):
    the fetched tip of the product checkout's current branch."""

    # The ref the commit came from: the upstream's own name, or "HEAD" when there was
    # nothing better. Informational; callers use `sha`.
    ref: str
    # The commit. None only when even `HEAD` could not be read (an unborn branch, no git).
    sha: str | None
    # Why it is not the plain fetched upstream (no remote, fetch failed, local commits
    # left out), for the run's log and the poll round's output. None when nothing to say.
    note: str | None
    # GH-1142: the short shas of the product checkout's commits the upstream lacks, and whether
    # the fetch failed; the data behind `note`, so no caller ever parses the note's text.
    left_out: tuple[str, ...] = ()
    fetch_failed: bool = False


@dataclass(frozen=True)
class FastForwardView:
    """What `Workspace.fast_forward_view` reads of the product checkout against a tip
    (GH-420): `ancestor` is whether its HEAD is an ancestor of the tip, `changed` the paths
    that differ between HEAD and the tip, `dirty` the paths of its untracked and modified
    files that git does not ignore. `rules.fast_forward_blocked` decides from these."""

    ancestor: bool
    changed: frozenset[str]
    dirty: frozenset[str]


@dataclass(frozen=True)
class MergeConflict:
    """`Workspace.merge` could not merge because the two sides edit the same code (GH-492):
    the merge left `paths` unmerged before it was undone. A fact about the code. `reason` is
    git's own text, the one the callers already log."""

    paths: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class MergeFailed:
    """`Workspace.merge` did not merge for any reason but a content conflict (GH-492): an
    unknown branch, a file the merge would overwrite, a git that refused. Nothing was left
    unmerged, so nothing is known about the code; never recorded as a conflict. `reason`
    is git's own text."""

    reason: str


MergeRefusal = MergeConflict | MergeFailed


@dataclass(frozen=True)
class UpstreamMerge:
    """What `Workspace.merge_upstream_into` reports (GH-239, the landing's sync): `clean`
    says the upstream is now in the checkout's history and committed; otherwise
    `conflicted` names the paths git left unmerged, for a Developer to resolve. `head` is
    the checkout's full HEAD after the attempt (unchanged when the merge conflicted).
    Not `domain.task.MergeOutcome`, which is the dependency merge's own shape."""

    clean: bool
    conflicted: tuple[str, ...]
    head: str


@dataclass(frozen=True)
class AddedAdr:
    """A file a non-merge commit of a branch added under `docs/adr` (GH-229): its `path`
    as the repository names it and the full sha of the `commit` that added it. A path a
    later commit of the branch deleted or renamed is still reported, for the commit that
    added it did: whether it exists at head is the caller's to read."""

    path: str
    commit: str


@dataclass(frozen=True)
class AddedLine:
    """A line a non-merge commit of a branch added (GH-229): the `text` without the
    patch's leading `+`, the `path` it was added to and the full sha of its `commit`."""

    path: str
    commit: str
    text: str


class PendingPaths(Protocol):
    """What a working tree has pending against its HEAD, read apart from `Workspace` so no
    existing implementation or fake gains a member."""

    def pending_paths(self, path: Path) -> tuple[str, ...]:
        """The paths the working tree at `path` has pending against HEAD: staged, unstaged,
        untracked and deleted ones, and both sides of a rename or copy; ignored files never.
        Names are raw, in first-seen order, with no duplicates. Raises `GitError` when git
        cannot say."""
        ...


@dataclass(frozen=True)
class MergeStepClean:
    """The member merged: `tree` is the merged tree and `commit` the prefix commit to merge the
    next member onto."""

    tree: str
    commit: str


@dataclass(frozen=True)
class MergeStepConflict:
    """git found a conflict."""


@dataclass(frozen=True)
class MergeStepUnread:
    """git could not say: a failure, a timeout or a missing commit. Neither clean nor conflict."""


MergeStep = MergeStepClean | MergeStepConflict | MergeStepUnread


class BatchGit(Protocol):
    """The git facts of a landing batch, and its publication. No method moves a ref under
    `refs/heads/` or touches a checkout.

    The caller owns the walk over the members: each step takes the commit of the previous one.
    The tree of (member head, master) is the tree of `merge_step(master, head)`."""

    def merge_step(self, base_commit: str, head: str) -> MergeStep:
        """Merge `head` onto `base_commit` in the object database. A member that changes nothing
        is clean, with the tree of `base_commit`. The same two commits give the same `commit`.
        Reads only the local object database: a commit missing from it is unread."""
        ...

    def tree_of(self, commit: str) -> str | None:
        """The tree of `commit`, `None` when it cannot be read. Reads only the local object
        database: a commit missing from it is `None`."""
        ...

    def fetch_commit(self, sha: str) -> bool:
        """Fetch the commit `sha` from `origin` when it is missing, under a timeout, and say
        whether it is now in the local object database. The only method that fetches. Never
        raises for a failed or timed-out fetch. Must not be called under the registry lock."""
        ...

    def publish_batch(self, owner_task_id: str, sha: str) -> None:
        """Point the batch dispatch ref of `owner_task_id` on `origin` at `sha`, whatever it
        held. Raises `GitError` with `stderr` on failure; no retry."""
        ...


class Workspace(Protocol):
    """The product repository as git sees it (ADR-0011): one branch and worktree per
    task, one per subtask, all idempotent so a use case can ask again."""

    def repository_at(self, path: Path) -> Path | None:
        """The repository `path` belongs to, as its common directory: a worktree answers
        the repository it was made from and not its own `.git`, so two paths in the same
        repository always answer the same thing. That is what lets `preflight` tell
        whether the product is the very repo the system runs from (ADR-0017), a worktree
        of it included. None when `path` is in no repository, or when git is not there."""
        ...

    def task_checkout(self, task_id: str, start: Callable[[], str] | None = None) -> Checkout:
        """The task's worktree on its branch. `start` is asked only when the branch does not
        exist and returns the sha it starts at; without it, the fetched upstream."""
        ...

    def subtask_checkout(self, task_id: str, subtask_id: str) -> Checkout: ...

    def head(self, path: Path) -> str: ...

    def write_index(self, path: Path, files: dict[str, str]) -> None:
        """Write the knowledge index `files` (path relative to `path` -> text, all under
        `.agentic/index/`) into the checkout at `path`. Each file lands atomically, the new
        ones before any stale file under that directory is deleted, and a file already
        holding the same content is left alone. The directory is excluded from git, so the
        index is never committed. A key outside it raises `ValueError`."""
        ...

    def full_head(self, path: Path) -> str:
        """The full object id of HEAD in `path`; read-only. `head` keeps its short form."""
        ...

    def full_sha(self, path: Path, rev: str) -> str:
        """The full 40-hex object id of the commit `rev` names in `path` (a short head, a ref);
        read-only. Raises `GitError` when `rev` does not resolve to a commit."""
        ...

    def tree(self, path: Path) -> str:
        """The id of `HEAD^{tree}` in the checkout at `path` (ADR-0065): what the code is,
        whichever commits led to it. Read-only; the key of a reusable result."""
        ...

    def record_setup_tree(self, path: Path) -> None:
        """Remember, in the checkout's own git dir (never in its files), the tree the
        product's setup has just run on. Called once, after every setup step passed. Best
        effort: when it cannot write, no record exists and no pass is stored; it never raises."""
        ...

    def setup_tree(self, path: Path) -> str | None:
        """The tree `record_setup_tree` wrote for the checkout at `path`, or `None` when
        there is no record or it does not name a tree object (`git cat-file -t`)."""
        ...

    def tree_changes(self, path: Path, old: str, new: str) -> tuple[str, ...]:
        """The paths whose content differs between the trees `old` and `new` (ADR-0065),
        read from the checkout at `path`: `git diff --name-only --no-renames`, a rename
        naming both of its paths. Raises `GitError` when git cannot say (an unknown tree)."""
        ...

    def is_clean(self, path: Path) -> bool:
        """No uncommitted change, tracked or untracked, under the checkout at `path`. Ignored
        files do not count. Untracked files count whatever `status.showUntrackedFiles` says.
        Raises `GitError` when git cannot answer."""
        ...

    def head_on_a_ref(self, path: Path) -> bool:
        """Whether the HEAD of the checkout at `path` is contained in a branch, a
        remote-tracking branch or a tag (`refs/heads`, `refs/remotes`, `refs/tags`).
        `refs/stash`, the per-worktree refs (`refs/worktree`, `refs/bisect`,
        `refs/rewritten`) and the system's `refs/agentic/*` do not count: they are temporary
        or disappear with the checkout, so they do not protect a commit. Raises `GitError`
        when git cannot answer, a timeout included, or the checkout's `.git` is not a regular
        file."""
        ...

    def differs_outside(self, path: Path, verified: str, head: str, excluded: str) -> bool:
        """Whether `head` differs from `verified` in anything but the path `excluded`
        (GH-358): `git diff --quiet <verified> <head> -- . ':!<excluded>'` is not quiet. The
        question behind a full-tier record covering a head: only the task's own document may
        have moved since the suite ran. Raises `GitError` for anything but git's two answers
        (an unknown commit, for one)."""
        ...

    def restore_clean(self, path: Path) -> None:
        """Puts the checkout at `path` back as its head holds it (GH-358): `git checkout --
        .`, then `git clean -fd`, never `-x`, so a tracked file a check edited and an
        untracked one it wrote are gone and the ignored environment stays."""
        ...

    def reset_hard(self, path: Path, sha: str) -> None:
        """Puts the checkout at `path` back at commit `sha` (GH-544): `git reset --hard <sha>`
        then `git clean -fd`, never `-x`. What a landing step that committed locally and did
        not push uses to leave the task branch where the pull request's head is. Raises
        `GitError`."""
        ...

    def is_committed(self, path: Path) -> bool:
        """No change to a **tracked** file under `path`. The looser one, and the question
        behind the `+dirty` of a system version (ADR-0008): a scratch file git never
        heard of does not change what the code is. A delivery asks `is_clean` instead,
        because a new file a Developer forgot to add is missing work."""
        ...

    def merge(self, path: Path, branch: str, message: str | None = None) -> MergeRefusal | None:
        """Bring `branch` into the checkout at `path`: a subtask starts on the code of
        the subtasks it depends on, and the fan-in brings each approved one into the
        task branch. `message` is the merge commit's message when one is made (GH-463: the
        merge gate builds a fresh-run commit with a fixed one); `None` keeps git's own.
        Merging again is a no-op. Returns `None` for a merge that happened, `MergeConflict`
        when it left unmerged paths and `MergeFailed` for any other refusal (GH-492); either
        way the checkout is as it was, for a role to resolve on its own. A conflict is a
        fact about the code, not a failure of the system, so the use case decides what to
        do with it."""
        ...

    def build_slice(self, path: Path, master: str, heads: Sequence[str], branch: str) -> str | None:
        """A slice of approved units on master (GH-297): in the checkout at `path`, creates
        `branch` from `master` (resetting one an earlier round left) and merges each of
        `heads` in the order given. Returns the new head's full sha, or `None` when any
        merge conflicts: then the merge is aborted, the checkout is back where it was and
        `branch` does not exist, so nothing half-merged is left. Raises `GitError` for a
        `master` or a checkout git refuses."""
        ...

    def integration_paths(
        self, path: Path, heads: Sequence[str], task_head: str, *, master: str | None = None
    ) -> frozenset[str] | None:
        """The paths of the integrator's own work (GH-297): `heads` merged, in a temporary
        worktree that is always removed, onto the merge-base of `task_head` and `master`
        (the fetched upstream of the product when not given); the paths that tree and
        `task_head` differ in, which includes what was resolved inside merge commits.
        `None` when that merge conflicts or has no base to start from."""
        ...

    def merge_keeping_conflicts(self, path: Path, branch: str) -> MergeOutcome:
        """Like `merge`, but a conflict is left in the checkout instead of undone: the
        dependency-merge path in `develop.py` is the only caller, and it hands the
        worktree to a Developer to resolve, never to a use case that assumes a clean
        tree back. `merge`'s own abort-on-conflict is untouched; this is a separately
        named operation (ADR-0004)."""
        ...

    def merge_upstream_into(self, checkout: Path, upstream_sha: str) -> UpstreamMerge:
        """Merge the commit `upstream_sha` (fetched already, `fetch_commit`) into the checkout,
        a conflict left in the tree like `merge_keeping_conflicts` does (GH-239). Raises
        `GitError` when git refused for any other reason than a conflict -- an unknown sha,
        a dirty tree -- since there is then nothing for a Developer to resolve."""
        ...

    def owned_drift(
        self, path: Path, head: str, master_sha: str, pathspecs: Sequence[str]
    ) -> tuple[str, ...]:
        """The files under `pathspecs` (the owned docs paths, spelled by
        `stack.docs_pathspecs`) that `head` changed since it branched from `master_sha`
        (GH-603): `git diff --name-only $(merge-base head master_sha) head`, two dots, so a
        master that moved on and regenerated them is never read as the branch's work. The
        master is always a sha the caller already holds (`remote_tip`, a sync's upstream),
        never a branch name, and nothing is fetched. No pathspec yields no file. Raises
        `GitError` when a sha is absent or the two have no merge base."""
        ...

    def restore_owned(self, path: Path, source: str, paths: Sequence[str], message: str) -> str:
        """Puts each of `paths` (literal, already decided by the domain) as `source` has it,
        or removes it when `source` lacks it, and commits that with `message` (GH-603);
        returns the head, unchanged when nothing differed. Only on a clean tree. Any failure
        resets the checkout to the head it started at and raises `GitError`."""
        ...

    def settle_owned(self, path: Path, paths: Sequence[str], source: str) -> None:
        """For a merge left open in the checkout at `path`: resolves each of `paths`
        (literal, decided by the domain) to what `source` has, or removes it when `source`
        lacks it, and stages that resolution (GH-603). Covers a modify/delete and a rename.
        Raises `GitError`; the merge stays open for the caller to abort."""
        ...

    def merge_settling(
        self, path: Path, branch: str, paths: Sequence[str], source: str
    ) -> MergeRefusal | None:
        """`merge` for a conflict confined to `paths` (GH-603): merges `branch`, settles
        `paths` from `source` and concludes the merge commit. When anything else conflicts,
        or any step fails, the merge is aborted and the checkout is back as it was, with no
        merge left open, and the refusal is returned like `merge` does."""
        ...

    def ancestry(self, path: Path, ours: str, theirs: str) -> Ancestry:
        """How the commits `ours` and `theirs` compare (GH-603): `same`, `ours-older` when
        `ours` is an ancestor of `theirs`, `theirs-older` for the reverse and `diverged` for
        neither. Raises `GitError` when git cannot say."""
        ...

    def abort_merge(self, path: Path) -> None:
        """`git merge --abort` in the checkout at `path`, only when a merge is in progress
        (`MERGE_HEAD` exists), so it is idempotent. Raises `GitError` only when the abort
        itself fails. `landing_sync.merges_cleared` is the only caller (GH-267)."""
        ...

    def merge_head(self, path: Path) -> str | None:
        """The full sha of `MERGE_HEAD` in the checkout at `path`, or `None` when no merge
        is in progress; read-only."""
        ...

    def merge_in_progress(self, path: Path) -> bool:
        """Whether the checkout at `path` holds an unfinished merge or a conflict (GH-392):
        `MERGE_HEAD` exists, or `git status --porcelain` lists an unmerged entry (UU, AA, DD,
        AU, UA, DU, UD). Read-only; a resume asks it before committing what a stopped run
        left, so it never commits over a merge a human is resolving. Raises `GitError` when
        git answers neither way."""
        ...

    def dependency_state(self, path: Path, branch: str, paths: Sequence[str]) -> DependencyState:
        """The facts a dependency merge leaves behind, for the pure verdict in
        `domain/rules.py` to decide from with no git call of its own: whether `branch`
        already landed in the checkout, whether a merge is still in progress, which of
        `paths` still hold a conflict marker in their own content, and the diff
        against `branch` over those paths as evidence for the review."""
        ...

    def commit_all(self, path: Path, message: str) -> str | None:
        """Commit everything changed under `path`; `None` when there was nothing. Nothing
        under `rules.UNSTAGEABLE` is staged, a tracked task document included; one that is
        already in the index raises `UnstageablePath`."""
        ...

    def commit_paths(self, path: Path, relatives: Sequence[str], message: str) -> str | None:
        """Commit only `relatives` (paths relative to the checkout at `path`), whatever
        else is changed there; `None` when those paths have nothing to commit. A path
        deleted from the worktree is committed as a deletion, so a rename is the old path
        and the new one together (GH-229). A path under `rules.UNSTAGEABLE` raises
        `UnstageablePath` before any git command runs. Raises `GitError`."""
        ...

    def commit_archived_document(
        self, ref: str, relative: str, text: str, message: str
    ) -> str | None:
        """The one staging of a path under `rules.UNSTAGEABLE` (GH-420): commit `text` as
        `relative`, exactly `.agentic/tasks/<id>.md`, on top of the archived branch `ref`
        (`archive/...`, with or without `refs/heads/`), in plumbing: no worktree, no checkout
        index and no `HEAD` is touched. Returns the new commit, or `None` when the ref already
        holds that text there (a retried archive). A ref outside `archive/` or any other path
        raises `GitError`, and so does a ref that moved while the commit was being made: it
        is moved with the tip read first as its expected old value."""
        ...

    def push(self, branch: str, *, lease: str | None = None) -> None:
        """Publish `branch` to `origin`. `None` is a plain push. A sha is a replace: a
        force push guarded by a lease on exactly that sha, so nothing pushed after the
        caller observed it is lost. The adapter never reads the remote again to pick the
        sha, and it never decides whether a replace is warranted: its caller does."""
        ...

    def remote_tip(self, path: Path, branch: str, *, bounded: bool = False) -> str | None:
        """The full sha `origin` holds for `branch`, whose object is local afterwards (it
        is fetched into a private ref, never under `refs/heads/`); `None` only when the
        remote has no such branch. A failed read, an unreachable origin or a remote that
        moved between the read and the fetch raises `GitError`: it is never "absent".
        `bounded=True` (the stacking judgement, GH-858) runs each git step under
        `FETCH_TIMEOUT_S`, a timeout being a `GitError` too, and fetches into
        `refs/agentic/stacking-tips/<branch>` instead of `refs/agentic/remote-tips/<branch>`;
        the default is the call every other caller makes."""
        ...

    def publish_ci_ref(self, path: Path, ref: str) -> None:
        """Force push `HEAD` of the checkout at `path` to `refs/heads/<ref>` on `origin`,
        with no lease: the ref belongs to the task and the run holds its lock. Only the
        `agentic-ci/` refs go through here, never `agentic/<id>`, which `push` writes.
        Raises `GitError` on any failure."""
        ...

    def delete_ci_ref(self, path: Path, ref: str) -> None:
        """Delete `refs/heads/<ref>` from `origin` when it holds it (GH-487), so a later
        `publish_ci_ref` is a branch create, which GitHub starts a run on (GH-462). A ref
        the remote does not hold is already deleted, and so is one a racing delete removed
        (`remote ref does not exist`): neither raises. One git step: the caller retries
        it (`application/ci_push`), this never does. Raises `GitError` on any other failure."""
        ...

    def publish_dispatch_ref(self, path: Path, ref: str) -> None:
        """Force push `HEAD` of the checkout at `path` to `refs/agentic-ci-dispatch/<ref>` on
        `origin` (GH-463), a ref outside `refs/heads/`: it fires no `push` event, and only a
        dispatched run of the base's workflow ever reads it. The commit built from an
        untrusted head goes here and never under `refs/heads/`. Raises `GitError` on any
        failure."""
        ...

    def delete_dispatch_ref(self, ref: str) -> None:
        """Delete `refs/agentic-ci-dispatch/<ref>` from `origin` (GH-463). Raises `GitError`,
        a ref `origin` lacks included."""
        ...

    def remote_dispatch_refs(self) -> tuple[str, ...]:
        """The names `origin` holds a `refs/agentic-ci-dispatch/<name>` ref for (GH-463), task
        ids and batch names, without the namespace: what `ci_ref_sweep` walks. A failed read or an
        unreachable origin raises `GitError`: it is never an empty answer."""
        ...

    def remote_refs(self, prefix: str) -> tuple[str, ...]:
        """The branch names `origin` holds under `refs/heads/<prefix>`, without
        `refs/heads/`. A failed read or an unreachable origin raises `GitError`: it is
        never an empty answer. The caller asks for `agentic-ci/` refs only."""
        ...

    def delete_remote_ref(self, ref: str) -> None:
        """Delete the branch `ref` from `origin`. Only the `agentic-ci/` refs go through
        here, never `agentic/<id>`. Raises `GitError`, a ref `origin` lacks included."""
        ...

    def show(self, ref: str, relative: str) -> str | None:
        """The text of `relative` at `ref` (a branch, `HEAD` or a commit), or `None` when
        the ref or the file does not exist there."""
        ...

    def commit_date(self, ref: str) -> str | None:
        """When the commit at `ref` was made, as an ISO-8601 instant in UTC with
        milliseconds (the form task documents carry), or `None` when `ref` is no commit."""
        ...

    def cleanup(self, task_id: str) -> None:
        """Remove the task's worktrees. The branches stay."""
        ...

    def discard(self, path: Path) -> None:
        """Remove one checkout, so asking for it again makes it anew. The branch stays,
        and so does whatever was committed on it."""
        ...

    def branch_head(self, branch: str) -> str | None:
        """The short commit `branch` points at; None when the branch does not exist."""
        ...

    def base_of(self, branch: str) -> str | None:
        """The commit `branch` started from, as recorded when the system created it."""
        ...

    def worktrees(self, task_id: str) -> list[Path]:
        """The task's checkouts that are on disk."""
        ...

    def prune(self) -> None:
        """Forget checkouts whose directory is gone, so asking for them again recreates
        them: a resume after the human removed a worktree."""
        ...

    def branches(self, prefix: str) -> list[str]:
        """Every branch name starting with `prefix`, verbatim (ADR-0011, sixth
        addendum): a dumb string verb with no notion of task or subtask. A repo at
        GH-88 answers `agentic/GH-1` *and* `agentic/GH-12` for the prefix
        `"agentic/GH-1"`, so a caller that means one task's own branches goes through
        `rules.branches_of_task`, never this verb's answer unfiltered."""
        ...

    def rename_branch(self, old: str, new: str) -> None:
        """`git branch -m old new`, carrying `branch.<b>.agenticBase` with it: the
        archiving verb (ADR-0011, sixth addendum). A no-op when `new` already exists
        and `old` does not -- the idempotent case a retried archive relies on."""
        ...

    def create_branch(self, name: str, sha: str) -> None:
        """`git branch name sha`: the restoring verb. A copy, never a rename, and never
        forced. A no-op when `name` already points at `sha` (`sha` may be short or full),
        the idempotent case a retried restore relies on; raises `GitError` when `name`
        already points elsewhere, and when `sha` is not a commit of this repository."""
        ...

    def is_ignored(self, root: Path, relative: str) -> bool:
        """Whether the product's own ignore rules under `root` ignore `relative`. Kept for
        the callers that still ask; the delivery no longer does, because it never commits
        the task document (see `UnstageablePath`)."""
        ...

    def is_ancestor(self, path: Path, sha: str, ref: str = "HEAD") -> bool:
        """Whether `sha` already sits on `ref` (`HEAD` by default) at `path` (GH-137: a
        blocking issue's merge commit, checked before the poller launches what it
        blocked). False, never an exception, for a `sha` this checkout has no object for
        at all -- a merge commit `gh` reported that a stale local checkout has not
        fetched yet -- which is the launch predicate's own "ante la duda, no lanza", not
        this port's business to tell apart from "fetched, but not an ancestor". Raises
        `GitError` for anything else `git merge-base --is-ancestor` answers beside its
        own two documented exit codes (0: is an ancestor, 1: is not): that is a git
        failure, not an unresolved blocker, and must not read as "launch anyway"."""
        ...

    def fast_forward_view(self, sha: str) -> FastForwardView:
        """The product checkout's own facts against the fetched tip `sha` (GH-420), read
        only: no merge, no checkout, no fetch. Raises `GitError` when git cannot answer."""
        ...

    def first_parent_commits(self, older: str, newer: str) -> tuple[Commit, ...]:
        """The commits on the first-parent line from `older` (excluded) to `newer` (included),
        oldest first, each with the ids of its parents, the first parent first (GH-408: what a
        resume reads to tell merges of approved subtasks from anything else). Read only.
        Raises `GitError` when git cannot answer, an unknown ref included."""
        ...

    def first_parent_since(self, last_green: str, tip: str, limit: int) -> tuple[str, ...] | None:
        """The shas on the first-parent line of `tip` strictly newer than `last_green`, newest
        first, `()` when they are the same commit; None when the span cannot be read whole:
        an id that is not 40 lowercase hex, `limit` below 1, git failing, or `last_green` not
        within `limit + 1` first-parent commits of `tip`. Never a prefix. Read only, and it
        does not fetch."""
        ...

    def merge_resolution(self, merge: str) -> str:
        """What a merge commit changed against what git's own merge of its parents gives
        (GH-589): the stdout of `git show --remerge-diff --format= <merge>`, `""` when the
        merge needed no resolution. Read only. Raises `RemergeDiffUnsupported`, without
        running the command, when `git_version()` is below `REMERGE_DIFF_MIN_GIT` or
        unknown; any other failure raises `GitError`."""
        ...

    def git_version(self) -> tuple[int, int] | None:
        """The major and minor of the git this port runs (GH-589), `None` when
        `git --version` cannot be read or parsed."""
        ...

    def commit_messages(self, base: str, head: str) -> str:
        """The messages of the commits in `base..head`, oldest first, as `git log --reverse
        --format=%B` prints them (GH-579: where an ADR decision's `keep <path>:<line>` lines
        are read). Raises `GitError`."""
        ...

    def changed_paths(self, base: str, head: str) -> tuple[str, ...]:
        """The paths `git diff --name-only <base>...<head>` names (GH-178): what the
        pull request changes against the commit it branched from. Raises `GitError`."""
        ...

    def touched_paths(self, base: str, head: str) -> tuple[str, ...]:
        """Every path `git diff --name-only --no-renames -z <base>...<head>` names (GH-591): a
        rename is its old and its new path, a deletion is listed. What the `risk_hits` net
        matches against the product's `risk_areas` globs. Raises `GitError`."""
        ...

    def changed_lines(self, base: str, head: str) -> int:
        """The lines added plus the lines deleted between `base` and `head`
        (`git diff --numstat --no-renames <base>...<head>`, GH-473): how big a subtask's
        change is. A binary file counts as 0. Raises `GitError`."""
        ...

    def numstat(self, upstream: str, head: str) -> tuple[NumstatRow, ...]:
        """The size of what `head` adds over `upstream` (`git diff --numstat -M -z
        <upstream>...<head>`, GH-592): one row per path, under its new name for a rename. The
        three-dot base keeps what the upstream gained since the branch point out of the count;
        rename detection makes a pure move cost 0/0. A binary file counts 0/0. Raises
        `GitError`."""
        ...

    def introduced_paths(
        self, path: Path, base: str, head: str, against: str | None
    ) -> tuple[str, ...]:
        """The paths a delivery introduces (GH-420): the added and modified rows of
        `git diff --name-status --no-renames <base>...<head>` at the checkout `path` (a
        rename is a delete plus an add, and a deletion is never returned), less every path
        whose blob at `head` equals its blob at `against`. A path missing at `against` is
        kept; `against=None` drops nothing. Names come back unquoted. Read only: it never
        fetches. Raises `GitError` when git cannot say."""
        ...

    def fetched_upstream(self) -> str | None:
        """The sha the product checkout's upstream ref holds as it stands (GH-420), the ref
        `upstream()` resolves, read without fetching. `None` when the branch is detached,
        has no upstream, tracks a local branch, or the ref was never fetched. Never raises
        for a git failure: an unreadable ref is a missing one."""
        ...

    def gain_paths(self, older: str, newer: str) -> tuple[str, ...]:
        """Every path that differs between `older` and `newer`, two-dot and with renames
        off, so a rename lists both its old and its new path: what master gained since a
        recorded check pass. This is the only read of a master gain's paths; `changed_paths`
        is the pull request's own three-dot diff and never stands in for it. Names are
        returned as they are, unquoted. Raises `GitError` on any git failure (an unknown
        sha included): a gain that cannot be read is the caller's "not covered"."""
        ...

    def added_adrs(self, master: str, head: str) -> tuple[AddedAdr, ...]:
        """Every path under `docs/adr` that a non-merge commit of `master..head` added,
        with the commit that added it (GH-229): the branch's own ADRs, whatever master
        took meanwhile and whatever a merge of master brought in. One read of the log.
        A rename counts as the new path being added. Raises `GitError`."""
        ...

    def adr_first_date(self, head: str, path: str) -> date | None:
        """The UTC date of the author date of the earliest non-merge commit of `head`'s history
        that added `path`, following renames (GH-611): the date a dated ADR name carries when
        its front matter has none. Never the commit that last moved or renamed the path. `None`
        when no commit added it. One `git log --follow`. Raises `GitError`."""
        ...

    def added_lines(self, master: str, head: str, numbers: Sequence[str]) -> tuple[AddedLine, ...]:
        """Every line a non-merge commit of `master..head` added that contains one of
        `numbers` as a plain substring (GH-229), once however many numbers it holds. The
        second phase of the collision read: it is asked only for the numbers that
        collide, and it knows no reference grammar -- what a line means is the domain's.
        Each number is a string of exactly four digits; anything else raises `ValueError`
        before git runs. Raises `GitError`."""
        ...

    def tree_names(self, ref: str, directory: str) -> tuple[str, ...]:
        """The base names of what `ref` (a commit, a branch) holds directly under
        `directory`, empty when it has no such directory (GH-229). Raises `GitError` for
        a `ref` git does not know."""
        ...

    def paths_naming(self, revision: str, needle: str) -> list[str]:
        """The tracked paths at `revision` whose text contains `needle` as a fixed string,
        sorted (GH-576: every file that names a moved ADR, whichever commit put the line
        there). Empty when none does. Raises `GitError` for a `revision` git does not know."""
        ...

    def fetch_commit(self, sha: str) -> bool:
        """Whether `sha` is a commit this checkout has, fetching it from `origin` when it
        is not (a pull request's head the local branch never saw). Never raises."""
        ...

    def checkout_path(self, name: str) -> Path:
        """Where the checkout `name` lives, `<product_dir>/.agentic/worktrees/<name>`
        (GH-315): the one place the layout is computed. Pure: no git, no filesystem."""
        ...

    def detached_checkout(self, name: str, sha: str) -> Path:
        """A throwaway worktree `.agentic/worktrees/<name>` detached at `sha` (GH-178);
        the caller removes it with `remove_checkout`. Raises `GitError`."""
        ...

    def remove_checkout(self, name: str) -> None:
        """Removes `.agentic/worktrees/<name>` whatever state it is in: registered or
        not, there or not. Never raises for one that is absent."""
        ...

    def checkout_names(self, prefix: str) -> list[str]:
        """The names of the directories under `.agentic/worktrees/` that start with
        `prefix` (GH-318: the `perf-*` a hard kill left behind), sorted; empty when there
        are none. Filesystem only: no git."""
        ...

    def is_checkout(self, path: Path) -> bool:
        """Whether `path/.git` exists, as a file (a linked worktree) or a directory (GH-824:
        the worktree sweep tells a checkout from a directory git lost). Filesystem only,
        never raises: an `OSError` answers False."""
        ...

    def checkout_size(self, path: Path) -> int:
        """The disk allocated to the checkout directory at `path`, in bytes: the sum of
        `st_blocks * 512` from `lstat` over it and everything under it. No symlink is followed.
        A non-directory with more than one hard link is not counted (removing the checkout
        would not free it); a directory always is. An entry below `path` that vanishes during
        the walk is skipped. Raises `OSError` for anything else that cannot be read, `path`
        missing or not a directory included. Filesystem only: no git."""
        ...

    def contains(self, head: str, master: str) -> Containment:
        """Whether the commit `head` has the commit `master` among its ancestors (GH-216),
        after fetching both shas: `yes` or `no`, and `unknown` for anything that could not
        be read -- a sha that cannot be fetched, a git failure, a missing git. Never
        raises, and `unknown` is never `yes`: the caller counts it as stale."""
        ...

    def merge_base(self, left: str, right: str) -> str:
        """The full sha of the best common ancestor of the commits `left` and `right`
        (GH-334), after fetching both shas: where a pull request branched from the master it
        would merge into. Raises `GitError` when either sha cannot be fetched or git fails, so
        a caller can tell an unreadable base from a file the base does not hold."""
        ...

    def merge_conflicts(self, head: str, master: str) -> MergeProbe | None:
        """What merging the commit `head` with the commit `master` shows (GH-255, GH-1229),
        after fetching both shas: `conflicts` `True` is a definite conflict, `False` a clean
        merge, and `paths` the files whose contents conflict, `None` when git's output names
        something else (`parse_merge_tree`). The whole answer is `None` for anything that
        could not be read -- a sha that cannot be fetched, a git failure, a timeout, a
        missing git. Never raises, and never writes a worktree, a branch or the index. `None`
        is never a verdict: the caller treats it as unread."""
        ...

    def overlay(self, checkout: Path, sha: str, paths: Sequence[str]) -> None:
        """Copies `paths` as the commit `sha` holds them into `checkout` (GH-318), so a
        measurement can run scripts the code under test does not carry. Raises `GitError`
        for a path the commit lacks or one that leaves the checkout."""
        ...

    def upstream(self) -> Upstream:
        """The fetched upstream of the checkout's current branch (GH-180). Never returns
        None and never raises for a git failure or a missing git: every failure is an
        `Upstream` with a `note`. The only place that fetches (never `pull`, `checkout`,
        `reset` or a fast-forward: the human's branch is theirs, ADR-0002) and the only
        one that picks a fallback when the fetch fails."""
        ...

    def heal_objects(self) -> HealReport:
        """Heal the product checkout's empty loose objects (GH-1295): move each zero-byte
        one aside, fetch, and check connectivity with `git fsck --connectivity-only`. A
        healthy checkout answers `none` at the cost of one stat per loose object: no
        subprocess, no lock, no write.

        The contract for the caller. Raises `CheckoutCorrupt` only for a repository that
        cannot be healed, and that is the only thing that asks for a person; no other
        exception escapes (a `RuntimeError` only for a misconfigured workspace). `wait`,
        `no_space` and `unreachable` are quiet results: the report says why and nothing
        was lost; counting repeats and escalating belong to the caller. `healed` means
        fsck found the connectivity sound, not that the content of any object was
        verified."""
        ...


@dataclass(frozen=True)
class IssueState:
    """The structured facts of one GitHub issue the poller's blocker/launch predicates
    read (GH-137; invariant: no predicate reads prose). `state_reason` is `""` for an
    open issue, `"COMPLETED"` or `"NOT_PLANNED"` for a closed one -- `gh`'s own closed
    set, never widened here. `blocked_by` is `None` when `gh` does not expose the
    native dependency at all (an older CLI, GH issue's own JSON field request failing);
    `()` when `gh` does expose it and answers `blockedBy.nodes: []`, "exposed, with no
    native blockers". Whether either shape falls back to the issue body's own
    `Blocked by:` line is not this type's own concern (GH-142): `rules.blocker_numbers`
    is the one place that decides it.
    `closing_merge_commit` is the merge commit of the pull request that closed this
    issue, when `gh` names one; `None` for an issue still open, one closed without a
    linked pull request, or one whose pull request never merged.
    `labels` is the names of the issue's labels (GH-328); `None` when they could not be read,
    which no caller may take for "none": an unread label set is not a removed `needs-human`.
    `body_blocked_by` is `rules.blockers_from_body` over the body of the same payload (GH-1320),
    as numbers only, never the text; `None` means the body was absent, null or blank, and the
    reader must read live: it never means "no blockers"."""

    state: Literal["OPEN", "CLOSED"]
    state_reason: str
    blocked_by: tuple[int, ...] | None
    closing_merge_commit: str | None
    labels: tuple[str, ...] | None = None
    body_blocked_by: tuple[int, ...] | None = None


@dataclass(frozen=True)
class OwnerRuleEntry:
    """A rule the owner marked, as the knowledge side parsed it (GH-431): `scope` is
    `product` or `system` (the file it belongs to), `replaces` the id of the entry it
    supersedes, `created_at` the comment's time and `url` where it came from."""

    text: str
    scope: Literal["product", "system"]
    replaces: str | None
    created_at: str
    url: str


@dataclass(frozen=True)
class DirectionDecision:
    """One design pick of the owner to log in the direction file: the question's `number`, the
    task's `issue`, the `date` (`YYYY-MM-DD`) and the `text` picked."""

    number: int
    issue: int
    date: str
    text: str


@dataclass(frozen=True)
class DirectionOutcome:
    """What writing picks into the direction file came to: `text` is the file's new text when
    `outcome` is `written`; `lines` is what the file would have, and `cap` the most it may have,
    when it is `over_cap`."""

    outcome: Literal["written", "heading", "over_cap"]
    text: str | None = None
    lines: int | None = None
    cap: int | None = None


@dataclass(frozen=True)
class IssueComment:
    """One comment of an issue, with its timestamp (GH-137): `rules.next_attempt_at`'s
    own `since` reads a structured `createdAt`, never a parsed sentence, and `prior`
    counts comments after the last one a human (not the system) wrote. `author` (the
    login) and `url` (the `#issuecomment-<id>` address) default to empty so every reader
    that predates them is unchanged (GH-431); empty means the tracker did not say."""

    body: str
    created_at: str
    author: str = ""
    url: str = ""


@dataclass(frozen=True)
class QueueEntry:
    """One queued issue as the queue call returns it (GH-1212): its `number` and the
    `updated_at` stamp GitHub gave in that same call. `updated_at` is `""` when GitHub gave
    none -- never `None` -- so a reader compares strings only. `labels` (GH-1277) are the label
    names of that same call, in GitHub's order: `None` when it did not say (the field absent,
    of the wrong type, or an entry without a text name) and never `()` for that, so a reader
    compares it only with `is None`; `()` is an issue GitHub said has no labels."""

    number: int
    updated_at: str
    labels: tuple[str, ...] | None = None


@dataclass(frozen=True)
class ListedPullRequest:
    """One pull request of the product as the playbook delivery reads it (ADR-0043):
    `state` is `OPEN`, `MERGED` or `CLOSED`, `merge_commit` the commit a merge made (empty
    otherwise) and `branch` the head it came from."""

    number: int
    url: str
    state: str
    body: str
    merge_commit: str
    branch: str
    cross_repository: bool | None = None
    """`True` for a pull request from a fork, `False` for one from this repository, `None`
    when the tracker did not say (or an older caller built the value without it)."""


@dataclass(frozen=True)
class BranchPullRequest:
    """One pull request whose head is a given branch, as `Tracker.pull_requests_on`
    reports it: `state` is the platform's own, nothing is inferred from it here."""

    number: int
    state: Literal["OPEN", "CLOSED", "MERGED"]
    url: str


Mergeable = Literal["MERGEABLE", "CONFLICTING", "UNKNOWN"]
"""GitHub's own `mergeable` values of a pull request; any other value reads as `None`."""


@dataclass(frozen=True)
class OpenPullRequestRow:
    """One open pull request as the paged listing reads it. `mergeable` is `None` when GitHub
    said nothing this code knows, never a clean verdict."""

    number: int
    url: str
    updated_at: str
    head_oid: str
    base_ref: str
    base_oid: str
    mergeable: Mergeable | None


@dataclass(frozen=True)
class OpenPullRequests:
    """The open pull requests of the product in creation order, a snapshot of the round: a
    pull request absent from it is not proof that it is closed. An unreadable listing is
    `None` at the port, never an empty `rows`."""

    rows: tuple[OpenPullRequestRow, ...]


class Tracker(Protocol):
    """Where the human is told (ADR-0011): the pull request, the issue's comments and
    labels. A task that did not come from an issue has no issue to write to; the
    adapter ignores those calls."""

    def open_pull_request(
        self, task_id: str, branch: str, title: str, body: str, *, closes_issue: bool = True
    ) -> str:
        """Returns the pull request's URL. Linking it to the task's issue, when there
        is one, is the adapter's: only it knows what a task id says about the tracker.
        With `closes_issue=False` the body carries no closing keyword, so merging the
        pull request does not close the issue: a slice of the task (GH-297), which is
        not the task's own pull request."""
        ...

    def close_issue(self, task_id: str, *, comment: str | None = None) -> None:
        """Closes the task's issue as completed (GH-344): the system's own answer to a
        pull request that merged without closing it. With a `comment` the closing note is
        posted in the same call (GH-619: a split parent says which parts landed), so there
        is no state with the comment and the issue still open. Raises `ValueError`/`OSError`
        when the platform cannot do it; a task with no issue is ignored, like the other calls."""
        ...

    def open_issue(
        self,
        title: str,
        body: str,
        *,
        label: str | None = None,
        labels: Sequence[str] = (),
    ) -> str:
        """Open a new issue and return its URL (ADR-0034): the stack review's own way
        of telling the human, with no task id to key off of. It passes no `label`: the
        absence of the `agentic` label (README.md, 5) is what keeps a proposal from
        starting a run on its own, and `gh issue create --label` exits non-zero on a label
        the product repo does not have, which would throw away a paid interview for one
        word. The landing (GH-239, ADR-0048) is the caller that passes one, `agentic`, for
        the follow-ups and flakes it files, which the product repo always has: it is the
        queue's own label. Any state a reader needs goes in `title` instead. `labels` adds
        more, one `--label` each after `label`, without repeats (GH-719); none at all sends
        no `--label`."""
        ...

    def comment_on_issue(self, reference: str, text: str) -> None:
        """Comments `text` on the issue at `reference`: the URL or number `open_issue`
        answers, and the first element of each `Inbox.open_issue_bodies()` pair. Not
        `comment`, which writes on the task's own issue by its task id. Raises
        `ValueError` when the platform refuses or cannot be reached, as `open_issue`."""
        ...

    def update_issue_body(self, number: int, body: str) -> None:
        """Replaces the whole body of issue `number` with `body` (GH-619: the split
        re-points the `Blocked by:` lines of its dependents). Raises `ValueError` for an
        empty or whitespace-only body or when the platform refuses it, and `OSError` when
        the body cannot be staged or the platform cannot be reached, like the other
        verbs."""
        ...

    def rerun_failed_ci(self, reference: str, head: str) -> list[str]:
        """Re-runs the failed CI runs of commit `head` of the pull request at `reference`
        (GH-239) and returns the URL of each run it asked to re-run, none when no run on
        that head failed. Raises `ValueError` for a reference that is not a pull request
        URL, before any call, and when the platform cannot answer."""
        ...

    def rerun_ci_run(self, run_id: str) -> CiUnreadable | None:
        """Re-runs the failed jobs of the workflow run `run_id` (GH-463), the fresh run of the
        merge gate that decided red, and nothing else: never the pull request's own runs
        (`rerun_failed_ci`). `None` means GitHub accepted it; a refusal is
        `CiUnreadable("dispatch_refused")` and a missing `gh` is `gh_unavailable`, chosen from
        the step that failed. Never raises."""
        ...

    def close_pull_request(self, reference: str) -> None:
        """Closes the pull request at `reference` unmerged (GH-239): the terminal path
        replaces the system's own pull request with a fresh one. Raises `ValueError` for
        a reference that is not a pull request URL, before any call, and when the
        platform refuses."""
        ...

    def reopen_pull_request(self, number: int) -> None:
        """Reopens the pull request `number` (the restoring verb, the inverse of
        `close_pull_request`). Does nothing when it is already open. Raises `ValueError`
        when the platform refuses (a merged pull request, or a deleted base branch) or
        cannot be reached; a restore reads the refusal, never retries it. Not a note to
        the tracker: it changes no comment, label or issue state."""
        ...

    def changed_files(self, pull_request: str) -> int:
        """How many files the pull request at `pull_request` (the URL `deliver` stored)
        shows as changed (`changedFiles`): the actual the plan's file estimate is compared
        with (ADR-0054). Raises `ValueError` for a reference that is not a pull request URL,
        before any call, and when the platform cannot answer or answers something unreadable;
        `TrackerTimedOut` is one, as every read."""
        ...

    def comment(self, task_id: str, text: str) -> None: ...

    def label(self, task_id: str, label: str) -> None: ...

    def unlabel(self, task_id: str, label: str) -> None: ...

    def note(self, task_id: str, text: str) -> TrackerFailure | None:
        """`comment`, best effort (GH-389): the failure of the call, as a `TrackerFailure`
        with a closed class, instead of raising. `None` when it landed or the task has no
        issue. A missing `gh` still raises: that is not a GitHub failure. For a comment the
        run can go on without; never for escalation, split, discard, tracker-only, ready,
        push or pull request creation."""
        ...

    def drop_label(self, task_id: str, label: str) -> TrackerFailure | None:
        """`unlabel`, best effort: returns the failure instead of raising, as `note`."""
        ...

    def put_label(self, task_id: str, label: str) -> TrackerFailure | None:
        """`label`, best effort: returns the failure (target `label`) instead of raising, as
        `drop_label` does for `unlabel`. `None` when it landed or the task has no issue."""
        ...

    def ensure_label(self, name: str) -> None:
        """Makes sure the repository has a label called `name` (GH-294), so `open_issue`
        can pass it. Creates it when missing and never touches an existing one, its color
        and description included. Raises `ValueError` when the platform cannot answer."""
        ...

    def list_pull_requests(self) -> list[ListedPullRequest]:
        """Every pull request of the product, any state, with its body: the playbook
        delivery filters them locally for its marker block (never through the search
        index, which lags a body edit)."""
        ...

    def open_pull_requests(self) -> OpenPullRequests | None:
        """Every open pull request, read in at most five pages of a hundred. A snapshot of the
        round: a pull request absent from it is not proof that it is closed. `None` means
        unreadable (cut at five pages, a failed page, a malformed row or `pageInfo`), never an
        empty listing."""
        ...

    def pull_requests_on(self, branch: str) -> list[BranchPullRequest]:
        """Every pull request, any state, whose head branch is `branch`. Raises
        `ValueError` when the platform cannot answer, answers something unreadable, or
        may have answered a truncated page: a failed lookup is never an empty list."""
        ...

    def update_pull_request_body(self, number: int, body: str) -> None:
        """Replaces the body of pull request `number` with `body` whole (`gh pr edit`). A change
        of the body starts no CI run by itself: a check that reads it reads it on the next
        `pull_request` event (a push, or a close and reopen). Raises `ValueError` when the
        platform refuses."""
        ...

    def pull_request_body(self, reference: str) -> str:
        """The body of the pull request at `reference` as it is now (GH-610): what the landing
        reads to know whether the product's required line is there. Raises `ValueError` for a
        reference that is not a pull request URL, before any call, and when the platform cannot
        answer or answers something unreadable."""
        ...

    def issue_comments(self, task_id: str) -> list[str]:
        """The bodies of the issue's comments, oldest first, whoever wrote them; none
        when the task has no issue."""
        ...

    def pull_request(self, reference: str) -> PullRequest | None:
        """The facts of a task's own pull request: `reference` is the URL `deliver`
        stored in the document, always explicit -- never the bare form, which would
        resolve whatever branch `product_dir` has checked out, and a task restarted
        with `--fresh` has two pull requests with only the document knowing which is
        this run's. Its own `.state` is the pull request's state -- no separate
        `pull_request_state` verb exists, since this already answers it."""
        ...

    def ci_report(self, reference: str) -> CiReport | CiUnreadable:
        """The CI of a task's own pull request (GH-216): `reference` is the URL `deliver`
        stored in the document, explicit like `pull_request`'s. The head oid, its checks
        (check runs and commit statuses), the base ref and the creation time come from one
        query, so the checks always belong to the head the report names. Never raises:
        what cannot be read is a `CiUnreadable` with its cause class."""
        ...

    def ci_reports(self, references: Sequence[str]) -> Mapping[str, CiReport | CiUnreadable]:
        """`ci_report` for many pull requests, read in batches: one entry per requested
        reference, keyed by its exact text, and no other key. A reference that names no pull
        request is `CiUnreadable('gh_unreadable')`; references naming the same number share one
        read. A rate limit makes every reference not yet read unreadable and ends the calls.
        Never raises. Read live on every call, never served from an earlier one."""
        ...

    def branch_ci(self, branch: str) -> CiReport | CiUnreadable:
        """The CI of the latest commit of `branch` (GH-216), the master side of a red
        check's comparison. `base_ref`, `base_sha` and `opened_at` are None. Never raises:
        what cannot be read is a `CiUnreadable`."""
        ...

    def watched_branch_ci(self, branch: str) -> CiReport | CiUnreadable:
        """The CI of the latest commit of `branch` as `branch_ci` reads it, plus
        `queued_empty_runs` (GH-601): the Actions runs whose suite is queued with no check run.
        The contract is `branch_ci`'s otherwise. Never raises: what cannot be read is a
        `CiUnreadable`."""
        ...

    def dispatch_ci(
        self, workflow: str, ref: str, inputs: Mapping[str, str]
    ) -> CiUnreadable | None:
        """Start the workflow file `workflow` as it is on `ref` with `inputs` (GH-462): `None`
        means GitHub accepted it. An empty `ref` is the repository's default branch, the one
        a delivery's pull request targets. A refusal is `CiUnreadable("dispatch_refused")` and
        a missing `gh` is `gh_unavailable`, chosen from the step that failed, never from what
        `gh` printed (ADR-0029). Never raises, and the caller never repeats a refused call."""
        ...

    def dispatched_ci(self, workflow: str, since: str) -> tuple[DispatchedRun, ...] | CiUnreadable:
        """The runs of `workflow` whose event is `workflow_dispatch`, created at or after the
        ISO instant `since` (a loose lower bound that only narrows the listing, GH-462), each
        with its jobs. Which run judges a head is `ci.chosen_run`'s, not this port's. Never
        raises: what cannot be read is a `CiUnreadable`."""
        ...

    def queue(self) -> list[int]:
        """Every open issue carrying the `agentic` label (README.md, 5), by number,
        ascending (GH-137): the poller's own candidate pool, so "primero el número más
        bajo" is decided here and not left to however `gh issue list` happens to order
        a page today."""
        ...

    def queue_entries(self) -> list[QueueEntry]:
        """The same pool as `queue()`, from the same single call, each issue with the
        `updatedAt` stamp and label names that call returned (GH-1212, GH-1277): ascending by
        number, `updated_at` `""` when GitHub gave none, `labels` `None` when it did not say.
        `queue()` is these numbers."""
        ...

    def held_issues(self) -> frozenset[int]:
        """The open issues labelled `HOLD_LABEL` (GH-839), one bounded `gh issue list`. Raises
        `TrackerCallFailed` when the read fails or cannot be trusted: `HeldListMayBeCut` for a
        page of exactly `HELD_LIMIT` rows, which may be a cut list."""
        ...

    def issue_state(self, number: int) -> IssueState:
        """The structured facts `poll_plan`'s predicates read off one issue -- a launch
        candidate or a blocker alike (GH-137)."""
        ...

    def timestamped_comments(self, task_id: str) -> list[IssueComment]:
        """Every comment of the task's issue, oldest first, each with its own
        timestamp (GH-137) -- `issue_comments`'s bodies-only answer is not enough for
        `rules.next_attempt_at`, which needs `createdAt` too. Named apart from
        `issue_comments` on purpose, not only `comments`: the in-memory double already
        carries a `comments` attribute of its own (every posted comment, the fixture's
        long-standing test-inspection surface), and the two must never collide. Empty
        when the task has no issue, the same shape `issue_comments` already has."""
        ...

    def issue_created_at(self, task_id: str) -> str | None:
        """When the task's issue was created, as the tracker writes it (GH-273: the start
        of a task's cycle, which the score `cycle_h` measures from). `None` for a task id
        that is not `GH-N`, or an issue that carries no creation time. A tracker that
        cannot answer raises `ValueError` (`TrackerTimedOut` included), as every read."""
        ...

    def merge(
        self, reference: str, head_sha: str, *, method: Literal["merge"] | None = None
    ) -> str:
        """Merges the pull request at `reference`, the URL `deliver` stored (the same key
        `pull_request` takes), only if its head is still `head_sha` (GH-178: the sha the
        automatic-merge decision was taken on, never "whatever is there now"), and returns
        the method used. Raises `MergeCallFailed` (a `ValueError`) when the tracker refuses
        -- the head moved, a check or a rule blocks it, the pull request is not open, the
        reference is unreadable -- carrying the class of the step that failed and `merge_sent`,
        `False` only when it was the read before the merge, so nothing was sent; `True` is not
        proof that the merge was sent. `method`
        `None` takes the first method the repository allows, as always; `"merge"` takes a
        merge commit or nothing: a repository without them raises
        `MergeCallFailed("no_merge_method")` and merges nothing."""
        ...


@dataclass(frozen=True)
class SystemRepo:
    """The system's own repo as two reads and one write the verb needs: the `tracker` that
    opens the issue and the `inbox` that lists the open ones. Built by the composition
    root over the stage0 checkout; the product's ports are never used for it (ADR-0002)."""

    tracker: Tracker
    inbox: Inbox


def tracker_failure_class(error: ValueError) -> TrackerFailureClass | None:
    """The closed class of a `gh` failure by the type of the error, never by its text;
    `None` for what is not one of those (a missing `gh`, or the plain `ValueError` `run_gh`
    raises on a refusal when there is no retry policy, ADR-0050), which a best-effort write
    does not absorb."""
    if isinstance(error, TrackerTimedOut):
        return "timed_out"
    if isinstance(error, TrackerUnreachable):
        return "unreachable"
    if isinstance(error, TrackerTransient):
        return "transient"
    if isinstance(error, TrackerRateLimited):
        return "rate_limited"
    if isinstance(error, TrackerRefused):
        return "refused"
    return None


class FormatFiler(Protocol):
    """Files, or comments on, the system's issue of a format refusal (GH-1011): the shape
    `run_role` calls, declared here so `ports.py` never imports the class that implements it.
    Never raises. Returns the record to keep (`None` when nothing was written) and the
    `tracker_failures` rows of a write that did not land."""

    def file(
        self,
        *,
        task_id: str,
        issue_number: int,
        product: str,
        role: str,
        failures: Sequence[Failure],
        existing: Sequence[FormatIssueRecord],
    ) -> tuple[FormatIssueRecord | None, list[TrackerFailureRecord]]: ...


class FormatFixReads(Protocol):
    """What the release of a format hold reads (GH-1067): the system's issue of a refusal and
    whether its fix runs. Reads only, never raises, never fetches and never writes.

    `closing` is the state of the issue at `issue_url`, or `None` when the URL is not an issue
    of the system's own repo or the read failed. `contains` is `True` when the commit is
    present and an ancestor of the commit this system runs (HEAD of the stage0 checkout),
    `False` when it is present and not an ancestor (never read it as 'the fix is absent'),
    and `None` when unknown: a missing object, a git error or an invalid sha."""

    def closing(self, issue_url: str) -> IssueState | None: ...

    def contains(self, sha: str) -> bool | None: ...


class LabelTimeline(Protocol):
    """When a label was last added to an issue (GH-599). Narrow on purpose and apart from
    `Tracker`: only the close and the system merge read it, to record a task's lead time."""

    def label_added_at(self, issue: int, label: str) -> str | None:
        """The ISO instant of the last addition of `label` to issue `issue`, or `None` when
        there is none or the read failed. Never raises: a failed read is not a failed close."""
        ...


@dataclass(frozen=True)
class LockRecord:
    """What `.agentic/runs/<task>.lock` holds: who is running this task's thread right
    now (Tech Lead plan, subtask `run-lock`), so a second invocation over the same
    task can tell before it spends anything."""

    pid: int
    host: str
    started_at: str
    command: str
    boot_id: str | None = None
    stopped_at_shutdown: bool = False
    # The system version a run recorded when it raised under the graph
    # (`RunLock.keep_crashed`); `None` for a record with no such mark.
    crashed_version: str | None = None
    # The holder's start time as the kernel counts it (`/proc/<pid>/stat`, field 22), so a
    # later process that reuses the pid is told apart; `None` for a record older than it.
    starttime: str | None = None
    # `agentic stop` ended this run on purpose, and it is the only writer (`RunLock.keep_stopped`,
    # `mark_stopped_recordless`): the poller never retakes it. A signal outside a shutdown leaves
    # no mark and the run is retaken.
    stopped_deliberately: bool = False


class LockHeld(Exception):
    """`RunLock.acquire` found a process already holding the task's thread: `record` is
    what it wrote, and `str(exc)` names the fact alone (pid, host, since when) -- the
    lock's own scope, why a `langgraph dev` server is not covered, is the caller's to
    say, not this port's."""

    def __init__(self, record: LockRecord, message: str):
        super().__init__(message)
        self.record = record


class RunLock(Protocol):
    """Is a process holding this task's thread right now. One claim, not a general
    lock: a live pid on this host refuses, a pid recorded on another host refuses by
    name and is **never** probed -- a recycled pid elsewhere is a coin flip -- and a
    dead pid's lock is taken over. Scoped to CLI invocations: a node the graph runs
    through `langgraph dev` never asks it (`default_ports` fires once per node and
    never sees a `thread_id`)."""

    def read(self, task_id: str) -> LockRecord | None:
        """The lock's contents, without taking or releasing it: what `--dry-run` and a
        refusal report."""
        ...

    def acquire(self, task_id: str, command: str) -> LockRecord | None:
        """Take the lock for this process (`os.getpid()`, this host). Returns the
        record of a dead lock taken over, for the caller to print, or `None` when the
        lock was free. Raises `LockHeld` when a live pid on this host or any pid on
        another host already holds it."""
        ...

    def refusal(self, task_id: str) -> str | None:
        """The message `acquire` would raise `LockHeld` with right now, without
        writing anything and without probing anything `acquire` itself would not
        probe (a pid on another host is still never probed). `None` when `acquire`
        would succeed. The one place the liveness rule and its message live, so a
        read-only caller -- `--detach`'s parent, refusing on the human's terminal
        before it spawns -- cannot drift from what `acquire` actually enforces."""
        ...

    def release(self, task_id: str) -> None:
        """Release, if this process holds it (same pid, same host). A no-op when
        there is none, or when the lock now belongs to someone else -- a takeover
        that happened after this process's own claim was lost must never be undone
        by this process releasing on its way out."""
        ...

    def keep_at_shutdown(self, task_id: str) -> None:
        """What a run does instead of `release` when the system shutdown stopped it:
        rewrite this process's own record (same pid, same host) with
        `stopped_at_shutdown` set, keeping its boot id, so the next boot can retake the
        run. A no-op when there is none, or when the record belongs to another pid."""
        ...

    def keep_crashed(self, task_id: str, system_version: str) -> None:
        """What a run does instead of `release` when the graph raised: the sibling of
        `keep_at_shutdown`. Rewrite this process's own record (same pid, same host) with
        `crashed_version` set to `system_version`, keeping its boot id, so the poller can
        retake the run. A no-op when there is none, or when the record belongs to another
        pid. Exclusive with `release` and `keep_at_shutdown`: a run calls one of the three."""
        ...

    def keep_stopped(self, task_id: str, pid: int) -> None:
        """Mark the record as a deliberate stop, only if it still names `pid`: rewrite it
        with `stopped_deliberately` set and keep everything else it holds (pid, host, boot
        id, starttime, start time, command). A run calls it on itself instead of `release`
        when a signal that is not a shutdown stopped it; `agentic stop` calls it with the
        pid of the run it is about to signal, before the signal. A no-op when there is no
        record or it names another pid (a takeover is never undone)."""
        ...

    def mark_stopped_recordless(self, task_id: str) -> None:
        """`agentic stop` found no record: write one with `stopped_deliberately` and the
        identity (pid, host, boot id, starttime) of the calling process, which is gone as
        soon as the command ends. Leaves an existing record alone."""
        ...


class RunProcess(Protocol):
    """The process a lock record names, as `agentic stop` reaches it. Never a bare pid: every
    call takes the whole `LockRecord`, and a process that is not the one the record names
    (another host, another boot, a different start time) is neither found nor signalled."""

    def holds(self, record: LockRecord) -> bool:
        """Is the process the record names still running: same host, same boot, the pid
        alive, and the start time the record holds (when it holds one) unchanged."""
        ...

    def terminate(self, record: LockRecord) -> None:
        """SIGTERM to the process the record names, only after the same check `holds`
        makes. Silent when it is gone or is not that process."""
        ...

    def kill(self, record: LockRecord) -> None:
        """SIGKILL, with the same guard as `terminate`."""
        ...


@dataclass(frozen=True)
class RunRegistration:
    """One live `agentic` child invocation, as `RunRegistry.live` hands it back
    (GH-137): what the poller counts against `AGENTIC_MAX_CONCURRENT_RUNS`, across
    every product on this machine -- the account's own 429 is not scoped to one. `kind`
    says whether it counts (`rules.counts_against_cap`); a record that names none is
    `role`."""

    pid: int
    host: str
    product: str
    task_id: str
    kind: RunKind = "role"


@dataclass(frozen=True)
class StackHint:
    """The Ready parent a stacked launch was judged to build on (GH-858, ADR-0103): its issue
    and the approved head the judgement saw. It only names the parent: the start gate reads
    the parent's facts afresh, so a hint never decides a base."""

    parent: int
    head: str


@dataclass(frozen=True)
class LaunchAttempt:
    """What a launch left behind when it tried but did not reach a registered run
    (GH-137, `launches/<product>-<issue>.json`): `since` and `prior` feed
    `rules.next_attempt_at` directly, the same shape a resume's own schedule has, so
    one issue is never relaunched every turn while its own backoff has not run out."""

    since: datetime
    prior: int
    # The arm the poller assigned this launch (GH-470): kept across every rewrite of the
    # record, so a relaunch of the same issue keeps it and it counts until a document
    # exists. `None` for a launch with no experiment, which is every launch of today.
    arm: str | None = None
    # The stacked-start hint of the launch (GH-858): rewritten by every `record_launch`, never
    # inherited, so a launch that is not stacked leaves none.
    stack_hint: StackHint | None = None


class CheckResults(Protocol):
    """The machine's store of passing check results (ADR-0065), keyed by
    `domain.check_results.check_key`. Only the presubmit and the run-check tool use it."""

    def get(self, key: str, now: float) -> CheckResult | None:
        """The stored pass for `key`, or `None`. An entry that is missing, unreadable,
        not signed by this machine's secret or older than `MAX_AGE_S` at `now` is a miss;
        a read never raises."""
        ...

    def put(self, key: str, row: CheckResult, now: float) -> None:
        """Store `row`, a pass, under `key` as of `now`; a row that did not pass is not
        stored. The output is stored as it is given: cut it before. Entries older than
        `MAX_AGE_S` and the oldest above the entry limit are pruned."""
        ...


class GithubCache(Protocol):
    """The per-product disk store of GitHub REST responses, keyed by
    `domain.etag_cache.entry_key`. Nothing is served from it without a revalidation: it
    only keeps the body and the validators to ask again with."""

    def get(self, key: str, now: float) -> CacheEntry | None:
        """The valid entry for `key`, or `None`. A missing, unreadable, torn, other-repo,
        other-version or expired entry is a miss; a read never raises and creates nothing.
        It may only renew the mtime of a valid entry, and failing to does not change the
        answer."""
        ...

    def put(self, entry: CacheEntry, now: float) -> None:
        """Store `entry` under its key as of `now`, pruning on the write. An entry that is
        not storable (no validator, a body over `BODY_MAX_BYTES`) is a no-op. Raises on
        I/O only `OSError`, and never leaves a partial or `.tmp` file: a caller reading
        through the cache catches it and returns GitHub's response as if there were no
        cache. `ValueError` only for a key that is not 64 lowercase hex, or an entry of
        another repo: misuse, which `entry_key` never produces."""
        ...


class RunRegistry(Protocol):
    """How many `agentic` invocations are alive on this machine right now, across every
    product (GH-137), and the poller's own record of a launch attempt that has not
    registered a run yet. Scoped to `Configuration.run_registry_dir`, outside every
    product -- the account's session limit a 429 names is the machine's, not a
    product's."""

    def register(self, product: str, task_id: str, kind: RunKind = "role") -> None:
        """Write this process's own entry (`os.getpid()`, this host) once, whole, under
        `kind`; it is never rewritten while the child runs. `run`/`resume`/`merge`/`land`
        call this inside their own per-task lock, right after they acquire it. Only the
        kinds for which `rules.counts_against_cap` is true occupy a slot of
        `AGENTIC_MAX_CONCURRENT_RUNS`."""
        ...

    def unregister(self) -> None:
        """Remove this process's own entry. A no-op if it never registered one."""
        ...

    def live(self) -> list[RunRegistration]:
        """Every entry whose pid answers on this host, right now. An entry recorded
        under a different host is never probed -- the same coin-flip `RunLock` already
        refuses to take -- and so never counts as live here either."""
        ...

    def exclusive(self) -> AbstractContextManager[None]:
        """The one lock the poller decides under (`runs/.lock`): counting `live()` and
        deciding how many launches fit is atomic across every poller on this machine,
        not only within one product's."""
        ...

    def flake_lock(self, product: str) -> AbstractContextManager[bool]:
        """The per-product lock the flake filing runs under (GH-464): a check-then-open of one
        tracker issue is atomic across the tasks of one machine. Yields `True` once it holds
        the lock, released when the block ends; yields `False` when it could not take it within
        `landing.FLAKE_LOCK_WAIT_S` or the lock cannot be made at all. Never raises out: a caller
        that gets `False` skips the filing, and a merge never waits on it past the bound."""
        ...

    def launch_attempts(self, product: str, issue: int) -> LaunchAttempt | None:
        """The schedule of a launch attempt that has not cleared yet; `None` when this
        issue has never been attempted, or its attempt already cleared."""
        ...

    def record_launch(
        self,
        product: str,
        issue: int,
        when: datetime,
        arm: str | None = None,
        stack_hint: StackHint | None = None,
    ) -> None:
        """Note one more launch attempt of `issue`, timestamped `when` (the poller's own
        clock, never read here): `prior` grows by one, `since` becomes `when`. `arm` (GH-470)
        is the arm assigned to this launch; `None` keeps the one the record already has, and a
        record that never had one stays `{since, prior}` exactly. `stack_hint` (GH-858) is the
        parent of a stacked launch; unlike the arm it is rewritten every time: `None` clears
        an old one."""
        ...

    def clear_launch(self, product: str, issue: int) -> None:
        """Forget the schedule once the launch registered a real run (`register` saw
        it) or once the issue is no longer a candidate at all. A no-op when there is
        none."""
        ...

    def publish_spend(
        self, root: Path, product: str, runs: Sequence[SpendRun], now: datetime
    ) -> list[str]:
        """Merge `runs` (this poller's own product, read from the task documents under
        `root`) into this poller's own spend file, keyed by the resolved `root` and
        replaced atomically (GH-177). Called under `exclusive()`. Returns the notes of
        what it could not read, never raises on a damaged file."""
        ...

    def spend(self, since: datetime) -> tuple[list[SpendRun], list[str]]:
        """Every product's published runs that ended at or after `since`, from the spend
        files under this registry only -- never from another product's directory --
        and the notes of the files or entries it skipped."""
        ...

    def land_waits(self, now: datetime) -> tuple[list[LandWait], list[str]]:
        """Every product's published Espera de aterrizaje (GH-362) that is still fresh at
        `now`, and a note per file it could not read. It filters for staleness only -- a
        record older than `rules.LAND_WAIT_TTL` or written under another boot -- and decides
        nothing: whether a record holds anything is `rules.poll_plan`'s."""
        ...

    def publish_land_wait(
        self,
        root: Path,
        product: str,
        issues: Sequence[int],
        since: datetime | None,
        now: datetime,
    ) -> None:
        """Write this poller's own wait record, keyed by the resolved `root`, whole and
        replaced atomically: the `issues` whose land waits for a slot, `since` when the wait
        began (`now` when `None`). Empty `issues` remove the record. Called under
        `exclusive()`; `waiting/` is created only when something is published."""
        ...

    def exempt_attempts(self, product: str) -> dict[tuple[int, ExemptKind], ExemptAttempt]:
        """The poller's own attempt records of `product` (GH-500), keyed `(issue, kind)`: the
        registry key is `(product, issue, kind)`, never the issue number alone. A damaged
        file is skipped. Nothing is created by reading."""
        ...

    def record_exempt_seen(self, product: str, issue: int, kind: ExemptKind, now: datetime) -> None:
        """Set `first_seen` of the record to `now` when it has none (or does not exist); an
        existing `first_seen` is kept. Called under `exclusive()` by the poller alone."""
        ...

    def record_exempt_attempt(
        self, product: str, issue: int, kind: ExemptKind, now: datetime
    ) -> None:
        """A child for the candidate starts at `now`: `last_attempt=now` and `starved_reported`
        is reset; `first_seen` is kept, or is `now` when there is no record. Called under
        `exclusive()` by the poller alone."""
        ...

    def mark_exempt_starved(self, product: str, issue: int, kind: ExemptKind) -> None:
        """The starvation line was said for the candidate: set `starved_reported`. A no-op
        without a record. Called under `exclusive()` by the poller alone."""
        ...

    def clear_exempt_attempt(self, product: str, issue: int, kind: ExemptKind) -> None:
        """Forget the record. A no-op when there is none. Called under `exclusive()` by the
        poller alone, and only on a fact (`exempt_queue.stale_keys`)."""
        ...

    def exempt_waits(self, now: datetime) -> tuple[list[ExemptWait], list[str]]:
        """Every product's published exempt wait (GH-500) that is still fresh at `now`, and a
        note per file it could not read. It filters for staleness only -- a record older than
        `exempt_queue.EXEMPT_WAIT_TTL` or written under another boot -- exactly as `land_waits`
        does, and decides nothing: whether to yield is `exempt_queue.behind`'s."""
        ...

    def publish_exempt_wait(
        self, root: Path, product: str, candidate: ExemptCandidate | None, now: datetime
    ) -> None:
        """Write this poller's own record, keyed by the resolved `root`, whole and replaced
        atomically: the head of its queue (`exempt_queue.rank` of `candidate` gives the `since`).
        `None` removes the record. Called under `exclusive()`; the directories are created
        only when something is published."""
        ...


class Launcher(Protocol):
    """Spawns one child `agentic` invocation, detached (GH-137): the poller's own way of
    closing, resuming and launching, never running a role in its own process (the
    plan's own invariant). Wraps `cli._spawn_detached`: the real implementation picks
    its own log path the same way `cli._log_file_for` already does, so
    `application/poll.py` never has to invent one, and can be tested against a
    recording double instead of a real `Popen`."""

    def spawn(self, argv: list[str]) -> int:
        """Returns the child's pid, exactly as `cli.Spawner` already does once its own
        log path is picked."""
        ...


class ProcessReaper(Protocol):
    """Stops the processes a role left running (GH-282, ADR-0052): everything that carries
    the environment mark of a role the system ran, found by the mark and never by where
    it runs. Built with the product's key, so a caller names only the task. TERM first, a
    bounded grace, then KILL; what is still alive afterwards is a `survived` entry, never
    an exception. No method ever raises: an unexpected failure is an `error` entry. A
    process whose environment cannot be read is skipped, never signalled, and absent from
    the answer."""

    def reap_task(self, task_id: str) -> tuple[ReapedProcess, ...]:
        """Every marked process of the task and of its subtasks, whichever run or attempt."""
        ...

    def reap_run(self, task_id: str, run: int) -> tuple[ReapedProcess, ...]:
        """Only the processes marked by the system process `run`: a dead run's own."""
        ...

    def reap_attempt(self, task_id: str, run: int, token: str) -> tuple[ReapedProcess, ...]:
        """Only the processes of one attempt of a role."""
        ...

    def reap_within(self, paths: Sequence[Path]) -> tuple[ReapedProcess, ...]:
        """Processes whose cwd is inside one of `paths` (GH-315). Only unmarked processes
        (a marked one belongs to the mark reap); never the system, its ancestors or a
        process with a controlling terminal; a path that is not strictly inside the
        worktrees root the reaper was built with is dropped. Never raises."""
        ...

    def child_activity(
        self, task_id: str, run: int, token: str, parent_pid: int
    ) -> ChildActivity | None:
        """What the attempt's marked processes are doing, the one marked process whose
        parent is `parent_pid` (the CLI) left out: their CPU time in all and whether any is
        running or in disk wait. `None` when it could not be read; never raises."""
        ...


class LoadReader(Protocol):
    """The machine's one-minute load average (GH-451): the one reading `PerfRunner` stamps on
    a run and `run_check` classifies a `not_ready` by (ADR-0065 addendum)."""

    def one_minute(self) -> float | None:
        """The one-minute load average, or None where the machine has none."""
        ...


class PerfRunner(Protocol):
    """Runs one `seed`, `measure` or `setup` command of a performance scenario (GH-318,
    ADR-0059) in `checkout`, with `extra_env` on top of a scrubbed environment, and returns
    the `Run`. A non-zero exit and a timeout are a `Run` (`timed_out`), never an exception:
    the verdict reads them.

    With the run's stop flag set (SIGTERM or SIGHUP reached `run`/`resume`, GH-385) `run` raises
    `RunStopped` before launching anything or after the command ended, and never returns a
    `Run` for a command the stop killed. It raises only once the command's process has ended."""

    def run(
        self, checkout: Path, command: str, extra_env: Mapping[str, str], timeout_s: float
    ) -> Run: ...


class PerfLock(Protocol):
    """The machine-wide lock two measurements take so they never share a CPU (GH-318)."""

    def acquire(self, wait_s: float) -> bool:
        """Takes the lock, waiting at most `wait_s` seconds; `False` when it is held. With the
        run's stop flag set it raises `RunStopped` without taking the lock, whether it was
        asked to or is already waiting."""
        ...

    def release(self) -> None:
        """Gives the lock back; harmless when it was never taken."""
        ...


class Scratch(Protocol):
    """A directory on the disk for one check or role attempt, so what it writes never
    lands on the RAM-backed `/tmp` (GH-391, ADR-0069)."""

    def open(
        self, task_key: str | None, kind: OwnerKind, token: str, slug: str
    ) -> AbstractContextManager[Path]:
        """The directory of one owner, under `<scratch root>/<product key>/<task>/`, outside every
        repository. Its
        owner record is written before the directory is created; on the way out the
        directory is removed, then the record, however the block ended. `token` is the
        one the owner's processes are marked with."""
        ...

    def ensure_kept(self, task_key: str | None) -> Path:
        """The task's evidence folder, `.agentic/kept/<task>/`, created if missing and
        never removed by this port."""
        ...

    def listing(self) -> ScratchListing:
        """What is on the disk under this product's partition of the scratch root: each task
        folder and each owner in it, with the mtimes and the liveness of its record already read
        (the poller's sweep decides on these facts; it touches no filesystem itself)."""
        ...

    @property
    def product_key(self) -> str:
        """The key of this product's partition: the one `partitions` never judges."""
        ...

    def partitions(self) -> PartitionListing:
        """Every product's partition under the scratch root, each with its mtime, its task
        folders' mtimes and every child's (hidden temp names included), the owners' record
        facts already read, and the `.<key>.swept-<token>` leftovers as their own kind. The
        orphan rule decides on these facts; this port only reads."""
        ...

    def kept_folders(self) -> Sequence[tuple[str, datetime]]:
        """Each `.agentic/kept/<task>/` with its mtime, which stands in for the close time of
        a task whose document cannot say."""
        ...

    def sweep(self, decision: SweepDecision) -> None:
        """Removes what `decision` names: for an owner its directory, then its record; an orphan
        partition is renamed aside at once, then removed, and a leftover is only removed (never
        this product's own partition, never a name that is not one plain segment of the root).
        A path already gone is not an error."""
        ...


class FreeSpace(Protocol):
    """What is left on the volume a path lives on (GH-391)."""

    def read(self, path: Path) -> SpaceReading: ...


@dataclass(frozen=True)
class IssueRow:
    """One issue as the board mirror reads it off the tracker: `state` is `open` or `closed`,
    `closed_at` the UTC day it closed (`None` while open)."""

    number: int
    state: Literal["open", "closed"]
    labels: frozenset[str]
    closed_at: date | None


@dataclass(frozen=True)
class SentEntry:
    """What was last sent for one issue: the card's fingerprint and the fields that carried
    a value, so a field that later has none knows there is something to clear. `hecho_until` is
    the last day it is a Hecho card (`None` for any other card) and `unread` counts the reads of
    it that failed in a row."""

    fingerprint: str
    present: frozenset[Field]
    hecho_until: date | None = None
    unread: int = 0


@dataclass(frozen=True)
class SentMemory:
    """The mirror's memory of what it sent (ADR-0073): never read from the board. Bound to
    the Project's node id; `failed_at` is the last whole-call failure; `unreadable` is set
    by a load that found a file it could not parse (one log line, then it reads as empty)."""

    project_id: str | None = None
    failed_at: datetime | None = None
    issues: Mapping[int, SentEntry] = field(default_factory=dict)
    unreadable: bool = False


@dataclass(frozen=True)
class BoardWritten:
    """What one `Board.write` sent (GH-438, ADR-0073 addendum). `written` are the issues whose
    add and every field write of the round came back without error. `complete` is `False`
    only for a transport cause: the write deadline, a chunk split down to one issue and given
    up, a stop, an unreadable body. An error that names an issue never lowers it: that issue
    is simply not in `written`."""

    written: frozenset[int]
    complete: bool


class Board(Protocol):
    """The GitHub Project the poller mirrors state to (GH-375, ADR-0073). Write-only as far
    as state goes: the only things read from the Project are node ids. Every method may raise
    `TrackerCallFailed` or `ValueError`."""

    def project_id(self) -> str:
        """The Project's node id, resolving (once per process) the field and option ids the
        writes need. `ValueError` naming what is missing when a field or option is."""
        ...

    def open_issues(self) -> list[IssueRow]:
        """Every open issue of the product's repo."""
        ...

    def all_issues(self) -> tuple[list[IssueRow], bool]:
        """Every issue, open and closed, and whether the read reached its limit (more exist)."""
        ...

    def issue(self, number: int) -> IssueRow:
        """One issue, open or closed."""
        ...

    def write(self, writes: Sequence[FieldWrite]) -> BoardWritten:
        """Adds each issue to the Project and writes its fields, in small requests. Never
        raises once an issue was sent: it returns what it sent (an issue not in `written` is
        not recorded as sent) and whether a transport cause cut the round short. With nothing
        sent, a stop raises its cause."""
        ...


class BoardSchemaRejected(Exception):
    """GitHub refused a schema change: its answer carried GraphQL errors. Plain on purpose,
    not a `TrackerCallFailed` or `TrackerTransient`: nothing retries a schema write."""


class BoardSchema(Protocol):
    """The GitHub Project's schema (GH-1166): what `board migrate` reads and changes. Apart
    from `Board`, which the poller holds and which can change nothing here."""

    def fields(self) -> tuple[FieldNode, ...]:
        """The Project's fields as they are now: one fresh read per call."""
        ...

    def apply(self, step: Step) -> None:
        """Makes one step true on the Project. `BoardSchemaRejected` when GitHub refuses."""
        ...


class BoardSent(Protocol):
    """The mirror's memory on disk, one per product."""

    def load(self) -> SentMemory:
        """The memory, empty when the file is missing or unreadable (`unreadable` then set)."""
        ...

    def save(self, memory: SentMemory) -> None: ...


@dataclass(frozen=True)
class Mail:
    """One message the notifier sends: a `subject` and a plain-text `body`."""

    subject: str
    body: str


@dataclass(frozen=True)
class ActivityRow:
    """One merged pull request or closed issue the activity read found."""

    number: int
    title: str
    url: str
    instant: datetime


class NotifyFailed(Exception):
    """A send that did not go through. `cause` is the type name of the underlying error and
    nothing else: the message of the original is never carried (GH-1056, ADR-0106)."""

    def __init__(self, cause: str):
        super().__init__(cause)
        self.cause = cause

    def __str__(self) -> str:
        return self.cause


@dataclass(frozen=True)
class NotifySettings:
    """What the notifier use case reads of the configuration (GH-1057), raw: `digest_hour` is the
    hour as written and `events` the kind names as written, `None` for all kinds."""

    digest_hour: str | None
    events: tuple[str, ...] | None


class RepoOrigin(Protocol):
    """Where the product's repository says it lives (GH-1205), read for the notifier's links."""

    def url(self) -> str | None:
        """The text of the `origin` remote, `None` when it cannot be read. Never raises, and
        nothing of a failure travels: a remote may carry credentials."""
        ...


class Notifier(Protocol):
    """Sends the email notices (GH-1056)."""

    def send(self, mail: Mail) -> None:
        """Sends `mail`. Raises `NotifyFailed` when it did not go through."""
        ...


class Notified(Protocol):
    """The notifier's memory of what it settled, on disk (GH-1056)."""

    def load(self) -> NotifiedRecord:
        """The record, empty when the file is missing or unreadable."""
        ...

    def save(self, record: NotifiedRecord) -> None: ...


class IssueReadCache(Protocol):
    """The poller's memory of issue reads, on disk (GH-1239). One writer: the poller."""

    def load(self) -> dict[int, IssueCacheEntry]:
        """The saved entries; empty when the file is missing, unreadable or of another version."""
        ...

    def save(self, entries: Mapping[int, IssueCacheEntry]) -> None: ...


@dataclass(frozen=True)
class ActivityPage:
    """What one Activity read returned: `rows` oldest first, ordered by `(instant, number)`,
    and `cut_at`, the instant of the first matching row that was not returned (the row
    `limit + 1`, the contract of `domain.notify.advance_read_at`), `None` when none was cut.
    Every instant is aware UTC; a page that is not is a `ValueError` at construction."""

    rows: tuple[ActivityRow, ...]
    cut_at: datetime | None

    def __post_init__(self) -> None:
        for row in self.rows:
            if not _is_utc(row.instant):
                raise ValueError("an activity row's instant is not aware UTC")
        if self.cut_at is not None and not _is_utc(self.cut_at):
            raise ValueError("an activity page's cut_at is not aware UTC")
        keys = [(row.instant, row.number) for row in self.rows]
        if keys != sorted(keys):
            raise ValueError("an activity page's rows are not sorted by (instant, number)")
        if self.cut_at is not None and self.rows and self.cut_at < self.rows[-1].instant:
            raise ValueError("an activity page's cut_at is earlier than its last row")

    @property
    def cut(self) -> bool:
        """Whether the read stopped at its limit with matching rows left."""
        return self.cut_at is not None


def _is_utc(instant: datetime) -> bool:
    offset = instant.utcoffset()
    return offset is not None and offset == timedelta(0)


class ActivityFailed(Exception):
    """An Activity read that did not go through. `cause` is the type name of the underlying
    error and nothing else: no message, HTTP status or `gh` output is carried (GH-1056)."""

    def __init__(self, cause: str):
        super().__init__(cause)
        self.cause = cause

    def __str__(self) -> str:
        return self.cause


class Activity(Protocol):
    """What happened in the product's repository, for the digest (GH-1056). Both reads return
    an `ActivityPage` oldest first, ordered by `(instant, number)`, with `since` exclusive.
    Both raise only `ActivityFailed`."""

    def merged_prs(self, since: datetime, limit: int) -> ActivityPage:
        """The pull requests merged after `since`, oldest first, at most `limit`."""
        ...

    def closed_issues(self, since: datetime, limit: int) -> ActivityPage:
        """The issues closed after `since`, oldest first, at most `limit`."""
        ...


@dataclass(frozen=True)
class CheckRequest:
    """A gate asking for a share of the machine's cores (GH-361, ADR-0070). `enqueued_at`
    and `token` are `None` on the gate's first call and are the grant's on every later one,
    so a gate keeps its place in the queue across calls. `wait_max_s` is how long this call
    may wait; `expires_after_s` is how long the share may be held before the ledger drops
    it, whatever its holder says. `cancelled` is the abandonment flag of the attempt that
    asks, or `None`: read on every pass of the wait, a set one leaves the queue by raising
    `CheckAbandoned` instead of booking. It is no part of what the request says."""

    priority: CheckPriority
    wait_max_s: float
    expires_after_s: float
    enqueued_at: float | None = None
    token: str | None = None
    cancelled: Callable[[], bool] | None = field(default=None, compare=False)


@dataclass(frozen=True)
class Grant:
    """What a gate holds while it runs checks. `wait_s` is the time this call spent waiting
    (never part of any check's timeout); `peers` the holders of a share when it was granted;
    `overdue` that the wait ran out and the share is the minimum, booked beyond the bound."""

    share: int
    wait_s: float
    peers: int
    overdue: bool
    enqueued_at: float
    token: str


class CheckScheduler(Protocol):
    """Bounds the CPU demand of the check suites that run at once on this machine, across
    products and processes. A gate takes a share before it starts and gives it back when it
    ends."""

    def acquire(self, request: CheckRequest) -> Grant:
        """Waits for a share, at most `request.wait_max_s`; then takes one anyway, the
        minimum and marked overdue, rather than never starting."""
        ...

    def release(self, grant: Grant) -> None:
        """Gives the share back; harmless when it was already given back."""
        ...


class CiLogs(Protocol):
    """The logs of the red jobs of a pull request head (GH-449), a port of its own so
    `Tracker` and its fakes stay as they were."""

    def failed_job_logs(self, reference: str, head: str) -> list[JobLog]:
        """One `JobLog` per red job of `reference`'s pull request (at most four), read only
        when the CI report belongs to `head` (`rules.same_commit`); each is bounded in bytes
        and time. Never raises: a log that was not read says why in `cause`. The text is for one
        prompt and is never stored."""
        ...

    def flake_block(
        self, reference: str, head: str, jobs: Sequence[str]
    ) -> list[tuple[str, list[str]]] | CiUnreadable:
        """GH-464: per job of `jobs` (the names the stack's `ci:` declares) that the pull
        request's CI report holds, the lines of its whole log that start with `agentic-flakes: `
        once gh's columns and timestamp are stripped, in log order. Reads only when the report
        belongs to `head` (`rules.same_commit`); the log is read as its last
        `CI_FLAKE_LOG_BYTES`, and a cap hit is no failure. `CiUnreadable` when the report is
        not `head`'s, a read times out or fails, or a log cannot be read. Never raises. The
        lines are evidence from the head under test: `parse_flake_blocks` reads them."""
        ...

    def job_log_tail(self, job: str, link: str) -> JobLog:
        """The last bytes of the whole log of the one job `link` names (a hung job, which
        printed no failed step). Never raises: a log that was not read says why in `cause`,
        one of the existing values. No `same_commit` guard: the link comes from the record of
        the judged head, so `other_head` is never answered. A truncated read starts at a whole
        line and counts what it dropped in `truncated_bytes`. The text is for one prompt."""
        ...


class ExperimentFile(Protocol):
    """A product's experiment declaration as its owner wrote it (GH-470,
    `.agentic/experiment.yaml`): the raw parsed YAML, validated by `domain.experiment`."""

    def read(self) -> object | None:
        """The parsed YAML, or `None` when the product declares no experiment (no file),
        which is every product of today. Raises `ValueError`, in one line, when the file
        cannot be read or is not YAML."""
        ...


class SpecReader(Protocol):
    """A spec as a commit of the product repo holds it (GH-594), never as the worktree does."""

    def read(self, commit: str, path: str) -> str:
        """The text of `path` at `commit`. `path` is `docs/specs/<name>.md` and `commit` a full
        lowercase id. Raises `SpecUnreadable` for anything else, or for a file that is not a
        regular blob of at most `SPEC_MAX_BYTES` bytes of UTF-8."""
        ...


DesignDirectionCause = Literal["commit", "git", "too_large", "too_many_entries", "encoding"]


class DesignDirectionUnreadable(Exception):
    """A design direction that cannot be read: the cause and nothing else. The message is the
    cause alone, so no git output, path or id ever reaches a log through it."""

    def __init__(self, cause: DesignDirectionCause) -> None:
        super().__init__(cause)
        self.cause: DesignDirectionCause = cause


class DesignDirectionReader(Protocol):
    """The design direction as a commit of the product repo holds it, never as the worktree does."""

    def read(self, commit: str) -> tuple[str | None, tuple[str, ...]]:
        """The text of the direction at `commit` (None when the commit has none) and the
        regular files of the moodboard directory, relative to it. `commit` is a full id.
        Raises `DesignDirectionUnreadable` for a commit that is not one, for a text over its
        byte cap or not UTF-8, and for a moodboard over its entry cap or with a name that is
        not UTF-8."""
        ...


class DesignDirectionJudge(Protocol):
    """Whether the text of a design direction is ready: the decision is Knowledge's, this port
    only names it for Process, in Process's own types."""

    def judge(self, text: str | None, moodboard: tuple[str, ...]) -> DirectionVerdict:
        """The verdict on `text` (None when the commit has no direction file) given the regular
        files of the moodboard directory: `absent`, `incomplete` with the headings still
        unfilled, or `ready`. Never `unread`: that is the caller's, when it could not read."""
        ...

    def reference_keys(self, text: str | None, moodboard: tuple[str, ...]) -> frozenset[str]:
        """The keys of the entries of the direction's Referencias, given the same moodboard
        files; empty for no file. Two references that point at the same page have one key."""
        ...

    def key_of(self, ref: str, moodboard: tuple[str, ...]) -> str | None:
        """The key a bare reference (a URL or a moodboard path) would have as a Referencias
        entry, or None when it could not be one: more than one line, a note after it, or
        pointing at nothing readable."""
        ...

    def cited(self, text: str | None, line: str, tokens: Collection[str]) -> bool:
        """Whether `line` is something the owner wrote in the direction `text` (None when the
        commit has no direction file: no line to match) or one of the answer `tokens` the owner
        gave. Knowledge's one rule: Process never compares a cite to direction text itself."""
        ...


class SpecValidator(Protocol):
    """Whether a spec's text is a valid, approved contract for a slice (GH-594): the decision
    is Knowledge's, this port only names it for Process, in Process's own types."""

    def validate(
        self, text: str, path: str, commit: str, slice_id: str | None, owner_login: str | None
    ) -> SpecContract | SpecCause:
        """The contract of the slice `slice_id` of the spec in `text`, or the cause that stops
        it. Never raises on any text."""
        ...


class SpecUnreadable(Exception):
    """A spec that cannot be read: the reason and the cause, and nothing else. The message is
    the reason alone, so no git output, path or id ever reaches a log through it. Not a
    `GitError`: a refused spec is an answer, not a broken checkout."""

    def __init__(self, reason: SpecReadRefusal) -> None:
        super().__init__(reason)
        self.reason: SpecReadRefusal = reason
        self.cause: SpecReadCause = "spec_unreadable"


class CpuPlacement(Protocol):
    """Lowers the CPU priority of this process and of everything it starts (GH-1623)."""

    def lower(self) -> str | None:
        """`None` when placed, else the reason it was not, on one line. Never raises and
        never blocks without a bound."""
        ...


@dataclass(frozen=True)
class Presence:
    """The readings that say whether the owner is at the computer (GH-1614), named and
    typed as in `Readings`."""

    idle: timedelta | Unknown
    media_or_call: bool | Unknown
    microphone_in_use: bool | Unknown


class PresenceReader(Protocol):
    def read(self) -> Presence:
        """Each reading is a value or an `Unknown` with its reason, on its own. Never
        raises."""
        ...


def utc_now() -> str:
    """The instant, ISO-8601 UTC at millisecond precision: the default `Ports.now`, the one
    clock an application node stamps a `pause_log` `at` from. A test hands its own."""
    return datetime.now(UTC).isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class Ports:
    runner: RoleRunner
    documents: TaskDocuments
    knowledge: ProductKnowledge
    prompts: Prompts
    flags: FlagVocabulary
    inbox: Inbox
    workspace: Workspace
    tracker: Tracker
    stack: ProductStack
    commands: Commands
    sample_app: SampleApp
    reaper: ProcessReaper
    # The machine-wide scheduler of check suites (GH-361): the only way a gate gets cores.
    check_scheduler: CheckScheduler
    # The log every `gh` adapter of these ports counts into (GH-1223): the same object, so a
    # `caller` scope opened here is the one the adapters' `record` reads. No default: a
    # construction that forgets it would charge every read to `other`.
    gh_calls: GhCallLog
    # How a run gives way to the owner's own work (GH-1623). No default: a construction that
    # forgets it would leave a run at full priority without a word.
    cpu_placement: CpuPlacement
    # The manual and automatic run limits (GH-1636). No default: a construction that forgets
    # it could not tell a limit set by hand from none. Not `limits`, below.
    run_limits_store: RunLimitStore
    # Not a port: the run as a process, shared by every branch of a fan-out, with
    # nothing outside it to talk to (`limits.py`). It rides here because `Ports` is
    # what a use case receives.
    limits: RunLimits = field(default_factory=RunLimits)
    # QA Performance's node (GH-318, ADR-0060) measures through these two and a use case
    # cannot build them: `None` for a product no convened task runs on. A node that finds
    # none fails loudly instead of measuring with a stand-in.
    perf_runner: PerfRunner | None = None
    perf_lock: PerfLock | None = None
    # The machine's store of passing check results (ADR-0065). `None` stores and reuses
    # nothing, which is how every checkout ran before it existed.
    check_results: CheckResults | None = None
    # The GitHub Project board mirror (GH-375, ADR-0073) and its memory. `None` mirrors
    # nothing and makes no call, which is how every round ran before they existed.
    board: Board | None = None
    board_sent: BoardSent | None = None
    # Where a check or a role attempt's temporary files go, and how much room the volumes
    # have (GH-391, ADR-0069). `None` leaves everything on the inherited `TMPDIR`, which is
    # how every checkout ran before.
    scratch: Scratch | None = None
    free_space: FreeSpace | None = None
    # The logs of the red jobs of a pull request head, for the Landing Diagnoser (GH-449).
    # `None` reads none and makes no call, which is how every landing ran before it existed.
    ci_logs: CiLogs | None = None
    # The machine's load average, which classifies a `not_ready` (GH-451). `None` reads no load,
    # so no exit is ever excused by one: a red stays red.
    load_reader: LoadReader | None = None
    # The product's experiment declaration (GH-470). `None` declares none and reads nothing,
    # which is how every round ran before it existed.
    experiment: ExperimentFile | None = None
    # Reads a spec from the product repo at a commit (GH-594). `None` reads no spec, which is how
    # every round ran before it existed.
    spec_reader: SpecReader | None = None
    # Reads the design direction of the product at a commit. `None` reads none, which is how
    # every round ran before it existed.
    design_direction_reader: DesignDirectionReader | None = None
    # Judges the text the reader read (design direction gate). `None` judges nothing, which is
    # how every round ran before it existed; the gate needs both the reader and the judge.
    design_direction_judge: DesignDirectionJudge | None = None
    # Decides whether the text a `SpecReader` read is an approved spec (GH-594). `None` decides
    # nothing, which is how every round ran before it existed; both are needed to honour a spec.
    spec_validator: SpecValidator | None = None
    # The clock the nodes stamp `pause_log` and `Failure` instants from (GH-467): injected so a
    # test sets it, and passed to the domain as an argument, never read there.
    now: Callable[[], str] = utc_now
    # Files or comments the issue of a format refusal in the system's repo (GH-1011). `None`
    # files nothing, which is how every run went before it existed (dry-run, evaluation).
    format_filing: FormatFiler | None = None
    # What the release of a format hold reads (GH-1067). `None` releases nothing and makes no
    # call, which is how every run went before it existed (dry-run, evaluation).
    format_fixes: FormatFixReads | None = None
    # The email notifier (GH-1056): what sends, what it remembers and what it reads. `None` for
    # all three, which is how every run goes until a later part wires them (dry-run, evaluation).
    notifier: Notifier | None = None
    notified: Notified | None = None
    # The poller's issue-read cache (GH-1239). `None` reads every issue live, which no
    # composition changes yet.
    issue_cache: IssueReadCache | None = None
    activity: Activity | None = None
    # The product's master health (landing trust). `None` stores and reads none, which is how
    # every run goes until a later part reads it.
    master_health: MasterHealthStore | None = None
    # The logs of the watched branch's red jobs, for the master-red flake cover (landing trust 5c).
    # `None` covers nothing: every new red opens its issue, as before the cover existed.
    master_ci_logs: CiLogs | None = None
    # The digest hour and the kinds to mail, as configured (GH-1057). `None` with the notifier.
    notify_settings: NotifySettings | None = None
    # Where the notifier's links point (GH-1205). `None` with the notifier.
    origin: RepoOrigin | None = None
    # The paths a checkout has pending against its HEAD. `None` reads none, which is how every
    # run went before it existed; nothing reads it yet.
    pending_paths: PendingPaths | None = None
    # The GitHub account's budget (GH-1085). `None` reads none, which is how every run went
    # before it existed; nothing acts on it yet.
    github_budget: GithubBudget | None = None
    # The view of the main tasks corpus (GH-1498). `None` offers none. The poll round, the CLI
    # and the merge verb's batch cover (GH-1481) read it. Where a caller replaces only
    # `documents` (`cli.py`, `langgraph/graph.py`, `schedule.py`) it keeps pointing at the main
    # corpus, so none of those readers may run on replaced ports.
    live: LiveTasks | None = None
    # The git reads of a landing batch (GH-1481). `None` covers no merge with a batch run, which
    # is how every merge went before it existed.
    batch_git: BatchGit | None = None


class Stage0Store(Protocol):
    """The state of stage0's rotation root (GH-632), one directory the rotator owns:

    - `<root>/.lock`: the lock `lock` takes, non-blocking;
    - `<root>/<sha40>`: a stage, a complete checkout, named by its 40 lowercase hex commit;
    - `<root>/<sha40>.partial`: a candidate being built, never a stage, never smoked in place
      of a stage: `promote` renames it to `<sha40>`;
    - `<root>/current`: a symlink to the current stage, changed only by `switch_current`;
    - `<root>/switch.json` `{previous, new, switched_at, expected}`: an INTENT record written just
      before `switch_current`. It is not proof that the switch happened: a reader confirms
      it against `current()`;
    - `<root>/rejected`: the shas a human or a policy refused;
    - `<root>/escalations.json`: the issue the rotation escalated to;
    - `<root>/unavailable.json` `{sha, count, cause}`: how many times in a row `sha` was
      unavailable, and why;
    - `<root>/.mirror` and `<root>/.mirror.clone`: the MasterWindow mirror, never a stage nor a
      candidate.

    Every state method of every part is declared here, so later parts never change the port.
    A port raises only for an infrastructure fault (a disk that cannot be written), never to
    say 'no': absence is a return value."""

    def lock(self) -> AbstractContextManager[bool]:
        """Takes `<root>/.lock` without blocking: yields True while held, False at once when
        another rotation holds it. Released when the context exits, whatever raised."""
        ...

    def clear_partials(self) -> None:
        """Removes every `<root>/*.partial`: what an interrupted run left behind."""
        ...

    def remove_partial(self, sha: str) -> None:
        """Removes `<root>/<sha>.partial` if it exists."""
        ...

    def stages(self) -> list[tuple[str, datetime]]:
        """Every directory of the root with its mtime, aware, as `prunable` expects."""
        ...

    def current(self) -> str | None:
        """The name `<root>/current` points at, or None when there is no link (bootstrap)."""
        ...

    def rejected(self) -> frozenset[str]:
        """The shas of `<root>/rejected`; empty when there is none."""
        ...

    def reject(self, sha: str) -> None:
        """Adds `sha` to `<root>/rejected`. The default failure policy never calls it."""
        ...

    def switch_record(self) -> SwitchRecord | None:
        """The `SwitchRecord` of `switch.json`, or None when absent. `expected` is empty when
        the file carries none or a malformed one. An intent: confirm it against `current()`
        before believing it."""
        ...

    def write_switch(
        self, previous: str | None, new: str, switched_at: datetime, expected: frozenset[str]
    ) -> None:
        """Writes `switch.json`, the intent of the switch `switch_current` is about to make,
        with the pollers `expected` to come back on `new` (stored as a sorted list)."""
        ...

    def unavailable_record(self) -> tuple[str, int, str] | None:
        """The `(sha, count, cause)` of `unavailable.json`, or None when absent."""
        ...

    def write_unavailable(self, sha: str, count: int, cause: str) -> None:
        """Writes `unavailable.json`."""
        ...

    def clear_unavailable(self) -> None:
        """Removes `unavailable.json` if it exists."""
        ...

    def escalation_issue(self) -> str | None:
        """The url in `escalations.json`, or None when the rotation never escalated."""
        ...

    def write_escalation_issue(self, url: str) -> None:
        """Writes `escalations.json`."""
        ...

    def copy_env(self, source: Path, dest: str) -> bytes:
        """Copies `<source>/.env` into the stage `<root>/<dest>` and returns the sha256 digest
        of the bytes copied, never printing or parsing them. A missing source `.env` removes
        any `.env` already in the destination, writes nothing and returns `sha256(b"")`."""
        ...

    def promote(self, sha: str) -> None:
        """Renames `<root>/<sha>.partial` to `<root>/<sha>`: the only way a stage gets its
        `<sha40>` name."""
        ...

    def switch_current(self, sha: str) -> None:
        """Points `<root>/current` at `<sha>` atomically: the only way `current` changes."""
        ...

    def remove(self, name: str) -> None:
        """Removes the stage directory `<root>/<name>`."""
        ...


class Heartbeats(Protocol):
    """What the pollers of one rotation root say about themselves: one file per key, written
    only by the adapter and read only by it. A key names ONE poller of ONE product
    (`<product>-<LOCK_KEY>`); no code builds a key from `poll.LOCK_KEY` alone, because two
    products share that lock key. A port never raises for what it reads: a file it cannot
    trust is `Unreadable`."""

    def write(
        self,
        key: str,
        checkout: Path,
        at: datetime,
        phase: Literal["start", "end", "stop"],
        interval_s: float,
    ) -> None:
        """Replaces the heartbeat of `key` whole. Raises ValueError, writing nothing, for a key
        that is not a slug, a relative `checkout`, a naive `at`, an unknown `phase` or an
        `interval_s` that is not a finite number in (0, 86400]."""
        ...

    def read_all(self) -> Mapping[str, Heartbeat | Unreadable]:
        """Every heartbeat by key; a `stop` beat and anything unreadable is `Unreadable`, so a
        clean stop drops that poller from `expected_pollers`. Empty when there are none."""
        ...


class Stage0Users(Protocol):
    """Which stages something is running from (a poller's checkout, an open process)."""

    def users(self) -> frozenset[str] | Unreadable:
        """The stage names in use; `Unreadable` when it could not be read."""
        ...


class CommitCiReader(Protocol):
    """The CI of one commit, read by its sha (GH-632, part 2c): what `MasterWindow` takes for
    each commit of the window. Another task (#704) implements it."""

    def read(self, oid: str) -> CiReport | CiUnreadable:
        """The CI of the commit `oid`. Never raises: a read that failed or timed out is
        `CiUnreadable`."""
        ...


class MasterWindow(Protocol):
    """The first-parent history of origin/master as the rotation reads it."""

    def entries(self, current: str | None) -> list[WindowEntry] | Unreadable:
        """At most 10 entries, newest first, each with its CI state and whether it strictly
        descends from `current`; `Unreadable` when the history could not be read."""
        ...


class Stage0Candidate(Protocol):
    """Builds and smokes a candidate stage."""

    def prepare(self, sha: str) -> Prepared | Unavailable:
        """Builds `<root>/<sha40>.partial`, `sha` possibly an abbreviated pin; the `Prepared`
        carries the 40-hex sha it resolved."""
        ...

    def smoke(self, stage: str) -> Green | Red | Unavailable:
        """Smokes the stage directory named `stage` (`<sha40>.partial` for a candidate). The
        installed products it runs `poll` for are a fixed tuple the adapter got when it was
        built, read once per rotation, so the candidate, rerun and control smokes all use the
        same list."""
        ...

    def settle(self, sha: str) -> Green | Unavailable:
        """Rebuilds the venv of the stage `<sha40>` where it now lives, after `promote`, and
        runs it: a venv carries absolute paths, so the one built in `<sha40>.partial` is not
        the one that works at `<sha40>`."""
        ...


class InstalledProducts(Protocol):
    """The product directories the smoke runs `poll --dry-run --once` for. Its consumer is the
    composition root, not `application`: `stage0_rotation` reads it once per rotation and hands
    the tuple to the candidate."""

    def read(self) -> tuple[Path, ...] | Unreadable:
        """The product directories, empty when there are none; `Unreadable` when they could
        not be read, which keeps the rotation."""
        ...


class Stage0Escalation(Protocol):
    """Escalates what a rotation cannot settle alone (a stage that stays unavailable)."""

    def run(self) -> None:
        """Never raises."""
        ...


class FailurePolicy(Protocol):
    """What a rotation does when a candidate fails: a strategy `rotate` takes as a parameter,
    so how failures are handled changes without editing `rotate`."""

    def prepare_failed(self, sha: str, outcome: Unavailable) -> Stop:
        """The candidate for `sha` could not be prepared."""
        ...

    def smoke_failed(self, sha: str, stage: str, outcome: Red | Unavailable) -> Proceed | Stop:
        """The smoke of `stage` was red or unavailable. `Proceed` carries a `Green` smoke
        that justifies adopting anyway."""
        ...

    def succeeded(self, sha: str) -> None:
        """`sha` is current and healthy. Idempotent: it is called again by every run that
        finds the rotation up to date."""
        ...


class GithubBudget(Protocol):
    """The GitHub account's budget as this process sees it."""

    def current(self) -> Budget:
        """The budget, reading `gh api rate_limit` at most once a minute per account."""
        ...

    def stored(self) -> Budget:
        """What the store holds and nothing else: no claim, no put, no `gh` call; `UNKNOWN`
        when nothing is stored."""
        ...


class MasterHealthStore(Protocol):
    """What was last read of a product's master CI (landing trust), one record per product.
    Writers may be concurrent, so each `save` replaces the whole record; which of two reads
    wins is the caller's rule, not the store's."""

    def load(self) -> MasterHealth | None:
        """The stored health; `None` when it is missing, unreadable or rejected by the
        domain parser."""
        ...

    def save(self, health: MasterHealth) -> None:
        """Writes `health` whole and atomically."""
        ...


@dataclass(frozen=True)
class StoredLimits:
    """One read of the run limit store: what it holds and a note per damaged file."""

    manual: ManualLimit | None = None
    automatic: AutomaticLimit | None = None
    notes: tuple[str, ...] = ()


class RunLimitStore(Protocol):
    """The manual and automatic run limits of this machine. Nothing writes the automatic
    one through this port yet."""

    def read(self) -> StoredLimits:
        """Never raises because of what is stored and never changes it."""
        ...

    def set_manual(self, limit: ManualLimit) -> None:
        """Writes `limit` whole and atomically; a failed write raises."""
        ...

    def clear_manual(self) -> None:
        """Removes the manual value, absent or not; a failed removal raises."""
        ...


class BudgetStore(Protocol):
    """The GitHub account's budget, shared by every process of this machine. Keyed by the
    account key (`github.com-` and 16 hex), never by the token. Nothing raises past it but a
    `ValueError` for a key of another shape: whatever cannot be read or written is unknown."""

    def load(self, key: str) -> Budget | None:
        """The stored budget; `None` when the file is missing, torn, foreign or of another
        version, or the store is disabled."""
        ...

    def claim(self, key: str, now: datetime) -> datetime | None:
        """Under the lock: `None` when the stored `read_at` is under `BUDGET_TTL` old.
        Otherwise it writes `read_at=now` (whole seconds), keeps the stored resources and
        `fetched_at`, and returns that instant: the caller may read `rate_limit` once."""
        ...

    def put(self, key: str, claim: datetime, budget: Budget) -> None:
        """Under the lock, re-reads the file and drops the write when the stored `read_at`
        is later than `claim` (a later claim already took the read). Otherwise writes
        `read_at=claim`, `fetched_at` and the resources."""
        ...

    def observe(self, key: str, budget: Budget) -> None:
        """Merge the budget one response's headers state into the stored one. Never blocks
        (one non-blocking lock attempt), creates no directory and no file, writes only when
        the stored value would change and never touches `read_at`."""
        ...
