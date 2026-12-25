"""`CheckoutPresubmit` with a check whose full form is left to CI (`AffectedPlan.full_on_ci`):
which commands ran, what the delivery got, what was stored and what stayed stuck. Over fakes."""

from pathlib import Path

import pytest

from agentic.core.process.application.ports import CommandResult
from agentic.core.process.application.presubmit import (
    CheckoutPresubmit,
    Readiness,
    Reuse,
    affected_plan,
    left_to_ci_lines,
    listed_plan,
)
from agentic.core.process.domain import forward_base
from agentic.core.process.domain.check_schedule import CheckPriority
from agentic.core.process.domain.presubmit import AffectedPlan, RerunForm
from tests.fakes import (
    MemoryCheckResults,
    MemoryCommands,
    MemoryStack,
    MemoryWorkspace,
    memory_ports,
)

PATH = Path("/memory/worktrees/GH-1560.gate")
CHECKS = {"tests": "pytest", "lint": "ruff check ."}
COMMANDS = {"tests": "pytest --since {base}"}
AFFECTED = "pytest --since abc"
ONE_OFF = "pytest-only a::t"
LINT = "ruff check ."
LISTED = frozenset({"tests"})
FORMS = {"tests": RerunForm("pytest-only {failed_ids}", r"FAILED (\S+)")}
RED = CommandResult(1, "FAILED a::t")
OK = CommandResult(0, "ok")
EMPTY = CommandResult(8, "nothing selected")
REFUSED = CommandResult(9, "cannot decide")
EMPTY_WITH_ID = CommandResult(8, "FAILED a::t")
REFUSED_WITH_ID = CommandResult(9, "FAILED a::t")
SLOW = CommandResult(0, "slow", timed_out=True)


def build(
    commands: MemoryCommands,
    *,
    plan: AffectedPlan | None = None,
    paths: tuple[str, ...] = ("src/a.py",),
    store: MemoryCheckResults | None = None,
    **options,
) -> CheckoutPresubmit:
    workspace = MemoryWorkspace()
    workspace.diff_paths = paths
    workspace.moved.add(PATH)
    workspace.trees[PATH] = "tree:one"
    workspace.record_setup_tree(PATH)
    ports = memory_ports(commands=commands, workspace=workspace, check_results=store)
    if store is not None:
        options["reuse"] = Reuse("agentic", (), "0123456789abcdef0123456789abcdef01234567")
    return CheckoutPresubmit(
        ports,
        PATH,
        "base",
        CHECKS,
        30.0,
        priority=CheckPriority.SUBTASK,
        affected=plan or AffectedPlan("abc", COMMANDS, ("*.lock",), LISTED),
        **options,
    )


def ran(commands: MemoryCommands) -> list[str]:
    return [command for _, command in commands.ran]


def rows_of_tests(gate: CheckoutPresubmit) -> list[dict]:
    return [dict(row) for row in gate.results or [] if row["name"] == "tests"]


@pytest.mark.parametrize(
    ("queues", "expected", "refused", "causes"),
    [
        ({}, [], False, [None]),
        ({AFFECTED: [RED, OK]}, [AFFECTED], False, ["affected_red"] * 2),
        ({AFFECTED: [RED, RED]}, [AFFECTED], True, ["affected_red"] * 2),
        ({AFFECTED: [RED, EMPTY]}, [AFFECTED], True, ["affected_red"] * 2),
        ({AFFECTED: [RED, REFUSED]}, [AFFECTED], True, ["affected_red"] * 2),
        ({AFFECTED: [EMPTY]}, [], False, ["script_empty"]),
        ({AFFECTED: [REFUSED]}, [], False, ["script_refused"]),
        ({AFFECTED: [SLOW]}, [], False, ["affected_red"]),
    ],
    ids=["green", "flake", "red", "rerun-8", "rerun-9", "exit-8", "exit-9", "timeout"],
)
def test_a_listed_check_runs_only_its_affected_form(queues, expected, refused, causes):
    commands = MemoryCommands(**queues)
    gate = build(commands)
    assert (gate() is not None) is refused
    assert ran(commands) == [AFFECTED, *expected, LINT]
    assert [row.get("left_to_ci") for row in rows_of_tests(gate)] == causes
    assert gate.stuck_full == set()


@pytest.mark.parametrize(
    ("queues", "expected"),
    [
        ({AFFECTED: [RED], ONE_OFF: [EMPTY_WITH_ID]}, [AFFECTED, ONE_OFF]),
        ({AFFECTED: [RED], ONE_OFF: [REFUSED_WITH_ID]}, [AFFECTED, ONE_OFF]),
        ({AFFECTED: [RED, EMPTY], ONE_OFF: [EMPTY]}, [AFFECTED, ONE_OFF, AFFECTED]),
        ({AFFECTED: [RED, REFUSED], ONE_OFF: [REFUSED]}, [AFFECTED, ONE_OFF, AFFECTED]),
    ],
    ids=["form-8", "form-9", "whole-command-fallback-8", "whole-command-fallback-9"],
)
def test_after_a_red_run_a_rerun_that_decided_nothing_still_refuses(queues, expected):
    commands = MemoryCommands(**queues)
    gate = build(commands, rerun_forms=FORMS)
    assert gate() is not None
    assert ran(commands) == [*expected, LINT]
    rows = rows_of_tests(gate)
    assert [rows[0]["left_to_ci"], rows[-1]["left_to_ci"]] == ["affected_red"] * 2
    assert [form["cause"] for form in gate.last_forms] == ["affected_red", "no_affected_form"]


def test_a_flakes_green_rerun_never_moves_the_green_head():
    gate = build(MemoryCommands(**{AFFECTED: [RED, OK]}), advance_base=True)
    assert gate() is None
    assert [flake["check"] for flake in gate.flakes()] == ["tests"]
    assert not forward_base.green_source(rows_of_tests(gate)[-1], frozenset())
    assert "tests" not in gate.green_heads and "lint" in gate.green_heads


def test_an_undecided_check_is_not_stored_and_does_not_move_the_green_head():
    store = MemoryCheckResults()
    gate = build(MemoryCommands(**{AFFECTED: [EMPTY]}), store=store, advance_base=True)
    assert gate() is None
    assert [row["name"] for _, row, _ in store.puts] == ["lint"]
    assert list(gate.green_heads) == ["lint"]
    assert "left to CI (script_empty)" in str(gate.markdown())


def test_the_delivery_after_a_red_runs_the_affected_form_again():
    commands = MemoryCommands(**{AFFECTED: [RED, RED]})
    gate = build(commands)
    assert gate() is not None
    assert gate() is None
    assert ran(commands) == [AFFECTED, AFFECTED, LINT, AFFECTED, LINT]


def test_a_forced_cause_marks_a_reused_pass_with_the_current_plan():
    commands, store = MemoryCommands(), MemoryCheckResults()
    assert build(commands, store=store)() is None
    second = build(commands, store=store, paths=("uv.lock",))
    assert second() is None
    assert ran(commands) == [AFFECTED, LINT]
    assert rows_of_tests(second)[0]["reused"] is True
    assert rows_of_tests(second)[0]["left_to_ci"] == "fallback_glob"
    assert all("left_to_ci" not in row for _, row, _ in store.puts if row["name"] == "lint")
    text = str(second.markdown())
    assert "full form left to CI (fallback_glob: `*.lock` matched `uv.lock`)" in text


def test_a_stored_pass_never_keeps_the_mark():
    store = MemoryCheckResults()
    assert build(MemoryCommands(), store=store, paths=("uv.lock",))() is None
    second = build(MemoryCommands(), store=store)
    assert second() is None
    assert rows_of_tests(second)[0]["reused"] is True
    assert "left_to_ci" not in rows_of_tests(second)[0]


class Saturated:
    def one_minute(self) -> float:
        return 1000.0


@pytest.mark.parametrize("code", [5, 8])
def test_a_not_ready_exit_refuses_with_no_rerun(code):
    commands = MemoryCommands(**{AFFECTED: [CommandResult(code, "not ready")]})
    gate = build(commands, readiness=Readiness({"tests": code}, Saturated(), 1))
    assert gate() is not None
    assert ran(commands) == [AFFECTED, LINT]


@pytest.mark.parametrize(
    ("result", "kept"),
    [(EMPTY, True), (CommandResult(8, "not ready"), False)],
    ids=["kept", "not-ready-wins"],
)
def test_an_empty_selection_since_the_green_head_keeps_the_verdict(result, kept):
    at_green = "pytest --since head0"
    commands = MemoryCommands(**{at_green: [result]})
    options = {} if kept else {"readiness": Readiness({"tests": 8}, Saturated(), 1)}
    gate = build(commands, advance_base=True, green_heads={"tests": "head0"}, **options)
    gate.ports.workspace.ancestors = {"head0"}
    assert (gate() is None) is kept
    assert ran(commands) == [at_green, LINT]
    assert ("reused_from" in rows_of_tests(gate)[0]) is kept
    assert ("left_to_ci" in rows_of_tests(gate)[0]) is not kept


def test_a_check_that_is_not_listed_still_runs_affected_then_full():
    plan = AffectedPlan("abc", {**COMMANDS, "lint": "ruff --since {base}"}, (), LISTED)
    commands = MemoryCommands(**{"ruff --since abc": [RED], AFFECTED: [EMPTY]})
    gate = build(commands, plan=plan)
    assert gate() is None
    assert ran(commands) == [AFFECTED, "ruff --since abc", LINT]
    assert all("left_to_ci" not in row for row in gate.results or [] if row["name"] == "lint")


def test_a_listed_check_without_an_affected_command_behaves_as_before():
    commands = MemoryCommands(pytest=[RED, RED])
    gate = build(commands, plan=AffectedPlan("abc", {}, (), LISTED))
    assert gate() is not None
    assert ran(commands) == ["pytest", "pytest", LINT]
    assert gate.stuck_full == {"tests"}


def test_the_builder_gives_none_without_an_affected_plan_and_carries_the_set_otherwise():
    bare = memory_ports(stack=MemoryStack())
    assert affected_plan(bare, "abc", ["tests"], ["tests"]) is None
    ports = memory_ports(
        stack=MemoryStack(affected_checks={**COMMANDS, "web": "w"}, affected_fallback=("*.lock",))
    )
    assert affected_plan(ports, "abc", ["types"]) is None
    assert affected_plan(ports, "abc", ["tests"], ["tests"]) == AffectedPlan(
        "abc", COMMANDS, ("*.lock",), LISTED
    )
    assert affected_plan(ports, "abc", ["tests"]) == AffectedPlan("abc", COMMANDS, ("*.lock",))


# The helpers for a gate that reads the names itself.

FORMS_AT_BASE = {"tests": "pytest --since {base}", "e2e": "playwright --since {base}"}


def listed_stack(*listed: str) -> MemoryStack:
    return MemoryStack(affected_checks=FORMS_AT_BASE, full_on_ci=listed)


def test_the_listed_plan_keeps_only_the_listed_checks_of_the_tier():
    ports = memory_ports(stack=listed_stack("tests", "e2e"))
    plan = listed_plan(ports, "abc", ["tests", "lint"])
    assert plan is not None
    assert plan.commands == {"tests": "pytest --since {base}"}
    assert plan.full_on_ci == {"tests"}


@pytest.mark.parametrize(
    ("listed", "names"),
    [
        ((), ["tests"]),
        (("e2e",), ["tests"]),
        (("lint",), ["lint"]),
    ],
    ids=["nothing-listed", "listed-outside-the-tier", "listed-without-an-affected-form"],
)
def test_the_listed_plan_is_none_when_the_tier_leaves_nothing_to_ci(listed, names):
    assert listed_plan(memory_ports(stack=listed_stack(*listed)), "abc", names) is None


def test_the_log_lines_name_each_check_left_to_ci_and_its_cause():
    gate = build(MemoryCommands(**{AFFECTED: [RED, RED]}))
    gate()
    assert left_to_ci_lines(gate.results or []) == [
        "check tests: affected form failed, full form left to CI (affected_red)"
    ]


def test_the_log_line_of_an_undecided_row_never_says_it_failed():
    gate = build(MemoryCommands(**{AFFECTED: [EMPTY]}))
    gate()
    assert left_to_ci_lines(gate.results or []) == [
        "check tests: affected form decided nothing, full form left to CI (script_empty)"
    ]


def test_there_are_no_log_lines_when_nothing_was_left_to_ci():
    gate = build(MemoryCommands())
    gate()
    assert left_to_ci_lines(gate.results or []) == [] == left_to_ci_lines([])
