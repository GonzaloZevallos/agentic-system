"""Where each role works (ADR-0011): the task's checkout for the definition, the
plan and the integration; a subtask's own checkout for its Developer, unless the
task has a single subtask, whose branch is then the task branch.

A checkout is not ready when git finishes with it. A worktree has no environment of its
own, and a tool that looks for one walks up until it finds the product's: a Developer's
`pytest` then imports the code of whatever checkout wrote that environment last, and a
`uv pip install -e .` inside a worktree repoints it for every sister branch at once
(issue #37). So the product's `setup` runs here, once, on the checkout that was just
made, before any role sees it. What the product declares is the product's business
(ADR-0016); a product that declares none is a product with nothing to prepare, and the
system says at startup that it cannot promise isolation (`preflight`)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import anyio

from agentic.shared.configuration import Configuration

from ..domain import instant, presubmit, rules, stacking
from ..domain.roles import Role
from ..domain.task import INTEGRATION, TaskState
from .ports import Checkout, CheckoutCorrupt, Ports, RunStopped
from .release import release_checkout


class SetupFailed(Exception):
    """The product's setup did not prepare a checkout the system just made. The step,
    the command and its output travel; `rules.setup_unprepared` turns them into the
    patch, because which role was about to start is the caller's to say."""

    def __init__(
        self,
        branch: str,
        step: str,
        command: str,
        output: str,
        common_dir: str | None = None,
        at: datetime | None = None,
    ):
        self.branch, self.step, self.command, self.output = branch, step, command, output
        # Only the objects failure (`objects_failure`) carries these: the repository and the
        # instant its escalation window starts at.
        self.common_dir, self.at = common_dir, at
        super().__init__(f"setup step {step!r} failed on {branch!r}")

    def patch(self, role: Role) -> TaskState:
        return rules.setup_unprepared(
            role,
            self.branch,
            self.step,
            self.command,
            self.output,
            common_dir=self.common_dir,
            at=self.at,
        )

    def escalation_patch(self) -> dict[str, Any]:
        """The escalation alone, no status and no role: what `land` writes on a task that is
        already delivered (GH-1296)."""
        return rules.setup_escalation(
            self.branch,
            self.step,
            self.command,
            self.output,
            common_dir=self.common_dir,
            at=self.at,
        )


OBJECTS_COMMAND = "git fsck --connectivity-only"


def objects_failure(branch: str, common_dir: str, tail: str, at: datetime) -> SetupFailed:
    """The one constructor of the objects `SetupFailed` (GH-1296): the step, the command and the
    `checkout: <common_dir>` first line of the output are spelled here and nowhere else, then the
    fsck tail. `at` starts the window `rules.objects_escalated` holds the heal back for."""
    return SetupFailed(
        branch,
        rules.OBJECTS_STEP,
        OBJECTS_COMMAND,
        f"checkout: {common_dir}\n{tail}",
        common_dir=common_dir,
        at=at,
    )


def _healed(state: TaskState, ports: Ports, branch: str) -> None:
    """The first call a checkout request makes on the workspace (GH-1296): heal the product
    checkout's empty git objects. `CheckoutCorrupt` is the escalation. Inside the window of an
    escalation already raised, a heal that could not look (`wait`, `unreachable`, `no_space`)
    raises it again, so a resume without a repair spends no role; any other answer goes on."""
    try:
        report = ports.workspace.heal_objects()
    except CheckoutCorrupt as error:
        now = instant.parse_instant(ports.now()) or datetime.now(UTC)
        raise objects_failure(branch, str(error.common_dir), error.fsck_tail, now) from error
    if report.outcome not in ("wait", "unreachable", "no_space"):
        return
    now = instant.parse_instant(ports.now()) or datetime.now(UTC)
    if rules.objects_escalated(state, now) and (paused := rules.objects_paused(state)):
        common_dir, at = paused
        raise objects_failure(branch, common_dir, f"objects still unhealed ({report.outcome})", at)


def task_base(state: TaskState, ports: Ports) -> str:
    """The commit the task started from: what its stack is read at, checks and setup
    alike, never the branch's own (ADR-0016, addendum). The product's HEAD when the
    branch carries no base, which only a branch the system did not create lacks."""
    return ports.workspace.base_of(rules.task_branch(state["id"])) or "HEAD"


def task_checkout(state: TaskState, cfg: Configuration, ports: Ports) -> Checkout:
    """The task's checkout. A task whose document carries a legible `stack_parent` and whose
    branch does not exist yet is started at the recorded head (GH-858): the sha is brought in
    here, outside git's lock, and handed to the workspace as an already-decided start. Only
    reads the record: it never writes the document nor returns a patch. Any other call is
    exactly as it always was. Raises `stacked_start.StackWait` for a head that cannot be had."""
    # Here and not at the top: `stacked_start` reads documents through `resume`, which imports this
    # module (through `spec_guard`), so a module-level import would be a cycle.
    from . import stacked_start

    _healed(state, ports, rules.task_branch(state["id"]))
    record = stacking.parse_stack_parent(state)
    if (
        isinstance(record, dict)
        and ports.workspace.branch_head(rules.task_branch(state["id"])) is None
    ):
        sha = stacked_start.branch_start(record, ports)
        return _prepared(ports.workspace.task_checkout(state["id"], lambda: sha), state, cfg, ports)
    return _prepared(ports.workspace.task_checkout(state["id"]), state, cfg, ports)


def subtask_checkout(
    state: TaskState, subtask_id: str, cfg: Configuration, ports: Ports
) -> Checkout:
    # The task's checkout first, always: a subtask branches off the task branch, so the
    # workspace makes that one on the way whether or not this call wanted it, and a
    # worktree nobody asked for is a worktree nobody prepares.
    task = task_checkout(state, cfg, ports)
    real = [sid for sid in state.get("subtasks", {}) if sid != INTEGRATION]
    if subtask_id == INTEGRATION or len(real) == 1:
        return task
    made = ports.workspace.subtask_checkout(state["id"], subtask_id)
    return _prepared(made, state, cfg, ports)


async def task_checkout_in_thread(state: TaskState, cfg: Configuration, ports: Ports) -> Checkout:
    """`task_checkout` for a node of the graph: making a checkout runs the product's setup,
    a command that can last minutes, and the event loop must stay free to hear a signal
    (GH-355). Nothing else differs."""
    return await anyio.to_thread.run_sync(task_checkout, state, cfg, ports)


async def subtask_checkout_in_thread(
    state: TaskState, subtask_id: str, cfg: Configuration, ports: Ports
) -> Checkout:
    """`subtask_checkout` off the event loop, for the same reason."""
    return await anyio.to_thread.run_sync(subtask_checkout, state, subtask_id, cfg, ports)


def _prepared(checkout: Checkout, state: TaskState, cfg: Configuration, ports: Ports) -> Checkout:
    """The checkout with the product's setup run in it, when this call is the one that
    made it. Asking again gets the one that exists: a subtask that adds a dependency
    installs it in its own environment, and that is its own work, not the system's.

    A checkout whose setup failed is discarded, branch and commits untouched. Otherwise
    it would sit there half built and every later ask would report it as existing, so
    the resume the escalation asks for would run roles in the very environment the human
    was told to fix."""
    if not checkout.created:
        return checkout
    for step, command in ports.stack.setup(task_base(state, ports)).items():
        try:
            result = ports.commands.run(checkout.path, command, cfg.check_timeout_s)
        except RunStopped:
            # The run was told to stop mid-setup (GH-355): the checkout is as good as a
            # failed one, a half-built tree a later `created=False` would take for ready.
            # Not a `SetupFailed`: nothing escalates, the resume makes it again.
            release_checkout(ports, checkout.path)
            ports.workspace.discard(checkout.path)
            raise
        if not result.passed:
            release_checkout(ports, checkout.path)
            ports.workspace.discard(checkout.path)
            said = presubmit.said(result.output, result.timed_out, cfg.check_timeout_s)
            raise SetupFailed(checkout.branch, step, command, said)
    # Setup passed on this tree: the record a stored pass needs (ADR-0065).
    ports.workspace.record_setup_tree(checkout.path)
    return checkout


def detached_checkout(
    state: TaskState, name: str, sha: str, base: str, cfg: Configuration, ports: Ports
) -> Checkout:
    """A throwaway checkout `name`, detached at `sha`, with the product's setup run in it
    (GH-473, the shadow review): the same preparation a subtask's checkout gets, through the
    same helper, so a reviewer never reads a tree whose environment is another's. The caller
    removes it with `Workspace.remove_checkout`. Raises `SetupFailed` (already discarded) and
    `GitError` (no checkout was made)."""
    _healed(state, ports, rules.task_branch(state["id"]))
    path = ports.workspace.detached_checkout(name, sha)
    return _prepared(Checkout(name, path, base, created=True), state, cfg, ports)


async def detached_checkout_in_thread(
    state: TaskState, name: str, sha: str, base: str, cfg: Configuration, ports: Ports
) -> Checkout:
    """`detached_checkout` off the event loop, for the reason `subtask_checkout_in_thread` has."""
    return await anyio.to_thread.run_sync(detached_checkout, state, name, sha, base, cfg, ports)
