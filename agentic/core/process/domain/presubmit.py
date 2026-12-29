"""The presubmit (glossary: Puerta de entrega): what a Developer's delivery must be
before it counts, checked by the system when the model hands it back, not after.

A delivery is committed code on a clean tree whose product checks pass (`core.knowledge`
declares them). The presubmit refuses at most `REFUSALS` times per Developer run, its retry
included, plus one more when the product declares `failed_ids` and the failure is moving
(`refusal_allowed`): the reason goes
back to the model inside its turn, which is cheaper than a role failure or a review
that returns it. Past that it lets the delivery through, and what the checks said is in
the Developer's section, written by the system, for the reviewer to read. The commit and
the clean tree are still checked after the run, as a role failure (`develop`)."""

from __future__ import annotations

import posixpath
import re
import shlex
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Literal, NotRequired, TypedDict

Mode = Literal["affected-only", "full"]

REFUSALS = 2
# The most refusals one run can reach: the one `REFUSALS` extra, earned only when the failure
# is moving (`refusal_allowed`).
MOVING_REFUSALS = REFUSALS + 1
TAIL_LINES = 30
# The stack file always forces the full form (ADR-0046): a change to what the checks are
# can never be measured by the selection that file declares.
STACK_FILE = ".agentic/stack.yaml"
# How many characters of a commit sha the checks table shows.
SHA_SHOWN = 8
BASE_TOKEN = "{base}"
WORKERS_TOKEN = "{workers}"
# Where a `rerun_checks` form takes the test ids `failed_ids` read from the red run (GH-530).
# Defined here and imported by the stack loader; `rerun_form_command` is the only place that
# expands it.
FAILED_IDS_TOKEN = "{failed_ids}"
# What `merge_checks` keeps of one failing command's output (GH-212): the last
# `TAIL_LINES` lines, then the last `MERGE_TAIL_CHARS` characters of those. The comment the
# poller posts about it never grows past `MERGE_COMMENT_MAX` (GitHub's own limit is 65536).
MERGE_TAIL_CHARS = 2000
MERGE_COMMENT_MAX = 60_000
# The checkout witness's own budget (glossary: Testigo del checkout), separate from
# `REFUSALS`: a misdeclared witness must never spend the budget the checks need.
WITNESS_REFUSALS = 1

NO_COMMIT = (
    "no commit on the branch: a delivery is committed code, commit your work on the "
    "current branch and then deliver"
)
# The most paths the unstageable refusal names; the rest are counted.
UNSTAGEABLE_NAMED = 5

UNCOMMITTED = (
    "uncommitted changes in the working tree: the branch must hold exactly what you "
    "tested, commit them (or discard them) and then deliver"
)

# Never a bare "witness mismatch": no prompt mentions a witness (`prompts.fingerprint`
# does not move), so the reason has to explain itself the moment it fires -- the
# command, what to do, and, once earned, what it printed and where the checkout is.
WITNESS_TIMED_OUT = (
    "the checkout witness `{command}` timed out: the system cannot tell where the code "
    "the checks just measured lives, so their result cannot be trusted here. Point its "
    "toolchain at this checkout, never up to a parent environment, and deliver again."
)
WITNESS_FAILED = (
    "the checkout witness `{command}` exited {exit_code}: the system cannot tell where "
    "the code the checks just measured lives, so their result cannot be trusted here. "
    "Point its toolchain at this checkout, never up to a parent environment, and "
    "deliver again."
)
WITNESS_OUTSIDE = (
    "the checkout witness `{command}` printed `{printed}`, which is not this checkout "
    "(`{checkout}`): the code the checks just measured does not live where this "
    "delivery does. Point its toolchain at this checkout, never up to a parent "
    "environment, and deliver again."
)


class CheckResult(TypedDict):
    name: str
    command: str
    passed: bool
    # The command's output, whole; the presubmit and the document keep its last lines.
    output: str
    # How long the command took, for `agentic.presubmit.duration`. Absent on a result
    # built before this field existed (none are, today: nothing persists a `CheckResult`).
    duration_s: NotRequired[float]
    # Which form ran, set by the system under an `AffectedPlan` and never by the model;
    # absent when the product declares no affected form.
    mode: NotRequired[Mode]
    # True on a row the system took from a stored pass instead of running the check
    # (ADR-0065). Set by the system on read, never stored and never by the model; absent
    # on a row that ran.
    reused: NotRequired[bool]
    # The full sha of G, the last commit this check was green on, on a kept row only (GH-1125):
    # the affected form selected nothing between G and the head, so G's verdict stands. Set by
    # `forward_base.kept_row`, never by the model; the row ran nothing.
    reused_from: NotRequired[str]
    # The full sha of G on an affected row that really ran against it (GH-1125): what
    # `kept_row` checks before it keeps G's verdict. Set by the system, absent otherwise.
    affected_base: NotRequired[str]
    # True on a row produced by the one rerun of a red check (ADR-0066). Set by the system,
    # never by the model; never stored in the check-result store; absent on a first run.
    rerun: NotRequired[bool]
    # True on a row whose command hit `check_timeout_s`: a fact, so the rerun rule never
    # reads prose to decide that a timed-out check is not rerun.
    timed_out: NotRequired[bool]
    # What a command with a declared `not_ready_exit` measured (GH-451): its exit, the load
    # before and after, and `not_ready` when it exited with that code on a saturated machine.
    # Set by the system, absent on every command with no declared exit.
    exit_code: NotRequired[int]
    load_before: NotRequired[float | None]
    load_after: NotRequired[float | None]
    not_ready: NotRequired[bool]
    # True on a row whose `output` is known not to be the whole of what the command wrote
    # (GH-453): the system could not drain it after the kill. Set by the system, never by the
    # model; absent otherwise. A truncated row is never deferred.
    truncated: NotRequired[bool]
    # True on a `full_checks` row that timed out while a gating CI job covers its suite
    # (GH-453): set only through `deferred_verdict`, never stored in the check-result store.
    deferred: NotRequired[bool]
    # How many workers the command ran with (GH-1075). Absent when nothing recorded it, which
    # reads as unknown, never as 1: `workers_of` is its one reader.
    workers: NotRequired[int]
    # On a row of a check whose full form was left to CI, why: set by the system only when a
    # full form was dropped (`left_to_ci_cause`), never by the model and never stored.
    left_to_ci: NotRequired[ModeCause]


class TimeoutFact(TypedDict):
    """One check whose command hit `check_timeout_s` (GH-1075): the head it ran on, the check's
    name, how long it ran and, when known, the workers it ran with. `workers` is absent when
    nothing recorded it, which reads as unknown, never as 1 (`workers_of`). Lives here because
    `task` imports this module; `task` re-exports it."""

    head: str
    check: str
    seconds: float
    workers: NotRequired[int]


FlakeVerdict = Literal["pass", "flake", "fail"]
# Which gate ran a check: the Developer's delivery gate, the merge gate (and the landing's
# slice gate), or `full_checks` (ADR-0066).
FlakeGate = Literal["delivery", "merge", "full_checks"]
# The last 64 KB of a check's output is all `failed_ids` reads (pytest's short summary and
# Playwright's failed list sit at the end), and 50 ids is all it returns: both bound the
# cost of a product-declared pattern.
FAILED_IDS_TAIL_BYTES = 65536
FAILED_IDS_MAX = 50
# The most UTF-8 bytes the quoted, space-joined ids of an expanded form may take: far below the
# kernel's argument limit, so a form never fails to start. Above it the whole command reruns.
FAILED_IDS_ARG_BYTES = 32768
# Substrings an id may never hold where it is written into a document or a command: a line break,
# a backtick, an HTML comment mark and a template brace pair. Two readers share this one list:
# `expandable` (an id that reaches a rerun command) and `ci.clean_flake_ids` (an id that reaches a
# tracker comment and a marker), so the two cannot drift apart.
ID_FORBIDDEN = ("\n", "\r", "`", "<!--", "-->", "{{", "}}")
_SYSTEM_TOKENS = (BASE_TOKEN, WORKERS_TOKEN, FAILED_IDS_TOKEN)
_CONTROL_ID = re.compile("[\x00-\x1f\x7f]")


@dataclass(frozen=True)
class RerunForm:
    """A product's "failed tests only" form of one check (`rerun_checks`, ADR-0066): the
    command that reruns just the failed tests, and the regex whose single group names a
    failed test in the check's output. Validated when the stack is parsed."""

    command: str
    test_id: str


@dataclass(frozen=True)
class CiCover:
    """The CI job that runs the same suite as one local check, and the regex of a failed line
    in that check's output (`ci_covers`, GH-453). Validated when the stack is parsed."""

    job: str
    failed: str


@dataclass(frozen=True)
class CiDispatch:
    """The workflow of the default branch the system dispatches to judge a head its own workflow
    cannot judge (it touches `.github/`, GH-462, or its pushes got no run, GH-531), and the
    `workflow_dispatch` input that carries the head sha (`ci_dispatch`). Validated when the
    stack is parsed."""

    workflow: str
    sha_input: str


@dataclass(frozen=True)
class ApiBreakLine:
    """The line a product's pull request body must carry when the task approves an API break
    (`api_break_line` of the stack, GH-610): the `prefix` it starts with (ends in `:`), the CI
    `check` that fails without it and the `step` of that check's job that does (the step's
    `name`). Validated when the stack is parsed."""

    prefix: str
    check: str
    step: str


# Why a `full_checks` run that wanted CI ran locally, for the causes a timeout may be deferred
# on (GH-453): CI produced no verdict for that head (`no_run`, `not_started`) or could not be
# read (`gh_unavailable`, `gh_unreadable`). Every other cause (`publish_failed`, `untrusted`,
# or none) keeps a timeout red.
DEFERRABLE = frozenset({"no_run", "not_started", "gh_unavailable", "gh_unreadable"})
# The most output a timed-out check may have written and still be deferred. The task documents
# of apostrophe GH-388 and GH-528 keep only the tail of the web-e2e log, so the whole size is
# estimated from it: 217 list-reporter lines of at most ~250 bytes, about 55 KB. One MiB is
# ~20 times that and bounds the scan: more output than this is never judged here.
DEFER_MAX_BYTES = 1_048_576


def deferred_verdict(
    row: CheckResult, gate: FlakeGate, cause: str | None, cover: CiCover | None
) -> bool:
    """Whether a timed-out row is deferred to the CI job that covers its suite (GH-453), the
    one decision of it: True only at the `full_checks` gate, for a fallback `cause` in
    `DEFERRABLE`, a check with a `cover`, a row that `timed_out`, whose captured output is
    whole (not `truncated`), not empty and at most `DEFER_MAX_BYTES`, and none of whose lines
    matches `cover.failed` (a red test is a red test, wherever in the output it is). It takes
    no CI report: when it runs, CI gave none for this head. Any doubt, a pattern that does
    not compile included, is not a deferral."""
    if gate != "full_checks" or cause not in DEFERRABLE or cover is None:
        return False
    if not row.get("timed_out", False) or row.get("truncated", False):
        return False
    output = row["output"]
    if not output.strip() or len(output) > DEFER_MAX_BYTES:
        return False
    if len(output.encode("utf-8", "replace")) > DEFER_MAX_BYTES:
        return False
    try:
        failed = re.compile(cover.failed)
    except re.error:
        return False
    return not any(failed.search(line) for line in output.splitlines())


def record_passed(rows: Sequence[Mapping[str, object]]) -> bool:
    """The `passed` of a record (GH-453), the one builder of it: every row passed, is
    `deferred` or decided nothing (`decided_nothing`). Neither of the last two is a failure
    here, and neither is a pass: each stays `passed: false` on its own entry. With none of
    them it is `all(row["passed"])`."""
    return all(
        bool(row.get("passed")) or bool(row.get("deferred")) or decided_nothing(row) for row in rows
    )


def flake_verdict(first: CheckResult, rerun: CheckResult | None) -> FlakeVerdict:
    """The one decision on a check at a gate (ADR-0066, invariant): `pass` when it was green
    the first time, `flake` when it was red and the rerun was green, `fail` otherwise. A
    timed-out first row is never rerun, so a rerun handed alongside it cannot save it."""
    if first["passed"]:
        return "pass"
    if rerun is not None and rerun["passed"] and not first.get("timed_out", False):
        return "flake"
    return "fail"


def refusal_allowed(
    refusals: int,
    previous_ids: Sequence[str] | None,
    current_ids: Sequence[str] | None,
) -> bool:
    """Whether the gate may refuse once more after `refusals` refusals. Below `REFUSALS`
    always. At exactly `REFUSALS` only when the product declares `failed_ids` (both lists
    present: the failed ids of the last two refusals) and they differ as sets, so the Developer
    is fixing something and the failure is moving. Never beyond `MOVING_REFUSALS`. A product
    without `failed_ids` passes `None` and gets `REFUSALS` exactly."""
    if refusals < REFUSALS:
        return True
    if refusals >= MOVING_REFUSALS or previous_ids is None or current_ids is None:
        return False
    return set(previous_ids) != set(current_ids)


def failed_ids(output: str, pattern: str) -> tuple[str, ...]:
    """The test ids a failing check's output names: group 1 of `pattern`, over at most the
    last `FAILED_IDS_TAIL_BYTES` bytes, deduplicated in order, at most `FAILED_IDS_MAX`.
    The only function that runs a product-declared pattern. A pattern that does not compile
    names nothing, which is a full rerun: the safe side."""
    tail = output[-FAILED_IDS_TAIL_BYTES:].encode("utf-8", "replace")[-FAILED_IDS_TAIL_BYTES:]
    text = tail.decode("utf-8", "ignore")
    try:
        matches = re.finditer(pattern, text)
        ids: list[str] = []
        for match in matches:
            found = match.group(1)
            if found and found not in ids:
                ids.append(found)
                if len(ids) == FAILED_IDS_MAX:
                    break
    except (re.error, IndexError):
        return ()
    return tuple(ids)


def ids_complete(output: str, ids: Sequence[str]) -> bool:
    """Whether `ids` can be taken as every test the failure named: fewer than `FAILED_IDS_MAX`
    (at the cap `failed_ids` stopped reading, so there may be more) and an output no longer
    than `FAILED_IDS_TAIL_BYTES` (a longer one has a head `failed_ids` never read). Only then
    is a form rerun of just those ids a fair retry of the check."""
    return (
        len(ids) < FAILED_IDS_MAX
        and len(output.encode("utf-8", "replace")) <= FAILED_IDS_TAIL_BYTES
    )


def expandable(ids: Sequence[str]) -> bool:
    """Whether every id may be written into a rerun command: none starts with `-` (the test
    runner would read it as an option, and quoting does not stop that), holds a token the system
    fills in (`{base}`, `{workers}`, `{failed_ids}`: a later substitution would rewrite it), a
    substring of `ID_FORBIDDEN` or a control character. The one predicate; the id still goes
    through `shlex.quote`, which is what keeps it one word."""
    return not any(
        item.startswith("-")
        or any(token in item for token in _SYSTEM_TOKENS)
        or any(bad in item for bad in ID_FORBIDDEN)
        or _CONTROL_ID.search(item)
        for item in ids
    )


def _quoted_ids(ids: Sequence[str]) -> str:
    return " ".join(shlex.quote(item) for item in ids)


def ids_fit(ids: Sequence[str]) -> bool:
    """Whether the ids, quoted and space-joined as `rerun_form_command` writes them, take at most
    `FAILED_IDS_ARG_BYTES`."""
    return len(_quoted_ids(ids).encode("utf-8", "replace")) <= FAILED_IDS_ARG_BYTES


def rerun_form_command(form: RerunForm, ids: Sequence[str]) -> str:
    """The form's command with `{failed_ids}` replaced by the ids, each `shlex.quote`d, in the
    given order, space-joined. The only expansion of the token. `replace`, never `format`, like
    `affected_command`: the command is shell text. A command without the token is unchanged.
    The caller decides, with `rerun_command`, whether the ids may be inserted at all."""
    return form.command.replace(FAILED_IDS_TOKEN, _quoted_ids(ids))


def rerun_command(
    full_command: str, first: CheckResult, form: RerunForm | None, gate: FlakeGate
) -> str | None:
    """The command that reruns a red check, or None when it is not rerun at all: a green
    row, a `timed_out` one, a `not_ready` one and a rerun row never are. The product's form
    runs at every gate, only when it exists, `failed_ids` found at least one id in the
    failure and `ids_complete` holds for them; every other case reruns the full command
    (ADR-0066). A form that carries `FAILED_IDS_TOKEN` also needs ids that are `expandable` and
    whose quoted join fits `FAILED_IDS_ARG_BYTES`; otherwise the full command reruns, never a
    truncated list (GH-530). The form is returned unexpanded, so the caller can tell it from the
    full command; `rerun_form_command` expands it. `gate` is kept for the callers' signature:
    no gate is treated apart."""
    if first["passed"] or first.get("timed_out", False) or first.get("rerun", False):
        return None
    if decided_nothing(first):
        return None
    # A machine too loaded to say is not a red a rerun may turn into a flake (GH-451).
    if first.get("not_ready", False):
        return None
    if form is not None:
        ids = failed_ids(first["output"], form.test_id)
        if ids and ids_complete(first["output"], ids) and _form_usable(form, ids):
            return form.command
    return full_command


def _form_usable(form: RerunForm, ids: Sequence[str]) -> bool:
    if FAILED_IDS_TOKEN not in form.command:
        return True
    return expandable(ids) and ids_fit(ids)


def rerun_resolved(form_row: CheckResult, ids: Sequence[str], form: RerunForm) -> bool:
    """Whether the rerun of the form settles the check. A green row does. A red one does only
    when `failed_ids` finds in its output one of the `ids` it was asked to rerun: nothing
    selected, a truncated id (`test_x[a`) or a command error is red without having rerun
    them, so the check goes back once to its whole command (ADR-0066)."""
    if form_row["passed"]:
        return True
    return any(found in ids for found in failed_ids(form_row["output"], form.test_id))


def check_runs(has_form: bool) -> int:
    """The most times one check runs in one look at a gate: the first run, the form rerun
    when the product declares one, and the whole-command rerun that follows an unresolved
    form (ADR-0066). The one source of it for every timeout the gate computes."""
    return 3 if has_form else 2


def outcomes(rows: Sequence[CheckResult]) -> dict[str, FlakeVerdict]:
    """The verdict of each check in `rows`, in first-seen order: a check whose last row is
    its rerun is judged by `flake_verdict(the row before it, the rerun)`; every other check
    by its last row alone. The only reader that turns rows into `pass | flake | fail`, so
    the Markdown, the record and the signal cannot disagree (ADR-0066). A check that decided
    nothing has no verdict, so a name in `rows` may be missing here."""
    grouped: dict[str, list[CheckResult]] = {}
    for row in rows:
        grouped.setdefault(row["name"], []).append(row)
    verdicts: dict[str, FlakeVerdict] = {}
    for name, group in grouped.items():
        last = group[-1]
        if decided_nothing(last):
            continue
        if last.get("rerun", False) and len(group) > 1:
            verdicts[name] = flake_verdict(group[-2], last)
        else:
            verdicts[name] = flake_verdict(last, None)
    return verdicts


@dataclass(frozen=True)
class AffectedPlan:
    """The affected-only forms a product declares, with the base they are measured
    against. `base` arrives computed (`task_base`); this domain never derives it."""

    base: str
    commands: Mapping[str, str]
    fallback: tuple[str, ...]
    # The checks whose full form CI runs, so a gate runs only their affected one. Empty is the
    # gate of before.
    full_on_ci: frozenset[str] = frozenset()


class WitnessResult(TypedDict):
    """What the checkout witness said the last time it ran, for `checks_markdown`: the
    declared command, verbatim, and what a human reads (`said`-annotated, never the raw
    output the verdict itself was decided from)."""

    command: str
    output: str
    passed: bool


def refusal(
    moved: bool,
    clean: bool,
    results: Sequence[CheckResult],
    regressions: Sequence[str] = (),
) -> str | None:
    """Why this delivery is not one yet, or None. A branch where nothing was committed,
    or with changes left, is refused before any check is read. `regressions` are the
    criteria documents the head pushes past their line cap (GH-334); they refuse on the same
    budget as the checks and share their reason."""
    if not moved:
        return NO_COMMIT
    if not clean:
        return UNCOMMITTED
    failed = [r for r in results if not r["passed"] and not decided_nothing(r)]
    parts: list[str] = []
    if failed:
        parts.append("the product's checks fail on your head; fix them, commit, and deliver again.")
        for r in failed:
            parts.append(_failed_text(r))
    if regressions:
        parts.append(_regressions_text(regressions))
    return "\n\n".join(parts) or None


def unstageable_refusal(introduced: Sequence[str]) -> str | None:
    """Why this delivery is not one yet because it introduces paths the system never
    versions on a delivery branch (GH-420), or None. `introduced` is what the workspace
    says the delivery adds or modifies; `rules.unstageable` decides which of those are the
    system's own. The reason names at most `UNSTAGEABLE_NAMED` of them, sorted, and says how
    to take them out."""
    # At call time: `rules` imports this module, so a module-level import is a cycle.
    from .rules import unstageable

    paths = sorted({path for path in introduced if unstageable(path)})
    if not paths:
        return None
    named = ", ".join(f"`{path}`" for path in paths[:UNSTAGEABLE_NAMED])
    more = len(paths) - UNSTAGEABLE_NAMED
    if more > 0:
        named += f" and {more} more"
    return (
        f"the delivery adds or changes files the system never versions on a delivery "
        f"branch: {named}. Take them out of the commit with `git rm --cached <path>` "
        "(the files stay on disk), commit, and deliver again."
    )


def _failed_text(r: CheckResult) -> str:
    body = f"\n\n```text\n{tail(r['output'])}\n```"
    if r.get("timed_out", False):
        # A rerun would spend the same time again: the Developer looks at the check first.
        return (
            f"`{r['name']}` timed out: `{r['command']}`; look at why it is slow or hangs, "
            f"do not just rerun it.{body}"
        )
    return f"`{r['name']}` failed: `{r['command']}`{body}"


def _regressions_text(regressions: Sequence[str]) -> str:
    return (
        "your head makes a criteria document longer past its line cap; the merge refuses it, "
        "so cut it or split it, commit, and deliver again:\n"
        + "\n".join(f"- {message}" for message in regressions)
    )


def affected_command(command: str, base: str) -> str:
    """The affected form with the base in it. `replace`, never `format`: a command is
    shell text and may carry braces of its own."""
    return command.replace(BASE_TOKEN, base)


def workers_command(command: str, workers: int) -> str:
    """The command with its `{workers}` sized to the gate's share (GH-361). `replace`, never
    `format`, for the same reason as `affected_command`, which runs first: `{base}`, then
    `{workers}`. A command that declares none comes back as it went in."""
    return command.replace(WORKERS_TOKEN, str(workers))


def workers_env(workers: int) -> dict[str, str]:
    """What every command of a granted gate gets in its environment: the count, for a check
    that reads it, and the one pytest-xdist reads for `-n auto`. Never an `AGENTIC_*` name:
    `without_own_configuration` strips that prefix from a check's environment."""
    return {"CHECK_WORKERS": str(workers), "PYTEST_XDIST_AUTO_NUM_WORKERS": str(workers)}


# The worker budget of a role session (GH-927). A role reproduces one test or one check, not a
# suite, and with several tasks in parallel its Bash must not compete with the gates' shares.
ROLE_WORKERS = 2


def role_workers_env() -> dict[str, str]:
    """What every role session gets in its environment: `workers_env` at `ROLE_WORKERS` plus
    the variable vitest reads. Never an `AGENTIC_*` name, for the reason `workers_env` gives.
    The gate never sees it: its env is built from the grant, not from a role's."""
    return {**workers_env(ROLE_WORKERS), "VITEST_MAX_WORKERS": str(ROLE_WORKERS)}


def affected_prefix(command: str) -> str:
    """The literal text before the first token the system fills in (`{base}`, or `{workers}`
    when it comes first), for the reviewer's `Bash(prefix:*)` rule: text past a token that is
    substituted before the run would never match what runs."""
    if BASE_TOKEN not in command:
        return command.rstrip()
    cuts = [i for i in (command.find(BASE_TOKEN), command.find(WORKERS_TOKEN)) if i >= 0]
    return command[: min(cuts)].rstrip()


def rule_prefix(command: str) -> str:
    """What a `Bash(prefix:*)` rule for a declared check may hold: the command cut at its first
    system token, stripped, and without a trailing word that starts with `-`, the option that
    owned the token (`-n` of `-n {workers}`: the number it took is not text a rule can name, and
    the rule stays what it was before the check was sized). A command without a token is
    returned exactly as it is. An empty cut is `""`, and the caller gives no rule for it."""
    cuts = [i for i in (command.find(token) for token in _SYSTEM_TOKENS) if i >= 0]
    if not cuts:
        return command
    cut = command[: min(cuts)].strip()
    head, _, last = cut.rpartition(" ")
    return head.strip() if last.startswith("-") else cut


class UngrantedWorkers(Exception):
    """A command that still holds `{workers}` was about to run with no share granted by the
    check scheduler (ADR-0070): the shell would take the token as text. An ordinary exception,
    not a `FailureReason`: no closed set gains a value for a state that is a bug of the caller."""

    def __init__(self, command: str) -> None:
        super().__init__(
            f"`{command}` holds {WORKERS_TOKEN} but the check scheduler granted no share: "
            "a command is never run with the token unfilled"
        )


# The exit codes this repo's `scripts/affected_tests.py` gives for "selected nothing" and
# "cannot decide". A convention of this repo, not a system contract: another product's affected
# script that exits 8 or 9 reads the same here, and any other exit is `affected_red`. A test pins
# both to the script's `EMPTY` and `REFUSED`.
AFFECTED_EMPTY_EXIT = 8
AFFECTED_REFUSED_EXIT = 9
# The most characters of a changed path a `GateForm` keeps.
FORM_PATH_MAX = 200
# The most `GateForm`s one attempt's `RoleRun.forms` keeps; the older ones are counted.
FORMS_MAX = 50

# Why a check ran the form it ran (the closed set `RoleRun.forms` records): the first five say
# why the plan chose it, then why an affected form was followed by the full one, and
# `kept_green`: the affected form selected nothing since G and G's verdict stands (GH-1125).
ModeCause = Literal[
    "none",
    "fallback_glob",
    "stack_file",
    "paths_unknown",
    "no_affected_form",
    "stuck_full",
    "script_empty",
    "script_refused",
    "affected_red",
    "kept_green",
]

# Who asked for a form: the delivery gate, or the Developer's `run_check` tool.
Via = Literal["gate", "tool"]


class GateForm(TypedDict):
    """The form one check of a delivery gate ran and why: written by the system from exit
    codes, declared globs and changed paths, never from a check's output. `glob` is the declared
    fallback glob (or `STACK_FILE`) that forced a full form and `path` the first changed path that
    matched it, cut to `FORM_PATH_MAX`."""

    check: str
    mode: Mode
    cause: ModeCause
    via: Via
    glob: NotRequired[str]
    path: NotRequired[str]
    # True when the full form was not run and CI is left to run it; absent otherwise.
    left_to_ci: NotRequired[bool]


@dataclass(frozen=True)
class PlannedForm:
    """What `plan_form` chose for one check, before anything ran."""

    mode: Mode
    cause: ModeCause
    glob: str | None
    path: str | None
    # This check's full form belongs to CI: the gate runs only the affected one.
    left_to_ci: bool = False


# What a gate with no affected plan ran: every check full, because the product declares no
# affected form for any of them.
UNPLANNED = PlannedForm("full", "no_affected_form", None, None)


def fallback_hit(glob: str, path: str) -> bool:
    """Whether `path` matches the `affected_fallback` glob `glob`: the whole POSIX path
    against the glob, so `*` crosses `/`. The one matcher of that list."""
    return fnmatchcase(path, glob)


def plan_form(
    check: str,
    changed_paths: Sequence[str] | None,
    fallback: Sequence[str],
    commands: Mapping[str, str],
    stuck: frozenset[str],
    full_on_ci: frozenset[str] = frozenset(),
) -> PlannedForm:
    """Which form one check runs and why, the first rule that applies: the changed paths are
    unknown (`None`, the lookup failed) or empty; a path matches a fallback glob, or the stack
    file; the check has no affected form; the check already failed in full on this instance.
    Globs match the whole POSIX path, so `*` crosses `/`: that errs toward running full.

    A check in `full_on_ci` that has an affected form always runs it, with the cause, glob and
    path the rules above give and `left_to_ci` set; it is never stuck."""
    forced = _forced_full(changed_paths, fallback)
    if check in commands and check in full_on_ci:
        chosen = forced or PlannedForm("full", "none", None, None)
        return replace(chosen, mode="affected-only", left_to_ci=True)
    if forced is not None:
        return forced
    if check not in commands:
        return PlannedForm("full", "no_affected_form", None, None)
    if check in stuck:
        return PlannedForm("full", "stuck_full", None, None)
    return PlannedForm("affected-only", "none", None, None)


def _forced_full(
    changed_paths: Sequence[str] | None, fallback: Sequence[str]
) -> PlannedForm | None:
    """Why the change itself forces the full form, whatever the check; None when it does not."""
    if not changed_paths:
        return PlannedForm("full", "paths_unknown", None, None)
    for glob in fallback:
        for path in changed_paths:
            if fallback_hit(glob, path):
                return PlannedForm("full", "fallback_glob", glob, path)
    for path in changed_paths:
        if fnmatchcase(path, STACK_FILE):
            return PlannedForm("full", "stack_file", STACK_FILE, path)
    return None


def check_modes(
    names: Sequence[str], plan: AffectedPlan, changed_paths: Sequence[str] | None
) -> dict[str, Mode]:
    """Which form each check runs: `plan_form`'s mode, with no check stuck."""
    return {
        name: plan_form(
            name, changed_paths, plan.fallback, plan.commands, frozenset(), plan.full_on_ci
        ).mode
        for name in names
    }


def settle_form(planned: PlannedForm, rows: Sequence[CheckResult], via: Via) -> GateForm:
    """The form one check ran, from its rows in run order. The affected row is the first one
    with mode `affected-only` that is not a rerun (a reused one included): when it passed, that
    is the form; when it did not, the full form followed it and the cause is its exit
    (`AFFECTED_EMPTY_EXIT`, `AFFECTED_REFUSED_EXIT`, else `affected_red`; a timed-out row is
    always `affected_red`). A rerun row never sets the cause. With no affected row the plan
    stands. A kept row (`reused_from`, GH-1125) settles it first: mode `affected-only`, cause
    `kept_green`. In the exit-8 case both rows are present, the exit-8 row first and then the
    kept row, so the kept row decides. When the full form was left to CI (`left_to_ci_cause`),
    no full run followed: mode `affected-only`, that cause and `left_to_ci`, with the plan's
    glob and path when the plan's cause wins. The only writer of a `GateForm`'s cause."""
    if any(
        r.get("mode") == "affected-only" and not r.get("rerun", False) and "reused_from" in r
        for r in rows
    ):
        return {
            "check": rows[0]["name"],
            "mode": "affected-only",
            "cause": "kept_green",
            "via": via,
        }
    affected = _affected_row(rows)
    form: GateForm = {
        "check": rows[0]["name"] if rows else "",
        "mode": planned.mode,
        "cause": planned.cause,
        "via": via,
    }
    if (cause := left_to_ci_cause(planned, rows)) is not None:
        form = {**form, "mode": "affected-only", "cause": cause, "left_to_ci": True}
        return _with_place(form, planned) if cause == planned.cause else form
    if affected is None:
        return _with_place(form, planned)
    if affected["passed"]:
        return {**form, "mode": "affected-only", "cause": "none"}
    return {**form, "mode": "full", "cause": _affected_cause(affected)}


def _affected_row(rows: Sequence[CheckResult]) -> CheckResult | None:
    """The first affected row that is not a rerun: the one that says why a full form is due."""
    return next(
        (r for r in rows if r.get("mode") == "affected-only" and not r.get("rerun", False)), None
    )


def _with_place(form: GateForm, planned: PlannedForm) -> GateForm:
    """`form` with the plan's glob and path, when the plan has them."""
    if planned.glob is not None:
        form["glob"] = planned.glob
    if planned.path is not None:
        form["path"] = planned.path[:FORM_PATH_MAX]
    return form


def left_to_ci_cause(planned: PlannedForm, rows: Sequence[CheckResult]) -> ModeCause | None:
    """Why the full form of a check was left to CI, or None when none was dropped: the one
    source of the cause the rows and the `GateForm` carry. The plan's cause wins; with none,
    the affected row says, and a passed one dropped nothing."""
    if not planned.left_to_ci:
        return None
    if planned.cause != "none":
        return planned.cause
    affected = _affected_row(rows)
    if affected is None or affected["passed"]:
        return None
    return _affected_cause(affected)


def decided_nothing(row: Mapping[str, object]) -> bool:
    """Whether a row neither passed nor failed: its full form is left to CI and the affected
    form selected nothing or could not decide (`AFFECTED_EMPTY_EXIT`, `AFFECTED_REFUSED_EXIT`).
    A rerun row never does: after a red run only a green rerun clears the check. A timed-out or
    `not_ready` row is not this either. Every reader of a not-passed row asks here."""
    return (
        "left_to_ci" in row
        and not any(row.get(key) for key in ("passed", "timed_out", "rerun", "not_ready"))
        and row.get("exit_code") in (AFFECTED_EMPTY_EXIT, AFFECTED_REFUSED_EXIT)
    )


def may_keep(planned: PlannedForm, row: CheckResult) -> bool:
    """Whether the kept verdict of an empty selection may stand in for this run. A check left
    to CI keeps it only when the plan forced nothing and the machine was ready."""
    if not planned.left_to_ci:
        return True
    return planned.cause == "none" and not row.get("not_ready", False)


def _affected_cause(affected: CheckResult) -> ModeCause:
    if affected.get("timed_out", False):
        return "affected_red"
    exit_code = affected.get("exit_code")
    if exit_code == AFFECTED_EMPTY_EXIT:
        return "script_empty"
    if exit_code == AFFECTED_REFUSED_EXIT:
        return "script_refused"
    return "affected_red"


def cap_forms(
    existing: Sequence[GateForm], new: Sequence[GateForm], cap: int = FORMS_MAX
) -> tuple[list[GateForm], int]:
    """`existing` then `new`, the last `cap` in order of arrival, and how many older ones were
    left out."""
    joined = [*existing, *new]
    kept = joined[-cap:] if cap > 0 else []
    return kept, len(joined) - len(kept)


def final_results(rows: Sequence[CheckResult]) -> list[CheckResult]:
    """The last row per check name, in first-seen order: a check that ran twice (affected
    then full) is decided by its later row. The only reader that decides passed or failed."""
    last: dict[str, CheckResult] = {}
    for row in rows:
        last[row["name"]] = row
    return list(last.values())


def red_names(rows: Sequence[CheckResult]) -> frozenset[str]:
    """The names of the checks whose final row is red; one that decided nothing is not."""
    return frozenset(
        row["name"] for row in final_results(rows) if not row["passed"] and not decided_nothing(row)
    )


def ran(row: CheckResult) -> bool:
    """Whether the row is a measured run on this tree: False for a reused row (ADR-0065), a
    rerun (ADR-0066) and a kept row (`reused_from`, GH-1125). The single test for a row that
    may enter the check-result store (together with `passed`), feed a duration, or count as a
    measured run: a kept row passed, but nothing ran for it."""
    return not (row.get("reused") or row.get("rerun") or "reused_from" in row)


def check_durations(rows: Sequence[CheckResult]) -> dict[str, float]:
    """Seconds spent per check name, summed over its rows; a row without one counts zero.
    A reused row never ran, so it adds nothing and a check with only reused rows has no
    entry (ADR-0065): its stored duration is another run's, not a sample of this one. A
    rerun row (ADR-0066) is a second run of the same check, not a sample of the first: it
    adds nothing either. In the exit-8 case (GH-1125) the real exit-8 row still counts and
    the kept row after it adds nothing: see `ran`."""
    totals: dict[str, float] = {}
    for row in rows:
        if not ran(row):
            continue
        totals[row["name"]] = totals.get(row["name"], 0.0) + row.get("duration_s", 0.0)
    return totals


def decided_durations(rows: Sequence[CheckResult]) -> dict[str, float]:
    """Seconds of the run that decided each passing check, by name (GH-365): the duration of
    the `final_results` row, when it passed and carries one. `check_durations` answers how long
    this invocation spent on a check, so it skips a reused row and a rerun; this answers how long
    the run whose verdict stands took: a flake is its green rerun, and a reused pass is its
    stored `duration_s`, measured on that same tree. A failed or timed-out check has no entry,
    and neither has a row without a duration: that is never counted as zero. A kept row
    (`reused_from`, GH-1125) is skipped too: its check gets no entry, never 0. This does not
    use `ran` on purpose: `ran` is False for a reused pass and a flake's rerun, and skipping
    those would change `budget_breaches` for every task."""
    return {
        row["name"]: row["duration_s"]
        for row in final_results(rows)
        if row["passed"] and "duration_s" in row and "reused_from" not in row
    }


class BudgetBreach(TypedDict):
    """One check that took longer than its declared budget: a declared name and two numbers,
    never text taken from a command or a role."""

    name: str
    duration_s: float
    budget_s: float


def budget_breaches(
    rows: Sequence[CheckResult], budgets: Mapping[str, float]
) -> list[BudgetBreach]:
    """The budgeted checks whose decided duration is strictly above their budget, in the
    budgets' declared order. A pure verdict of recorded rows and declared budgets; an
    unbudgeted check never appears."""
    decided = decided_durations(rows)
    return [
        BudgetBreach(name=name, duration_s=decided[name], budget_s=budget)
        for name, budget in budgets.items()
        if name in decided and decided[name] > budget
    ]


def over_budget_markdown(breaches: Sequence[BudgetBreach]) -> str:
    """The pull request's `Checks over budget` part: one row per breach of the record in force,
    and the one sentence on how to read it. Called only with at least one breach."""
    rows = [f"| {b['name']} | {b['duration_s']} | {b['budget_s']} |" for b in breaches]
    table = "\n".join(["| Check | Seconds | Budget (s) |", "|---|---|---|", *rows])
    return (
        f"{table}\n\nOnly a breach that repeats across tasks means the suite grew; the remedy "
        "is the budget in `stack.yaml` or a smaller suite."
    )


def refused(reason: str, count: int) -> str:
    """The reason as the model reads it, with how many refusals are left."""
    limit = REFUSALS if count <= REFUSALS else MOVING_REFUSALS
    return f"The presubmit refused this delivery ({count} of {limit}): {reason}"


def witness_refusal(
    command: str, output: str, exit_code: int, timed_out: bool, checkout: Path
) -> str | None:
    """Why the checkout witness disagrees with this checkout, or None (glossary:
    Testigo del checkout). Decided strictly in this order, never by reading text before
    it is earned: timed out, then a non-zero exit, only then the last non-empty line of
    the RAW `output`, stripped, which must be an absolute path that falls under
    `checkout` -- the last line and not any line, because `ShellCommands` merges
    stderr into stdout on purpose and a witness printing one path in and one out would
    otherwise pass. `checkout` arrives already resolved: the `.resolve()` this needs
    for a checkout reached through a symlink belongs to `CheckoutPresubmit`, the layer
    with a filesystem. What stays here is pure text algebra: `posixpath.normpath`
    collapses `.`/`.` segments lexically (no filesystem, no existence check), so a
    path that only textually starts with the checkout but escapes it once normalised
    (`<checkout>/../sibling`) never reads as one still inside it -- `is_relative_to`
    alone, being a plain prefix comparison of path parts, would otherwise accept it."""
    if timed_out:
        return WITNESS_TIMED_OUT.format(command=command)
    if exit_code != 0:
        return WITNESS_FAILED.format(command=command, exit_code=exit_code)
    printed = _last_nonempty_line(output)
    candidate = Path(posixpath.normpath(printed)) if printed and printed.startswith("/") else None
    if candidate is not None and candidate.is_relative_to(checkout):
        return None
    return WITNESS_OUTSIDE.format(
        command=command, printed=printed or "(nothing)", checkout=checkout
    )


def witness_refused(reason: str) -> str:
    """The witness's reason as the model reads it, on its own budget
    (`WITNESS_REFUSALS`), never `REFUSALS`, the checks' own."""
    return (
        f"The presubmit refused this delivery (checkout witness, {WITNESS_REFUSALS} of "
        f"{WITNESS_REFUSALS}): {reason}"
    )


def _last_nonempty_line(output: str) -> str:
    for line in reversed(output.splitlines()):
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def said(output: str, timed_out: bool, timeout_s: float) -> str:
    """What a product's command said, with the note that makes an empty output legible:
    a killed process often drains nothing, so without this the human reads a blank block
    and no reason for it."""
    return f"{output}\n(timed out after {timeout_s:.0f} s)" if timed_out else output


def tail(output: str, lines: int = TAIL_LINES) -> str:
    return "\n".join(output.rstrip("\n").splitlines()[-lines:])


def checks_markdown(
    head: str,
    results: Sequence[CheckResult],
    witness: WitnessResult | None = None,
    *,
    base: str | None = None,
    regressions: Sequence[str] = (),
    forms: Sequence[GateForm] = (),
) -> str:
    """The checks as the Developer's section opens with them: written by the system, so
    the reviewer reads what ran, not what the Developer says ran (ADR-0016, addendum).
    Every row shows, a superseded one too.

    `witness`, when a checkout witness ran, gets its own line in this same block,
    printing the declared command verbatim beside the checks' own commands, agreed or
    not (glossary: Testigo del checkout) -- never a table row, so it is never read as a
    fourth check: it carries no `agentic.presubmit.checks` label of its own.

    A mode column and one line on what `affected-only` means appear only when some row
    carries a `mode`; `base` names what that selection was measured against.

    `regressions`, when the last look found some, are listed after the checks: a delivery
    the gate let through after its refusals still shows what it leaves over the cap.

    A row whose full form was left to CI says so with its cause, and with the glob and path
    its form in `forms` has; one that decided nothing reads `left to CI`, never `failed`."""
    placed = {form["check"]: form for form in forms}
    moded = any("mode" in r for r in results)
    if moded:
        header = "| Check | Command | Mode | Result | Seconds |\n|---|---|---|---|---|\n"
    else:
        header = "| Check | Command | Result | Seconds |\n|---|---|---|---|\n"
    verdicts = outcomes(results)
    seconds = check_durations(results)
    rows = []
    for r in results:
        outcome = "passed" if r["passed"] else "**failed**"
        if r.get("rerun"):
            # The one rerun of a red check (ADR-0066): green is a flake, never plain passed.
            outcome = "flake" if verdicts[r["name"]] == "flake" else "**failed**"
            outcome += " (rerun)"
        if r.get("reused"):
            outcome += " (reused)"
        if "reused_from" in r:
            outcome += f" (kept from {r['reused_from'][:SHA_SHOWN]})"
        if "affected_base" in r:
            outcome += f" against {r['affected_base'][:SHA_SHOWN]}"
        if "left_to_ci" in r:
            outcome = _on_ci_outcome(outcome, r, placed.get(r["name"]))
        cells = [f"`{r['name']}`", f"`{r['command']}`"]
        if moded:
            cells.append(r.get("mode", "-"))
        shown = f"{seconds[r['name']]:.1f}" if r["name"] in seconds else "-"
        if "reused_from" in r:
            shown = "-"
        rows.append("| " + " | ".join([*cells, outcome, shown]) + " |")
    parts = [
        f"### Checks\n\nRun by the system on `{head}` when the Developer delivered.",
        header + "\n".join(rows),
    ]
    if moded:
        against = f"`{base}`" if base else "the task base"
        marked = any("reused_from" in r or "affected_base" in r for r in results)
        scope = (
            "`affected-only` rows without `against` or `kept from`"
            if marked
            else ("`affected-only` rows")
        )
        parts.append(
            f"{scope} ran the tests selected against {against} (the whole "
            "branch, `task_base..head`, not the increment under review); the full suite "
            "runs at merge (ADR-0045)."
        )
    if witness is not None:
        verdict = "agreed" if witness["passed"] else "**disagreed**"
        parts.append(
            f"Checkout witness (not a check): `{witness['command']}`, {verdict}. "
            f"It printed:\n\n```text\n{tail(witness['output'])}\n```"
        )
    if regressions:
        parts.append(_regressions_text(regressions))
    flaked = [name for name, verdict in verdicts.items() if verdict == "flake"]
    if flaked:
        names = ", ".join(f"`{name}`" for name in flaked)
        parts.append(
            f"Flake: {names} failed and then passed on the system's one rerun; the delivery "
            "passes and the flake is recorded (ADR-0066)."
        )
    for r in results:
        if not r["passed"] and not decided_nothing(r):
            parts.append(f"`{r['name']}`, last lines:\n\n```text\n{tail(r['output'])}\n```")
    return "\n\n".join(parts)


def _on_ci_outcome(outcome: str, row: CheckResult, form: GateForm | None) -> str:
    """The result cell of a row whose full form was left to CI."""
    why: str = row["left_to_ci"]
    if form is not None and "glob" in form:
        path = form.get("path", "").replace("|", "\\|")
        why += f": `{form['glob']}` matched `{path}`"
    if decided_nothing(row):
        return f"left to CI ({why})"
    return f"{outcome}, full form left to CI ({why})"


def _ci_message(names: Sequence[str]) -> str:
    """What a role is told about the checks whose full form CI runs, true of a check inside
    and outside the delivery tier."""
    listed = ", ".join(f"`{name}`" for name in names)
    return (
        f"CI runs the full form of {listed}: this run uses only the affected-only form, and "
        "nobody runs the full one by hand."
    )


def describe_checks(
    checks: Mapping[str, str],
    *,
    affected: AffectedPlan | None = None,
    on_ci: Sequence[str] = (),
) -> str:
    """The declared checks as a prompt lists them. With an `affected` plan, each check
    that has an affected form also lists it, the base already in it, and the text says
    such a row is not evidence for the whole suite. It names once the checks whose full form
    CI runs: `on_ci`, or else those of `affected.full_on_ci`."""
    lines: list[str] = []
    for name, command in checks.items():
        lines.append(f"- `{name}`: `{command}`")
        if affected is not None and name in affected.commands:
            form = affected_command(affected.commands[name], affected.base)
            lines.append(f"  - affected-only form: `{form}`")
    if affected is not None:
        lines.append(
            f"An `affected-only` row selected against `{affected.base}` (the whole branch, "
            "`task_base..head`, not the increment under review) is not evidence for the whole "
            "suite; the full suite runs at merge (ADR-0045)."
        )
        on_ci = on_ci or [n for n in checks if n in affected.commands and n in affected.full_on_ci]
    if on_ci:
        lines.append(_ci_message(on_ci))
    return "\n".join(lines)


# --- The evidence of a merge-checks run (GH-212, ADR-0045) -------------------------------

# Where a run that did not pass stopped, the closed set `merge_checks.failed_step` takes.
FailedStep = Literal["worktree", "conflict", "setup", "no_checks", "witness", "checks"]

_EARLY_STEPS = ("worktree", "conflict", "setup")
_FIXED_SUMMARY = {
    "worktree": "Failed: the worktree could not be built",
    "conflict": "Failed: the head does not merge with master",
    "no_checks": "Failed: no checks are declared",
}
_WITNESS_ENTRY = "witness"
_WITNESS_SUMMARY = "checkout witness disagreed"
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?")
_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f  ]")
_MENTION = re.compile(r"([@#])(?=\w)")
_ZERO_WIDTH_SPACE = "​"


def merge_checks_record(
    *,
    head: str,
    master: str,
    duration_s: float,
    declared: Mapping[str, str],
    results: Sequence[CheckResult] | None,
    witness: WitnessResult | None,
    failed_step: FailedStep | None = None,
    setup_failure: tuple[str, str] | None = None,
    gate: Mapping[str, object] | None = None,
    row_master: str | None = None,
) -> dict[str, object]:
    """The whole `merge_checks` mapping of one run (ADR-0045): the four keys it always
    had, `checks` (one entry per declared check, in declared order, the failing ones with
    their `tail`) and `failed_step` (only when the run did not pass). `passed` is the
    expression the merge verb always used, moved here: no declared check proves nothing, a
    missing result is a failure, and a witness that disagrees makes the checks prove
    nothing either; a worktree, a merge or a setup step that failed (`failed_step` says
    which) never passed. `setup_failure` is the failing setup step's name and what it
    said. A check that decided nothing is `passed: false` with no tail and does not fail the
    record. The tails are the only text taken from a command: sanitized and capped here,
    displayed and never parsed. `row_master`, when given, is the master the checks ran on:
    each entry then carries it as `master`; without it the entries are as they always were."""
    # A check decides by its last row: a flake's first row is red and its rerun green.
    decided = final_results(results or [])
    passed = (
        failed_step not in _EARLY_STEPS
        and bool(declared)
        and results is not None
        and record_passed(decided)
        and (witness is None or witness["passed"])
    )
    by_name = {result["name"]: result for result in decided}
    verdicts = outcomes(results or [])
    # The only place a record's per-check seconds come from; absent where there is no sample.
    seconds = check_durations(results or [])
    entries: list[dict[str, object]] = []
    for name in declared:
        found = by_name.get(name)
        if found is None or decided_nothing(found):
            entries.append({"name": name, "passed": False})
        elif found["passed"]:
            entry: dict[str, object] = {"name": name, "passed": True}
            if found.get("reused"):
                entry["reused"] = True
            if verdicts[name] == "flake":
                entry["flake"] = True
            entries.append(entry)
        else:
            failed: dict[str, object] = {
                "name": name,
                "passed": False,
                "tail": _tail_of(found["output"]),
            }
            if found.get("rerun"):
                failed["rerun"] = True
            entries.append(failed)
        if found is not None and name in seconds:
            entries[-1]["duration_s"] = round(seconds[name], 1)
    if witness is not None and not witness["passed"]:
        entries.append(
            {"name": _WITNESS_ENTRY, "passed": False, "tail": _tail_of(witness["output"])}
        )
    if setup_failure is not None:
        step_name, output = setup_failure
        entries.append({"name": step_name, "passed": False, "tail": _tail_of(output)})
    if row_master is not None:
        # Every entry, a reused one and a failing one too, names the master it ran on.
        entries = [{**entry, "master": row_master} for entry in entries]
    record: dict[str, object] = {
        "head": head,
        "master": master,
        "passed": passed,
        "duration_s": duration_s,
        "checks": entries,
    }
    if not passed:
        record["failed_step"] = failed_step or _derived_step(declared, results)
    if gate is not None:
        # The wait for a share apart from the run (GH-361); absent when no grant was taken.
        record["gate"] = dict(gate)
    return record


class RedCheck(TypedDict):
    """One check of a gate run that failed, as a landing entry keeps it (GH-570): its name,
    the sanitized last lines of its last failing row (empty when it `recovered`, that is its
    last row passed) and whether that failing row `timed_out` (GH-585; read from the row's
    field, never from its text; an entry stored before reads as False)."""

    name: str
    tail: list[str]
    recovered: bool
    timed_out: bool


RED_CHECKS_MAX = 3
"""The most red checks a landing entry keeps the detail of (GH-570); the rest are counted."""

LINE_DROPPED = "[line dropped]"


def red_checks(results: Sequence[CheckResult]) -> tuple[list[RedCheck], int]:
    """Which checks of a gate run were red, for a landing entry (GH-570): every name with a
    failing row, in order of first failure, those still red (their last row failed) before
    those that recovered (their last row passed). At most `RED_CHECKS_MAX` are kept; the
    int is how many were left out. A check still red carries the tail of its last failing
    row in the `_tail_of` shape, each line holding an `ID_FORBIDDEN` token replaced by
    `LINE_DROPPED`; a recovered one carries no tail. The only place a stored check detail
    is built and sanitized."""
    first: dict[str, int] = {}
    last_failing: dict[str, CheckResult] = {}
    last_passed: dict[str, bool] = {}
    for row in results:
        name = row["name"]
        last_passed[name] = row["passed"]
        if not row["passed"] and not decided_nothing(row):
            first.setdefault(name, len(first))
            last_failing[name] = row
    names = sorted(first, key=lambda name: (last_passed[name], first[name]))
    shown: list[RedCheck] = []
    for name in names[:RED_CHECKS_MAX]:
        recovered = last_passed[name]
        lines = [] if recovered else _tail_of(last_failing[name]["output"])
        shown.append(
            {
                "name": name,
                "tail": [
                    LINE_DROPPED if any(bad in line for bad in ID_FORBIDDEN) else line
                    for line in lines
                ],
                "recovered": recovered,
                "timed_out": not recovered and last_failing[name].get("timed_out", False),
            }
        )
    return shown, max(0, len(names) - RED_CHECKS_MAX)


def gate_verdict(results: Sequence[CheckResult]) -> Literal["green", "red", "timed_out"]:
    """How a gate run came out (GH-585), judged over `final_results` only: `red` when some
    check's last row failed without timing out, else `timed_out` when some check's last row
    timed out, else `green`. A real red beats a timeout. The one place a timeout is told from a
    failure, from the row's `timed_out` field and never from its output."""
    last = [row for row in final_results(results) if not decided_nothing(row)]
    if any(not row["passed"] and not row.get("timed_out", False) for row in last):
        return "red"
    if any(row.get("timed_out", False) and not row["passed"] for row in last):
        return "timed_out"
    return "green"


def check_timeout(results: Sequence[CheckResult]) -> bool:
    """Whether a gate run came out `timed_out` (GH-1075): a timeout with no failing test. Reads
    only the rows' `timed_out` field through `gate_verdict`, never their output text."""
    return gate_verdict(results) == "timed_out"


def workers_of(row: Mapping[str, object]) -> int | None:
    """The workers a check ran with, or `None` when nothing recorded them (GH-1075). The only
    reader of `workers`, on a `CheckResult` or a `TimeoutFact`: an absent value is unknown,
    never 1."""
    workers = row.get("workers")
    return workers if isinstance(workers, int) and not isinstance(workers, bool) else None


def timeout_facts(results: Sequence[CheckResult], head: str) -> list[TimeoutFact]:
    """One fact per check of the final rows that timed out, sorted by check; `workers` only
    when `workers_of` gives one. The caller decides whether the run `check_timeout`s: a real red
    beside a timeout is not one, and has its own facts all the same."""
    facts: list[TimeoutFact] = []
    for row in sorted(final_results(results), key=lambda r: r["name"]):
        if row["passed"] or not row.get("timed_out", False):
            continue
        fact: TimeoutFact = {
            "head": head,
            "check": row["name"],
            "seconds": row.get("duration_s", 0.0),
        }
        if (workers := workers_of(row)) is not None:
            fact["workers"] = workers
        facts.append(fact)
    return facts


def storable(row: CheckResult) -> bool:
    """Whether the check-result store may keep `row` (GH-1075): only a row that passed and did
    not time out. A pass that a timeout cut short is no pass."""
    return row["passed"] and not row.get("timed_out", False)


def timeout_line(fact: TimeoutFact) -> str:
    """The fixed line for `### Checks` and the claim of a timeout row (GH-1075): what ran out
    and with how many workers, never why. Unverified: nothing says the timeout is the check's."""
    workers = workers_of(fact)
    return (
        f"{fact['check']} timed out after {fact['seconds']:g}s with "
        f"{'unknown' if workers is None else workers} workers, unverified"
    )


def _derived_step(declared: Mapping[str, str], results: Sequence[CheckResult] | None) -> FailedStep:
    if not declared:
        return "no_checks"
    if results is None or red_names(results):
        return "checks"
    return "witness"


def _tail_of(output: str) -> list[str]:
    """One command's output as the record keeps it, a list of lines (a multi-line scalar
    would break `record_closure`'s one-line surgery): no escape sequence, no control
    character but the newline, tabs as spaces, then the last `TAIL_LINES` lines and the
    last `MERGE_TAIL_CHARS` characters of those, in that order."""
    clean = _CONTROL.sub("", _ANSI.sub("", output).replace("\t", "    "))
    return tail(clean)[-MERGE_TAIL_CHARS:].splitlines()


def _failures(record: Mapping[str, object]) -> list[tuple[str, list[str]]]:
    """The failing entries of a recorded `checks`, name and tail, in the order recorded;
    whatever is not shaped like one is skipped, and a tail that is not a list of strings
    reads as empty (a document is edited by hand)."""
    checks = record.get("checks")
    found: list[tuple[str, list[str]]] = []
    for entry in checks if isinstance(checks, list) else []:
        if not isinstance(entry, dict) or entry.get("passed") is not False:
            continue
        name, entry_tail = entry.get("name"), entry.get("tail")
        if isinstance(name, str) and name:
            lines = entry_tail if isinstance(entry_tail, list) else []
            found.append((name, [line for line in lines if isinstance(line, str)]))
    return found


def failed_checks_summary(record: Mapping[str, object], head: str | None) -> str:
    """One line naming what failed in `record`, or "" when it says nothing about `head`
    (another head, a run that passed, a record written before GH-212). Never reads a tail."""
    if head is None or record.get("head") != head or record.get("passed") is not False:
        return ""
    step = record.get("failed_step")
    if isinstance(step, str) and step in _FIXED_SUMMARY:
        return _FIXED_SUMMARY[step]
    names = [" ".join(name.split()) for name, _ in _failures(record)]
    if not names:
        return ""
    if step == "setup":
        return f"Failed at setup: {names[0]}"
    shown = [_WITNESS_SUMMARY if name == _WITNESS_ENTRY else name for name in names]
    return f"Failed: {', '.join(shown)}"


def failed_checks_markdown(
    record: Mapping[str, object], head: str | None, *, neutralise: bool = True
) -> str:
    """`failed_checks_summary`, then each failing entry's name and tail, every tail in a
    fence one backtick longer than the longest run inside it. `neutralise` (the comment
    wants it, a log does not) puts U+200B after an `@` or `#` followed by a word
    character, in the tails only. Over `MERGE_COMMENT_MAX` the tails go, last entry
    first; the names stay."""
    summary = failed_checks_summary(record, head)
    if not summary:
        return ""
    blocks = [
        (name, _fenced("\n".join(lines), neutralise)) for name, lines in _failures(record) if lines
    ]

    def text(kept: int) -> str:
        parts = [summary]
        for i, (name, fenced) in enumerate(blocks):
            suffix = f"last lines:\n\n{fenced}" if i < kept else "last lines omitted"
            parts.append(f"`{name}`, {suffix}")
        return "\n\n".join(parts)

    return fit_comment(text, len(blocks))


def fit_comment(text: Callable[[int], str], blocks: int) -> str:
    """The comment `text(kept)` renders with the tails of the first `kept` of `blocks`
    entries, for the largest `kept` that fits `MERGE_COMMENT_MAX`: the tails go last entry
    first, and `text(0)` is returned when even that is over."""
    kept = blocks
    while kept > 0 and len(text(kept)) > MERGE_COMMENT_MAX:
        kept -= 1
    return text(kept)


def fence_tail(lines: Sequence[str]) -> str:
    """`lines` in a `text` fence a comment can carry, mentions neutralised as in the merge
    evidence."""
    return _fenced("\n".join(lines), True)


def _fenced(tail_text: str, neutralise: bool) -> str:
    longest = max((len(run) for run in re.findall(r"`+", tail_text)), default=0)
    fence = "`" * max(3, longest + 1)
    body = _MENTION.sub(rf"\1{_ZERO_WIDTH_SPACE}", tail_text) if neutralise else tail_text
    return f"{fence}text\n{body}\n{fence}"


def failed_names(record: Mapping[str, object]) -> list[str]:
    """The names of the failing entries of a recorded `checks`, in recorded order: what a
    landing rerun runs again (GH-239)."""
    return [name for name, _ in _failures(record)]


def _entries(record: Mapping[str, object]) -> list[dict[str, object]]:
    checks = record.get("checks")
    return (
        [entry for entry in checks if isinstance(entry, dict)] if isinstance(checks, list) else []
    )


def rerun_record(previous: Mapping[str, object], rerun: Mapping[str, object]) -> dict[str, object]:
    """The `merge_checks` mapping after only the failed checks ran again (GH-239): the
    rerun's entries replace the previous ones of the same name, the rest stay as recorded,
    and `passed` is every entry passing. A rerun that stopped early (worktree, conflict,
    setup) proved nothing about the checks: its record stands as it is. A kept entry keeps
    the `master` it ran on; the record's own `master` is the rerun's."""
    if rerun.get("failed_step") in _EARLY_STEPS:
        return dict(rerun)
    again = {entry.get("name"): entry for entry in _entries(rerun)}
    earlier = previous.get("master")
    kept = [again.pop(entry.get("name"), _ran_on(entry, earlier)) for entry in _entries(previous)]
    entries = [*kept, *again.values()]
    passed = bool(entries) and all(entry.get("passed") is True for entry in entries)
    record: dict[str, object] = {**rerun, "checks": entries, "passed": passed}
    if passed:
        record.pop("failed_step", None)
    else:
        record["failed_step"] = rerun.get("failed_step") or previous.get("failed_step") or "checks"
    return record


def _ran_on(entry: dict[str, object], recorded: object) -> dict[str, object]:
    """A kept entry as it ran: its own `master` when it has one. An entry written before
    each row named its master ran on the record's `master`; the rerun replaces that key, so
    the kept entry takes it now, or it would read as having run on the newer master."""
    if "master" in entry or not isinstance(recorded, str):
        return entry
    return {**entry, "master": recorded}


def row_masters(record: Mapping[str, object]) -> tuple[str, ...]:
    """The distinct masters the entries of a `merge_checks` mapping ran on, in first-seen
    order. An entry without a `master` takes the record's (a document written before each
    row named its own); a `master` that is not a string is skipped."""
    recorded = record.get("master")
    seen: dict[str, None] = {}
    for entry in _entries(record):
        master = entry.get("master", recorded)
        if isinstance(master, str) and master:
            seen.setdefault(master)
    return tuple(seen)


def tier_section(fast: Sequence[str], rest: Sequence[str], on_ci: Sequence[str] = ()) -> str:
    """The section `develop` appends to a Developer's prompt for a product that declares
    tiers (GH-358): the delivery gate runs only `fast`, the rest -- and `fast` without
    affected forms -- runs once on the integrated head. Written by the system, never by the
    shared template, so a product without tiers renders today's text. `rest` may be empty.
    `on_ci` names the checks whose full form CI runs."""
    fast_names = ", ".join(fast)
    if rest:
        later = (
            f"`{', '.join(rest)}`, and `{fast_names}` without affected forms, run once on the "
            "integrated head"
        )
    else:
        later = f"`{fast_names}` without affected forms run once on the integrated head"
    section = (
        "### Delivery checks\n\n"
        f"This product runs two tiers. The delivery gate runs only `{fast_names}`. "
        f"The full suite runs once per task: {later}, before the pull request opens. "
        "You must not run the full suite yourself. The full suite reuses your pass only when "
        "the integrated tree is yours. This supersedes the sentence above saying "
        "that every check runs at delivery."
    )
    return f"{section} {_ci_message(on_ci)}" if on_ci else section
