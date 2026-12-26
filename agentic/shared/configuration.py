"""Runtime configuration. Imports nothing from the project (README.md, 14).

Precedence: environment variable `AGENTIC_<FIELD>` > overrides > default. The
overrides are whatever the entry point carries: the graph's `config["configurable"]`,
nothing for the CLI. Every node reads it at the start of its run.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

ENV_PREFIX = "AGENTIC_"
# The legacy, shared checkpointer file, relative to the product root, outside version
# control (README.md, 8; ADR-0003). A task with rows already there keeps using it until
# it is restarted; every other task gets its own file under `STATE_DIR` (ADR-0003,
# addendum 2026-10-04).
STATE_FILE = Path(".agentic/state.sqlite")
# One checkpoint store per task, relative to the product root, outside version control:
# `STATE_DIR / f"{task_id}.sqlite"` (`state_file_for`). Concurrent runs on one product
# never contend for the same file (ADR-0003, addendum 2026-10-04).
STATE_DIR = Path(".agentic/state")
# Where every invocation's log lives, relative to the product root, outside version
# control: one file per invocation under this, named `<task>-<UTC timestamp>.log`
# (README.md, 14; issue #33).
LOGS_DIR = Path(".agentic/logs")

_BOARD_PROJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[1-9][0-9]*")
RoleKind = Literal["actor", "verifier"]
# The review-arm switch's values (issue #28, GH-473): `full` is today's path.
ReviewMode = Literal["full", "light", "single"]
# What `max_parallel_subtasks` resolves to when unset, before the role-slot cap (GH-364).
DEFAULT_PARALLEL_SUBTASKS = 4


class MissingProductDir(ValueError):
    pass


class Configuration(BaseModel):
    # Actors make most of the calls; verifiers need a model the actor did not
    # have, which is the cheapest asymmetry to build and measure (README.md, 10).
    actor_model: str = "claude-sonnet-5-5"
    verifier_model: str = "claude-opus-5-5"
    # Per-role override, keyed by role slug. Wins over the kind mapping.
    model_overrides: dict[str, str] = Field(default_factory=dict)
    max_changes_requested_per_pair: int = Field(default=2, ge=0)
    role_retries: int = Field(default=1, ge=0)
    # Money cap of one attempt of any role (README.md, 4): a safety net against a
    # runaway role, well above what a subtask costs (3-4 USD in GH-12), not a work
    # budget. Every role gets it, not only the ones that execute: a review with
    # sub-agents spent 10 USD a pass in GH-12 without running a thing (ADR-0004,
    # second addendum). Exceeding it is a role failure, not a return: the return limit
    # measures quality, not money.
    max_budget_usd: float = Field(default=10.0, gt=0)
    # What one attempt of the reflector may cost (ADR-0043): it reads a closed task's
    # returns and proposes lessons, nothing that needs the 10 above. `reflect` also stops
    # at `reflect_max_tasks_per_run` tasks per invocation, so the most one run spends is
    # that many tasks times two attempts times this.
    reflect_max_budget_usd: float = Field(default=1.0, gt=0)
    # How many closed tasks one `agentic reflect` invocation reflects on (ADR-0043); the
    # rest wait for the next run, so one invocation never costs more than this times two
    # attempts times the cap above.
    reflect_max_tasks_per_run: int = Field(default=5, ge=1)
    # Money cap of the whole run, checked before every attempt of any role: reached,
    # the task escalates and pauses instead of spending more (ADR-0004, third addendum).
    # `task_max_budget_usd` is the flat task cap, the same for any plan size (ADR-0004,
    # 2026-10-05 addendum). Parallel branches see the total at the fan-out, so the
    # overrun is bounded by the attempt cap.
    task_max_budget_usd: float = Field(default=250.0, gt=0)
    # The cap the human sets for one run, `agentic resume --task-budget`: it raises the
    # cap in force above the flat ceiling, never lowers it.
    task_budget_usd: float | None = Field(default=None, gt=0)
    # The model of every sub-agent a role spawns through the Agent tool, the two of
    # the `code-review` skill among them. They read and summarise for a parent that
    # keeps its own model; on the parent's model they cost 5-10 USD a review
    # (ADR-0013, addendum). Forced: an agent type whose definition names a model
    # (`Explore` inherits the parent's) would otherwise ignore it (issue #19).
    subagent_model: str = "claude-sonnet-5-5"
    # How long one product check may run inside the presubmit before it counts as
    # failed (issue #22). The presubmit's hook waits for all of them.
    check_timeout_s: float = Field(default=600.0, gt=0)
    # How long `full_checks` waits for a ci: product's GitHub CI to show any run on the pushed
    # head before it publishes the ref once more, and again before it escalates (GH-462). A
    # declared value, not a measured one: a few minutes covers GitHub's usual queueing. Always
    # strictly below `check_timeout_s`, the bound of a run that did start.
    ci_start_grace_s: float = Field(default=180.0, gt=0)
    # The ceiling of any wall a product declares for a check or a verification (`stack.yaml`,
    # ADR-0065 addendum, GH-451): the system's, set by the owner in `.env`. A declared figure
    # above it is refused at preflight and never clipped; never below `check_timeout_s`, the
    # wall a check has when its product declares none.
    verification_wall_max_s: float = Field(default=3600.0, gt=0)
    # How long a role attempt may go with no sign of life before the watchdog kills it
    # and fails it as a stall (GH-299, ADR-0057): above the longest legitimate silence,
    # which the in-flight hook counter and the pending-tool rule cover on their own, so
    # no cross-check against `check_timeout_s`. The floor is `domain.stall.STALL_FLOOR_S`
    # (600), written out because `shared` imports nothing of the project.
    stall_timeout_s: float = Field(default=1800.0, ge=600.0)
    # Roles that may run at once across the whole process (ADR-0004, fifth addendum).
    # With the review inside each branch of the fan-out, a wave of four subtasks puts
    # four Developers and four reviewers in flight, each reviewer with its own
    # sub-agents. A 429 arrives as a role failure and two of those escalate the task,
    # which is dearer than waiting for a slot.
    max_concurrent_roles: int = Field(default=4, ge=1)
    # Subtasks one task runs at once (GH-364). Unset resolves to `min(4, max_concurrent_roles)`
    # (`parallel_subtasks`): 4 is the default until the machine-wide scheduler (#361) makes a
    # higher value safe. Only an explicit value above `max_concurrent_roles` is rejected, so
    # no environment that was valid before this field is refused, and one role per subtask
    # in flight means a review never waits for a slot behind a new Developer.
    max_parallel_subtasks: int | None = Field(default=None, ge=1)
    # Conflict lanes the poller may open at once beside the head (GH-1303): a delivered pull
    # request that conflicts with master resolves it on its own. Unset: as many as there are free
    # slots; 0: off. Nothing reads it until the poller is wired.
    max_conflict_lanes: int | None = Field(default=None, ge=0)
    # When a flaky test opens a tracker issue (GH-464): at least this many distinct tasks must
    # have recorded it within the last `flake_issue_days` days. Below it a flake is only a
    # record. Declared values, not measured ones.
    flake_issue_tasks: int = Field(default=3, ge=1)
    flake_issue_days: int = Field(default=14, ge=1)
    # Rounds an interview may take before the interviewer closes with what it has
    # (ADR-0014).
    interview_max_rounds: int = Field(default=4, ge=1)
    # Whether a request that carries `## Decided` runs its interviews in one round
    # (`rules.entering`, ADR-0014 addendum of 2026-10-06). A switch for the human's
    # counterfactual, read in one place only (`cli._run`), and deliberately not an arm:
    # it is absent from `EXPERIMENT_KEYS` and `experiment_snapshot`.
    decided_cap: bool = True
    # Closed tasks PjM watches before judging a process change (README.md, 4).
    evaluation_window: int = Field(default=10, ge=1)
    # Stream each role's generation to stderr (`agentic run --verbose`).
    verbose: bool = False
    # Identity of every commit made in the product, the adapter's and the roles' that
    # execute (ADR-0011, addendum). The system's own, so a machine without `git config
    # user.*` still commits and the author says who did it.
    git_author_name: str = "agentic-system"
    git_author_email: str = "agentic-system@users.noreply.github.com"
    # Root of the product repo, the product context (README.md, 8). Required: the
    # system never writes inside its own repo (ADR-0002), so there is no sane default.
    product_dir: Path
    # Where this invocation streams a role's generation (README.md, 14). `None` outside
    # the CLI door -- `langgraph dev` never passes `configurable`, so no file is opened
    # (issue #33). Coerced from the `str` the CLI puts in `configurable`, the same way
    # `product_dir` is coerced from a plain string today.
    log_file: Path | None = None
    # The review-arm switch (issue #28): `full` is today's path. The review-arm
    # subtask is what picks a role and a model off it; this subtask only declares
    # the field and reads it back into `experiment_snapshot` below for the record.
    # Both new fields reproduce today's path at their default; no module but the two
    # arms and `experiment_snapshot` reads either one.
    review_mode: ReviewMode = "full"
    # The `single` arm's shadow (GH-473): how long the integration's review node waits for
    # the shadow reviews after the single review returns (seconds), and how many shadows run
    # at once, bounded further by `rules.shadow_slots`. Neither is an arm switch, so neither
    # enters `experiment_snapshot` nor a prompt hash; no validator relates `shadow_parallel`
    # to `max_concurrent_roles`.
    shadow_grace_s: int = Field(default=180, ge=0)
    shadow_parallel: int = Field(default=2, ge=1)
    # The ephemeral-arm switch (issue #28): whether the solution stage's interview is
    # skipped. `False` is today's path; the ephemeral-arm subtask is the only other
    # reader.
    skip_ephemeral: bool = False
    # The plan-shape arm (GH-471): `free` is today's path, the Tech Lead plans as many
    # subtasks as the work needs; `single` makes the plan exactly one subtask, with no
    # integration (`schemas.plan_check_for`, `rules.plan_shape_text`). Omitted from
    # `experiment_snapshot` and from `metrics.arm_label` at `free`.
    plan_shape: Literal["free", "single"] = "free"
    # The plan-review arm switch (GH-472): `interview` is today's path, the ephemeral Tech
    # Lead interviewing the Tech Lead. `critic` plans cold and has one adversarial critic
    # review the draft, the full interview staying only for tasks sized at or above
    # `plan_interview_min_usd`. Read only through `ARM_SWITCHES`, `Configuration` and
    # `process.domain.plan_route`. It cannot be combined with `skip_ephemeral`.
    plan_review: Literal["interview", "critic"] = "interview"
    # Estimated cost, in USD, from which a task gets the full interview even under
    # `plan_review=critic`. 55.0 is the p75 of the 95 `estimate.cost_usd` values in the
    # history: calibrated on the plan's estimate, not on the pre-estimate's own scale.
    plan_interview_min_usd: float = Field(default=55.0, gt=0)
    # Runs alive at once across every product on this machine (GH-137, the poller's
    # first piece): the human's own call is one at a time, default **1** -- two in
    # parallel already hit the account's own session limit (one 429 for the whole
    # account, never per product) and clashed merging. It is the last fallback of the
    # effective run limit (GH-1637): a manual value of `<run_registry_dir>/limit` that has not
    # ended, else a fresh automatic one, else this. The poller counts the live entries under
    # `run_registry_dir` that can spend a model session (role runs and model-spending land
    # children) against that limit before it launches a role run, plus one reserved slot that
    # only a land step for a delivered task may use (`rules.LAND_HEADROOM`, ADR-0045); a
    # merge or checks-only land child runs no model and takes no slot (GH-263, ADR-0045
    # addendum). The evaluation launcher does not obey the effective limit yet: it compares
    # against this setting until #1641.
    max_concurrent_runs: int = Field(default=1, ge=1)
    # Spend-paced concurrency (GH-177): off by default, so the poller behaves exactly as
    # before. When on, a launch beyond the first live run goes out only while the
    # machine's trailing 5 h spend is under `spend_pace_usd_per_h`; the effective run limit
    # stays the hard ceiling. The pace is read only when `spend_pacing` is true, and 35
    # is a starting value taken from one 41 h sample (ADR-0039), not a measured one.
    spend_pacing: bool = False
    spend_pace_usd_per_h: float = Field(default=35.0, gt=0)
    # Where `run`/`resume` register the pid, host, product and task of a live
    # invocation and its kind, and the poller counts those that can spend a model against
    # the effective run limit (GH-137, GH-263).
    # Outside every product, one per machine: `$XDG_STATE_HOME/agentic/runs`, or
    # `~/.local/state/agentic/runs` when that variable is unset, the same fallback the
    # XDG base-directory spec gives. A plain field, not a property reading the
    # environment straight: the override precedence above (`AGENTIC_RUN_REGISTRY_DIR`)
    # is what lets a test redirect it, the same way every other field already does, so
    # no test ever writes to the real registry.
    run_registry_dir: Path = Field(default_factory=lambda: _default_run_registry_dir())
    # `agentic perf` (GH-318, ADR-0059). One command (`seed` or `measure`) is killed with
    # its process group after `perf_timeout_s`, and the whole invocation after
    # `perf_node_timeout_s`: what remains of it caps each command. The machine-wide lock is
    # waited for at most `perf_lock_wait_s` (0 never waits) before every scenario is
    # `inconclusive/busy`.
    perf_timeout_s: float = Field(default=1800, gt=0)
    perf_node_timeout_s: float = Field(default=3600, gt=0)
    perf_lock_wait_s: float = Field(default=1800, ge=0)
    # The widest (p90 - p10) / median a metric may show and still be judged. UNCALIBRATED:
    # 0.25 is a first guess until the human's run over the old apostrophe commit settles it
    # (ADR-0059); with five runs it is a range, not a percentile band.
    perf_spread_max: float = Field(default=0.25, gt=0)
    # The machine-wide lock two measurements take so they never share a CPU: outside every
    # product, built like `run_registry_dir`.
    perf_lock_path: Path = Field(default_factory=lambda: _default_perf_lock_path())
    # The machine-wide scheduler of check suites (GH-361, ADR-0070). `check_cores` is what
    # the scheduler may book across every product at once: the cores this process may run
    # on, lowered to leave room for what it does not see (role sessions, lint, types).
    # A quarter of it is a reserve only `integration` and `land` gates may use. A gate gets
    # at most `check_share_max` cores (`cores - reserve` when unset) and a `subtask` gate at
    # most `check_share_max_subtask` (half of that when unset), never less than
    # `check_share_min`. One waits at most `check_wait_max_s` for a share before it takes the
    # minimum, marked overdue. The ledger lives outside every product, built like
    # `run_registry_dir`.
    check_cores: int = Field(default_factory=lambda: _default_check_cores(), ge=1)
    check_share_min: int = Field(default=2, ge=1)
    check_share_max: int | None = Field(default=None, ge=1)
    check_share_max_subtask: int | None = Field(default=None, ge=1)
    check_wait_max_s: float = Field(default=1800, ge=0)
    check_ledger_dir: Path = Field(default_factory=lambda: _default_check_ledger_dir())
    # The machine's store of passing check results (ADR-0065): outside every checkout and
    # shared by every product, built like `run_registry_dir`.
    check_results_dir: Path = Field(default_factory=lambda: _default_check_results_dir())
    # The GitHub Project the poller mirrors each issue's stage to (GH-375, ADR-0073), as
    # `<owner>/<number>`. `None` mirrors nothing and makes no call.
    board_project: str | None = None
    # The login of the owner whose `Owner's rule:` comments may be written into a decisions
    # file (GH-431). Empty means no owner is configured and nothing is written.
    owner_login: str = ""

    @field_validator("board_project")
    @classmethod
    def _board_project_shape(cls, value: str | None) -> str | None:
        if value is not None and _BOARD_PROJECT.fullmatch(value) is None:
            raise ValueError(f"board_project must be <owner>/<number>, got {value!r}")
        return value

    @property
    def board_owner_and_number(self) -> tuple[str, int] | None:
        """`board_project` split into the owner login and the project number."""
        if self.board_project is None:
            return None
        owner, _, number = self.board_project.partition("/")
        return owner, int(number)

    # Where every run's scratch directories live, one partition per product (GH-397): on the
    # disk, outside every repository, built like `check_results_dir` but from the cache
    # home, since it is regenerable.
    scratch_dir: Path = Field(default_factory=lambda: _default_scratch_dir())
    # Where the per-product stores of GitHub REST responses live (GH-1071): under the cache
    # home, since every entry is regenerable by asking GitHub again. The adapter receives
    # this resolved root and never reads the environment itself.
    github_cache_dir: Path = Field(default_factory=lambda: _default_github_cache_dir())
    # Where the heal of a product checkout (GH-1295) keeps the empty git objects it moves
    # aside, one partition per product. Under the data home, not the cache: nothing here is
    # regenerable. It must lie outside every repository; the heal refuses one that does not.
    quarantine_dir: Path = Field(default_factory=lambda: _default_quarantine_dir())
    # The free space, in MB, under which a volume holding scratch (the product's disk, or
    # `/tmp`) counts as full (GH-391, ADR-0069): the poller starts nothing below it.
    # Declared, not measured: a few parallel runs' worth of build and test scratch.
    scratch_floor_mb: int = Field(default=2048, ge=0)
    # Where GitHub write turns are serialized: one file per machine under this directory. Every
    # writer (the systemd poller, the shell `run`/`resume`, the merge and land children) must
    # resolve the same cache root, `$XDG_CACHE_HOME` or `~/.cache`, or the spacing between
    # writes splits across two files.
    github_dir: Path = Field(default_factory=lambda: _default_github_dir())
    # Where the GitHub account's request budget is kept, one file per account (GH-1071): a
    # per-user cache, regenerable like scratch.
    github_budget_dir: Path = Field(default_factory=lambda: _default_github_budget_dir())

    @model_validator(mode="after")
    def _ceiling_covers_the_check_timeout(self) -> Configuration:
        if self.verification_wall_max_s < self.check_timeout_s:
            raise ValueError(
                f"verification_wall_max_s ({self.verification_wall_max_s:g}) is below "
                f"check_timeout_s ({self.check_timeout_s:g}): a check with no declared wall "
                "would already be over the ceiling"
            )
        return self

    @model_validator(mode="after")
    def _ci_grace_below_the_check_timeout(self) -> Configuration:
        if self.ci_start_grace_s >= self.check_timeout_s:
            raise ValueError(
                f"ci_start_grace_s ({self.ci_start_grace_s:g}) is not below "
                f"check_timeout_s ({self.check_timeout_s:g}): a CI that never starts would be "
                "waited for as long as one that did"
            )
        return self

    @model_validator(mode="after")
    def _critic_needs_the_draft_to_be_cold_not_skipped(self) -> Configuration:
        if self.plan_review == "critic" and self.skip_ephemeral:
            raise ValueError(
                "plan_review=critic cannot be combined with skip_ephemeral: "
                "skip_ephemeral already plans cold with no review"
            )
        return self

    @model_validator(mode="after")
    def _parallel_within_role_slots(self) -> Configuration:
        if (
            self.max_parallel_subtasks is not None
            and self.max_parallel_subtasks > self.max_concurrent_roles
        ):
            raise ValueError(
                f"max_parallel_subtasks ({self.max_parallel_subtasks}) exceeds "
                f"max_concurrent_roles ({self.max_concurrent_roles}): a review would wait "
                "for a slot behind a new Developer"
            )
        return self

    @property
    def parallel_subtasks(self) -> int:
        """Subtasks one task runs at once: the explicit setting, or `min(4, roles)`."""
        if self.max_parallel_subtasks is not None:
            return self.max_parallel_subtasks
        return min(DEFAULT_PARALLEL_SUBTASKS, self.max_concurrent_roles)

    @classmethod
    def from_sources(
        cls, overrides: Mapping[str, Any] | None, env: Mapping[str, str]
    ) -> Configuration:
        overrides = overrides or {}
        values: dict[str, Any] = {}
        for name, field in cls.model_fields.items():
            raw = env.get(ENV_PREFIX + name.upper())
            if raw:  # an empty variable is unset, not Path(".")
                values[name] = _from_env(raw, field.annotation)
            elif name in overrides:
                values[name] = overrides[name]
        if "product_dir" not in values:
            raise MissingProductDir(
                "product_dir is required: set AGENTIC_PRODUCT_DIR or pass "
                "config['configurable']['product_dir'] pointing at the product repo"
            )
        return cls(**values)

    def model_for(self, slug: str, kind: RoleKind) -> str:
        if slug in self.model_overrides:
            return self.model_overrides[slug]
        return self.actor_model if kind == "actor" else self.verifier_model

    @property
    def scratch_floor_bytes(self) -> int:
        return self.scratch_floor_mb * 1024 * 1024

    @property
    def agentic_dir(self) -> Path:
        return self.product_dir / ".agentic"

    @property
    def git_identity(self) -> dict[str, str]:
        """The identity as environment, the one form every `git` honours and that beats
        any `user.*` in a config: for the adapter's own commands and for the process
        of a role that commits."""
        return {
            "GIT_AUTHOR_NAME": self.git_author_name,
            "GIT_AUTHOR_EMAIL": self.git_author_email,
            "GIT_COMMITTER_NAME": self.git_author_name,
            "GIT_COMMITTER_EMAIL": self.git_author_email,
        }

    @property
    def role_env(self) -> dict[str, str]:
        """What every role's process gets on top of the inherited environment: the git
        identity and the sub-agent model, which Claude Code reads from
        `CLAUDE_CODE_SUBAGENT_MODEL` for every Agent tool call, skills included. Alone,
        the variable is a default: an agent type that names its model in its definition
        or a call that passes `model` wins over it, and that is how 5 of 10 review passes
        ran `Explore` on Opus (issue #19). `CLAUDE_CODE_SUBAGENT_MODEL_FORCE` drops both
        overrides, so the variable decides for every sub-agent."""
        return {
            **self.git_identity,
            "CLAUDE_CODE_SUBAGENT_MODEL": self.subagent_model,
            "CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "1",
        }


# The `Configuration` switches an experiment arm may set, in the order every writer
# uses: the single source (GH-470). `EXPERIMENT_KEYS`, `experiment_snapshot`, the
# experiment validator (`process.domain.experiment`) and `metrics.ARM_KEYS`/`arm_label`
# all derive from it; a new switch is appended, so the old keys keep their places.
# `reviewer_model` is not one: free text, not an enum (ADR-0030).
ARM_SWITCHES = ("review_mode", "skip_ephemeral", "plan_review", "plan_shape")

# The keys `experiment_snapshot` writes, in the order every writer uses
# (`document.render`'s frontmatter, `evaluation.baseline_id`'s digest): the switches
# above, plus the model resolved for whichever reviewer actually ran. The last switch
# (`plan_shape`, GH-471) is the one written only when it moved off its default, so it
# comes after `reviewer_model` and a document of the older arms is unchanged.
EXPERIMENT_KEYS = (*ARM_SWITCHES[:-1], "reviewer_model", ARM_SWITCHES[-1])


# The `plan_shape` of every path that runs no plan-shape arm, read off the field so the
# modules that compare against it (`cost_history`, `schemas`, `rules`) share one source.
DEFAULT_PLAN_SHAPE = str(Configuration.model_fields["plan_shape"].default)


def arm_input(cfg: Configuration) -> dict[str, str]:
    """Every `ARM_SWITCHES` key mapped to its value as a string (`str(bool)` for a flag),
    the input of `metrics.arm_label` and the shape `experiment_snapshot` reads. The one
    place a caller builds it, so a new switch cannot be left out of a label."""
    return {key: str(getattr(cfg, key)) for key in ARM_SWITCHES}


def with_review_mode(cfg: Configuration, mode: ReviewMode) -> Configuration:
    """`cfg` as a review that resolved `mode` ran it, for the record of what ran. Here because
    only this module names a switch."""
    return cfg.model_copy(update={"review_mode": mode})


def experiment_snapshot(cfg: Configuration, reviewer_model: str) -> dict[str, str]:
    """The `experiment` state/frontmatter value (`TaskState.experiment`,
    `document.render`): `{}` when every `ARM_SWITCHES` switch is at its default, so a
    document produced on the default path stays byte-identical to one written before
    this task (the plan's omit-at-default pattern). Otherwise `review_mode`,
    `skip_ephemeral`, `plan_review` and `reviewer_model`, verbatim and in that order --
    `reviewer_model` travels even when it happens to equal the default model, so an operator
    who sets
    `AGENTIC_REVIEW_MODE=light` without a matching `model_overrides` entry can be
    caught reading this key after the run, never prevented (out of this subtask's
    scope; said in the pull request body) -- and `plan_shape` after them only when it
    is not `free` (GH-471), so a document of the older arms is unchanged."""
    defaults = Configuration.model_fields
    if all(getattr(cfg, key) == defaults[key].default for key in ARM_SWITCHES):
        return {}
    switches = arm_input(cfg)
    snapshot = {key: switches[key] for key in ARM_SWITCHES[:-1]}
    snapshot["reviewer_model"] = reviewer_model
    if cfg.plan_shape != defaults["plan_shape"].default:
        snapshot["plan_shape"] = cfg.plan_shape
    return snapshot


def state_file_for(task_id: str) -> Path:
    """`STATE_DIR / f"{task_id}.sqlite"`, relative to the product root like `STATE_FILE`
    (`composition.checkpointer`'s routing, ADR-0003 addendum 2026-10-04). `task_id`
    reaches here straight from the CLI (an issue number or a title's slug), so it is
    rejected rather than trusted: empty, or carrying `/`, `\\` or `..`, could otherwise
    name a file outside `STATE_DIR` or collide with another task's."""
    if not task_id or "/" in task_id or "\\" in task_id or ".." in task_id:
        raise ValueError(f"not a valid task id for a state file: {task_id!r}")
    return STATE_DIR / f"{task_id}.sqlite"


def _default_run_registry_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME")
    root = Path(base) if base else Path.home() / ".local" / "state"
    return root / "agentic" / "runs"


def _default_check_results_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME")
    root = Path(base) if base else Path.home() / ".local" / "state"
    return root / "agentic" / "check-results"


def _default_cache_root() -> Path:
    """`$XDG_CACHE_HOME` when set and not empty, else `~/.cache`: the one root every cache of
    the machine hangs from, so the writers that share a file under it resolve the same path."""
    base = os.environ.get("XDG_CACHE_HOME")
    return Path(base) if base else Path.home() / ".cache"


def _default_scratch_dir() -> Path:
    return _default_cache_root() / "agentic" / "scratch"


def _default_quarantine_dir() -> Path:
    """`$XDG_DATA_HOME/agentic/quarantine` when the variable is set and not empty, else
    `~/.local/share/agentic/quarantine`; read when the configuration is built."""
    base = os.environ.get("XDG_DATA_HOME")
    root = Path(base) if base else Path.home() / ".local" / "share"
    return root / "agentic" / "quarantine"


def _default_github_dir() -> Path:
    return _default_cache_root() / "agentic" / "github"


def _default_github_budget_dir() -> Path:
    return _default_cache_root() / "agentic" / "github" / "budget"


def _default_github_cache_dir() -> Path:
    return _default_cache_root() / "agentic" / "github"


def _default_perf_lock_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME")
    root = Path(base) if base else Path.home() / ".local" / "state"
    return root / "agentic" / "perf.lock"


def _default_check_ledger_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME")
    root = Path(base) if base else Path.home() / ".local" / "state"
    return root / "agentic" / "checks"


def _default_check_cores() -> int:
    """The cores this process may run on; `os.cpu_count` where the platform has no
    affinity call."""
    try:
        return max(1, len(os.sched_getaffinity(0)))
    except AttributeError:
        return os.cpu_count() or 1


def _from_env(raw: str, annotation: Any) -> Any:
    # Pydantic parses numbers and paths from strings; dicts need explicit JSON.
    if annotation is dict or getattr(annotation, "__origin__", None) is dict:
        return json.loads(raw)
    return raw
