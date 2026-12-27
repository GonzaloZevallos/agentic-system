"""The affected-only form of this repo's `tests` check (ADR-0046, and its sibling ADR on
this selection): `uv run python scripts/affected_tests.py <base>` runs the tests a change
since `<base>` can reach, and refuses to guess otherwise.

The decision is pure (`parse_changes`, `module_name`, `graph`, `select`); `main` is the
thin shell around it. The script never runs the whole suite: the gate's retry is the only
path to full (ADR-0046, "Reintento"). Exit codes: pytest's own when a selection ran,
`EMPTY` when it selected nothing, `REFUSED` when it cannot decide. On those two it writes
exactly one stderr line and prints no selection.
"""

from __future__ import annotations

import ast
import fnmatch
import re
import subprocess
import sys
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

EMPTY = 8
REFUSED = 9

ROOTS = ("agentic/", "tests/")
# Not part of the graph: the skills plugin is a pinned submodule (ADR-0013), and the
# `llm` tests are deselected by `-m "not llm and not slow"`; `slow` ones only here: the full
# tier (`-m "not llm"`) runs them.
EXCLUDED = ("agentic/plugins/", "tests/llm/")
LOADERS = frozenset({"import_module", "__import__", "spec_from_file_location"})
DOTTED = re.compile(r"^agentic(?:\.\w+)+")


class Row(NamedTuple):
    """A non-import input: a change to a path matching `glob` can affect `targets`.
    A target is a test file, a directory of tests (ends with `/`), or `module:<name>`,
    the tests that reach that module."""

    glob: str
    targets: tuple[str, ...]
    reason: str


# What a test reads without importing it. `tests/test_affected_tests.py` fails when a test
# reads a repo path that neither this table, `affected_fallback` nor one of its own
# allowances covers.
WALKERS = (
    "tests/test_architecture.py",
    "tests/test_rate_limit_reader.py",
    "tests/test_language.py",
    "tests/test_checkout_creators.py",
    "tests/test_arm_input_single_source.py",
    "tests/test_pause_stamps.py",
    "tests/core/measurement/adapters/otel/test_semconv.py",
    "tests/core/process/application/test_pause_log_guard.py",
    "tests/core/process/domain/test_reaping.py",
    "tests/core/process/domain/test_returns.py",
    "tests/core/process/domain/test_escalation_spec_guard.py",
    "tests/core/process/domain/test_conflict_lane.py",
    "tests/core/process/domain/test_design_reference.py",
    "tests/core/process/application/test_release.py",
    "tests/core/process/application/test_prompt_placeholder_scan.py",
    "tests/test_owner_decision.py",
    "tests/core/process/application/test_master_health.py",
    "tests/core/process/application/test_notify.py",
    "tests/test_open_pull_requests.py",
    "tests/core/process/domain/test_task_path_readers.py",
)
KNOWLEDGE = "agentic.core.knowledge.domain"
TABLE: tuple[Row, ...] = (
    Row("agentic/*.py", WALKERS, "these walk every source file of the package with ast"),
    Row(
        "agentic/*.py",
        ("tests/test_affected_tests.py",),
        "its guard builds the import graph of the whole package",
    ),
    Row(
        "tests/*.py",
        ("tests/test_affected_tests.py", "tests/test_tracker_doubles.py"),
        "ADR-0047's guard parses every test file for the repo paths it reads, and the "
        "Tracker-doubles guard parses every test file for doubles installed as "
        "`pull_request` or `merge`",
    ),
    Row(
        "docs/adr/*",
        ("tests/test_poll_reexec.py",),
        "it lists docs/adr and asserts the ADR of the poller's re-exec exists once, by slug",
    ),
    Row(
        "agentic/core/process/domain/regenerate.py",
        ("tests/core/process/domain/test_regenerate.py",),
        "no module imports it until part 2b of GH-1229 wires `landing_regenerate` into the "
        "landing table, so the import graph does not reach its test",
    ),
    Row(
        "agentic/core/process/application/landing_regenerate.py",
        (
            "tests/core/process/application/test_landing_regenerate.py",
            "tests/core/process/application/test_landing_regenerate_for_real.py",
        ),
        "no module imports it until part 2b of GH-1229 wires it into the landing table, so the "
        "import graph does not reach its tests",
    ),
    Row(
        "agentic/core/process/adapters/filesystem/heartbeats.py",
        (
            "tests/core/process/adapters/filesystem/test_perf_lock.py",
            "tests/core/process/adapters/filesystem/test_prompts.py",
            "tests/core/process/adapters/shell/test_perf_runner.py",
            "tests/core/process/adapters/test_evaluation.py",
            "tests/core/process/adapters/github/test_tracker.py",
            "tests/core/process/application/test_dry_run.py",
            "tests/test_conformance_scope.py",
        ),
        "no module imports it until the rollback of #738 wires it, and these scan the adapter "
        "directory or name it as the stand-in of the `Heartbeats` port",
    ),
    Row(
        "agentic/core/process/adapters/filesystem/budget_store.py",
        (
            "tests/core/process/adapters/filesystem/test_perf_lock.py",
            "tests/core/process/adapters/filesystem/test_prompts.py",
            "tests/core/process/adapters/shell/test_perf_runner.py",
            "tests/core/process/adapters/test_evaluation.py",
            "tests/core/process/adapters/github/test_tracker.py",
            "tests/core/process/application/test_dry_run.py",
            "tests/test_conformance_scope.py",
        ),
        "`tests/conformance.py` names it as the only implementation of the `BudgetStore` "
        "port, and these import `tests/conformance.py` or read it with the stand-in check",
    ),
    Row(
        "agentic/core/process/adapters/github/rate_limit_watch.py",
        (
            "tests/core/process/adapters/filesystem/test_perf_lock.py",
            "tests/core/process/adapters/filesystem/test_prompts.py",
            "tests/core/process/adapters/shell/test_perf_runner.py",
            "tests/core/process/adapters/test_evaluation.py",
            "tests/core/process/adapters/github/test_tracker.py",
            "tests/core/process/application/test_dry_run.py",
            "tests/test_conformance_scope.py",
        ),
        "`tests/conformance.py` names it as the only implementation of the `RateLimitWatch` "
        "port, and these import `tests/conformance.py` or read it with the stand-in check",
    ),
    Row(
        "agentic/core/process/adapters/filesystem/notified.py",
        (
            "tests/core/process/adapters/filesystem/test_perf_lock.py",
            "tests/core/process/adapters/filesystem/test_prompts.py",
            "tests/core/process/adapters/shell/test_perf_runner.py",
            "tests/core/process/adapters/test_evaluation.py",
            "tests/core/process/adapters/github/test_tracker.py",
            "tests/core/process/application/test_dry_run.py",
            "tests/test_conformance_scope.py",
        ),
        "`tests/conformance.py` names it as a stand-in of the `Notified` port, and these import "
        "`tests/conformance.py` or read it with the stand-in check",
    ),
    Row(
        "agentic/core/process/adapters/filesystem/issue_cache.py",
        (
            "tests/core/process/adapters/filesystem/test_perf_lock.py",
            "tests/core/process/adapters/filesystem/test_prompts.py",
            "tests/core/process/adapters/shell/test_perf_runner.py",
            "tests/core/process/adapters/test_evaluation.py",
            "tests/core/process/adapters/github/test_tracker.py",
            "tests/core/process/application/test_dry_run.py",
            "tests/test_conformance_scope.py",
        ),
        "`tests/conformance.py` names it as the only implementation of the `IssueReadCache` "
        "port, and these import `tests/conformance.py` or read it with the stand-in check",
    ),
    Row(
        "agentic/core/process/adapters/filesystem/master_health.py",
        (
            "tests/core/process/adapters/filesystem/test_perf_lock.py",
            "tests/core/process/adapters/filesystem/test_prompts.py",
            "tests/core/process/adapters/shell/test_perf_runner.py",
            "tests/core/process/adapters/test_evaluation.py",
            "tests/core/process/adapters/github/test_tracker.py",
            "tests/core/process/application/test_dry_run.py",
            "tests/test_conformance_scope.py",
        ),
        "`tests/conformance.py` names it as the only implementation of the `MasterHealthStore` "
        "port, and these import `tests/conformance.py` or read it with the stand-in check",
    ),
    Row(
        "agentic/core/process/adapters/github/account.py",
        (
            "tests/core/process/adapters/filesystem/test_perf_lock.py",
            "tests/core/process/adapters/filesystem/test_prompts.py",
            "tests/core/process/adapters/shell/test_perf_runner.py",
            "tests/core/process/adapters/test_evaluation.py",
            "tests/core/process/adapters/github/test_tracker.py",
            "tests/core/process/application/test_dry_run.py",
            "tests/test_conformance_scope.py",
        ),
        "`tests/conformance.py` names it as the only implementation of the `GithubBudget` "
        "port, and these import `tests/conformance.py` or read it with the stand-in check",
    ),
    Row(
        "agentic/core/process/adapters/filesystem/documents.py",
        (
            "tests/core/process/adapters/filesystem/test_perf_lock.py",
            "tests/core/process/adapters/filesystem/test_prompts.py",
            "tests/core/process/adapters/shell/test_perf_runner.py",
            "tests/core/process/adapters/test_evaluation.py",
            "tests/core/process/adapters/github/test_tracker.py",
            "tests/core/process/application/test_dry_run.py",
            "tests/test_conformance_scope.py",
        ),
        "`tests/conformance.py` names it as the only implementation of the `LiveTasks` "
        "port, and these import `tests/conformance.py` or read it with the stand-in check",
    ),
    Row(
        "agentic/core/process/adapters/git/batch_git.py",
        (
            "tests/core/process/adapters/filesystem/test_perf_lock.py",
            "tests/core/process/adapters/filesystem/test_prompts.py",
            "tests/core/process/adapters/shell/test_perf_runner.py",
            "tests/core/process/adapters/test_evaluation.py",
            "tests/core/process/adapters/github/test_tracker.py",
            "tests/core/process/application/test_dry_run.py",
            "tests/test_conformance_scope.py",
        ),
        "`tests/conformance.py` names it as the only implementation of the `BatchGit` "
        "port, and these import `tests/conformance.py` or read it with the stand-in check",
    ),
    Row(
        "agentic/core/process/adapters/git/workspace.py",
        (
            "tests/core/process/adapters/filesystem/test_perf_lock.py",
            "tests/core/process/adapters/filesystem/test_prompts.py",
            "tests/core/process/adapters/shell/test_perf_runner.py",
            "tests/core/process/adapters/test_evaluation.py",
            "tests/core/process/adapters/git/test_workspace_merge.py",
            "tests/core/process/adapters/github/test_tracker.py",
            "tests/core/process/application/test_dry_run.py",
            "tests/test_conformance_scope.py",
        ),
        "`tests/conformance.py` names it as the only implementation of the `PendingPaths` "
        "port, and these import `tests/conformance.py` or read it with the stand-in check; "
        "`test_workspace_merge.py` holds the real-git fixtures of the merge-tree probe",
    ),
    Row(
        "agentic/core/process/application/landing*.py",
        ("tests/core/process/domain/test_document.py",),
        "its guard reads the keys the landing writes through `record_closure` and requires "
        "each to be a scalar or in `RECORD_KEYS`",
    ),
    Row(
        "agentic/core/knowledge/domain/*.md",
        (f"module:{KNOWLEDGE}.knowledge",),
        "the default standards and brief template are read through `knowledge`",
    ),
    Row(
        "agentic/core/knowledge/domain/stack.yaml",
        (f"module:{KNOWLEDGE}.stack",),
        "the stack template is read through `stack.TEMPLATE`",
    ),
    Row(
        "agentic/core/knowledge/domain/flags.yaml",
        (f"module:{KNOWLEDGE}.flags",),
        "the default flag vocabulary is read through `flags.DEFAULT`",
    ),
    Row(
        "CODING_STANDARDS.md",
        ("tests/test_stack.py",),
        "the pin guard reads this repo's own standards",
    ),
    Row(
        "observability/README.md",
        ("module:tests.readme_metrics",),
        "the metrics table is parsed by `readme_metrics`",
    ),
    Row(
        "observability/collector/otel-collector.yaml",
        ("tests/test_observability_config.py",),
        "that test parses the collector config",
    ),
    Row(
        "docs/*",
        ("tests/test_docs.py",),
        "its pages are checked for links, language and the generator's outputs",
    ),
    Row("docs/adr/*", ("tests/test_adr_numbers.py",), "that test lists the ADR directory"),
    Row(
        "docs/decisiones-del-dueño.md",
        (
            "tests/test_owner_decisions.py",
            "tests/core/process/application/test_review_landing.py",
        ),
        "the first validates the real seed file entry by entry; the second checks that every "
        "rule a review prompt cites exists in it",
    ),
    Row(
        "docs/orquestacion.md",
        ("tests/test_owner_decisions.py",),
        "that test builds the knowledge index entry of the real file",
    ),
    Row(
        ".gitattributes",
        ("tests/test_owner_decisions.py",),
        "that test checks the merge attribute of the owner-decision paths",
    ),
    Row(
        ".agentic/playbooks/*",
        (
            "tests/core/process/application/test_run_role.py",
            "tests/test_reflect_records.py",
        ),
        "those tests read the playbook files and summaries of this repo",
    ),
    Row(
        "tests/fixtures/langfuse_dashboards/*",
        (
            "tests/core/measurement/domain/test_dashboards.py",
            "tests/core/measurement/application/test_dashboards.py",
        ),
        "the dashboard definitions and the recorded columns are checked against the golden "
        "catalogue of Langfuse's schema",
    ),
    Row(
        "tests/fixtures/imports/*",
        ("tests/test_imports.py",),
        "the fixture package whose imports the reader is pinned against",
    ),
    Row(
        "tests/fixtures/split/*",
        ("tests/core/process/application/test_split_gh407.py",),
        "the GH-407 plan the size budget and the parts check are run against",
    ),
    Row(
        "tests/fixtures/pre_performance_document.md",
        ("tests/core/process/domain/test_schemas.py",),
        "an old task document that must still parse with no performance scenarios",
    ),
    Row(
        "tests/core/process/adapters/github/fixtures/project_v2_schema.json",
        ("tests/core/process/adapters/github/test_board.py",),
        "the declared GraphQL types of the board's mutations are checked against it",
    ),
    Row(
        "tests/core/measurement/adapters/github/fixtures/issues_page.json",
        ("tests/core/measurement/adapters/github/test_issue_listing.py",),
        "the recorded page of the issues listing GhIssueListing parses",
    ),
    Row(
        "tests/core/process/adapters/github/fixtures/*_[0-9][0-9][0-9]*.json",
        ("tests/core/process/adapters/github/test_tracker.py",),
        "the answers of `gh api -i` the moved writes (pr create, comment, edit) are run against",
    ),
    Row(
        "tests/core/process/adapters/github/fixtures/commit_ci_synthetic.json",
        ("tests/core/process/adapters/github/test_commit_ci.py",),
        "the synthetic answer to COMMIT_CI_QUERY the by-sha CI reader is run against",
    ),
    Row(
        "tests/core/process/domain/fixtures/github_access/*",
        ("tests/core/process/domain/test_github_access.py",),
        "the recorded and synthetic `gh api -i` responses and their sidecars the table tests read",
    ),
    Row(
        "tests/core/process/domain/fixtures/github_access/.gitattributes",
        ("tests/test_owner_decisions.py",),
        "the guard that reads every .gitattributes in the tree; this one keeps the CRLF bytes",
    ),
    Row(
        "tests/fixtures/presubmit/*",
        ("tests/core/process/application/test_presubmit_rerun.py",),
        "a real pytest output past the failed-ids window: the form rerun must not trust it",
    ),
    Row(
        "tests/fixtures/ci_logs/flake_block_*",
        ("tests/core/process/adapters/github/test_ci_logs.py",),
        "gh run view --log captures with the flake block: the adapter reads them through the "
        "real tail stream",
    ),
    Row(
        "tests/fixtures/ci_logs/*",
        (
            "tests/core/process/domain/test_ci_log_excerpt.py",
            "tests/core/process/domain/test_full_checks_excerpt_rules.py",
            "tests/core/process/domain/test_test_failure_excerpt.py",
            "tests/core/process/application/test_develop_ci_excerpt.py",
            "tests/core/process/domain/test_ci_last_reported_test.py",
        ),
        "red CI log captures: the excerpt golden digests, the failing-test excerpt, the "
        "recorded failing-test hashes, the last test a log reports and the reopened "
        "Developer's prompt read them",
    ),
    Row(
        "tests/core/process/domain/fixtures/GH-484.yaml",
        (
            "tests/core/process/domain/test_landing_pass_rules.py",
            "tests/core/process/domain/test_document.py",
            "tests/core/process/application/test_resume.py",
        ),
        "apostrophe#484's frontmatter as a kill left it: the landing pass rules read it, and the "
        "document test proves a load and render of it stays byte-identical",
    ),
    Row(
        "tests/core/process/domain/fixtures/GH-538.yaml",
        (
            "tests/core/process/domain/test_schemas.py",
            "tests/core/process/application/test_review_plan_ci.py",
        ),
        "the facts of apostrophe#538 as the issue quotes them: plan and review tests read them",
    ),
    Row(
        "tests/core/process/domain/fixtures/playwright_list_failure.txt",
        (
            "tests/core/process/domain/test_presubmit.py",
            "tests/core/process/domain/test_ci_failing_headers.py",
        ),
        "a Playwright list-reporter tail with one failure: the `{failed_ids}` expansion test "
        "and the CI header reader's real-line test read it",
    ),
    Row(
        "tests/core/process/domain/fixtures/spec_schemas_golden.json",
        (
            "tests/core/process/domain/test_spec_schemas_golden.py",
            "tests/core/process/domain/test_spec_assumptions.py",
        ),
        "the six spec-path schemas as rendered before the spec subclasses: the golden test and "
        "the sync test read it",
    ),
    Row(
        "tests/core/process/domain/fixtures/role_schemas_golden.json",
        ("tests/core/process/domain/test_role_schemas_golden.py",),
        "every role's schema as rendered before the design question: its golden test reads it",
    ),
    # Scripts that left `affected_fallback` (GH-1068): the targets are the tests that run each
    # one. The scripts no test runs have no Row: a change to one of them is refused with 9,
    # which is the full suite.
    Row(
        "scripts/ci_flakes.py",
        ("tests/test_ci_flakes.py",),
        "that test runs the script as a process over junit fixtures",
    ),
    Row(
        "scripts/docs/check.py",
        ("tests/test_docs.py",),
        "that test runs the checker as a process; the other modules of scripts/docs have no Row",
    ),
    Row(
        "scripts/docs/groups.py",
        ("tests/test_docs.py", "tests/test_docs_classes.py", "tests/test_docs_layers.py"),
        "those tests load the cluster tables and check them against the process modules",
    ),
    Row(
        "scripts/docs/generate.py",
        ("tests/test_docs.py",),
        "that test loads the generator and runs it as a process over a temporary root",
    ),
    Row(
        "scripts/gate_concurrency.py",
        ("tests/test_gate_concurrency.py",),
        "that test loads the script by path and runs it over recorded transcripts",
    ),
    Row(
        "scripts/poll_waits.py",
        ("tests/test_poll_waits.py",),
        "that test loads the script by path and runs it over journal text",
    ),
    Row(
        "scripts/install-poller.sh",
        ("tests/test_install_poller.py",),
        "that test runs the installer, and the copy of this script it renders from, in a temp dir",
    ),
    Row(
        "scripts/systemd/*",
        (
            "tests/core/process/domain/test_poller_units.py",
            "tests/test_install_poller.py",
        ),
        "the first renders the poller unit template; the second copies the directory and "
        "renders every template through the installer",
    ),
)
# Paths no test reads (the guard asserts it); a change to them selects nothing.
IGNORE: tuple[str, ...] = (
    ".agentic/tasks/*",
    "docs/agents/*",
    "docs/product/*",
    "agentic/core/*/docs/adr/*",
)


@dataclass(frozen=True)
class Graph:
    """`imports`: module -> every module name it depends on, by name (a name need not be
    a module that exists: a deleted module is still a name an importer refers to).
    `paths`: module -> its file. `loaders`: test files that load code by a name they
    compute, so any source change can reach them."""

    imports: Mapping[str, frozenset[str]]
    paths: Mapping[str, str]
    loaders: frozenset[str]


@dataclass(frozen=True)
class Selection:
    files: tuple[str, ...]


@dataclass(frozen=True)
class Empty:
    reason: str


@dataclass(frozen=True)
class Refusal:
    reason: str


@dataclass(frozen=True)
class Options:
    """What the caller asked pytest to run with: `-n <workers>` and `--dist load`, each only
    when it was given. Nothing else passes through to pytest."""

    workers: int | None
    dist: str | None


RunPytest = Callable[[Sequence[str], Path, Options], int]
WORKERS = re.compile(r"[1-9][0-9]*", re.ASCII)


class Undecided(Exception):
    """The graph or the change set cannot be read; the script refuses."""


class GitFailure(Exception):
    pass


def module_name(path: str) -> str:
    parts = path.removesuffix(".py").split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def in_graph(path: str) -> bool:
    return path.endswith(".py") and path.startswith(ROOTS) and not path.startswith(EXCLUDED)


def is_test(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return path.startswith("tests/") and fnmatch.fnmatchcase(name, "test_*.py")


def matches(glob: str, path: str) -> bool:
    """The same match ADR-0046 gives `affected_fallback`: `*` crosses `/`."""
    return fnmatch.fnmatchcase(path, glob)


def parse_changes(diff: str, untracked: str) -> list[str]:
    """The changed set: `git diff --name-status -M -z` (both sides of a rename) plus
    `git ls-files --others --exclude-standard -z`."""
    tokens = diff.split("\0")
    if tokens and tokens[-1] == "":
        tokens.pop()
    paths: list[str] = []
    i = 0
    while i < len(tokens):
        status = tokens[i]
        width = 2 if status[:1] in ("R", "C") else 1
        paths.extend(tokens[i + 1 : i + 1 + width])
        i += 1 + width
    paths.extend(p for p in untracked.split("\0") if p)
    return sorted(set(paths))


def _git(root: Path, *args: str) -> str:
    try:
        done = subprocess.run(
            ["git", *args],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="surrogateescape",
            check=False,
        )
    except OSError as error:
        raise GitFailure(str(error)) from error
    if done.returncode != 0:
        raise GitFailure(done.stderr.strip())
    return done.stdout


def changed(base: str, root: Path) -> list[str]:
    """The working tree against `base`, plus untracked files. `base` is one argv element
    to git, never a shell word."""
    diff = _git(root, "diff", "--name-status", "-M", "-z", base, "--")
    untracked = _git(root, "ls-files", "--others", "--exclude-standard", "-z")
    return parse_changes(diff, untracked)


def read_sources(root: Path) -> dict[str, str]:
    sources: dict[str, str] = {}
    for top in ROOTS:
        for file in sorted((root / top).rglob("*.py")):
            rel = file.relative_to(root).as_posix()
            if in_graph(rel):
                sources[rel] = file.read_text(encoding="utf-8")
    return sources


def _dependencies(path: str, tree: ast.AST) -> tuple[set[str], bool]:
    """The names `tree` depends on and whether it loads code by a computed name."""
    own = module_name(path)
    package = own if path.endswith("__init__.py") else own.rpartition(".")[0]
    names: set[str] = set()
    computed = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                up = package.split(".")[: len(package.split(".")) - (node.level - 1)]
                base = ".".join([*up, *([node.module] if node.module else [])])
            names.add(base)
            names.update(f"{base}.{a.name}" for a in node.names if a.name != "*")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found = DOTTED.match(node.value)
            if found:
                parts = found.group(0).split(".")
                names.update(".".join(parts[:n]) for n in range(2, len(parts) + 1))
        elif isinstance(node, ast.Call):
            func = node.func
            called = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            arguments = [*node.args, *(k.value for k in node.keywords)]
            literal = all(
                isinstance(a, ast.Constant) and isinstance(a.value, str) for a in arguments
            )
            if called in LOADERS and not (arguments and literal):
                computed = True
    return names, computed


def graph(sources: Mapping[str, str]) -> Graph:
    """Parse `agentic/**/*.py` and `tests/**/*.py`. Every import, and every string
    constant that starts with `agentic.` (a `patch(...)` target, a `setattr` path), is an
    edge. A computed loader under `agentic/` makes the graph incomplete, so it refuses;
    in a test it joins the tests every source change reaches."""
    imports: dict[str, frozenset[str]] = {}
    paths: dict[str, str] = {}
    loaders: set[str] = set()
    for path, text in sources.items():
        if not in_graph(path):
            continue
        try:
            tree = ast.parse(text, filename=path)
        except SyntaxError as error:
            raise Undecided(f"{path} does not parse: {error.msg}") from error
        names, computed = _dependencies(path, tree)
        if computed and path.startswith("agentic/"):
            raise Undecided(f"{path} imports by a computed name")
        if computed:
            loaders.add(path)
        module = module_name(path)
        imports[module], paths[module] = frozenset(names), path
    return Graph(imports, paths, frozenset(loaders))


def reaching(names: Iterable[str], graph_: Graph) -> set[str]:
    """The test files whose reverse transitive closure reaches any of `names`. The match
    is by name: a test that imports a module deleted since is still selected, and fails."""
    importers: dict[str, set[str]] = defaultdict(set)
    for module, depends in graph_.imports.items():
        for name in depends:
            importers[name].add(module)
    seen = set(names)
    queue = deque(seen)
    while queue:
        for module in importers.get(queue.popleft(), ()):
            if module not in seen:
                seen.add(module)
                queue.append(module)
    return {graph_.paths[m] for m in seen if m in graph_.paths and is_test(graph_.paths[m])}


def targets_of(row: Row, graph_: Graph) -> set[str]:
    found: set[str] = set()
    tests = {p for p in graph_.paths.values() if is_test(p)}
    for target in row.targets:
        if target.startswith("module:"):
            found |= reaching([target.removeprefix("module:")], graph_)
        elif target.endswith("/"):
            found |= {t for t in tests if t.startswith(target)}
        else:
            found |= tests & {target}
    return found


def select(
    changes: Iterable[str], graph_: Graph, table: Sequence[Row], ignore: Sequence[str]
) -> Selection | Empty | Refusal:
    names: set[str] = set()
    picked: set[str] = set()
    for path in sorted(set(changes)):
        base = path.rsplit("/", 1)[-1]
        if base in ("__init__.py", "conftest.py"):
            return Refusal(f"{path} changes what every test imports or sees")
        rows = [row for row in table if matches(row.glob, path)]
        for row in rows:
            picked |= targets_of(row, graph_)
        if in_graph(path):
            names.add(module_name(path))
            if path.startswith("agentic/"):
                picked |= graph_.loaders
        elif not rows and not any(matches(glob, path) for glob in ignore):
            return Refusal(f"{path} maps to no test, input-table row or ignore entry")
    picked |= reaching(names, graph_)
    chosen = tuple(sorted(picked))
    if not chosen:
        return Empty("the change reaches no test")
    return Selection(chosen)


def closure_fraction(glob_files: Iterable[str], graph_: Graph) -> float:
    """The share of the graph's test files that reaching selects for the worst file of a
    glob: its import closure. A file outside the graph contributes 0.0, and so do an empty
    glob and a graph with no tests. The loaders and the Rows are not counted: `select` adds
    them."""
    total = sum(1 for path in graph_.paths.values() if is_test(path))
    if not total:
        return 0.0
    return max(
        (
            len(reaching([module_name(path)], graph_)) / total
            for path in glob_files
            if in_graph(path)
        ),
        default=0.0,
    )


def _run_pytest(files: Sequence[str], root: Path, options: Options) -> int:
    given = [] if options.workers is None else ["-n", str(options.workers)]
    given += [] if options.dist is None else ["--dist", options.dist]
    argv = [sys.executable, "-m", "pytest", "-m", "not llm and not slow", *given, *files]
    return subprocess.run(argv, cwd=root, check=False).returncode


def _say(kind: str, reason: str) -> None:
    sys.stderr.write(f"affected-tests: {kind}: {' '.join(reason.split())}\n")


def parse_options(words: Sequence[str]) -> Options | None:
    """`[-n <int >= 1>] [--dist load]`, in that form and that order, and nothing else: no
    prefix, no `=` form, no `auto`. By hand, because argparse would accept those."""
    rest = list(words)
    workers: int | None = None
    dist: str | None = None
    if rest[:1] == ["-n"]:
        if len(rest) < 2 or not WORKERS.fullmatch(rest[1]):
            return None
        workers = int(rest[1])
        rest = rest[2:]
    if rest[:2] == ["--dist", "load"]:
        dist = "load"
        rest = rest[2:]
    return Options(workers, dist) if not rest else None


def main(
    argv: Sequence[str],
    *,
    root: Path | None = None,
    run_pytest: RunPytest = _run_pytest,
) -> int:
    top = root if root is not None else Path(__file__).resolve().parent.parent
    options = parse_options(argv[1:])
    if not argv or not argv[0] or argv[0].startswith("-") or options is None:
        _say(
            "refused",
            "expected one base revision that does not start with '-', then optionally "
            "-n <integer >= 1> and --dist load, in that form",
        )
        return REFUSED
    try:
        paths = changed(argv[0], top)
        found = graph(read_sources(top))
    except GitFailure:
        _say("refused", "git")
        return REFUSED
    except (Undecided, OSError, ValueError) as error:
        _say("refused", str(error))
        return REFUSED
    result = select(paths, found, TABLE, IGNORE)
    if isinstance(result, Refusal):
        _say("refused", result.reason)
        return REFUSED
    if isinstance(result, Empty):
        _say("empty", result.reason)
        return EMPTY
    return run_pytest(result.files, top, options)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
