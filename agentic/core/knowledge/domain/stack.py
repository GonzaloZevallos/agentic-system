r"""The product's stack: how its code is prepared and verified, as the product declares it.

The system imposes the practices (hexagonal, DDD, SOLID, tests at agreed seams, strict
typing); which tools meet them is the product's to say, and may change over the
product's life. That declaration is `.agentic/stack.yaml` in the product repo, and it is
mandatory: a product that does not declare it does not run, and `preflight` says so
before a single role is paid (issue #36). Unlike the flag vocabulary, the file that holds
is the one at the task's base commit, never the branch's: a task that edits it does not
change the bar it is measured against, and the change applies from the next task, after
the merge.

**`product`**: the name the product goes by, which every span and every metric of a run
carries as a label (issue #47). **`checks`**: the commands with which the product says its
code is sound. **`setup`**: the commands that prepare a fresh checkout to run them,
optional, because a product with no dependencies prepares nothing. **`witness`**: optional,
the command with which the product says where the code its checks just measured lives.
**`forbidden`**: optional (issue #38), the suppressions -- a comment syntax, a linter
directive, whatever the product's own tools spell -- an Edit or a Write may not add: a
pattern, the extensions it applies to and the reason a denial carries verbatim. The system
itself knows none of this; every spelling lives here, in the product's own file. Loading is
the `ProductStack` port's job; running the setup when a checkout is born, the checks when a
Developer delivers, and the suppression cage while it writes, is `core.process`'s.

**`parallel_checks`**: optional, a strict boolean (ADR-0044), absent meaning `False`. `true`
is the product saying that no two of its declared checks share a port, a database file or a
cache, so the delivery gate may run them concurrently; without it the gate runs them one
after the other, as it always has. Anything that is not a bool (`"true"`, `1`, `null`) is a
declaration that is there but broken, and fails at load instead of being read as a no.

**`affected_checks`** and **`affected_fallback`**: optional (ADR-0046). The first maps a
check's name, which must also be under `checks`, to its affected-only command: it carries the
literal token `{base}`, never at its start, and the delivery gate and the reviewer -- never
the merge -- run it in place of the full one. The second lists the globs of the paths whose
change forces the full form. Absent they read as `{}` and `()`. Present and empty (`{}`,
`[]`, or a key with no value) is a half-written declaration and fails at load, so leave the
key out to declare none; a wrong shape fails too.

**`delivery_checks`**: optional, the fast tier of the two-tier gate. A list of the names of
checks, each also under `checks`, that the delivery gate runs at every subtask delivery; the
rest of `checks` runs once per task, on the integrated head, before the pull request opens.
Absent it reads as `()`: no tiers, every delivery runs all of `checks` as it always has. A
list equal to all of `checks` is valid (tiers are on, and the full tier is the run without
affected forms). Present and empty, a non-list, a blank or non-string entry, a duplicate and
a name that is not under `checks` all fail at load.

**`rerun_checks`**: optional (ADR-0066). A mapping of a check's name, which must also be under
`checks`, to `{command, test_id}`: the "failed tests only" form of the check and the regex whose
single group names a failed test in its output. The delivery, merge and full-checks gates run the
form (GH-464, ADR-0085), and only after a failure whose output `test_id` found ids in, all of them
(`presubmit.ids_complete`); every other rerun is the check's own command, and a form rerun that
stays red without naming one of the ids it reran falls back once to the whole command. A form
requires `delivery_checks`, so the full run on the integrated head that tier guarantees always
covers what the form skipped. The regex runs inside the system's process,
so it is validated here: it compiles, has exactly one group, is at most 200 characters, has no
quantified group that contains a quantifier and no alternation inside a quantified group (the
shapes that backtrack catastrophically). Absent it reads as `{}`: the gate of today.

*The `{failed_ids}` token* (GH-530): a form's `command` may carry it, once, as a bare word (not
quoted, not glued to other text). When the form reruns, the system replaces it with the ids
`test_id` read from the red run's own output, so no runner cache is involved: each id
shell-quoted, joined by one space, in the order the output named them, deduplicated, at most 50, and
no regex escaping (what `test_id` captures is the id). Fallbacks, never a truncation: an id holding
a `{base}`, `{workers}` or `{failed_ids}` token, a backtick, `{{`, `}}`, `<!--`, `-->` or a control
character, or ids whose quoted join passes 32768 bytes, make the whole check command rerun. The
token is refused at load in every other command key. A form without it runs as written. For
Playwright's list reporter, `test_id` captures the `file:line` of a `›` line, without the `:col`
(from the `✘` line and the numbered summary, deduplicated):
`(?m)^(?:  ✘ +\d+ | +\d+\) | +)\[[^\]]+\] › (\S+?:\d+):\d+ ›`, with the command
`npx playwright test {failed_ids}`.

*The worker count* (GH-927): a check takes its worker count from `{workers}` or `CHECK_WORKERS`
(`PYTEST_XDIST_AUTO_NUM_WORKERS` for pytest-xdist's `-n auto`), never from a literal such as
`-n 8` or `--maxWorkers=8`. Under `parallel_checks` each check gets its equal slice of the gate's
share, the same number in its env and in `{workers}`. Role sessions, whose Bash runs outside any
gate, get `ROLE_WORKERS` through `CHECK_WORKERS`, `PYTEST_XDIST_AUTO_NUM_WORKERS` and
`VITEST_MAX_WORKERS`. A literal count is capped by none of them.

*The CI flake block* (GH-464, ADR-0085): a job named under `ci` may print, for the tests its own
rerun found flaky, one line `agentic-flakes: {"v":1,"check":"<name>","tests":["<id>",...]}` per
check, where `<name>` is a name under `checks`. The `full_checks` CI path and the merge gate read it
(`GhCiLogs.flake_block`, from `gh run view --job --log`) only when the CI report is the judged
head's, and record it as flakes: the last block per job and check wins, a check not under `checks`
at the task's base commit is dropped, ids are capped at 50 and 200 characters each and an id with a
newline, backtick, `<!--`, `-->`, `{{` or `}}` is dropped, and a malformed line is dropped whole.
It is evidence from the head under test: it can add flake records, never change a verdict or a
merge.

**`ci_covers`**: optional (GH-453). A mapping of a check's name, which must also be under `checks`,
to `{job, failed}`: the name of the CI job that runs the same suite as a merge gate and the regex
of a failed line in the check's output. A full check that times out is deferred to that job only
when no line of its output matches `failed` (`presubmit.deferred_verdict`). The job need not be
under `ci`; the key is independent of `ci`, `rerun_checks` and `delivery_checks`. `failed` runs
inside the system's process, so it is bounded like `test_id`: it compiles, is at most 200
characters and has no quantified group containing a quantifier or an alternation; it needs no
capturing group. Absent it reads as an empty mapping: nothing is deferred.

**`ci_dispatch`**: optional (GH-462). A mapping of exactly `workflow`, the bare file name (`.yml`
or `.yaml`, no `/`) of a workflow under `.github/workflows/` on the task's base branch, and
`sha_input`, the name of the `workflow_dispatch` input that carries the head sha. It requires `ci`.
With it, a head that touches `.github/` -- which its own workflow cannot judge -- is judged by a
dispatched run of the base's workflow at that sha, and so is a head whose pushes to the CI ref get
no run (GH-531: an old branch whose own workflow lacks the trigger); without it the first runs the
local suite and the second escalates. The
accessor returns a `CiDispatch` or, absent, `None`. Both values are validated here, and the workflow
name is later handed to `gh workflow run`, so it can never be a path.

**`full_on_ci`**: optional. A non-empty list of distinct, non-blank check names: the checks whose
full form CI runs, on the integrated head. Each name must be declared under `checks` and under
`affected_checks`, and the key requires `ci`. Absent it reads as `()`. Present and empty, or any
shape that is not that, fails at load.

**`api_break_line`**: optional (GH-610). A mapping of exactly `prefix`, `check` and `step`, all
non-empty strings, `prefix` ending in `:`: the line (`Breaking-API:`) a pull request body must
carry for the task's approved API break, the CI check that fails without it and the name of the
step of that check's job that does. With it the system writes the line first in the body of its
own pull requests, puts it back when that step is red and the body lacks it, and never restarts a
task for that failure. The accessor returns an `ApiBreakLine` or, absent, `None`.

**`check_budgets`**: optional (GH-365). A mapping of a check's name, which must also be under
`checks`, to the seconds the check may take: a positive number (an int or a float, never a bool).
The budget is compared only by the once-per-task `full_checks` run on the integrated head, never by
the delivery gate or the merge, so the key requires `delivery_checks`, the tiers that create that
run. It is per check and never per tier: under `parallel_checks` a tier's wall time is not the sum
of its checks. Absent it reads as `{}`: no budget, every verdict as before. Present and empty, or
any shape that is not that, fails at load.

**`verifications`**, **`check_timeouts`** and **`not_ready_exit`**: optional (ADR-0065, addendum
GH-451). `verifications` maps a name to `{command, wall_s}`: a run longer than a Developer's
foreground step, which `run_check` takes to completion within `wall_s` seconds; its name may not
collide with a check's. `check_timeouts` maps a check's name to the wall, in seconds, that check
may take instead of `Configuration.check_timeout_s`. `not_ready_exit` maps a check's or a
verification's name to the exit code (1 to 255; the convention is 75) that says the environment
was not ready. Every name goes through `stack_checks.require_declared`, the one function that
also reads `check_budgets`, `delivery_checks`, `affected_checks` and `rerun_checks`. A wall
above the ceiling `Configuration.verification_wall_max_s` is refused at preflight, never
clipped. Absent they read as `{}`.

**`adr_naming`**: optional (GH-611). `numbered` or `dated`: whether the product names its ADRs
`NNNN-slug.md` or `yyyymmdd-slug.md`. The landing of a branch reads it at master, never from the
file names: on a `dated` product a branch's numbered ADR is renamed to the dated form instead of
renumbered. Absent it reads as `numbered`, the numbering of today; any other value fails at load.

**`performance`**: optional (GH-318, ADR-0059). A mapping of scenario name to the `seed` and
`measure` one-line commands, the `volume` and its `volume_unit` (`rows|days|months|years`)
they must run against, and the `limits` of its metrics (`{limit, unit: ms|queries|kb}`; the
metric's name ends with its unit's suffix). Read only by `agentic perf`: it never joins
`checks`, the presubmit, `affected_checks`, `ci` or the merge gate. Absent it reads as `{}`;
present and empty, or any shape that is not that, fails at load like `design`.

**`generated`**: optional (GH-592). A non-empty list of path globs the product generates, which
never count against a task's size budget, besides the lockfiles and the `docs.paths`. Each entry
goes through the same refusal as a `docs` path, so a glob that matches every path is refused at
load. Absent it reads as `()`.

**`hotspots`**, **`footprint_ignore`** and **`footprint_admission`**: optional (GH-1230), read by
nothing yet. The first two are non-empty lists of path globs, absent reading as `()`: `hotspots`
groups paths (two task footprints overlap when each has a path matching the same glob) and
`footprint_ignore` lists the paths that never enter a footprint. Each glob goes through
`master_gain.footprint_glob_refusal`, which refuses a glob that matches every path and one the
segment matcher cannot read, and a glob repeated within its key. `footprint_admission` is a strict
boolean, absent reading as `True`; `false` turns footprint-aware admission off.

**`merge_batch`**: optional, a strict boolean, absent reading as `False`. `true` lets several
approved pull requests land on one shared CI run: the poller composes the batch and the merge
verb reads it.

**`merge_inert`**: optional. A non-empty list of path globs the product promises none of its
checks reads: master's gain since a recorded check pass that touches only those paths cannot
change the pass, and the merge reuses it (ADR-0045, amendment). Each entry goes through
`master_gain.glob_refusal` at load, which refuses a glob that would whitelist everything. Absent
it reads as `()`: the merge gate of today. Present and empty, or a wrong shape, fails at load.

**`risk_areas`**: optional (GH-591). A non-empty list of `{id, description, paths?}`: the areas of
risk the product adds to the built-in ones for the PjM's classification. `id` is a lowercase
kebab-case slug, unique in the list and never one of the six built-in ids (`BUILTIN_RISK_IDS`);
`description` a non-empty single line; `paths` an optional non-empty list of non-empty fnmatch
globs, parsed and returned and matched by nothing yet. Absent it reads as `()`. Present and empty,
or any invalid shape, fails at load, so the Puerta de arranque refuses it before anything is spent.

**`security_paths`**: optional (GH-1585). A non-empty mapping from a security area id
(`process/domain/security_surface.py`) to a non-empty list of fnmatch globs the product adds to
that area's built-in ones, for the security surface the review derives. Globs only add: no value
removes or replaces a built-in pattern. Matching is case-sensitive, `*` crosses `/`, and `*/x`
misses an `x` at the root. The key is read at the task's base, so an edit governs from the next
task. Absent it reads as `{}`. An unknown area, an empty list or an unusable glob fails at load;
at review a key that cannot be read counts as every area.

**`docs`**: optional. A mapping of `generate`, the one-line command that rewrites every generated
doc artifact, and `paths`, the non-empty list of globs it owns. With it the system adds one check,
`docs`, last in `checks` (and in `delivery_checks` when that is declared): it runs `generate`,
fails when that leaves anything changed or untracked under the owned paths, and puts them back as
HEAD has them on every exit, pass or fail. The name is reserved: a declared check called `docs`
fails at load. Every path is validated, because the check deletes what it matches: not absolute,
no `..` or `.` segment, not starting with `:`, a non-empty literal prefix (the text before the
first `*?[`), and no overlap, in either direction, with `docs/adr`, `.agentic` or `.git`. With
`parallel_checks: true`, no declared command may name an owned path's literal prefix. The command
is built here and nowhere else (`docs_command`). Absent it reads as `None`: every answer as before.
`docs.mode` is `commit` (the default, all of the above) or `validate` (GH-603): the check then only
fails when `generate` exits non-zero, restores the owned paths on every exit and never prints
`DOCS_STALE`, while the system keeps those paths out of every feature branch. Any other value, or
a non-string, fails at load. Like the rest of the stack it is read at the task's base: a branch
that adds `mode: validate` stays in `commit` until the next task.

The name is the one part that is not read at the task's base. It says *who* the repository
is, not what held at a commit: read at the base, a task older than the key would resume
into a run with no name, and a rename mid-task would split one task's samples across two
labels. It is also the only key the product cannot derive from anything else — a directory
name changes when someone clones under another name, and a remote changes on a fork —
which is why it is declared and not guessed.
"""

from __future__ import annotations

import importlib
import posixpath
import re
import shlex
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, Protocol, TypeGuard

from agentic.core.process.domain import master_gain
from agentic.core.process.domain import performance as perf
from agentic.core.process.domain.design import (
    Capture,
    Design,
    Visual,
    VisualScreen,
    VisualSize,
)
from agentic.core.process.domain.docs import Docs
from agentic.core.process.domain.master_gain import footprint_glob_refusal as footprint_glob_refusal
from agentic.core.process.domain.presubmit import (
    FAILED_IDS_TOKEN,
    ApiBreakLine,
    CiCover,
    CiDispatch,
    RerunForm,
)
from agentic.core.process.domain.presubmit import FlakeGate as FlakeGate
from agentic.core.process.domain.run_check import Verification
from agentic.core.process.domain.security_surface import SECURITY_AREAS, SecurityArea
from agentic.core.process.domain.suppressions import Forbidden
from agentic.core.process.domain.task_path import usable_glob

from . import stack_checks

# What a product copies to start, shown by the error when it declared nothing. It is a
# template and no longer a default: no run ever falls back to it (issue #36).
TEMPLATE = Path(__file__).resolve().parent / "stack.yaml"
OVERLAY = Path(".agentic/stack.yaml")
# Every key the file may declare. An unknown one is a typo, not an extension: a product
# that misspells `checks` would otherwise run with half a stack and never know.
KEYS = (
    "product",
    "setup",
    "checks",
    "witness",
    "parallel_checks",
    "affected_checks",
    "affected_fallback",
    "delivery_checks",
    "forbidden",
    "design",
    "ci",
    "performance",
    "rerun_checks",
    "ci_covers",
    "ci_dispatch",
    "full_on_ci",
    "api_break_line",
    "check_budgets",
    "merge_inert",
    "risk_areas",
    "security_paths",
    "docs",
    "generated",
    "verifications",
    "check_timeouts",
    "not_ready_exit",
    "adr_naming",
    "stacking",
    "hotspots",
    "footprint_ignore",
    "footprint_admission",
    "merge_disjoint",
    "merge_batch",
)
# The six risk ids every product has (GH-591). The process side defines its own `BUILTIN_RISKS`
# and a test pins the two equal: this tuple is only here so `risk_areas` can refuse a repeat.
BUILTIN_RISK_IDS = (
    "data-migration",
    "money-rounding",
    "authn-authz-sessions",
    "tenant-isolation",
    "user-data-deletion",
    "public-api-break",
)
RISK_AREA_KEYS = ("id", "description", "paths")
RISK_ID = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
# The reserved name of the check a `docs` block adds to `checks`: no other module builds it.
DOCS_CHECK = "docs"
# Every sub-key `docs` may declare, and the roots no owned path may overlap: the written
# ADRs, the system's own files and git's.
DOCS_KEYS = ("generate", "paths", "mode")
# The two values of `docs.mode`; the first is the default (ADR-0066, amendment).
DOCS_MODES = ("commit", "validate")
DOCS_PROTECTED_ROOTS = ("docs/adr", ".agentic", ".git")
GLOB_CHARACTERS = "*?["
# The line the docs check prints before the files a regeneration changed.
DOCS_STALE = "docs stale: commit these"
# The token an affected-only command carries where the task's base sha goes (ADR-0046).
BASE_TOKEN = "{base}"
# What a key that is declared but empty is told, after its source and its key (ADR-0046,
# addendum): the one wording, so the docs and the template can be checked against it.
EMPTY_DECLARATION = "is declared empty; leave the key out to declare none"
# Every sub-key `design` may declare (ADR-0040): the same "unknown is a typo" rule,
# one level down.
DESIGN_KEYS = ("prototype", "entry", "sample_app", "compare", "captures", "visual")
CAPTURE_KEYS = ("image", "screen", "paths")
# Every sub-key of `design.visual`, of one of its sizes and of one of its screens (GH-1527).
# All are required but those in the optional tuple.
VISUAL_KEYS = (
    "paths",
    "sizes",
    "themes",
    "capture",
    "criteria",
    "examples",
    "screens",
    "harness",
)
VISUAL_OPTIONAL_KEYS = ("calibration",)
VISUAL_SIZE_KEYS = ("name", "width", "height")
VISUAL_SCREEN_KEYS = ("screen", "paths", "states")
# The name is a label value in Prometheus and a variable in the dashboard: a slug keeps
# one product from arriving under two spellings and keeps the panels' regexes honest.
# Every sub-key one `performance` scenario declares, and the two of each limit (GH-318).
PERFORMANCE_KEYS = ("seed", "measure", "volume", "volume_unit", "limits")
LIMIT_KEYS = ("limit", "unit")
VOLUME_UNITS = ("rows", "days", "months", "years")
# Every sub-key one `rerun_checks` entry declares, and the longest `test_id` it accepts (ADR-0066).
RERUN_KEYS = ("command", "test_id")
# The `test_id` the `rerun_checks` documentation gives for Playwright's list reporter (GH-530):
# the `file:line` of a `›` line, without the `:col`, from the `✘` line and the numbered summary.
PLAYWRIGHT_TEST_ID = r"(?m)^(?:  ✘ +\d+ | +\d+\) | +)\[[^\]]+\] › (\S+?:\d+):\d+ ›"
TEST_ID_MAX_LENGTH = 200
# Every sub-key one `ci_covers` entry declares (GH-453).
COVER_KEYS = ("job", "failed")
# Every sub-key `api_break_line` declares (GH-610).
API_BREAK_KEYS = ("prefix", "check", "step")
# Every sub-key `ci_dispatch` declares (GH-462), and the shape of its `workflow`: a bare file
# name, so `gh workflow run` is never handed a path.
DISPATCH_KEYS = ("workflow", "sha_input")
WORKFLOW_FILE = re.compile(r"^[\w-][\w.-]*\.ya?ml$")
SLUG = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


class StackUnreadable(ValueError):
    """The stack cannot be read at the commit that decides: no such commit, or a file that is
    not YAML. A `ValueError`, so the CLI and the poller refuse with it. Outside the knowledge
    context it is always named with its module: `poll.py` has its own `StackUnreadable`."""


class NotDeclared(StackUnreadable):
    """The product declares no stack at the commit that decides. A `ValueError`, so the
    CLI refuses with it."""


def not_declared(source: object) -> NotDeclared:
    return NotDeclared(
        f"{source}: the product declares no stack, and the system has no default to fall "
        f"back on (issue #36). Write {OVERLAY} and commit it:\n\n"
        + TEMPLATE.read_text(encoding="utf-8")
    )


def product(data: object, source: object) -> str:
    """The name the product goes by, the label every run of it carries (issue #47).

    Required: a run whose samples land under no name, or under a name that changed when
    the checkout moved, poisons the very comparison the label exists for (README.md, 9)."""
    declared = _declared(data, source)
    name = declared.get("product")
    if not isinstance(name, str) or not SLUG.match(name.strip()):
        raise ValueError(
            f"{source}: expected `product`, the name this product goes by, as a slug "
            "(lowercase letters, digits and dashes). It labels every span and every "
            "metric of a run, so two products never add up (issue #47)."
        )
    return name.strip()


def checks(data: object, source: object) -> dict[str, str]:
    """Check name -> command, in the file's order. A product that declares no check has
    declared nothing, which is an error, not the default."""
    found = _commands(_declared(data, source), source, "checks")
    block = docs(data, source)
    if block is None:
        return found
    if DOCS_CHECK in found:
        raise ValueError(
            f"{source}: a check named `{DOCS_CHECK}` is declared under `checks`, but with a "
            f"`docs` block `{DOCS_CHECK}` is reserved for the check the system builds from it"
        )
    return {**found, DOCS_CHECK: docs_command(block)}


def docs(data: object, source: object) -> Docs | None:
    """The optional `docs` block: the one-line `generate` command that rewrites every
    generated doc artifact and the `paths` it owns, validated at load.

    Absent is `None`, a product that declares no generated docs. Present, it is a mapping of
    `generate` and `paths` and optionally `mode`; every owned path goes through
    `_path_refusal`, because the docs check removes and restores what it matches, and
    `parallel_checks` is refused when a declared command reads an owned path, which the
    restore could race with."""
    declared = _declared(data, source)
    if "docs" not in declared:
        return None
    found = _declared_nonempty(declared, source, "docs")
    if not isinstance(found, dict):
        raise ValueError(f"{source}: expected `docs`, a mapping of {DOCS_KEYS}")
    if unknown := [key for key in found if key not in DOCS_KEYS]:
        raise ValueError(
            f"{source}: unknown key(s) {', '.join(sorted(map(str, unknown)))} under `docs`; "
            f"expected {DOCS_KEYS}"
        )
    generate = found.get("generate")
    if not isinstance(generate, str) or not generate.strip() or "\n" in generate.strip():
        raise ValueError(
            f"{source}: expected `generate` under `docs`, a non-blank one-line command"
        )
    _misplaced_failed_ids(generate, "docs", source)
    mode = found.get("mode", "commit")
    if not isinstance(mode, str) or mode not in DOCS_MODES:
        raise ValueError(
            f"{source}: expected `mode` under `docs` to be one of {DOCS_MODES}, got {mode!r}"
        )
    entries = found.get("paths")
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"{source}: expected `paths` under `docs`, a non-empty list of globs")
    if not all(isinstance(entry, str) and entry.strip() for entry in entries):
        raise ValueError(f"{source}: expected `paths` under `docs` to hold non-blank strings")
    paths = tuple(entry.strip() for entry in entries)
    for path in paths:
        if reason := _path_refusal(path):
            raise ValueError(f"{source}: {path!r} under `docs` `paths` is refused: {reason}")
    if parallel_checks(data, source):
        _refuse_readers_of(paths, declared, source)
    return Docs(
        generate=generate.strip(), paths=paths, mode="validate" if mode == "validate" else "commit"
    )


def docs_pathspecs(block: Docs) -> tuple[str, ...]:
    """The owned paths as git `:(glob)` pathspecs, in declaration order: the one place that
    spells them, so every git command built from `docs.paths` shares the same semantics as
    the matcher `core.process.domain.docs.owned`."""
    return tuple(f":(glob){path}" for path in block.paths)


def generated(data: object, source: object) -> tuple[str, ...]:
    """The globs of the paths the product generates, besides `docs.paths` and the lockfiles:
    they never count against a task's size budget (`size_budget`, GH-592). Absent is `()`.
    Present, it is a non-empty list of non-blank globs, each through `_path_refusal` like a
    `docs` path, so a glob that matches every path (`*`, `**`, `**/*`) fails at load: it would
    exclude the whole tree from the budget."""
    declared = _declared(data, source)
    if "generated" not in declared:
        return ()
    found = _declared_nonempty(declared, source, "generated")
    if not isinstance(found, list) or not all(
        isinstance(glob, str) and glob.strip() for glob in found
    ):
        raise ValueError(f"{source}: expected `generated` to be a list of non-blank glob strings")
    globs = tuple(glob.strip() for glob in found)
    for glob in globs:
        if reason := _path_refusal(glob):
            raise ValueError(f"{source}: {glob!r} under `generated` is refused: {reason}")
    return globs


def docs_command(block: Docs) -> str:
    """The shell command of the reserved `docs` check, the only place that builds it (POSIX
    `sh`, every argument quoted, the owned paths as `:(glob)` pathspecs).

    It runs `generate` in a subshell, reads `git status --porcelain` over the owned paths,
    and then puts those paths back as HEAD has them, on every exit: unstaged, tracked files
    restored one pathspec at a time (a pathspec that matches no tracked file yet is not an
    error), untracked files removed. It exits 1 when `generate` failed or anything under the
    owned paths changed or appeared, printing `DOCS_STALE` and the porcelain lines.

    In `validate` mode the status is never read: the same restore runs on every exit and the
    command exits 1 only when `generate` did, printing `docs generate exited N`."""
    pathspecs = docs_pathspecs(block)
    specs = " ".join(shlex.quote(spec) for spec in pathspecs)
    restores = "\n".join(
        f"git checkout -q -- {shlex.quote(spec)} 2>/dev/null" for spec in pathspecs
    )
    if block.mode == "validate":
        return f"""(
{block.generate}
)
generated=$?
git reset -q HEAD -- {specs} 2>/dev/null
{restores}
git clean -fdq -- {specs}
if [ "$generated" -ne 0 ]; then echo "docs generate exited $generated"; exit 1; fi
exit 0
"""
    return f"""(
{block.generate}
)
generated=$?
stale=$(git status --porcelain --untracked-files=all -- {specs})
inspected=$?
git reset -q HEAD -- {specs} 2>/dev/null
{restores}
git clean -fdq -- {specs}
if [ "$generated" -ne 0 ]; then echo "docs generate exited $generated"; fi
if [ "$inspected" -ne 0 ]; then echo "docs: git status failed"; fi
if [ -n "$stale" ]; then echo {shlex.quote(DOCS_STALE)}; echo "$stale"; fi
if [ "$generated" -ne 0 ] || [ "$inspected" -ne 0 ] || [ -n "$stale" ]; then exit 1; fi
exit 0
"""


def _literal_prefix(path: str) -> str:
    """The text of an owned path before its first glob character."""
    for position, character in enumerate(path):
        if character in GLOB_CHARACTERS:
            return path[:position]
    return path


def _path_refusal(path: str) -> str | None:
    """Why an owned path may not be one, or None: the docs check deletes and restores what
    it matches, so an entry that could reach outside the docs, or the written ADRs, the
    system's files or git's, is refused. Judged on the literal prefix, both directions."""
    segments = path.split("/")
    if path.startswith("/"):
        return "it is absolute"
    if ".." in segments:
        return "it has a `..` segment"
    if "." in segments:
        return "it has a `.` segment; write the path without it"
    if path.startswith(":"):
        return "it starts with `:`, a pathspec magic of git's"
    prefix = _literal_prefix(path)
    if not prefix:
        return "it has an empty literal prefix: it would match the whole repository"
    for root in DOCS_PROTECTED_ROOTS:
        if prefix.startswith(root) or root.startswith(prefix):
            return f"its literal prefix {prefix!r} overlaps `{root}`, which is not generated"
    return None


def _refuse_readers_of(paths: tuple[str, ...], declared: dict[str, Any], source: object) -> None:
    """Under `parallel_checks`, no declared command may name an owned path: the docs check
    restores those paths while the others run. Reads the raw declaration, tolerating any
    shape, because the malformed ones are the business of their own loaders."""
    rerun = declared.get("rerun_checks")
    forms = {
        name: body.get("command")
        for name, body in (rerun.items() if isinstance(rerun, dict) else ())
        if isinstance(body, dict)
    }
    for key, group in (
        ("checks", declared.get("checks")),
        ("affected_checks", declared.get("affected_checks")),
        ("rerun_checks", forms),
    ):
        for name, command in group.items() if isinstance(group, dict) else ():
            if not isinstance(command, str):
                continue
            for path in paths:
                if (prefix := _literal_prefix(path)) in command:
                    raise ValueError(
                        f"{source}: {name!r} under `{key}` reads the owned path {path!r} "
                        f"(it contains {prefix!r}), and with `parallel_checks` the `docs` check "
                        "restores that path while it runs"
                    )


def _known_checks(data: object, source: object) -> dict[str, str]:
    """Every check the product has, the declared ones and the reserved `docs`: the mapping
    each name validator reads."""
    return checks(data, source)


def setup(data: object, source: object) -> dict[str, str]:
    """Setup step -> command, in the file's order, run once when a checkout is born.

    Empty when the product declares none, which is a product that prepares nothing, not
    an error: a Go product or one without dependencies has nothing to do here. Declared
    but empty is a half-written file, and that does fail."""
    declared = _declared(data, source)
    return _commands(declared, source, "setup") if "setup" in declared else {}


def witness(data: object, source: object) -> str | None:
    """The command with which the product says where the code its checks just measured
    lives (process glossary: Testigo del checkout), run by the presubmit in the
    Developer's checkout before them. Optional: a key absent is a product that declares
    none, and `None` -- never `""`, which this never returns -- is that answer's only
    spelling. A scalar, not a mapping like `checks` and `setup`: one testigo, one
    verdict, no name to declare, so it does not go through `_commands`, which is shaped
    for mappings. Declared but blank or not a string is the same half-written-file
    error `setup` raises for an empty step."""
    declared = _declared(data, source)
    if "witness" not in declared:
        return None
    value = declared["witness"]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{source}: expected a command for `witness`, a non-empty string")
    _misplaced_failed_ids(value, "witness", source)
    return value.strip()


def parallel_checks(data: object, source: object) -> bool:
    """Whether the product lets its declared checks run concurrently (ADR-0044).

    Opt-in: a key absent is `False`, the serial gate of today. Present, it must be a real
    bool -- `isinstance`, so `1` and `"true"` are refused and not coerced -- the same
    "declared but broken" rule `witness` follows: a typo that quietly read as a no would
    leave a product serial while it believes it is parallel, and one that read as a yes
    would race checks that share a port."""
    declared = _declared(data, source)
    if "parallel_checks" not in declared:
        return False
    value = declared["parallel_checks"]
    if not isinstance(value, bool):
        raise ValueError(f"{source}: expected `parallel_checks` to be true or false, a boolean")
    return value


ADR_NAMINGS = ("numbered", "dated")


def adr_naming(data: object, source: object) -> Literal["numbered", "dated"]:
    """How the product names its ADRs (GH-611): `numbered` (`NNNN-slug.md`) or `dated`
    (`yyyymmdd-slug.md`). A key absent is `numbered`, every product of today; present, it must be
    one of the two words, spelt so: a typo that quietly read as `numbered` would leave a dated
    product renumbering its ADRs, the loop the key exists to end."""
    declared = _declared(data, source)
    if "adr_naming" not in declared:
        return "numbered"
    value = declared["adr_naming"]
    if value == "dated":
        return "dated"
    if value == "numbered":
        return "numbered"
    raise ValueError(f"{source}: expected `adr_naming` to be one of {ADR_NAMINGS}, not {value!r}")


def stacking(data: object, source: object) -> bool:
    """Whether the product lets a part start on its Ready same-split parent's branch (GH-858,
    ADR-0103, ADR-0104). Opt-in: a key absent is `False`, the launch of today. Present, it must
    be a real bool -- `isinstance`, so `1` and `"true"` are refused and not coerced: a typo that
    quietly read as a no would leave a product waiting the way it did before, and one read as a
    yes would start parts on a branch nobody asked to build on. Not a version pin."""
    declared = _declared(data, source)
    if "stacking" not in declared:
        return False
    value = declared["stacking"]
    if not isinstance(value, bool):
        raise ValueError(f"{source}: expected `stacking` to be true or false, a boolean")
    return value


def _footprint_globs(
    declared: dict[str, Any], source: object, key: str, label: str | None = None
) -> tuple[str, ...]:
    """The globs under `key`, in file order, stripped and kept as declared. Absent is `()`;
    present, a non-empty list of non-blank strings (`[]` and `null` are `EMPTY_DECLARATION`),
    each through `footprint_glob_refusal`, none repeated exactly. `label` is the name the
    messages give the key, when `key` alone does not say where it is."""
    name = label or key
    if key not in declared:
        return ()
    found = _declared_nonempty(declared, source, key)
    if not isinstance(found, list) or not all(
        isinstance(glob, str) and glob.strip() for glob in found
    ):
        raise ValueError(f"{source}: expected `{name}` to be a list of non-blank glob strings")
    globs = tuple(glob.strip() for glob in found)
    for position, glob in enumerate(globs):
        if glob in globs[:position]:
            raise ValueError(f"{source}: {glob!r} under `{name}` is declared twice")
        if reason := footprint_glob_refusal(glob):
            raise ValueError(f"{source}: {glob!r} under `{name}` is refused: {reason}")
    return globs


def hotspots(data: object, source: object) -> tuple[str, ...]:
    """The globs that group paths for the footprint comparison: two task footprints overlap
    when each has some path matching the same hotspot glob (GH-1230). Absent is `()`. Nothing
    reads it yet. Overlapping hotspots are allowed, and two spellings that normalise to the same
    glob both load: comparing globs is the later part's business, never textual."""
    return _footprint_globs(_declared(data, source), source, "hotspots")


def footprint_ignore(data: object, source: object) -> tuple[str, ...]:
    """The globs of the paths that never enter a task's footprint, the append-only files such as
    glossaries and ADRs (GH-1230). Absent is `()`. Nothing reads it yet. The same rules as
    `hotspots`: overlap is allowed, comparing globs is the later part's business."""
    return _footprint_globs(_declared(data, source), source, "footprint_ignore")


def footprint_admission(data: object, source: object) -> bool:
    """The kill switch of footprint-aware admission (GH-1230). Absent is `True`; present, it
    must be a real bool -- `isinstance`, so `null`, `1` and `"true"` are refused and not
    coerced, as `stacking` does. The `True` default holds only while nothing reads the key:
    the part that adds the first reader decides it again."""
    declared = _declared(data, source)
    if "footprint_admission" not in declared:
        return True
    value = declared["footprint_admission"]
    if not isinstance(value, bool):
        raise ValueError(f"{source}: expected `footprint_admission` to be true or false, a boolean")
    return value


def merge_disjoint(data: object, source: object) -> bool:
    """Whether a merge may rely on the pull request's green checks when master's delta since
    that pass is disjoint from the pull request's paths. Opt-in: a key absent is `False`, the
    merge of today. Present, it must be a real bool -- `isinstance`, so `1` and `"true"` are
    refused and not coerced: a typo that read as a yes would let a merge skip checks nobody
    agreed to skip. Not a version pin."""
    declared = _declared(data, source)
    if "merge_disjoint" not in declared:
        return False
    value = declared["merge_disjoint"]
    if not isinstance(value, bool):
        raise ValueError(f"{source}: expected `merge_disjoint` to be true or false, a boolean")
    return value


def merge_batch(data: object, source: object) -> bool:
    """Whether several approved pull requests may land on one shared CI run. Opt-in: a key
    absent is `False`, one landing per run. Present, it must be a real bool, as
    `merge_disjoint` does: a typo never reads as a yes. The poller composes the batch and the
    merge verb reads it."""
    declared = _declared(data, source)
    if "merge_batch" not in declared:
        return False
    value = declared["merge_batch"]
    if not isinstance(value, bool):
        raise ValueError(f"{source}: expected `merge_batch` to be true or false, a boolean")
    return value


def ci(data: object, source: object) -> tuple[str, ...]:
    """The check-run names that gate a merge when the product trusts its GitHub CI
    (ADR-0045, GH-216 amendment), in the file's order.

    Opt-in: a key absent is `()`, a product that keeps the local merge gate as it is.
    Present, it is a non-empty list of distinct non-empty strings: a declared name that
    can never match, or that matches twice, is a gate that quietly waits forever or counts
    one run twice, so every shape that is not that fails at load, naming the key."""
    declared = _declared(data, source)
    if "ci" not in declared:
        return ()
    found = declared["ci"]
    if not isinstance(found, list) or not found:
        raise ValueError(f"{source}: expected `ci`, a non-empty list of check-run names")
    names: list[str] = []
    for item in found:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{source}: expected non-empty check-run names under `ci`")
        names.append(item.strip())
    if len(set(names)) != len(names):
        raise ValueError(f"{source}: `ci` declares the same check-run name twice")
    return tuple(names)


def merge_inert(data: object, source: object) -> tuple[str, ...]:
    """The globs of the paths master may gain without a recorded check pass going stale, in
    file order. Absent is `()`. Present, it is a non-empty list of non-blank strings, none
    refused by `master_gain.glob_refusal`: a glob that quietly whitelisted everything would
    skip checks the product believes run, so every refusal fails at load with its reason."""
    declared = _declared(data, source)
    if "merge_inert" not in declared:
        return ()
    found = _declared_nonempty(declared, source, "merge_inert")
    if not isinstance(found, list) or not all(
        isinstance(glob, str) and glob.strip() for glob in found
    ):
        raise ValueError(f"{source}: expected `merge_inert` to be a list of non-blank glob strings")
    globs = tuple(glob.strip() for glob in found)
    for glob in globs:
        if reason := master_gain.glob_refusal(glob):
            raise ValueError(f"{source}: {glob!r} under `merge_inert` is refused: {reason}")
    return globs


def risk_areas(data: object, source: object) -> tuple[DeclaredRiskArea, ...]:
    """The areas of risk the product declares, in file order. Absent is `()`. Present, a
    non-empty list of mappings of `id`, `description` and optionally `paths`; any other shape
    fails at load naming `risk_areas` and the offending entry."""
    declared = _declared(data, source)
    if "risk_areas" not in declared:
        return ()
    found = _declared_nonempty(declared, source, "risk_areas")
    if not isinstance(found, list):
        raise ValueError(f"{source}: expected `risk_areas` to be a list of areas of risk")
    areas: list[DeclaredRiskArea] = []
    for entry in found:
        area = _risk_area(entry, source)
        if any(area.id == earlier.id for earlier in areas):
            raise ValueError(f"{source}: {area.id!r} under `risk_areas` is declared twice")
        areas.append(area)
    return tuple(areas)


def _risk_area(entry: object, source: object) -> DeclaredRiskArea:
    where = f"{source}: {entry!r} under `risk_areas`"
    if not isinstance(entry, dict):
        raise ValueError(f"{where} is not a mapping of `id`, `description` and `paths`")
    if unknown := [key for key in entry if key not in RISK_AREA_KEYS]:
        raise ValueError(
            f"{where} has unknown key(s) {', '.join(sorted(map(str, unknown)))}; "
            f"expected {RISK_AREA_KEYS}"
        )
    identifier = entry.get("id")
    if not isinstance(identifier, str) or not RISK_ID.fullmatch(identifier):
        raise ValueError(f"{where} needs an `id` that is a lowercase kebab-case slug")
    where = f"{source}: {identifier!r} under `risk_areas`"
    if identifier in BUILTIN_RISK_IDS:
        raise ValueError(f"{where} is a built-in risk id; declare another")
    description = entry.get("description")
    if not isinstance(description, str) or not description.strip():
        raise ValueError(f"{where} needs a non-empty `description`")
    if "\n" in description.strip() or "\r" in description:
        raise ValueError(f"{where} needs a one-line `description`")
    paths: tuple[str, ...] = ()
    if "paths" in entry:
        globs = entry["paths"]
        if not isinstance(globs, list) or not globs:
            raise ValueError(f"{where} needs `paths` to be a non-empty list of globs")
        if not all(isinstance(glob, str) and glob.strip() for glob in globs):
            raise ValueError(f"{where} needs every glob under `paths` to be a non-empty string")
        paths = tuple(glob.strip() for glob in globs)
    return DeclaredRiskArea(identifier, description.strip(), paths)


def security_paths(data: object, source: object) -> dict[SecurityArea, tuple[str, ...]]:
    """The globs the product adds to each security area, in file order. Absent is `{}`.
    Present, a non-empty mapping of area id to a non-empty list of usable globs; any other
    shape fails at load naming `security_paths`, the offending entry and the valid areas."""
    declared = _declared(data, source)
    if "security_paths" not in declared:
        return {}
    found = _declared_nonempty(declared, source, "security_paths")
    areas = f"the areas are {', '.join(SECURITY_AREAS)}"
    if not isinstance(found, dict):
        raise ValueError(
            f"{source}: expected `security_paths` to be a mapping of area to globs; {areas}"
        )
    paths: dict[SecurityArea, tuple[str, ...]] = {}
    for name, globs in found.items():
        where = f"{source}: {name!r} under `security_paths`"
        area = next((known for known in SECURITY_AREAS if known == name), None)
        if area is None:
            raise ValueError(f"{where} is not a security area; {areas}")
        if not isinstance(globs, list) or not globs:
            raise ValueError(f"{where} needs a non-empty list of globs; {areas}")
        kept: list[str] = []
        for glob in globs:
            if not isinstance(glob, str) or not glob.strip():
                raise ValueError(f"{where} has {glob!r}, not a non-blank string; {areas}")
            if not usable_glob(glob.strip()):
                raise ValueError(f"{where} has {glob!r}, not a usable glob; {areas}")
            kept.append(glob.strip())
        paths[area] = tuple(kept)
    return paths


def affected_checks(data: object, source: object) -> dict[str, str]:
    """Check name -> its affected-only command, in the file's order (ADR-0046).

    Empty when the product declares none: the gate of today, byte for byte. Present, every
    entry is a command that the gate can substitute `{base}` into and the reviewer's
    permission rule can prefix: it carries the literal token and does not start with it.
    A name that is not a declared check is refused, because it would never run and the
    product would believe it did."""
    declared = _declared(data, source)
    if "affected_checks" not in declared:
        return {}
    _declared_nonempty(declared, source, "affected_checks")
    found = _commands(declared, source, "affected_checks")
    known = _known_checks(data, source)
    for name, command in found.items():
        stack_checks.require_declared(name, "affected_checks", known, source)
        if BASE_TOKEN not in command:
            raise ValueError(
                f"{source}: the command for {name!r} under `affected_checks` has no "
                f"{BASE_TOKEN} token to carry the task's base"
            )
        if command.startswith(BASE_TOKEN):
            raise ValueError(
                f"{source}: the command for {name!r} under `affected_checks` must not "
                f"start with {BASE_TOKEN}: the reviewer is allowed the prefix before it"
            )
    return found


def affected_fallback(data: object, source: object) -> tuple[str, ...]:
    """The globs whose change forces the full form of every check (ADR-0046), in file
    order. Absent is `()`. Present and empty (`[]`, or a key with no value) is a
    half-written declaration and fails here, like `ci`, `forbidden` and `setup`: leave the
    key out to declare none. Anything that is not a list of non-blank strings fails too."""
    declared = _declared(data, source)
    if "affected_fallback" not in declared:
        return ()
    found = _declared_nonempty(declared, source, "affected_fallback")
    if not isinstance(found, list) or not all(
        isinstance(glob, str) and glob.strip() for glob in found
    ):
        raise ValueError(
            f"{source}: expected `affected_fallback` to be a list of non-blank glob strings"
        )
    return tuple(glob.strip() for glob in found)


def delivery_checks(data: object, source: object) -> tuple[str, ...]:
    """The names of the checks the delivery gate runs, the fast tier, in the file's order.

    Absent is `()`: no tiers, the gate of today. Present, it is a non-empty list of distinct
    non-blank names, every one a check declared under `checks`: a name that is not one would
    never run, and the product would believe its gate did. A list equal to all of `checks`
    is valid. Every shape that is not that fails at load, naming the key."""
    declared = _declared(data, source)
    if "delivery_checks" not in declared:
        return ()
    found = _declared_nonempty(declared, source, "delivery_checks")
    if not isinstance(found, list):
        raise ValueError(f"{source}: expected `delivery_checks`, a list of check names")
    names: list[str] = []
    for item in found:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{source}: expected non-blank check names under `delivery_checks`")
        names.append(item.strip())
    known = _known_checks(data, source)
    for position, name in enumerate(names):
        if name in names[:position]:
            raise ValueError(f"{source}: {name!r} is declared twice under `delivery_checks`")
        stack_checks.require_declared(name, "delivery_checks", known, source)
    if docs(data, source) is not None and DOCS_CHECK not in names:
        names.append(DOCS_CHECK)
    return tuple(names)


def rerun_checks(data: object, source: object) -> dict[str, RerunForm]:
    """Check name -> its failed-tests-only form, in the file's order (ADR-0066).

    Empty when the product declares none. Present, every entry is `{command, test_id}`, its
    check is declared under `checks`, the product declares `delivery_checks`, and `test_id`
    passes `_test_id_refusal`. Every shape that is not that fails at load, naming the key."""
    declared = _declared(data, source)
    if "rerun_checks" not in declared:
        return {}
    found = _declared_nonempty(declared, source, "rerun_checks")
    if not isinstance(found, dict):
        raise ValueError(f"{source}: expected `rerun_checks`, a mapping of checks to forms")
    if not delivery_checks(data, source):
        raise ValueError(
            f"{source}: `rerun_checks` requires `delivery_checks`: a form skips tests, and "
            "only the full run on the integrated head that tier guarantees covers them"
        )
    known = _known_checks(data, source)
    forms: dict[str, RerunForm] = {}
    for name, body in found.items():
        stack_checks.require_declared(name, "rerun_checks", known, source)
        forms[name] = _rerun_form(name, body, source)
    return forms


def ci_covers(data: object, source: object) -> Mapping[str, CiCover]:
    """Check name -> the CI job that runs the same suite and the pattern of a failed line in
    its output, in the file's order (GH-453), read-only.

    Empty when the product declares none. Present, a non-empty mapping whose every name is a
    check declared under `checks` and every entry is `{job, failed}`: `job` a non-empty
    string (it need not be one of `ci`: it is the job that runs the suite) and `failed` a
    pattern that passes `_failed_refusal`. Independent of `ci`, `rerun_checks` and
    `delivery_checks`. Every shape that is not that fails at load, naming the key."""
    declared = _declared(data, source)
    if "ci_covers" not in declared:
        return MappingProxyType({})
    found = _declared_nonempty(declared, source, "ci_covers")
    if not isinstance(found, dict):
        raise ValueError(f"{source}: expected `ci_covers`, a mapping of checks to jobs")
    known = _known_checks(data, source)
    covers: dict[str, CiCover] = {}
    for name, body in found.items():
        stack_checks.require_declared(name, "ci_covers", known, source)
        covers[name] = _ci_cover(name, body, source)
    return MappingProxyType(covers)


def _ci_cover(name: str, body: object, source: object) -> CiCover:
    where = f"{source}: {name!r} under `ci_covers`"
    if not isinstance(body, dict):
        raise ValueError(f"{where} is not a mapping of {COVER_KEYS}")
    if unknown := [key for key in body if key not in COVER_KEYS]:
        raise ValueError(
            f"{source}: unknown key(s) {', '.join(sorted(map(str, unknown)))} under "
            f"`ci_covers`; expected {COVER_KEYS}"
        )
    for key in COVER_KEYS:
        value = body.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{where}: expected a non-empty `{key}`, which goes with the other")
    pattern = body["failed"]
    if reason := _failed_refusal(pattern):
        raise ValueError(f"{where}: `failed` {reason}")
    return CiCover(job=body["job"].strip(), failed=pattern)


def ci_dispatch(data: object, source: object) -> CiDispatch | None:
    """The workflow the system dispatches on the default branch to judge a head that touches
    `.github/` (GH-462) or whose pushes get no run (GH-531), and the input that carries the head
    sha. Absent is `None`: the first keeps today's local run, the second escalates.

    Present, a mapping of exactly `workflow` and `sha_input`, both non-empty strings, `workflow`
    a bare `.yml`/`.yaml` file name (no `/`), and the product declares `ci`: a dispatch with no
    CI to read would judge nothing. Every shape that is not that fails at load, naming the key."""
    declared = _declared(data, source)
    if "ci_dispatch" not in declared:
        return None
    found = _declared_nonempty(declared, source, "ci_dispatch")
    if not isinstance(found, dict):
        raise ValueError(f"{source}: expected `ci_dispatch`, a mapping of {DISPATCH_KEYS}")
    if unknown := [key for key in found if key not in DISPATCH_KEYS]:
        raise ValueError(
            f"{source}: unknown key(s) {', '.join(sorted(map(str, unknown)))} under "
            f"`ci_dispatch`; expected {DISPATCH_KEYS}"
        )
    for key in DISPATCH_KEYS:
        value = found.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{source}: expected a non-empty `{key}` under `ci_dispatch`")
    workflow = found["workflow"].strip()
    if not WORKFLOW_FILE.match(workflow):
        raise ValueError(
            f"{source}: `workflow` under `ci_dispatch` must be a bare file name ending in "
            f".yml or .yaml, with no `/`; got {workflow!r}"
        )
    if not ci(data, source):
        raise ValueError(f"{source}: `ci_dispatch` requires `ci`: it judges what `ci` reads")
    return CiDispatch(workflow=workflow, sha_input=found["sha_input"].strip())


def full_on_ci(data: object, source: object) -> tuple[str, ...]:
    """The checks whose full form CI runs, on the integrated head, stripped and in the file's
    order. Absent is `()`. Present, every shape `stack_checks.parse_full_on_ci` refuses fails at
    load. Unlike `delivery_checks` it never adds `docs`: only the declared names come back."""
    declared = _declared(data, source)
    if "full_on_ci" not in declared:
        return ()
    found = _declared_nonempty(declared, source, "full_on_ci")
    return stack_checks.parse_full_on_ci(
        found,
        source,
        _known_checks(data, source),
        affected_checks(data, source),
        ci_declared=bool(ci(data, source)),
    )


def api_break_line(data: object, source: object) -> ApiBreakLine | None:
    """The line a pull request body must carry for an approved API break, the check that fails
    without it and its step (GH-610). Absent is `None`: the system writes no such line.

    Present, a mapping of exactly `prefix`, `check` and `step`, each a non-empty string, `prefix`
    ending in `:`. Every shape that is not that fails at load, naming the key."""
    declared = _declared(data, source)
    if "api_break_line" not in declared:
        return None
    found = _declared_nonempty(declared, source, "api_break_line")
    if not isinstance(found, dict):
        raise ValueError(f"{source}: expected `api_break_line`, a mapping of {API_BREAK_KEYS}")
    if unknown := [key for key in found if key not in API_BREAK_KEYS]:
        raise ValueError(
            f"{source}: unknown key(s) {', '.join(sorted(map(str, unknown)))} under "
            f"`api_break_line`; expected {API_BREAK_KEYS}"
        )
    for key in API_BREAK_KEYS:
        value = found.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{source}: expected a non-empty `{key}` under `api_break_line`")
    prefix = found["prefix"].strip()
    if not prefix.endswith(":"):
        raise ValueError(
            f"{source}: `prefix` under `api_break_line` must end in `:`; got {prefix!r}"
        )
    return ApiBreakLine(prefix=prefix, check=found["check"].strip(), step=found["step"].strip())


def check_budgets(data: object, source: object) -> dict[str, float]:
    """Check name -> the seconds it may take on the `full_checks` run, in the file's order
    (GH-365).

    Empty when the product declares none. Present, a non-empty mapping whose every name is a
    check declared under `checks` and every figure a positive int or float (never a bool), and
    the product declares `delivery_checks`: the budget is compared only on the once-per-task
    full run that tiers create. Every shape that is not that fails at load, naming the key."""
    declared = _declared(data, source)
    if "check_budgets" not in declared:
        return {}
    found = _declared_nonempty(declared, source, "check_budgets")
    tiered = bool(delivery_checks(data, source)) if isinstance(found, dict) else False
    return stack_checks.parse_check_budgets(found, source, _known_checks(data, source), tiered)


def verifications(data: object, source: object) -> dict[str, Verification]:
    """Verification name -> its command and wall, in the file's order (ADR-0065, addendum
    GH-451). Empty when the product declares none. Present, a non-empty mapping of
    `{command, wall_s}` whose names collide with no check; every other shape fails at load."""
    declared = _declared(data, source)
    if "verifications" not in declared:
        return {}
    found = _declared_nonempty(declared, source, "verifications")
    parsed = stack_checks.parse_verifications(found, source, _known_checks(data, source))
    for name, verification in parsed.items():
        _misplaced_failed_ids(verification.command, "verifications", source, name)
    return parsed


def check_timeouts(data: object, source: object) -> dict[str, float]:
    """Check name -> the wall, in seconds, the product gives it (ADR-0065, addendum GH-451).
    Empty when the product declares none: every check keeps `Configuration.check_timeout_s`.
    The ceiling is the system's and is read at preflight, not here."""
    declared = _declared(data, source)
    if "check_timeouts" not in declared:
        return {}
    found = _declared_nonempty(declared, source, "check_timeouts")
    return stack_checks.parse_check_timeouts(found, source, _known_checks(data, source))


def not_ready_exit(data: object, source: object) -> dict[str, int]:
    """Name of a check or a verification -> the exit code that says the environment was not
    ready (ADR-0065, addendum GH-451). Empty when the product declares none: no exit code
    reads as `not_ready`."""
    declared = _declared(data, source)
    if "not_ready_exit" not in declared:
        return {}
    found = _declared_nonempty(declared, source, "not_ready_exit")
    known = [*_known_checks(data, source), *verifications(data, source)]
    return stack_checks.parse_not_ready_exit(found, source, known)


def _bare_token(command: str) -> bool:
    """Whether `{failed_ids}` is in `command` exactly once, as a bare word: whitespace or the ends
    around it, and a word of its own once the shell has unquoted the command (so `'{failed_ids}'`
    and `'a {failed_ids} b'` are not). A command the shell could not split is not bare."""
    if command.count(FAILED_IDS_TOKEN) != 1:
        return False
    if not re.search(rf"(?:^|\s){re.escape(FAILED_IDS_TOKEN)}(?:\s|$)", command):
        return False
    try:
        return FAILED_IDS_TOKEN in shlex.split(command)
    except ValueError:
        return False


def _rerun_form(name: str, body: object, source: object) -> RerunForm:
    where = f"{source}: {name!r} under `rerun_checks`"
    if not isinstance(body, dict):
        raise ValueError(f"{where} is not a mapping of {RERUN_KEYS}")
    if unknown := [key for key in body if key not in RERUN_KEYS]:
        raise ValueError(
            f"{source}: unknown key(s) {', '.join(sorted(map(str, unknown)))} under "
            f"`rerun_checks`; expected {RERUN_KEYS}"
        )
    for key in RERUN_KEYS:
        value = body.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{where}: expected a non-empty `{key}`, which goes with the other")
    pattern = body["test_id"]
    if reason := _test_id_refusal(pattern):
        raise ValueError(f"{where}: `test_id` {reason}")
    command = body["command"].strip()
    if FAILED_IDS_TOKEN in command and not _bare_token(command):
        raise ValueError(
            f"{where}: {FAILED_IDS_TOKEN} must appear once in `command`, as its own word: "
            "not quoted, not glued to other text, not repeated"
        )
    return RerunForm(command=command, test_id=pattern)


# The opcodes of `re._parser` that repeat what they hold, and the one that picks between
# alternatives: the only two shapes `_test_id_refusal` looks for.
_REPEATS = ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT")


class _Tree(Protocol):
    """The part of `re._parser.SubPattern` the scanner reads: its items, each an opcode and
    its argument. The standard library ships no stub for the private module, so this is the
    shape the walk below is typed against, not `Any`."""

    @property
    def data(self) -> Sequence[tuple[object, object]]: ...


class _Parsed(_Tree, Protocol):
    @property
    def state(self) -> _State: ...


class _State(Protocol):
    @property
    def groups(self) -> int: ...


def _test_id_refusal(pattern: str) -> str | None:
    """Why a product's `test_id` may not run inside the system, or None. Structural, over the
    parse tree of `re._parser` (the standard library's own, so what is checked is what runs):
    a pattern that does not compile; one without exactly one capturing group; one longer than
    `TEST_ID_MAX_LENGTH`; a quantified group whose body contains another quantifier (`(a+)+`)
    or an alternation (`(a|ab)+`), the two shapes that backtrack catastrophically. Plain
    quantifiers (`\\S+`) and alternation outside a quantified group stay legal."""
    parsed = _parse_pattern(pattern)
    if isinstance(parsed, str):
        return parsed
    if parsed.state.groups != 2:
        return (
            f"has {parsed.state.groups - 1} capturing groups; expected exactly one capturing group"
        )
    return _catastrophic(parsed)


def _failed_refusal(pattern: str) -> str | None:
    """Why a product's `ci_covers` `failed` pattern may not run inside the system, or None
    (GH-453): the same bounds as `_test_id_refusal` (length, compiles, no quantified group
    containing a quantifier or an alternation, which also refuses every nested unbounded
    repeat), without its capturing-group rule: the pattern only has to match a line."""
    parsed = _parse_pattern(pattern)
    return parsed if isinstance(parsed, str) else _catastrophic(parsed)


def _parse_pattern(pattern: str) -> _Parsed | str:
    """The parse tree of `pattern`, or why it is refused for length or for not compiling."""
    if len(pattern) > TEST_ID_MAX_LENGTH:
        return (
            f"is {len(pattern)} characters long; expected at most {TEST_ID_MAX_LENGTH} characters"
        )
    parser = importlib.import_module("re._parser")
    try:
        re.compile(pattern)
        parsed: _Parsed = parser.parse(pattern)
    except (re.error, RecursionError, OverflowError) as exc:
        return f"does not compile: {exc}"
    return parsed


def _catastrophic(tree: _Tree) -> str | None:
    for opcode, value in tree.data:
        name = str(opcode)
        children = _parts(value)
        if name in _REPEATS:
            body = _parts(value)[-1]
            if _has(body, _REPEATS):
                return "has a quantified group that contains a quantifier; write it without one"
            if _has(body, ("BRANCH",)):
                return "has an alternation inside a quantified group; write it without one"
        for child in children:
            if (found := _catastrophic(child)) is not None:
                return found
    return None


def _has(tree: _Tree, names: tuple[str, ...]) -> bool:
    for opcode, value in tree.data:
        if str(opcode) in names:
            return True
        if any(_has(part, names) for part in _parts(value)):
            return True
    return False


def _is_tree(value: object) -> TypeGuard[_Tree]:
    """Whether one parsed item is itself a sub-pattern: it holds `data`, its items."""
    return hasattr(value, "data")


def _parts(value: object) -> list[_Tree]:
    """Every sub-pattern one parsed item holds, however the opcode nests it."""
    if _is_tree(value):
        return [value]
    if isinstance(value, tuple | list):
        return [part for item in value for part in _parts(item)]
    return []


def forbidden(data: object, source: object) -> tuple[Forbidden, ...]:
    """The suppressions this product forbids a Developer's Edit or Write from adding,
    declared under `forbidden`: a rule per entry, in file order -- the order the
    process domain's pure predicate (`process.domain.suppressions.denial`) tries them
    in, first match wins, so the reason a Developer reads is deterministic.

    Absent is a product that forbids none, legitimate like `setup`'s absence: a Go
    product, or one that genuinely forbids nothing, is not a half-written file.
    Present and empty, or any entry missing a piece, is: every failure below is a
    `ValueError` raised here, at load, so a broken declaration never reaches a hook at
    run time to fail open or fail closed on it."""
    declared = _declared(data, source)
    if "forbidden" not in declared:
        return ()
    found = declared["forbidden"]
    if not isinstance(found, list) or not found:
        raise ValueError(f"{source}: expected `forbidden`, a non-empty list of rules")
    return tuple(_forbidden_rule(entry, source, index) for index, entry in enumerate(found))


def design(data: object, source: object) -> Design | None:
    """The optional `design` block (ADR-0040, glossary: Diseño del producto): the
    static prototype's directory and entry screen, and the two optional commands --
    `sample_app` and `compare` -- a design role may run instead of a browser.

    Absent is a product that has not handed the human a prototype yet, the same
    legitimate absence `witness` has: `None`, never an error. Present, it validates
    like `forbidden`'s own entries: a non-mapping, a blank `prototype` or `entry`, a
    missing `entry`, a non-string or blank command, or an unknown sub-key all raise
    here, at load, so a broken declaration never reaches a lead mid-task."""
    declared = _declared(data, source)
    if "design" not in declared:
        return None
    found = _mapping(declared["design"], source, "design")
    if unknown := [key for key in found if key not in DESIGN_KEYS]:
        raise ValueError(
            f"{source}: unknown key(s) {', '.join(sorted(unknown))} under `design`; "
            f"expected {DESIGN_KEYS}"
        )
    prototype = found.get("prototype")
    if not isinstance(prototype, str) or not prototype.strip():
        raise ValueError(f"{source}: expected a non-empty `prototype` under `design`")
    entry = found.get("entry")
    if not isinstance(entry, str) or not entry.strip():
        raise ValueError(f"{source}: expected a non-empty `entry` under `design`")
    return Design(
        prototype=prototype.strip(),
        entry=entry.strip(),
        sample_app=_design_command(found, source, "sample_app"),
        compare=_design_command(found, source, "compare"),
        captures=_captures(found, source),
        visual=_visual(found, source),
    )


def _captures(found: dict[str, Any], source: object) -> tuple[Capture, ...]:
    """The optional `captures` under `design` (glossary: Dibujo aprobado): a non-empty
    list of `{image, screen, paths?}`, `paths` being `fnmatch` globs relative to the repo
    root. Read at the task's base commit, like the rest of the block.

    The check is textual only: it never touches the filesystem, never resolves a symlink
    and does not check that the image exists at the base commit (that is the departure
    check's job, not the loader's). `image` comes back through `posixpath.normpath`;
    `paths` come back as given. Every refusal is a `ValueError` naming the source."""
    if "captures" not in found:
        return ()
    entries = found["captures"]
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"{source}: expected `captures` under `design`, a non-empty list")
    captures: list[Capture] = []
    for index, entry in enumerate(entries):
        capture = _capture(entry, source, f"`captures[{index}]`")
        if any(seen.image == capture.image for seen in captures):
            raise ValueError(f"{source}: `captures[{index}]` repeats the image {capture.image!r}")
        if any(seen.screen == capture.screen for seen in captures):
            raise ValueError(f"{source}: `captures[{index}]` repeats the screen {capture.screen!r}")
        captures.append(capture)
    return tuple(captures)


def _capture(entry: object, source: object, where: str) -> Capture:
    if not isinstance(entry, dict):
        raise ValueError(f"{source}: expected a mapping for {where} under `captures`")
    if unknown := [key for key in entry if key not in CAPTURE_KEYS]:
        raise ValueError(
            f"{source}: unknown key(s) {', '.join(sorted(map(str, unknown)))} in {where} "
            f"under `captures`; expected {CAPTURE_KEYS}"
        )
    image = entry.get("image")
    if not isinstance(image, str) or not image.strip():
        raise ValueError(f"{source}: expected a non-empty `image` in {where} under `captures`")
    screen = entry.get("screen")
    if not isinstance(screen, str) or not screen.strip():
        raise ValueError(f"{source}: expected a non-empty `screen` in {where} under `captures`")
    paths: tuple[str, ...] = ()
    if "paths" in entry:
        declared = entry["paths"]
        if not isinstance(declared, list) or not declared:
            raise ValueError(
                f"{source}: expected `paths` in {where} under `captures`, a non-empty list"
            )
        for glob in declared:
            if not isinstance(glob, str) or not glob.strip():
                raise ValueError(
                    f"{source}: expected only non-empty strings in `paths` of {where} "
                    "under `captures`"
                )
            _repo_relative(glob.strip(), source, f"a `paths` entry of {where} under `captures`")
        paths = tuple(declared)
    return Capture(
        image=_capture_image(image.strip(), source, where), screen=screen.strip(), paths=paths
    )


def _capture_image(image: str, source: object, where: str) -> str:
    return _file_path(image, source, f"the `image` of {where} under `captures`")


def _file_path(path: str, source: object, what: str) -> str:
    """`path` normalised, refused unless it names a file of the repo: text only."""
    if path.endswith("/") or "\\" in path:
        raise ValueError(
            f"{source}: expected {what} to be a file path with `/` separators, got {path!r}"
        )
    normal = _repo_relative(path, source, what)
    if normal == ".":
        raise ValueError(f"{source}: expected {what} to name a file, got {path!r}")
    return normal


def _repo_relative(path: str, source: object, what: str) -> str:
    """`path` normalised, refused when it is absolute or climbs out with `..`: text only."""
    normal = posixpath.normpath(path)
    if posixpath.isabs(normal) or normal == ".." or normal.startswith("../"):
        raise ValueError(f"{source}: expected {what} relative to the repo root, got {path!r}")
    return normal


def _visual(found: dict[str, Any], source: object) -> Visual | None:
    """The optional `visual` under `design` (GH-1527): how the product's screens are looked
    at. Textual only, like `captures`: no file is ever checked to exist. Every refusal is a
    `ValueError` naming the source and the full location of the value."""
    if "visual" not in found:
        return None
    where = "design.visual"
    block = _exact_keys(found["visual"], source, where, VISUAL_KEYS, VISUAL_OPTIONAL_KEYS)
    sizes = tuple(
        _visual_size(entry, source, f"{where}.sizes[{index}]")
        for index, entry in enumerate(_visual_list(block, source, where, "sizes"))
    )
    themes = tuple(
        _visual_slug(theme, source, f"{where}.themes[{index}]")
        for index, theme in enumerate(_visual_list(block, source, where, "themes"))
    )
    screens = tuple(
        _visual_screen(entry, source, f"{where}.screens[{index}]")
        for index, entry in enumerate(_visual_list(block, source, where, "screens"))
    )
    _unrepeated([size.name for size in sizes], source, f"{where}.sizes", ".name")
    _unrepeated(themes, source, f"{where}.themes")
    _unrepeated([screen.screen for screen in screens], source, f"{where}.screens", ".screen")
    calibration = (
        _visual_file(block["calibration"], source, f"{where}.calibration")
        if "calibration" in block
        else None
    )
    return Visual(
        paths=_visual_globs(block, source, where, "paths"),
        sizes=sizes,
        themes=themes,
        capture=_visual_text(block["capture"], source, f"{where}.capture"),
        criteria=_visual_file(block["criteria"], source, f"{where}.criteria"),
        examples=_visual_file(block["examples"], source, f"{where}.examples"),
        screens=screens,
        harness=_visual_globs(block, source, where, "harness"),
        calibration=calibration,
    )


def _exact_keys(
    value: object,
    source: object,
    where: str,
    required: tuple[str, ...],
    optional: tuple[str, ...] = (),
) -> dict[str, Any]:
    """`value` as a mapping that holds every `required` key and no key outside `required` and
    `optional`."""
    if not isinstance(value, dict):
        raise ValueError(f"{source}: expected `{where}`, a mapping")
    known = (*required, *optional)
    if unknown := [key for key in value if key not in known]:
        named = ", ".join(f"`{where}.{key}`" for key in sorted(map(str, unknown)))
        raise ValueError(f"{source}: unknown key(s) {named}; expected {known}")
    if missing := [key for key in required if key not in value]:
        named = ", ".join(f"`{where}.{key}`" for key in missing)
        raise ValueError(f"{source}: missing key(s) {named}")
    return value


def _visual_list(block: dict[str, Any], source: object, where: str, key: str) -> list[object]:
    value = block[key]
    if not isinstance(value, list) or not value:
        raise ValueError(f"{source}: expected `{where}.{key}`, a non-empty list")
    return value


def _visual_size(entry: object, source: object, where: str) -> VisualSize:
    size = _exact_keys(entry, source, where, VISUAL_SIZE_KEYS)
    return VisualSize(
        name=_visual_slug(size["name"], source, f"{where}.name"),
        width=_visual_dimension(size["width"], source, f"{where}.width"),
        height=_visual_dimension(size["height"], source, f"{where}.height"),
    )


def _visual_screen(entry: object, source: object, where: str) -> VisualScreen:
    screen = _exact_keys(entry, source, where, VISUAL_SCREEN_KEYS)
    states = tuple(
        _visual_slug(state, source, f"{where}.states[{index}]")
        for index, state in enumerate(_visual_list(screen, source, where, "states"))
    )
    _unrepeated(states, source, f"{where}.states")
    return VisualScreen(
        screen=_visual_slug(screen["screen"], source, f"{where}.screen"),
        paths=_visual_globs(screen, source, where, "paths"),
        states=states,
    )


def _visual_globs(block: dict[str, Any], source: object, where: str, key: str) -> tuple[str, ...]:
    """The globs under `key`, as `_footprint_globs` reads them. An empty list is refused here
    first, since that key is required, and so is a trailing `/`: `master_gain.matches` would
    match no file inside the directory."""
    _visual_list(block, source, where, key)
    label = f"{where}.{key}"
    globs = _footprint_globs(block, source, key, label)
    for glob in globs:
        if glob.endswith("/"):
            raise ValueError(
                f"{source}: {glob!r} under `{label}` ends in `/` and matches no file inside "
                f"the directory; write {glob.rstrip('/') + '/**'!r}"
            )
    return globs


def _visual_slug(value: object, source: object, where: str) -> str:
    if not isinstance(value, str) or not SLUG.fullmatch(value):
        raise ValueError(
            f"{source}: expected `{where}` to be a slug (lowercase letters, digits and "
            f"dashes), got {value!r}"
        )
    return value


def _unrepeated(slugs: Sequence[str], source: object, where: str, key: str = "") -> None:
    for index, slug in enumerate(slugs):
        if slug in slugs[:index]:
            raise ValueError(f"{source}: `{where}[{index}]{key}` repeats {slug!r}")


def _visual_dimension(value: object, source: object, where: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{source}: expected `{where}`, an integer above 0, got {value!r}")
    return value


def _visual_text(value: object, source: object, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{source}: expected `{where}`, a non-blank string")
    return value.strip()


def _visual_file(value: object, source: object, where: str) -> str:
    return _file_path(_visual_text(value, source, where), source, f"`{where}`")


def performance(data: object, source: object) -> dict[str, perf.Scenario]:
    """Scenario name -> its declaration, in the file's order (GH-318). Empty when the key is
    absent. Every refusal is a `ValueError` naming the source, the scenario and the key, so
    a broken declaration fails at load and not in the middle of a measurement."""
    declared = _declared(data, source)
    if "performance" not in declared:
        return {}
    found = _declared_nonempty(declared, source, "performance")
    if not isinstance(found, dict):
        raise ValueError(f"{source}: expected `performance`, a mapping of scenarios")
    scenarios: dict[str, perf.Scenario] = {}
    for name, body in found.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{source}: expected a non-empty scenario name under `performance`")
        scenarios[name] = _scenario(name, body, source)
    return scenarios


def _scenario(name: str, body: object, source: object) -> perf.Scenario:
    where = f"{source}: scenario {name!r} under `performance`"
    if not isinstance(body, dict):
        raise ValueError(f"{where} is not a mapping")
    if unknown := [key for key in body if key not in PERFORMANCE_KEYS]:
        raise ValueError(
            f"{where} has unknown key(s) {', '.join(sorted(map(str, unknown)))}; "
            f"expected {PERFORMANCE_KEYS}"
        )
    if missing := [key for key in PERFORMANCE_KEYS if key not in body]:
        raise ValueError(f"{where} lacks `{missing[0]}`")
    commands: dict[str, str] = {}
    for key in ("seed", "measure"):
        command = body[key]
        if not isinstance(command, str):
            raise ValueError(f"{where}: expected a command for `{key}`, a one-line string")
        if reason := perf.command_refusal(command):
            raise ValueError(f"{where}: `{key}` is refused: {reason}")
        _misplaced_failed_ids(command, f"performance` `{key}", source, name)
        commands[key] = command.strip()
    volume = _positive(body["volume"])
    if volume is None:
        raise ValueError(f"{where}: expected `volume` to be a positive number")
    unit = body["volume_unit"]
    if unit not in VOLUME_UNITS:
        raise ValueError(f"{where}: expected `volume_unit` to be one of {', '.join(VOLUME_UNITS)}")
    return perf.Scenario(
        name=name,
        seed=commands["seed"],
        measure=commands["measure"],
        volume=volume,
        volume_unit=unit,
        limits=_limits(body["limits"], where),
    )


def _limits(found: object, where: str) -> dict[str, perf.Limit]:
    if not isinstance(found, dict) or not found:
        raise ValueError(f"{where}: expected `limits`, a non-empty mapping of metrics")
    limits: dict[str, perf.Limit] = {}
    for metric, entry in found.items():
        if (
            not isinstance(entry, dict)
            or set(entry) != set(LIMIT_KEYS)
            or (number := _positive(entry["limit"])) is None
            or (unit := _unit(entry["unit"])) is None
        ):
            raise ValueError(
                f"{where}: expected {metric!r} under `limits` to be "
                "{limit: a positive number, unit: ms|queries|kb}"
            )
        suffix = perf.UNIT_SUFFIX[unit]
        if not isinstance(metric, str) or not metric.endswith(suffix) or metric == suffix:
            raise ValueError(
                f"{where}: the metric {metric!r} under `limits` must end with {suffix}, "
                f"the suffix of its unit {unit}"
            )
        limits[metric] = perf.Limit(number, unit)
    return limits


def _unit(value: object) -> perf.Unit | None:
    """The limit unit a stack declared, or None for anything that is not one of the three."""
    if value == "ms":
        return "ms"
    if value == "queries":
        return "queries"
    if value == "kb":
        return "kb"
    return None


def _positive(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:  # an int too big for a float
        return None
    return number if 0 < number < float("inf") else None


def _design_command(found: dict[str, Any], source: object, key: str) -> str | None:
    if key not in found:
        return None
    value = found[key]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{source}: expected a command for `{key}` under `design`")
    return value.strip()


def _forbidden_rule(entry: object, source: object, index: int) -> Forbidden:
    where = f"`forbidden[{index}]`"
    if not isinstance(entry, dict):
        raise ValueError(f"{source}: expected a mapping for {where}")
    pattern = entry.get("pattern")
    if not isinstance(pattern, str) or not pattern.strip():
        raise ValueError(f"{source}: expected a non-empty `pattern` for {where}")
    try:
        compiled = re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"{source}: {where}'s `pattern` does not compile: {exc}") from exc
    extensions = entry.get("extensions")
    if not isinstance(extensions, list) or not extensions:
        raise ValueError(f"{source}: expected a non-empty `extensions` list for {where}")
    cleaned = []
    for ext in extensions:
        if not isinstance(ext, str) or not ext.strip():
            raise ValueError(f"{source}: expected non-empty extension strings for {where}")
        cleaned.append(ext.strip())
    reason = entry.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError(f"{source}: expected a non-empty `reason` for {where}")
    return Forbidden(pattern=compiled, extensions=frozenset(cleaned), reason=reason.strip())


def _declared(data: object, source: object) -> dict[str, Any]:
    declared = _mapping(data, source)
    if unknown := [key for key in declared if key not in KEYS]:
        raise ValueError(f"{source}: unknown key(s) {', '.join(sorted(unknown))}; expected {KEYS}")
    return declared


def split_declared(data: object, source: object) -> tuple[dict[str, Any], tuple[str, ...]]:
    """The declaration split into the keys this system knows and the names of those it does not,
    sorted. The one place that drops a top-level key, and only the git adapter calls it: a newer
    system's key must not stop an older one from reading the rest, while `_declared` stays
    strict. Keys inside a section are not touched. The same non-empty mapping as `_mapping`."""
    declared = _mapping(data, source)
    known = {key: value for key, value in declared.items() if key in KEYS}
    unknown = tuple(sorted(str(key) for key in declared if key not in KEYS))
    return known, unknown


def _declared_nonempty(declared: dict[str, Any], source: object, key: str) -> object:
    """`declared[key]`, refusing a value that is there but empty (`None`, `{}`, `[]`)."""
    value = declared[key]
    if value is None or (isinstance(value, dict | list) and not value):
        raise ValueError(f"{source}: `{key}` {EMPTY_DECLARATION}")
    return value


def _misplaced_failed_ids(
    command: str, key: str, source: object, name: object | None = None
) -> None:
    """Refuse `{failed_ids}` in a command that is not a `rerun_checks` form (GH-530): only a
    form is expanded, so anywhere else the token would reach the shell as literal text. Names the
    key, and the entry under it when there is one."""
    if FAILED_IDS_TOKEN in command:
        entry = f"{name!r} under " if name is not None else ""
        raise ValueError(
            f"{source}: {entry}`{key}` holds {FAILED_IDS_TOKEN}, which only a `rerun_checks` "
            "`command` takes"
        )


def _commands(declared: dict[str, Any], source: object, key: str) -> dict[str, str]:
    found = _mapping(declared.get(key), source, key)
    for name, command in found.items():
        if not isinstance(command, str) or not command.strip():
            raise ValueError(f"{source}: expected a command for {name!r} under `{key}`")
        _misplaced_failed_ids(command, key, source, name)
    return {str(name): command.strip() for name, command in found.items()}


def _mapping(data: object, source: object, key: str | None = None) -> dict[str, Any]:
    if not isinstance(data, dict) or not data:
        what = f"`{key}`, a non-empty mapping" if key else "a non-empty mapping"
        raise ValueError(f"{source}: expected {what}")
    return data


@dataclass(frozen=True)
class DeclaredRiskArea:
    """One entry of `risk_areas`: the slug, the one-line description and the globs, kept as
    declared and matched by nothing yet."""

    id: str
    description: str
    paths: tuple[str, ...]


@dataclass(frozen=True)
class Computed:
    """A key whose absence is a value the reader computes itself (`{}`, `()`, `False`).

    `absent_as` is the one case the generated reference cannot derive from the reader's type: a
    bool that reads `True` when absent (`footprint_admission`) says so here, as the text the
    reference prints, and a bool without it reads as `false`."""

    absent_as: str | None = None


@dataclass(frozen=True)
class DependsOn:
    """A key whose absence reads as a value that another key changes."""

    key: str


@dataclass(frozen=True)
class Disabled:
    """A key whose absence is the feature off: its reader returns `None`."""


KeyDefault = Computed | DependsOn | Disabled


@dataclass(frozen=True)
class KeyReference:
    """What the product contract says about one key of `KEYS`, for the generated reference.

    `reader` is the module function that reads the key, `sub_keys` the tuple of sub-keys it
    accepts (`()` for a key with none), `default` what absence means (`None` for the required
    keys, which have none) and `description` one hand-written line with the YAML shape."""

    name: str
    reader: Callable[[object, object], object] | None
    sub_keys: tuple[str, ...]
    default: KeyDefault | None
    description: str


# One entry per key of `KEYS`, in the same order; a test holds the two together.
KEY_REFERENCE: tuple[KeyReference, ...] = (
    KeyReference(
        "product",
        product,
        (),
        None,
        "string, a slug: the name the product goes by, the label of every span and metric",
    ),
    KeyReference(
        "setup",
        setup,
        (),
        Computed(),
        "mapping of step name to one-line command, run once when a checkout is born",
    ),
    KeyReference(
        "checks",
        checks,
        (),
        None,
        "mapping of check name to one-line command: how the product says its code is sound",
    ),
    KeyReference(
        "witness",
        witness,
        (),
        Disabled(),
        "string, one command whose last printed line is the path of the code the checks measured",
    ),
    KeyReference(
        "parallel_checks",
        parallel_checks,
        (),
        Computed(),
        "boolean: true lets the delivery gate run the declared checks concurrently",
    ),
    KeyReference(
        "affected_checks",
        affected_checks,
        (),
        Computed(),
        "mapping of check name to its affected-only command, which carries the token `{base}`",
    ),
    KeyReference(
        "affected_fallback",
        affected_fallback,
        (),
        Computed(),
        "list of globs whose change forces the full form of every check: the inputs with no "
        "reliable mapping to the tests they can break",
    ),
    # Computed, not DependsOn("checks"): the reader returns `()` whenever the key is absent
    # (no tiers), whatever `checks` holds. The owner kept it so (GH-400): the reference
    # documents what the code does; a dependency on `checks` would be a separate issue.
    KeyReference(
        "delivery_checks",
        delivery_checks,
        (),
        Computed(),
        "list of check names the delivery gate runs at every subtask delivery; "
        "absent means no tiers: every delivery runs all of `checks`",
    ),
    KeyReference(
        "forbidden",
        forbidden,
        (),
        Computed(),
        "list of mappings of `pattern`, `extensions` and `reason`: suppressions a Developer "
        "may not add",
    ),
    KeyReference(
        "design",
        design,
        DESIGN_KEYS,
        Disabled(),
        "mapping of `prototype`, `entry`, `sample_app`, `compare`, `captures` and `visual`: the "
        "static prototype, its approved captures and how its screens are looked at. The globs "
        "of `visual` match segment by segment (`*` does not cross `/`), unlike "
        "`captures[].paths`; a bare directory matches only that exact path, so use `<dir>/**`",
    ),
    KeyReference(
        "ci",
        ci,
        (),
        Computed(),
        "list of GitHub check-run names that gate a merge when the product trusts its CI",
    ),
    KeyReference(
        "performance",
        performance,
        PERFORMANCE_KEYS,
        Computed(),
        "mapping of scenario name to a mapping of `seed`, `measure`, `volume`, `volume_unit` "
        "and `limits`, read only by `agentic perf`",
    ),
    KeyReference(
        "rerun_checks",
        rerun_checks,
        RERUN_KEYS,
        Computed(),
        "mapping of check name to a mapping of `command` and `test_id`: the failed-tests-only "
        "form of the check. `command` may carry `{failed_ids}` once, as a bare word: the system "
        "fills it with the ids `test_id` found in the red run, shell-quoted, space-joined, in "
        "order, at most 50, no regex escaping; an id it cannot insert safely, or over 32768 "
        "bytes of ids, reruns the whole command. E.g. for Playwright's list reporter, which "
        "prints `file:line:col` on a `›` line, a `test_id` of "
        "`" + PLAYWRIGHT_TEST_ID + "` (`file:line` without the `:col`) and the command "
        "`npx playwright test {failed_ids}`",
    ),
    KeyReference(
        "ci_covers",
        ci_covers,
        COVER_KEYS,
        Computed(),
        "mapping of check name to a mapping of `job` and `failed`: the CI job that runs the "
        "same suite and the pattern of a failed line, so a full check that times out is "
        "deferred to it",
    ),
    KeyReference(
        "ci_dispatch",
        ci_dispatch,
        DISPATCH_KEYS,
        Disabled(),
        "mapping of `workflow` (a bare file name under .github/workflows/) and `sha_input`; "
        "requires `ci`. A head that touches .github/ is judged by a workflow_dispatch run of "
        "the base branch's workflow at that sha, and without the key it runs the local suite "
        "([ADR-0080](../adr/0080-un-producto-con-ci-corre-su-nivel-completo-solo-en-github.md))",
    ),
    KeyReference(
        "full_on_ci",
        full_on_ci,
        (),
        Computed(),
        "list of check names: the checks whose full form CI runs, on the integrated head. Each "
        "is declared under `checks` and `affected_checks`; requires `ci`",
    ),
    KeyReference(
        "api_break_line",
        api_break_line,
        API_BREAK_KEYS,
        Disabled(),
        "mapping of `prefix` (ends in `:`), `check` and `step`: the line a pull request body "
        "carries for an approved API break, the CI check that fails without it and the name of "
        "its step; the system writes the line and puts it back instead of restarting the task",
    ),
    KeyReference(
        "check_budgets",
        check_budgets,
        (),
        Computed(),
        "mapping of check name to a positive number of seconds, compared on the full run",
    ),
    KeyReference(
        "merge_inert",
        merge_inert,
        (),
        Computed(),
        "list of path globs none of the checks reads, so master's gain there keeps a check pass",
    ),
    KeyReference(
        "risk_areas",
        risk_areas,
        (),
        Computed(),
        "list of mappings of `id` (a kebab-case slug, never a built-in risk id), `description` "
        "(one line) and optionally `paths` (fnmatch globs, not matched yet): the areas of risk "
        "the PjM classifies against besides the built-in ones",
    ),
    KeyReference(
        "security_paths",
        security_paths,
        (),
        Computed(),
        "mapping of security area (`" + "`, `".join(SECURITY_AREAS) + "`) to a non-empty list "
        "of fnmatch globs (case-sensitive, `*` crosses `/`, so `*/x` misses an `x` at the root) "
        "that only add to the built-in patterns of the area; read at the task's base, so an edit "
        "governs from the next task",
    ),
    KeyReference(
        "docs",
        docs,
        DOCS_KEYS,
        Disabled(),
        "mapping of `generate` and `paths` and optionally `mode` (`commit` or `validate`): the "
        "command that rewrites generated docs, the globs it owns and whether a branch commits "
        "the output",
    ),
    KeyReference(
        "generated",
        generated,
        (),
        Computed(),
        "list of path globs the product generates, besides `docs.paths` and the lockfiles: they "
        "never count against a task's size budget",
    ),
    KeyReference(
        "verifications",
        verifications,
        stack_checks.VERIFICATION_KEYS,
        Computed(),
        "mapping of verification name to a mapping of `command` and `wall_s`: a long run the "
        "Developer's `run_check` takes to completion",
    ),
    KeyReference(
        "check_timeouts",
        check_timeouts,
        (),
        Computed(),
        "mapping of check name to a positive number of seconds: the wall of that check",
    ),
    KeyReference(
        "not_ready_exit",
        not_ready_exit,
        (),
        Computed(),
        "mapping of check or verification name to the exit code (1 to 255) that says the "
        "environment was not ready",
    ),
    KeyReference(
        "adr_naming",
        adr_naming,
        (),
        Computed(),
        "`numbered` or `dated`: how the product names its ADRs (`NNNN-slug.md` or "
        "`yyyymmdd-slug.md`); on `dated`, landing renames a branch's numbered ADR to the dated "
        "form instead of renumbering it",
    ),
    KeyReference(
        "stacking",
        stacking,
        (),
        Computed(),
        "boolean: true lets a part start on its Ready same-split parent's branch, once the "
        "launch judgement reads it; absent means false, the launch of today",
    ),
    KeyReference(
        "hotspots",
        hotspots,
        (),
        Computed(),
        "list of path globs that group paths: two task footprints overlap when each has a path "
        "matching the same glob; nothing reads it yet",
    ),
    KeyReference(
        "footprint_ignore",
        footprint_ignore,
        (),
        Computed(),
        "list of path globs whose paths never enter a task footprint, such as append-only "
        "glossaries and ADRs; nothing reads it yet",
    ),
    KeyReference(
        "footprint_admission",
        footprint_admission,
        (),
        Computed(absent_as="`true`"),
        "boolean: false is the switch that turns footprint-aware admission off; absent means "
        "true; nothing reads it yet",
    ),
    KeyReference(
        "merge_disjoint",
        merge_disjoint,
        (),
        Computed(),
        "boolean: true lets a merge rely on the pull request's green checks when master's delta "
        "since that pass is disjoint, once a consumer reads it; absent means false, the merge "
        "of today",
    ),
    KeyReference(
        "merge_batch",
        merge_batch,
        (),
        Computed(),
        "boolean: true lets several approved pull requests land on one shared CI run; absent "
        "means false; the merge verb lets a member of a green batch merge with no fresh CI run, "
        "and the poller composes the batch from approved pull requests",
    ),
)
