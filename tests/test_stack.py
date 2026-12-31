"""The contract between `.agentic/stack.yaml`, `.github/workflows/ci.yml` and
`[tool.mypy]` in `pyproject.toml` (ADR-0021, subtask `types`).

`checks.types` is `uv run mypy`, with no paths, byte-identical in `.agentic/stack.yaml`
and in the CI step: this is the seam that verifies that identity without running the
checker (this task's base grants `uv run pytest`, never `uv run mypy`). The checked
scope lives in `[tool.mypy] files`, never in the command, so this file also verifies
that scope is well-formed: non-empty, every entry an existing path under `agentic/`,
`agentic/plugins` (a pinned submodule, ADR-0013) never among them.

Only one direction is checked: every value of `checks` and of `setup` in `stack.yaml`
must appear verbatim as a `run:` step in `ci.yml`. The reverse does not hold — a
`run:` step with no matching declared check is exactly the below-floor state ADR-0021
allows (`mypy` in CI, `checks.types` withheld) — and `uses:` steps are not commands.

This file also guards pins in `.github/workflows/**` (ADR-0027, subtask `pin-guard`,
GH-74): a version literal that no command under `checks` or `setup` ever executes,
verified offline because no role in this system's path can query a registry
(`unknown_pins`, below). What it does NOT cover, named so it is not mistaken for
more: a version reaching a step through `env:` rather than `with:`, a composite
action's own internals, a version written in a file the workflow only reads, and
the *existence* of a `uses:` ref — only whether a ref *moved* is decidable offline;
whether it exists at all needs the network this guard refuses to touch.
"""

import copy
import os
import re
import shlex
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any, get_type_hints

import pytest
import yaml

from agentic.core.knowledge.domain import stack, stack_checks
from agentic.core.process.domain import footprint, presubmit
from tests.fakes import real_commands

REPO = Path(__file__).resolve().parent.parent
STACK_YAML = REPO / ".agentic" / "stack.yaml"
CI_YML = REPO / ".github" / "workflows" / "ci.yml"
PYPROJECT = REPO / "pyproject.toml"
STANDARDS = REPO / "CODING_STANDARDS.md"


def _declared_commands() -> list[str]:
    data = yaml.safe_load(STACK_YAML.read_text(encoding="utf-8"))
    declared = stack.checks(data, STACK_YAML)
    # The reserved `docs` check is a generated command; CI runs it through `check.py`, which
    # `tests/test_docs.py` pins as a step of the job.
    declared.pop("docs", None)
    declared.update(stack.setup(data, STACK_YAML))
    return list(declared.values())


def _run_steps() -> list[str]:
    ci = yaml.safe_load(CI_YML.read_text(encoding="utf-8"))
    steps = ci["jobs"]["check"]["steps"]
    return [step["run"] for step in steps if "run" in step]


def _setup_uv_step() -> dict:
    ci = yaml.safe_load(CI_YML.read_text(encoding="utf-8"))
    steps = ci["jobs"]["check"]["steps"]
    for step in steps:
        if str(step.get("uses", "")).startswith("astral-sh/setup-uv"):
            return step
    raise AssertionError("no astral-sh/setup-uv step in ci.yml")


def _mypy_files() -> list[str]:
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    return data["tool"]["mypy"]["files"]


_SHELL_OPERATORS = (";", "&", "|", "`", "$(", "\n")


def _declared_command_in_steps(command: str, run_steps: list[str]) -> bool:
    """Whether `command` is a `run:` step, or the head of one that retries it (GH-464): the
    stripped first line of the step starts with `command + " "` and what follows it, before the
    first `||`, is options only (no `;`, `&`, `|`, command substitution or second command)."""
    # `{workers}` is the one token a declared command may hold (GH-979): the step carries the
    # share the system fills in as a positive integer literal, never `auto`, never nothing.
    pattern = re.compile(
        "([1-9][0-9]*)".join(re.escape(piece) for piece in command.split("{workers}"))
    )
    if any(pattern.fullmatch(step) for step in run_steps):
        return True
    for step in run_steps:
        lines = step.strip().splitlines()
        first = lines[0].strip() if lines else ""
        found = pattern.match(first)
        if found is None or not first[found.end() :].startswith(" "):
            continue
        options = first[found.end() :].split("||", 1)[0]
        if not any(op in options for op in _SHELL_OPERATORS) and "uv" not in options.split():
            return True
    return False


def test_every_declared_check_and_setup_command_is_a_run_step_in_ci():
    run_steps = _run_steps()
    for command in _declared_commands():
        assert _declared_command_in_steps(command, run_steps), (
            f"{command!r} is declared in {STACK_YAML} but is not a `run:` step in {CI_YML}"
        )


PYTEST = 'uv run pytest -m "not llm"'


def test_the_declared_command_matcher_accepts_an_exact_step_and_a_retrying_head():
    assert _declared_command_in_steps(PYTEST, [PYTEST])
    assert _declared_command_in_steps(PYTEST, [f'{PYTEST} --junitxml="$T/a.xml" || {{\n  x\n}}'])


def test_the_declared_command_matcher_rejects_a_step_without_the_command():
    assert not _declared_command_in_steps(PYTEST, ["uv run ruff check ."])


def test_the_declared_command_matcher_rejects_the_command_on_a_later_line():
    assert not _declared_command_in_steps(PYTEST, [f"echo start\n{PYTEST} --x || exit 1"])


def test_the_declared_command_matcher_rejects_a_command_behind_another_one():
    assert not _declared_command_in_steps(PYTEST, [f"echo x && {PYTEST}"])
    assert not _declared_command_in_steps(PYTEST, [f"{PYTEST} --x && echo done"])
    assert not _declared_command_in_steps(PYTEST, [f"{PYTEST} --x | tee log"])
    assert not _declared_command_in_steps(PYTEST, [f"{PYTEST} --x; uv run other"])
    assert not _declared_command_in_steps(PYTEST, [f"{PYTEST} uv run other"])


SIZED = 'uv run pytest -m "not llm" -n {workers} --dist load'


def test_a_workers_token_matches_only_an_integer_literal_in_the_step():
    assert _declared_command_in_steps(SIZED, ['uv run pytest -m "not llm" -n 4 --dist load'])
    assert _declared_command_in_steps(
        SIZED, ['uv run pytest -m "not llm" -n 12 --dist load -o x=1 || {\n  y\n}']
    )


@pytest.mark.parametrize(
    "step",
    [
        'uv run pytest -m "not llm" -n auto --dist load',
        'uv run pytest -m "not llm" --dist load',
        'uv run pytest -m "not llm" -n {workers} --dist load',
        'uv run pytest -m "not llm" -n 0 --dist load',
        'uv run pytest -m "not llm" -n 04 --dist load',
        'uv run pytest -m "not llm" -n -1 --dist load',
        'uv run pytest -m "not llm" -n 4x --dist load',
        'uv run pytest -m "not llm" -n 4 --dist loadscope',
        'uv run pytest -m "not llm" -n 4',
        'echo x && uv run pytest -m "not llm" -n 4 --dist load',
        'uv run pytest -m "not llm" -n 4 --dist load && echo done',
    ],
)
def test_a_workers_token_is_never_matched_by_anything_but_a_positive_integer(step: str):
    assert not _declared_command_in_steps(SIZED, [step])


def test_a_workers_token_at_the_end_of_a_command_needs_a_whole_integer():
    assert _declared_command_in_steps("pytest -n {workers}", ["pytest -n 4"])
    assert _declared_command_in_steps("pytest -n {workers}", ["pytest -n 4 -x"])
    assert not _declared_command_in_steps("pytest -n {workers}", ["pytest -n 4x"])
    assert not _declared_command_in_steps("pytest -n {workers}", ["pytest -n auto"])


def _stack_data() -> dict:
    return yaml.safe_load(STACK_YAML.read_text(encoding="utf-8"))


def test_the_full_and_the_affected_tests_commands_carry_the_workers_token():
    data = _stack_data()
    assert "-n {workers} --dist load" in stack.checks(data, STACK_YAML)["tests"]
    assert "-n {workers} --dist load" in stack.affected_checks(data, STACK_YAML)["tests"]


def test_the_failed_tests_retry_is_serial_in_the_stack_and_in_ci():
    data = _stack_data()
    form = stack.rerun_checks(data, STACK_YAML)["tests"]
    assert not re.search(r"(?:^|\s)-n(?:\s|=|\d|$)|--numprocesses|\{workers\}", form.command)
    retry = [line for line in _pytest_step().splitlines() if "--last-failed" in line]
    assert len(retry) == 1 and not re.search(r"(?:^|\s)-n(?:\s|=|\d|$)", retry[0])


def _tests_rerun_form() -> presubmit.RerunForm:
    return stack.rerun_checks(_stack_data(), STACK_YAML)["tests"]


def ids_form_violations(command: str) -> list[str]:
    """What keeps `command` from rerunning exactly the ids handed to it. The serial half of the
    contract is `test_the_failed_tests_retry_is_serial_in_the_stack_and_in_ci`."""
    violations = []
    token = presubmit.FAILED_IDS_TOKEN
    if command.count(token) != 1 or token not in command.split():
        violations.append(f"{token} is not carried once as a standalone word")
    if '-m "not llm"' not in command:
        violations.append('-m "not llm" is missing')
    return violations


def test_the_failed_tests_form_carries_the_ids_and_keeps_llm_tests_out():
    assert ids_form_violations(_tests_rerun_form().command) == []


@pytest.mark.parametrize(
    "command",
    [
        'pytest -m "not llm" --last-failed',
        'pytest -m "not llm" --deselect={failed_ids}',
        'pytest -m "not llm" {failed_ids} {failed_ids}',
        "pytest {failed_ids}",
    ],
)
def test_the_failed_tests_form_guard_rejects_a_command_that_breaks_the_contract(command):
    assert len(ids_form_violations(command)) == 1


def test_a_failed_id_with_spaces_and_a_quote_stays_one_argument_of_the_form():
    form = _tests_rerun_form()
    node = "tests/test_a.py::test_x[it's a case]"
    ids = presubmit.failed_ids(f"FAILED {node} - assert False\n", form.test_id)
    assert shlex.split(presubmit.rerun_form_command(form, ids)).count(node) == 1


_TWO_RED_ONE_GREEN = """import pytest


@pytest.mark.parametrize("value", [1], ids=["it's two words"])
def test_parametrized(value):
    assert False


def test_plain():
    assert False


def test_green():
    pass
"""


def _pytest_in(project: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    """Real pytest in `project`, free of the outer run's options and colours: a coloured
    `FAILED` line is one `test_id` does not match."""
    outer = ("PYTEST_ADDOPTS", "FORCE_COLOR", "PY_COLORS")
    env = {name: value for name, value in os.environ.items() if name not in outer}
    return subprocess.run(
        [sys.executable, "-m", "pytest", *args],
        capture_output=True,
        text=True,
        cwd=project,
        timeout=60,
        env={**env, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
    )


def test_the_failed_tests_form_reruns_exactly_the_red_tests_with_real_pytest(tmp_path):
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "test_mod.py").write_text(_TWO_RED_ONE_GREEN, encoding="utf-8")
    form = _tests_rerun_form()
    ids = presubmit.failed_ids(_pytest_in(tmp_path, []).stdout, form.test_id)
    argv = shlex.split(presubmit.rerun_form_command(form, ids))
    assert argv[:3] == ["uv", "run", "pytest"]
    rerun = _pytest_in(tmp_path, argv[3:])
    assert "2 failed" in rerun.stdout and "passed" not in rerun.stdout, rerun.stdout
    assert set(presubmit.failed_ids(rerun.stdout, form.test_id)) == {
        "test_mod.py::test_parametrized[it's two words]",
        "test_mod.py::test_plain",
    }


def test_the_first_run_of_the_ci_step_is_sized_to_four_workers():
    first = _pytest_step().strip().splitlines()[0]
    assert first.startswith('uv run pytest -m "not llm" -n 4 --dist load ')


def _pytest_step() -> str:
    steps = [step for step in _run_steps() if step.lstrip().startswith("uv run pytest")]
    assert len(steps) == 1, f"expected one pytest `run:` step in {CI_YML}, found {len(steps)}"
    return steps[0]


def test_the_pytest_step_keeps_the_retry_shape():
    """A guard on the shape only; `test_the_pytest_step_exit_is_the_second_runs` is the proof."""
    lines = [line.strip() for line in _pytest_step().strip().splitlines()]
    assert lines[0].endswith("|| {")
    assert lines[-2:] == ["exit $rc", "}"]
    assert any("--last-failed" in line for line in lines)
    assert any("scripts/ci_flakes.py --check tests" in line for line in lines)


# A stub `uv`: it logs its argv and exits as the case scripts. The first `uv run pytest` is the
# first run, the second one the retry; `uv run python ...` is `ci_flakes.py`.
_UV_STUB = """#!/bin/bash
echo "$*" >> "$STUB_LOG"
if [ "$2" = pytest ]; then
  if [ "$(grep -c '^run pytest' "$STUB_LOG")" = 1 ]; then exit "$FIRST_RC"; fi
  exit "$SECOND_RC"
fi
exit "$SCRIPT_RC"
"""

_BASH_MODES = (["bash", "-e", "-c"], ["bash", "-eo", "pipefail", "-c"])
# first run, retry, script -> the step's exit, whether the retry ran, whether the script ran.
_EXIT_CASES = [
    pytest.param(0, 0, 0, 0, False, False, id="first-green"),
    pytest.param(1, 0, 0, 0, True, True, id="red-then-green"),
    pytest.param(1, 1, 0, 1, True, True, id="red-then-red"),
    pytest.param(1, 0, 3, 0, True, True, id="script-fails-after-green-retry"),
    pytest.param(1, 1, 3, 1, True, True, id="script-fails-after-red-retry"),
    pytest.param(1, 5, 0, 5, True, True, id="retry-finds-nothing-cached"),
]


@pytest.mark.parametrize("mode", _BASH_MODES, ids=["bash-e", "bash-e-pipefail"])
@pytest.mark.parametrize(
    ("first", "second", "script", "expected", "retried", "reported"), _EXIT_CASES
)
def test_the_pytest_step_exit_is_the_second_runs(
    tmp_path, mode, first, second, script, expected, retried, reported
):
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    uv = stub_dir / "uv"
    uv.write_text(_UV_STUB, encoding="utf-8")
    uv.chmod(0o755)
    log = tmp_path / "uv.log"
    env = {
        **os.environ,
        "PATH": f"{stub_dir}{os.pathsep}{os.environ['PATH']}",
        "RUNNER_TEMP": str(tmp_path),
        "STUB_LOG": str(log),
        "FIRST_RC": str(first),
        "SECOND_RC": str(second),
        "SCRIPT_RC": str(script),
    }
    result = subprocess.run(
        [*mode, _pytest_step()], env=env, capture_output=True, text=True, timeout=30
    )
    calls = log.read_text(encoding="utf-8").splitlines()
    assert result.returncode == expected, result.stderr
    assert sum(call.startswith("run pytest") for call in calls) == (2 if retried else 1)
    assert any("scripts/ci_flakes.py" in call for call in calls) == reported
    assert ("ci_flakes: no block" in result.stdout) == (script != 0)


# `ruff format --check .` has the same flag with another meaning: only the script's counts.
_CHECK_FLAG = re.compile(r"ci_flakes\.py\s+--check[ =]+(\S+)")


def undeclared_check_names(run_steps: list[str], declared: set[str]) -> list[str]:
    """The `--check <name>` values in `run_steps` that are not a name under `checks`."""
    names = [name for step in run_steps for name in _CHECK_FLAG.findall(step)]
    return sorted({name.strip("\"'") for name in names} - declared)


def _stack_data() -> Any:
    return yaml.safe_load(STACK_YAML.read_text(encoding="utf-8"))


def test_every_check_flag_in_ci_and_every_rerun_key_is_a_declared_check():
    data = _stack_data()
    declared = set(stack.checks(data, STACK_YAML))
    assert _CHECK_FLAG.search(_pytest_step())
    assert undeclared_check_names(_run_steps(), declared) == []
    assert set(stack.rerun_checks(data, STACK_YAML)) <= declared


def test_the_check_flag_guard_rejects_a_name_the_stack_does_not_declare():
    assert undeclared_check_names(
        ["ci_flakes.py --check tests a b", "ci_flakes.py --check nope", "ruff --check ."], {"tests"}
    ) == ["nope"]
    assert undeclared_check_names(['ci_flakes.py --check "ghost" a b'], {"tests"}) == ["ghost"]


def test_setup_uv_has_an_explicit_version():
    step = _setup_uv_step()
    version = step.get("with", {}).get("version")
    assert version, f"astral-sh/setup-uv in {CI_YML} has no explicit `version:` (ADR-0022)"


def test_mypy_files_is_non_empty():
    assert _mypy_files()


def test_every_mypy_file_exists():
    for entry in _mypy_files():
        assert (REPO / entry).exists(), f"[tool.mypy] files: {entry!r} does not exist"


# The two paths under `tests/` the checked scope admits: the in-memory doubles and the module
# that assigns them to their ports (GH-227, the 2026-10-08 addendum to ADR-0021). Nothing else
# under `tests/` is checked, so nothing else is admitted.
MYPY_TEST_ENTRIES = frozenset({"tests/fakes.py", "tests/conformance.py"})
# The scripts the scope admits: the read-only poller-journal measure (GH-362) and the gate
# duration by concurrency table (GH-361), and the pure renderer and the stale check of the
# docs generator (GH-400; `generate.py` imports `render` by name and stays out), its phase
# table, the shared import reader, the process package-graph builder and the class-page model
# (GH-430), the CI flake block writer (GH-479). Other scripts are not checked, so none is admitted.
MYPY_SCRIPT_ENTRIES = frozenset(
    {
        "scripts/poll_waits.py",
        "scripts/gate_concurrency.py",
        "scripts/docs/render.py",
        "scripts/docs/check.py",
        "scripts/docs/groups.py",
        "scripts/docs/imports.py",
        "scripts/docs/packages.py",
        "scripts/docs/classes.py",
        "scripts/ci_flakes.py",
    }
)


def _outside_scope(entries: list[str]) -> list[str]:
    """The entries that are neither `agentic` itself, nor under `agentic/`, nor one of
    `MYPY_TEST_ENTRIES` or `MYPY_SCRIPT_ENTRIES`."""
    admitted = MYPY_TEST_ENTRIES | MYPY_SCRIPT_ENTRIES
    return [
        entry
        for entry in entries
        if not (entry == "agentic" or entry.startswith("agentic/") or entry in admitted)
    ]


def test_every_mypy_file_is_inside_agentic():
    outside = _outside_scope(_mypy_files())
    assert not outside, f"[tool.mypy] files: {outside!r} is outside agentic/ and the named tests"


def test_the_guard_admits_the_named_doubles_and_refuses_any_other_test_file():
    assert _outside_scope(["agentic/shared", "tests/fakes.py", "tests/conformance.py"]) == []
    assert _outside_scope(["tests/fakes.py", "tests/other.py", "tests"]) == [
        "tests/other.py",
        "tests",
    ]


def test_the_guard_admits_the_named_script_and_refuses_any_other_script():
    assert _outside_scope(["scripts/poll_waits.py", "scripts/gate_concurrency.py"]) == []
    assert _outside_scope(["scripts/poll_waits.py", "scripts/affected_tests.py", "scripts"]) == [
        "scripts/affected_tests.py",
        "scripts",
    ]


def test_the_script_entries_in_mypy_files_are_exactly_the_named_set():
    entries = {entry for entry in _mypy_files() if entry.startswith("scripts")}
    assert entries == MYPY_SCRIPT_ENTRIES


def test_the_test_entries_in_mypy_files_are_exactly_the_named_set():
    entries = {entry for entry in _mypy_files() if entry.startswith("tests")}
    assert entries == MYPY_TEST_ENTRIES


def test_mypy_files_excludes_the_pinned_plugins_submodule():
    for entry in _mypy_files():
        assert not entry.startswith("agentic/plugins"), (
            f"[tool.mypy] files: {entry!r} is inside the pinned plugins submodule (ADR-0013)"
        )


def test_the_declared_witness_runs_at_the_repo_root_and_resolves_under_it():
    """The witness's own contract, separate from the checks/setup <-> ci.yml one above
    (ADR-0024): this repo's declared `witness`, read off `.agentic/stack.yaml` through
    the domain exactly as `GitStack` would, must actually run through the same project
    runner as the checks and print a path that resolves under the repo it just
    measured. `witness` is deliberately not among `_declared_commands()` above and has
    no `run:` step in `ci.yml`: it is not a check, CI delivers nothing and has no
    checkout to verify against."""
    data = yaml.safe_load(STACK_YAML.read_text(encoding="utf-8"))
    command = stack.witness(data, STACK_YAML)
    assert command is not None

    result = real_commands().run(REPO, command, timeout_s=120.0)
    assert result.passed, result.output

    lines = [line.strip() for line in result.output.splitlines() if line.strip()]
    printed = Path(lines[-1])
    assert printed.is_absolute() and printed.is_relative_to(REPO), result.output


def test_the_declared_parallel_checks_is_a_bool_the_gate_can_read():
    """This repo's own `parallel_checks`, read through the domain exactly as `GitStack`
    would: opted in only on the evidence ADR-0044 pastes, and a real bool either way, so
    a broken value fails here before it fails preflight."""
    data = yaml.safe_load(STACK_YAML.read_text(encoding="utf-8"))
    assert stack.parallel_checks(data, STACK_YAML) is True
    assert "ADR-0044" in STACK_YAML.read_text(encoding="utf-8")


def test_this_repo_declares_stacking_on_and_the_gate_reads_a_real_bool():
    """GH-858: agentic-system turns the stacked start on (apostrophe stays off by default),
    read through the domain exactly as `GitStack.stacking` would, so a malformed value fails
    here and not in the poller's launch judgement."""
    data = yaml.safe_load(STACK_YAML.read_text(encoding="utf-8"))
    assert stack.stacking(data, STACK_YAML) is True
    assert stack.stacking({"checks": {"tests": "pytest"}}, STACK_YAML) is False


def test_this_repos_stack_loads_through_the_three_footprint_loaders():
    """GH-1230: this repo's real `.agentic/stack.yaml`, read through the domain exactly as
    `GitStack` would. Its four append-only paths never enter a footprint, it names no hotspot
    and leaves the admission switch at its default."""
    data = yaml.safe_load(STACK_YAML.read_text(encoding="utf-8"))
    # One string, so the guard of `test_affected_tests.py` does not read the paths as reads.
    assert stack.footprint_ignore(data, STACK_YAML) == tuple(
        "CONTEXT-MAP.md agentic/core/*/CONTEXT.md docs/adr/** docs/decisiones-del-dueño.md".split()
    )
    assert stack.hotspots(data, STACK_YAML) == ()
    assert stack.footprint_admission(data, STACK_YAML) is True
    assert "hotspots" not in data
    assert "footprint_admission" not in data


def test_this_repos_stack_declares_the_complexity_baseline_as_generated():
    """GH-1439: the baseline is declared before the file exists, so the size budget reads it from
    the task's base. A glob that matches every path stays refused, and the footprint drops it."""
    data = yaml.safe_load(STACK_YAML.read_text(encoding="utf-8"))
    # Built in two pieces, so the guard of `test_affected_tests.py` does not read it as a read.
    baseline = "scripts/" + "complexity_baseline.json"
    declared = stack.generated(data, STACK_YAML)
    assert baseline in declared
    with pytest.raises(ValueError, match="refused"):
        stack.generated({**data, "generated": ["**"]}, STACK_YAML)
    assert footprint.ignored(baseline, declared, ()) is True
    assert footprint.ignored("scripts/other.json", declared, ()) is False


def test_the_declared_delivery_checks_are_this_repos_four_checks_and_docs_in_order():
    """This repo's own fast tier, read through the domain exactly as `GitStack` would; the
    reserved `docs` check joins it last because the stack declares `docs:` (ADR-0074)."""
    data = yaml.safe_load(STACK_YAML.read_text(encoding="utf-8"))
    assert stack.delivery_checks(data, STACK_YAML) == ("tests", "lint", "format", "types", "docs")


def unknown_ci_names(declared: tuple[str, ...], workflow: dict[str, Any]) -> list[str]:
    """What is wrong with the `ci` names a stack declares, against the jobs of a workflow
    (GH-216): a name must be exactly a job's `name:` (its id when it has none), or one
    expansion `name (value, ...)` of a matrix job; a bare matrix name stands for all its
    expansions (GH-535, `ci.matches`). Empty when every name is a real check run."""
    jobs = workflow.get("jobs", {})
    reported: dict[str, bool] = {}
    for job_id, job in jobs.items():
        reported[str(job.get("name", job_id))] = "matrix" in (job.get("strategy") or {})
    matrix_jobs = [job for job, is_matrix in reported.items() if is_matrix]
    violations = []
    for name in declared:
        if any(name.startswith(f"{job} (") and name.endswith(")") for job in matrix_jobs):
            continue  # one expansion of a matrix job, as GitHub reports it
        if name not in reported:
            violations.append(f"`ci` declares {name!r}, which is no job `name:` or id")
    return violations


def _workflow_triggers(workflow: dict[str, Any]) -> set[str]:
    """The event names a workflow triggers on, from the string, list or mapping form."""
    # PyYAML (YAML 1.1) loads a bare `on` as `True`.
    on = workflow.get("on", workflow.get(True))
    if isinstance(on, str):
        return {on}
    if isinstance(on, (list, dict)):
        return {str(event) for event in on}
    return set()


def ci_gate_violations(declared: tuple[str, ...], workflow: dict[str, Any]) -> list[str]:
    """What keeps the `ci` names a stack declares from gating a merge, beyond being real
    check-run names (`unknown_ci_names`): a declared job with a job-level `if` can be
    skipped, and a skipped job never reports success; and a workflow that does not
    trigger on `pull_request` reports nothing on the reviewed head."""
    violations = []
    for job_id, job in workflow.get("jobs", {}).items():
        if str(job.get("name", job_id)) in declared and "if" in job:
            violations.append(f"the job {job_id!r} is declared in `ci` but has a job-level `if`")
    if "pull_request" not in _workflow_triggers(workflow):
        violations.append("the workflow does not trigger on `pull_request`")
    return violations


def test_every_declared_ci_name_is_a_job_of_ci_yml_that_reports_under_that_name():
    """This repo's live `ci` (ADR-0045, GH-216 amendment), read through `stack.ci`, against
    `ci.yml`: every name is a job that reports under it, the job is unconditional and the
    workflow triggers on `pull_request`. The guard is also run on workflows it must reject.

    The product template `agentic/core/knowledge/domain/stack.yaml` is out of scope on
    purpose: it is not this repo's declaration, and its `ci` is its own to keep off."""
    text = STACK_YAML.read_text(encoding="utf-8")
    declared = stack.ci(yaml.safe_load(text), STACK_YAML)
    assert declared, f"{STACK_YAML} declares no `ci`"
    workflow = yaml.safe_load(CI_YML.read_text(encoding="utf-8"))
    assert unknown_ci_names(declared, workflow) == []
    assert ci_gate_violations(declared, workflow) == []
    assert "ADR-0045" in text

    skippable = copy.deepcopy(workflow)
    skippable["jobs"]["check"]["if"] = "github.event_name == 'push'"
    assert any("job-level `if`" in v for v in ci_gate_violations(declared, skippable))

    no_pull_request = copy.deepcopy(workflow)
    no_pull_request[True if True in no_pull_request else "on"] = {"push": None}
    assert any("pull_request" in v for v in ci_gate_violations(declared, no_pull_request))
    assert ci_gate_violations(declared, {**workflow, "on": ["push", "pull_request"]}) == []


def test_unknown_ci_names_rejects_a_name_that_is_no_job_and_a_prefix_of_one():
    workflow = {"jobs": {"check": {"steps": []}, "e2e": {"name": "End to end", "steps": []}}}
    assert unknown_ci_names(("check", "End to end"), workflow) == []
    assert unknown_ci_names(("e2e",), workflow) != []  # the id of a named job is not reported
    [violation] = unknown_ci_names(("chec",), workflow)  # never matched by prefix
    assert "'chec'" in violation


def test_unknown_ci_names_accepts_a_matrix_job_bare_or_expanded_and_rejects_a_stray_one():
    workflow = {"jobs": {"web": {"strategy": {"matrix": {"node": [20, 22]}}, "steps": []}}}
    assert unknown_ci_names(("web",), workflow) == []  # the id stands for all expansions
    assert unknown_ci_names(("web (20)", "web (22)"), workflow) == []
    assert unknown_ci_names(("web (", "webs (20)"), workflow) != []
    [violation] = unknown_ci_names(("api",), workflow)
    assert "'api'" in violation


def _mypy_option_names() -> list[str]:
    """Every `[tool.mypy]` key except `files` itself: the registry `CODING_STANDARDS.md`
    is allowed to point at, never one of its options (ADR-0012, adenda `standards`)."""
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    return [key for key in data["tool"]["mypy"] if key != "files"]


def _standards_violations(text: str) -> list[str]:
    """Every forbidden spelling this repo's own `CODING_STANDARDS.md` must not carry: a
    path under `agentic/`, or the name of a `[tool.mypy]` option other than the
    registry key `files` (ADR-0021's dial, not its contents)."""
    found = ["agentic/"] if "agentic/" in text else []
    found += [option for option in _mypy_option_names() if option in text]
    return found


def test_this_repos_standards_name_its_type_checker_and_its_test_runner():
    """A materialisation that names no tool is an empty file passing for a full one
    (ADR-0012, adenda `standards`, subtask `standards`)."""
    text = STANDARDS.read_text(encoding="utf-8")
    assert "mypy" in text
    assert "pytest" in text


def test_this_repos_standards_name_no_path_under_agentic_and_no_mypy_option():
    text = STANDARDS.read_text(encoding="utf-8")
    assert _standards_violations(text) == []


def test_the_standards_violation_check_actually_rejects_a_forbidden_spelling():
    """Proves the guard above is not vacuous: a path under `agentic/` and a bare
    `[tool.mypy]` option both trip it, not only their absence in today's file."""
    bad = "See `agentic/core/knowledge/domain` and set `disallow_untyped_defs = true`."
    assert _standards_violations(bad) == ["agentic/", "disallow_untyped_defs"]


# ---------------------------------------------------------------------------
# Pin guard (ADR-0027, subtask `pin-guard`): GH-74 pinned `astral-sh/setup-uv`'s
# `version:` to `"10.2.0"`, the action's own major, not a uv release -- uv is at
# 0.12.x and the tarball 404'd in CI. Neither the Developer nor the Tech Lead
# reviewer can query a registry, so the defect class is verified offline
# instead: a version literal in a file no command under `checks` or `setup`
# ever executes. `.github/workflows/**` is today's only instance.

# `uses:` prefix -> the local command whose output states this project's version
# of the tool that action pins. One entry today. Never read from a module global
# by `unknown_pins` -- passed in as `table`, so a rejecting case (an unknown
# prefix) is expressible without touching this real table.
PIN_ORACLE: dict[str, str] = {"astral-sh/setup-uv": "uv --version"}

# `uses:` prefix -> the ref pinned the last time a human touched it (ADR-0022).
# Verbatim against `ci.yml` today; `test_unknown_pins_accepts_todays_real_steps`
# is what keeps this table honest, the same discipline `_mypy_option_names`
# already applies to the mypy registry.
PINNED_REFS: dict[str, str] = {
    "actions/checkout": "v7",
    "astral-sh/setup-uv": "v10.2.0",
}

_VERSION_KEY = re.compile(r"^version$|(-|_)version$")
_LITERAL_VERSION = re.compile(r"^\d+(\.\d+)*$")
_RUN_VERSION_LITERAL = re.compile(r"==\d+(\.\d+)*|@\d+\.\d+(\.\d+)*|/\d+\.\d+(\.\d+)*(?:/|$)")
_UV_VERSION_LINE = re.compile(r"^uv (\d+(?:\.\d+)*)\b")

PIN_NO_ORACLE = (
    "`ci.yml`'s `{step}` step pins `with: {key}: {value!r}` but `{prefix}` has no "
    "oracle in PIN_ORACLE (tests/test_stack.py): add one naming the local command "
    "that states this project's version of what `{prefix}` pins, or take the pin "
    "out."
)
PIN_NOT_LITERAL = (
    "`ci.yml`'s `{step}` step pins `{key}: {value!r}`, which is not a single "
    "literal version (the accepted shape: digits and dots only, stated once here "
    "and pointed at by CODING_STANDARDS.md). `latest`, a range and a `${{ }}` "
    "expression all reinstate the mobile uv `version:` exists to prevent "
    "(ADR-0022); pin a literal release instead."
)
PIN_MALFORMED_OBSERVED = (
    "`ci.yml`'s `{step}` step pins `{key}`, but `{command}` printed `{output}`, "
    "not a parseable version: the guard cannot state this tool's major here, so "
    "it fails closed. Run `{command}` locally and confirm it prints `uv X.Y.Z "
    "(...)`."
)
PIN_MISMATCH = (
    '`ci.yml`\'s `{step}` step pins `{key}: "{pinned}"`; the uv that runs this '
    "repo's checks reports `{observed}`, from `{command}`. `{key}` claims uv "
    "`{pinned}` shares a major with that uv; it does not -- uv went major. Bump "
    "`version:` in `ci.yml`'s `{step}` step to a `{observed_major}.x` release, a "
    "human commit (ADR-0022), and name the bump in the pull request body."
)
PIN_RUN_LITERAL = (
    "`ci.yml`'s `{step}` step's `run:` carries a version literal (`{token}`) with "
    "no oracle: add one, or take the version out of the command. Being declared "
    "under `checks` or `setup` does not exempt it -- only carrying no version "
    "literal does."
)
PIN_REF_CHANGED = (
    "`ci.yml`'s `{step}` step's `uses:` ref changed from `{prefix}@{expected}` to "
    "`{actual}`: a `uses:` ref is a human commit (ADR-0022); revert it and name "
    "the bump in the pull request body."
)


def _is_version_key(key: str) -> bool:
    """A `with:` key this guard governs: named exactly `version`, or ending in
    `-version`/`_version` -- spelled by key name so two Developers cannot draw
    the boundary differently."""
    return bool(_VERSION_KEY.search(key))


def _uses_prefix(uses: str) -> str:
    return uses.split("@", 1)[0]


def _parse_pin_version(value: object) -> str | None:
    """The accepted shape a `with:` version input must hold: a single literal
    version, digits and dots only. `latest`, a range, a `${{ }}` expression and
    an empty string all return `None`."""
    if not isinstance(value, str) or not _LITERAL_VERSION.match(value):
        return None
    return value


def _version_major(version: str) -> str:
    return version.split(".", 1)[0]


def _parse_observed_uv_version(output: str) -> str | None:
    """`uv --version` prints `uv 0.12.13 (<sha> <date>)`; anything else -- an
    unreachable binary's shell error, a future format -- fails closed."""
    match = _UV_VERSION_LINE.match(output.strip())
    return match.group(1) if match else None


def _step_label(step: dict[str, Any], index: int) -> str:
    name = step.get("name")
    return str(name) if name else f"step {index}"


def unknown_pins(
    steps: list[dict[str, Any]],
    table: dict[str, str],
    observed: dict[str, str] | None = None,
    pinned_refs: dict[str, str] | None = None,
) -> list[str]:
    """PURE: no subprocess, no filesystem. One message per offending step,
    fail-closed by enumeration over EVERY step.

    `table` maps a `uses:` prefix to the oracle command naming this project's
    version of what that prefix pins; passed as a parameter, never read from a
    module global, so a rejecting case is expressible without touching the real
    `PIN_ORACLE`. `observed` maps that same command string to its raw output, so
    both version parses -- the workflow value and the oracle's output line --
    live inside this pure layer; the caller owns the one subprocess. `pinned_refs`
    defaults to `PINNED_REFS`.

    Three independent rules walk every step:
    1. A `with:` key named exactly `version` or ending in `-version`/`_version`
       whose `uses:` prefix is absent from `table` fails (fail-closed
       enumeration). Present but not a single literal version fails. Present,
       literal, and the prefix's oracle has been observed: fails unless the
       pinned and observed versions share a major (a namespace claim, not
       equality -- a patch bump on either side never fails this).
    2. A `uses:` ref whose prefix is in `pinned_refs` but whose suffix changed
       fails: `uses:` refs are a human commit (ADR-0022).
    3. A `run:` step (no `uses:`) carrying a version-literal token fails with "no
       oracle for this pin", whether or not that command is declared under
       `checks`/`setup` -- the exemption is conjunctive (declared AND
       version-free); a declared command that gains a literal fails like any
       other, which is GH-74's shape reinstated as a `run:` step.
    """
    observed = observed or {}
    pinned_refs = PINNED_REFS if pinned_refs is None else pinned_refs
    violations: list[str] = []

    for index, step in enumerate(steps):
        label = _step_label(step, index)
        uses = step.get("uses")
        prefix = _uses_prefix(uses) if uses else None

        for key, value in (step.get("with") or {}).items():
            if not _is_version_key(key):
                continue
            if prefix is None or prefix not in table:
                violations.append(
                    PIN_NO_ORACLE.format(
                        step=label, key=key, value=value, prefix=prefix or "(no uses:)"
                    )
                )
                continue
            pinned = _parse_pin_version(value)
            if pinned is None:
                violations.append(PIN_NOT_LITERAL.format(step=label, key=key, value=value))
                continue
            command = table[prefix]
            output = observed.get(command)
            if output is None:
                continue
            observed_version = _parse_observed_uv_version(output)
            if observed_version is None:
                violations.append(
                    PIN_MALFORMED_OBSERVED.format(
                        step=label, key=key, command=command, output=output
                    )
                )
                continue
            if _version_major(pinned) != _version_major(observed_version):
                violations.append(
                    PIN_MISMATCH.format(
                        step=label,
                        key=key,
                        pinned=pinned,
                        observed=observed_version,
                        command=command,
                        observed_major=_version_major(observed_version),
                    )
                )

        if uses and prefix in pinned_refs:
            expected = pinned_refs[prefix]
            actual = uses.split("@", 1)[1] if "@" in uses else ""
            if actual != expected:
                violations.append(
                    PIN_REF_CHANGED.format(
                        step=label, prefix=prefix, expected=expected, actual=actual
                    )
                )

        if uses is None and "run" in step:
            match = _RUN_VERSION_LITERAL.search(step["run"])
            if match:
                violations.append(PIN_RUN_LITERAL.format(step=label, token=match.group(0)))

    return violations


def _all_ci_steps() -> list[dict[str, Any]]:
    ci = yaml.safe_load(CI_YML.read_text(encoding="utf-8"))
    steps: list[dict[str, Any]] = ci["jobs"]["check"]["steps"]
    return steps


def test_unknown_pins_accepts_todays_real_steps():
    assert unknown_pins(_all_ci_steps(), PIN_ORACLE) == []


def test_unknown_pins_rejects_a_with_key_absent_from_the_oracle_table():
    step = {"uses": "actions/setup-python@v5", "with": {"python-version": "3.13"}}
    violations = unknown_pins([step], PIN_ORACLE)
    assert violations and "actions/setup-python" in violations[0]


def test_unknown_pins_accepts_a_step_whose_uses_is_in_the_table():
    step = {"uses": "astral-sh/setup-uv@v10.2.0", "with": {"enable-cache": True}}
    assert unknown_pins([step], PIN_ORACLE) == []


def test_unknown_pins_rejects_the_historical_setup_uv_major_mismatch():
    """GH-74: `version: "10.2.0"` was the action's own major, not a uv release;
    uv on `PATH` was 0.12.x and the tarball 404'd in CI."""
    step = {"uses": "astral-sh/setup-uv@v10.2.0", "with": {"version": "10.2.0"}}
    observed = {"uv --version": "uv 0.12.13 (deadbeef 2026-08-01)"}
    violations = unknown_pins([step], PIN_ORACLE, observed=observed)
    assert violations and "10.2.0" in violations[0] and "0.12.13" in violations[0]


def test_unknown_pins_accepts_a_patch_only_drift():
    step = {"uses": "astral-sh/setup-uv@v10.2.0", "with": {"version": "0.12.13"}}
    observed = {"uv --version": "uv 0.12.14 (deadbeef 2026-08-01)"}
    assert unknown_pins([step], PIN_ORACLE, observed=observed) == []


def test_unknown_pins_rejects_latest():
    step = {"uses": "astral-sh/setup-uv@v10.2.0", "with": {"version": "latest"}}
    violations = unknown_pins([step], PIN_ORACLE)
    assert violations and "literal" in violations[0]


def test_unknown_pins_rejects_a_range():
    step = {"uses": "astral-sh/setup-uv@v10.2.0", "with": {"version": ">=0.12,<1"}}
    violations = unknown_pins([step], PIN_ORACLE)
    assert violations and "literal" in violations[0]


def test_unknown_pins_rejects_an_expression():
    step = {"uses": "astral-sh/setup-uv@v10.2.0", "with": {"version": "${{ vars.UV_VERSION }}"}}
    violations = unknown_pins([step], PIN_ORACLE)
    assert violations and "literal" in violations[0]


def test_unknown_pins_rejects_an_empty_string():
    step = {"uses": "astral-sh/setup-uv@v10.2.0", "with": {"version": ""}}
    violations = unknown_pins([step], PIN_ORACLE)
    assert violations and "literal" in violations[0]


def test_unknown_pins_rejects_a_malformed_uv_version_line():
    step = {"uses": "astral-sh/setup-uv@v10.2.0", "with": {"version": "0.12.13"}}
    observed = {"uv --version": "command not found: uv"}
    violations = unknown_pins([step], PIN_ORACLE, observed=observed)
    assert violations and "not a parseable version" in violations[0]


def test_unknown_pins_rejects_a_run_step_with_a_version_literal():
    step = {"run": "pipx install uv==10.2.0"}
    violations = unknown_pins([step], PIN_ORACLE)
    assert violations and "no oracle" in violations[0]


def test_unknown_pins_rejects_a_declared_command_that_gains_a_version_literal():
    """The exemption is conjunctive (declared under `checks`/`setup` AND
    version-free): a command sharing a declared prefix still fails once it
    carries a literal -- GH-74's shape reinstated as a `run:` step. A blanket
    "every undeclared run: step fails" would be wrong too (see the accepting
    case below), which is why this rule checks the literal, not declaration."""
    declared = _declared_commands()
    assert "uv sync --locked" in declared
    step = {"run": "uv sync --locked && pipx install uv==10.2.0"}
    violations = unknown_pins([step], PIN_ORACLE)
    assert violations and "no oracle" in violations[0]


def test_unknown_pins_accepts_a_declared_version_free_run_step():
    declared = _declared_commands()
    step = {"run": declared[0]}
    assert unknown_pins([step], PIN_ORACLE) == []


def test_unknown_pins_rejects_a_changed_uses_ref():
    step = {"uses": "astral-sh/setup-uv@v7", "with": {"version": "0.12.13"}}
    violations = unknown_pins([step], PIN_ORACLE)
    assert violations and "human commit" in violations[0]


def test_pin_mismatch_message_names_all_four_parts():
    """On the model of `test_the_standards_violation_check_actually_rejects_a_
    forbidden_spelling`: proves `PIN_MISMATCH` is not vacuous -- the pinned value
    and its source, the observed value and the command that produced it, the
    claim, and the single edit that fixes it, all land in a formatted instance."""
    message = PIN_MISMATCH.format(
        step="setup-uv",
        key="version",
        pinned="10.2.0",
        observed="0.12.13",
        command="uv --version",
        observed_major="0",
    )
    assert "10.2.0" in message and "ci.yml" in message and "setup-uv" in message
    assert "0.12.13" in message and "uv --version" in message
    assert "major" in message
    assert "version:" in message and "human commit" in message


def test_pin_guard_accepts_the_real_ci_workflow_against_the_locally_observed_uv():
    """The ONE test in this file that spawns the `uv --version` subprocess
    (ADR-0027, subtask `pin-guard`). When uv is unreachable this fails HERE, by
    name, naming the pin guard -- never at import time, never as a collection
    error elsewhere in this file. Runs through `ShellCommands`, the same runner
    the checks use, since `uv` itself (unlike `python`, ADR-0024) is not a
    per-venv artefact `without_own_toolchain` would strip off `PATH`."""
    command = PIN_ORACLE["astral-sh/setup-uv"]
    result = real_commands().run(REPO, command, timeout_s=30.0)
    assert result.passed, (
        f"the pin guard's oracle command {command!r} did not run, so it cannot "
        f"verify astral-sh/setup-uv's `version:` in {CI_YML}: {result.output}"
    )
    assert _parse_observed_uv_version(result.output) is not None, (
        f"the pin guard's oracle command {command!r} printed {result.output!r}, "
        "which does not parse as `uv X.Y.Z (...)`"
    )
    assert unknown_pins(_all_ci_steps(), PIN_ORACLE, observed={command: result.output}) == []


# ---------------------------------------------------------------------------
# Floor/lock guard (GH-131, subtask `harness`, ADR-0027-class hole): `setup: deps:
# uv sync --locked` runs once when a checkout is born, against the BASE
# `pyproject.toml` (ADR-0011, third addendum), and none of the four declared
# checks re-locks. So a floor moved above a stale `uv.lock` entry delivers green
# here and goes red in CI, the same defect class `unknown_pins` closes for a
# `.github/workflows/**` literal -- except this literal lives in `pyproject.toml`
# and `uv.lock`, which `unknown_pins` does not scope. Verified offline: parsed
# TOML in, a list of violation strings out, no subprocess.

# The three dependencies ADR-0022 names as ungrouped in its Dependabot split: each
# gets its own PR, never folded into the weekly grouped stream. Passed as a
# parameter's default, never hidden inside the function, so a rejecting case can
# name a narrower or different tuple without touching the real one.
UNGROUPED_DEPENDENCIES: tuple[str, ...] = (
    "claude-agent-sdk",
    "langgraph",
    "langgraph-checkpoint-sqlite",
)

_FLOOR_SPEC = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)>=([0-9]+(?:\.[0-9]+)*)$")

FLOOR_MISSING = (
    "{name!r} is in UNGROUPED_DEPENDENCIES but has no `name>=X.Y.Z` floor in "
    "`[project] dependencies` of {pyproject} -- add one or drop it from the tuple."
)
FLOOR_NO_LOCK_ENTRY = (
    "{name!r} floors `{name}>={floor}` in {pyproject}, but {lock} resolves no "
    "version for it -- run `uv lock` (or `uv lock --upgrade-package {name}`) and "
    "commit the result."
)
FLOOR_UNSATISFIED = (
    "{name!r} floors `{name}>={floor}` in {pyproject}, but {lock} resolves "
    "`{locked}`, which does not satisfy that floor -- the checkout's one-time "
    "`uv sync --locked` (ADR-0011) will deliver green on this stale lock and go "
    "red in CI. Run `uv lock` and commit the result."
)
FLOOR_NOT_EXACT = (
    "`claude-agent-sdk` is pinned by its BUNDLED CLI (ADR-0035), not by its pip "
    "version: {lock} resolves `{locked}`, which satisfies the `>={floor}` floor "
    "in {pyproject} but is not equal to it. Move the floor to `{locked}` (or "
    "re-lock to the floor's own version) so the two literals this task cares "
    "about -- the floor a human reads and the wheel a Developer's `uv sync "
    "--locked` actually installs -- name the same release. `langgraph` and "
    "`langgraph-checkpoint-sqlite` are not held to this: their floors are open "
    "ranges this repo does not pin to a specific bundled artefact."
)


def _dependency_floors(dependencies: list[str]) -> dict[str, str]:
    """name -> floor version, parsed from each `[project] dependencies` entry of
    the shape `name>=X.Y.Z` -- the only operator every floor in this file uses
    today. An entry of a different shape (an extra, a different operator, no
    version at all) is silently skipped: only the three named dependencies are
    ever looked up by `floor_lock_disagreements` below, and a genuinely missing
    floor for one of those three is `FLOOR_MISSING`, not a silent pass."""
    floors: dict[str, str] = {}
    for entry in dependencies:
        match = _FLOOR_SPEC.match(entry.replace(" ", ""))
        if match:
            floors[match.group(1)] = match.group(2)
    return floors


def _locked_versions(lock: dict[str, Any]) -> dict[str, str]:
    return {
        package["name"]: package["version"]
        for package in lock.get("package", [])
        if "name" in package and "version" in package
    }


def _version_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def floor_lock_disagreements(
    dependencies: list[str],
    lock_versions: dict[str, str],
    names: tuple[str, ...] = UNGROUPED_DEPENDENCIES,
    pyproject_label: str = "pyproject.toml",
    lock_label: str = "uv.lock",
) -> list[str]:
    """PURE: no filesystem, no subprocess -- `dependencies` is `[project]
    dependencies` already parsed by `tomllib`, `lock_versions` is `name ->
    version` already parsed from `uv.lock`'s `[[package]]` array. One message per
    offending dependency, over exactly `names` (ADR-0022's ungrouped three by
    default).

    Two rules, asymmetric on purpose (the asymmetry lives in the message, not
    only here): every name in `names` must have its `uv.lock` version SATISFY
    its `pyproject.toml` floor (`>=`, compared as a version tuple, never as a
    string). `claude-agent-sdk` ADDITIONALLY must resolve to EXACTLY its floor.
    `langgraph` floors at `>=1.0` and `langgraph-checkpoint-sqlite` at
    `>=3.1.1`; neither is held to equality, because neither floor names a
    specific bundled artefact the way `claude-agent-sdk`'s does (ADR-0035) --
    holding all three to equality would go red on this repo's own lock the
    moment `uv lock` picks a patch release above either open floor.
    """
    floors = _dependency_floors(dependencies)
    violations: list[str] = []
    for name in names:
        floor = floors.get(name)
        if floor is None:
            violations.append(FLOOR_MISSING.format(name=name, pyproject=pyproject_label))
            continue
        locked = lock_versions.get(name)
        if locked is None:
            violations.append(
                FLOOR_NO_LOCK_ENTRY.format(
                    name=name, floor=floor, pyproject=pyproject_label, lock=lock_label
                )
            )
            continue
        if _version_tuple(locked) < _version_tuple(floor):
            violations.append(
                FLOOR_UNSATISFIED.format(
                    name=name,
                    floor=floor,
                    locked=locked,
                    pyproject=pyproject_label,
                    lock=lock_label,
                )
            )
            continue
        if name == "claude-agent-sdk" and locked != floor:
            violations.append(
                FLOOR_NOT_EXACT.format(
                    floor=floor, locked=locked, pyproject=pyproject_label, lock=lock_label
                )
            )
    return violations


def _pyproject_dependencies() -> list[str]:
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    deps: list[str] = data["project"]["dependencies"]
    return deps


def _uv_lock_versions() -> dict[str, str]:
    lock = tomllib.loads((REPO / "uv.lock").read_text(encoding="utf-8"))
    return _locked_versions(lock)


def test_floor_lock_disagreements_accepts_todays_real_pyproject_and_lock():
    assert floor_lock_disagreements(_pyproject_dependencies(), _uv_lock_versions()) == []


def test_floor_lock_disagreements_rejects_a_lock_below_the_floor():
    """The core of the ADR-0027-class hole this guard closes: a floor moved
    above a stale `uv.lock` entry, exactly the shape a Developer produces by
    editing `pyproject.toml` without re-running `uv lock`."""
    deps = ["langgraph-checkpoint-sqlite>=3.1.1"]
    locked = {"langgraph-checkpoint-sqlite": "3.0.0"}
    violations = floor_lock_disagreements(deps, locked, names=("langgraph-checkpoint-sqlite",))
    assert violations and "3.0.0" in violations[0] and "3.1.1" in violations[0]


def test_floor_lock_disagreements_accepts_a_satisfied_open_floor_that_is_not_exact():
    """`langgraph` and `langgraph-checkpoint-sqlite` are never held to equality:
    a lock that satisfies but does not equal the floor is accepted for them,
    unlike `claude-agent-sdk` below."""
    deps = ["langgraph>=1.0"]
    locked = {"langgraph": "1.2.11"}
    assert floor_lock_disagreements(deps, locked, names=("langgraph",)) == []


def test_floor_lock_disagreements_rejects_claude_agent_sdk_off_by_a_patch():
    """`claude-agent-sdk` alone needs exact equality: this repo depends on the
    CLI a specific wheel BUNDLES (ADR-0035), not on the range its floor merely
    satisfies, so a lock that satisfies but does not equal the floor still
    fails here -- the branch `test_floor_lock_disagreements_accepts_a_satisfied_
    open_floor_that_is_not_exact` above proves is not taken for the other two."""
    deps = ["claude-agent-sdk>=0.2.159"]
    locked = {"claude-agent-sdk": "0.2.160"}
    violations = floor_lock_disagreements(deps, locked, names=("claude-agent-sdk",))
    assert violations and "0.2.160" in violations[0] and "0.2.159" in violations[0]


def test_floor_lock_disagreements_rejects_a_dependency_with_no_floor_at_all():
    violations = floor_lock_disagreements([], {}, names=("claude-agent-sdk",))
    assert violations and "claude-agent-sdk" in violations[0]


def test_floor_lock_disagreements_rejects_a_floor_with_no_matching_lock_entry():
    deps = ["claude-agent-sdk>=0.2.159"]
    violations = floor_lock_disagreements(deps, {}, names=("claude-agent-sdk",))
    assert violations and "resolves no version" in violations[0]


# `KEY_REFERENCE` (GH-400, subtask `entry-points`): the table the generated stack-yaml
# reference is written from. It is checked against the readers it describes.
MINIMAL = {"product": "p", "checks": {"tests": "pytest"}}
SUB_KEYS = {
    "docs": stack.DOCS_KEYS,
    "design": stack.DESIGN_KEYS,
    "performance": stack.PERFORMANCE_KEYS,
    "rerun_checks": stack.RERUN_KEYS,
    "verifications": stack_checks.VERIFICATION_KEYS,
    "ci_covers": stack.COVER_KEYS,
    "ci_dispatch": stack.DISPATCH_KEYS,
    "api_break_line": stack.API_BREAK_KEYS,
    "internal_paths": ("tests", "other"),
}
# A valid declaration of each key a default may depend on.
DECLARED = {"docs": {"generate": "echo hi", "paths": ["docs/generated/**"]}}


def _default_mismatch(entry: stack.KeyReference) -> str | None:
    """Why `entry.default` does not describe what its reader does on a minimal stack, or None."""
    assert entry.reader is not None
    answer = entry.reader(MINIMAL, "stack.yaml")
    match entry.default:
        case stack.Disabled():
            return None if answer is None else f"{entry.name} is Disabled but reads {answer!r}"
        case stack.Computed(absent_as=absent_as):
            if answer is None:
                return f"{entry.name} is Computed but reads None"
            if isinstance(answer, bool):
                # The generated reference prints `false` for a bool unless `absent_as` says more.
                printed = absent_as or "`false`"
                if printed != f"`{str(answer).lower()}`":
                    return (
                        f"{entry.name} reads {answer!r} when absent but is documented as {printed}"
                    )
            return None
        case stack.DependsOn(key):
            changed = entry.reader({**MINIMAL, key: DECLARED[key]}, "stack.yaml")
            return None if changed != answer else f"{entry.name} does not change with {key}"
        case None:
            return f"{entry.name} has no default"
    return None


def test_key_reference_lists_every_key_in_order_with_its_sub_keys():
    assert tuple(entry.name for entry in stack.KEY_REFERENCE) == stack.KEYS
    for entry in stack.KEY_REFERENCE:
        assert entry.sub_keys == SUB_KEYS.get(entry.name, ()), entry.name
        assert entry.description.strip(), entry.name


def test_every_reader_declares_its_return_type():
    for entry in stack.KEY_REFERENCE:
        assert entry.reader is not None, entry.name
        assert "return" in get_type_hints(entry.reader), entry.name


def test_required_keys_have_no_default_and_the_others_have_one():
    required = {entry.name for entry in stack.KEY_REFERENCE if entry.default is None}
    assert required == {"product", "checks"}


def test_each_default_describes_what_its_reader_does_on_a_minimal_stack():
    for entry in stack.KEY_REFERENCE:
        if entry.default is not None:
            assert _default_mismatch(entry) is None, entry.name


def test_a_depends_on_default_is_met_by_a_reader_that_changes_with_its_key():
    # No key of the contract reads differently when another is absent today, so the
    # branch is proved on `checks`, which gains the reserved `docs` check with a block.
    entry = stack.KeyReference("checks", stack.checks, (), stack.DependsOn("docs"), "x")
    assert _default_mismatch(entry) is None


def test_a_default_that_contradicts_its_reader_is_reported():
    for wrong in (stack.Disabled(), stack.DependsOn("docs")):
        entry = stack.KeyReference("setup", stack.setup, (), wrong, "x")
        assert _default_mismatch(entry) is not None
    assert _default_mismatch(
        stack.KeyReference("witness", stack.witness, (), stack.Computed(), "x")
    )
    assert _default_mismatch(stack.KeyReference("product", stack.product, (), None, "x"))


def ci_dispatch_violations(dispatch: stack.CiDispatch, workflow: dict[str, Any]) -> list[str]:
    """What keeps `workflow` from being judged safely by a dispatch of itself on the base's
    copy (GH-462): the declared sha input exists, `permissions` is read-only, the checkout
    takes the input, the run title carries it, and a step validates the sha before anything
    runs it."""
    violations: list[str] = []
    triggers = workflow.get("on", workflow.get(True))
    dispatched = triggers.get("workflow_dispatch") if isinstance(triggers, dict) else None
    inputs = dispatched.get("inputs") if isinstance(dispatched, dict) else None
    if not isinstance(inputs, dict) or dispatch.sha_input not in inputs:
        violations.append(f"no `workflow_dispatch` input `{dispatch.sha_input}`")
    if f"inputs.{dispatch.sha_input}" not in str(workflow.get("run-name", "")):
        violations.append(f"the `run-name` does not carry `inputs.{dispatch.sha_input}`")
    permissions = workflow.get("permissions")
    if not isinstance(permissions, dict) or set(permissions.values()) != {"read"}:
        violations.append("`permissions` is not read-only at workflow level")
    expression = f"inputs.{dispatch.sha_input}"
    steps = workflow.get("jobs", {}).get("check", {}).get("steps", [])
    checkouts = [s for s in steps if str(s.get("uses", "")).startswith("actions/checkout")]
    if not checkouts or any(
        expression not in str(c.get("with", {}).get("ref", "")) for c in checkouts
    ):
        violations.append(f"the checkout ref does not use `{expression}`")
    validating = [
        s
        for s in steps
        if "run" in s
        and "[0-9a-f]{40}" in s["run"]
        and expression in str(s.get("env", {}))
        and "inputs." not in s["run"]
    ]
    if not validating:
        violations.append("no step validates the sha input through `env` before checkout")
    elif checkouts and steps.index(validating[0]) > steps.index(checkouts[0]):
        violations.append("the sha validation runs after the checkout")
    return violations


def test_ci_yml_accepts_the_dispatch_this_repos_stack_declares_and_the_guard_rejects_unsafe_ones():
    data = yaml.safe_load(STACK_YAML.read_text(encoding="utf-8"))
    dispatch = stack.ci_dispatch(data, STACK_YAML)
    assert dispatch is not None, f"{STACK_YAML} declares no `ci_dispatch`"
    assert dispatch.workflow == CI_YML.name
    workflow = yaml.safe_load(CI_YML.read_text(encoding="utf-8"))
    assert ci_dispatch_violations(dispatch, workflow) == []
    assert "workflow_dispatch" in _workflow_triggers(workflow)
    assert "pull_request" in _workflow_triggers(workflow)

    no_input = copy.deepcopy(workflow)
    no_input[True]["workflow_dispatch"] = None
    assert any("input" in v for v in ci_dispatch_violations(dispatch, no_input))

    untitled = copy.deepcopy(workflow)
    del untitled["run-name"]
    assert any("run-name" in v for v in ci_dispatch_violations(dispatch, untitled))

    writable = copy.deepcopy(workflow)
    writable["permissions"] = {"contents": "write"}
    assert any("read-only" in v for v in ci_dispatch_violations(dispatch, writable))
    unset = copy.deepcopy(workflow)
    del unset["permissions"]
    assert any("read-only" in v for v in ci_dispatch_violations(dispatch, unset))

    head_checkout = copy.deepcopy(workflow)
    for step in head_checkout["jobs"]["check"]["steps"]:
        if str(step.get("uses", "")).startswith("actions/checkout"):
            del step["with"]
    assert any("checkout ref" in v for v in ci_dispatch_violations(dispatch, head_checkout))

    unvalidated = copy.deepcopy(workflow)
    unvalidated["jobs"]["check"]["steps"] = [
        s for s in unvalidated["jobs"]["check"]["steps"] if "[0-9a-f]{40}" not in str(s.get("run"))
    ]
    assert any("validates" in v for v in ci_dispatch_violations(dispatch, unvalidated))

    inline = copy.deepcopy(workflow)
    for step in inline["jobs"]["check"]["steps"]:
        if "[0-9a-f]{40}" in str(step.get("run")):
            step["run"] += " # ${{ inputs.sha }}"
    assert any("validates" in v for v in ci_dispatch_violations(dispatch, inline))
