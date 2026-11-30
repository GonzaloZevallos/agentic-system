"""The pure delta rule: one row per cause, the order of its checks, the paths that void trust,
normalisation, renames and the closed cause/mode table. No git, no file, no clock."""

from __future__ import annotations

import inspect
from typing import Any, NamedTuple, get_args

import pytest

from agentic.core.process.domain.merge_trust import (
    _MODE_OF,
    DeltaCause,
    DeltaMode,
    DeltaVerdict,
    delta_verdict,
)

DOCS = ["docs/architecture/generated/**", "docs/reference/**"]
STACK = ".agentic/stack.yaml"


def _verdict(**overrides: Any) -> DeltaVerdict:
    """A verdict whose every condition is the quiet one (-> trust/disjoint), with changes."""
    arguments: dict[str, Any] = {
        "pr_paths": ["src/a.py"],
        "gain_paths": ["src/b.py"],
        "green_master": "green",
        "current_master": "current",
        "is_ancestor": True,
        "stacked": False,
        "declared": True,
        "fallback_globs": [],
        "docs_paths": [],
        "setup_commands": [],
    }
    arguments.update(overrides)
    return delta_verdict(**arguments)


class Row(NamedTuple):
    name: str
    overrides: dict[str, Any]
    mode: DeltaMode
    cause: DeltaCause


CAUSES = [
    Row("not_declared", {"declared": False}, "full", "not_declared"),
    Row("stacked", {"stacked": True}, "full", "stacked"),
    Row("unreadable pr", {"pr_paths": None}, "full", "unreadable"),
    Row("unreadable gain", {"gain_paths": None}, "full", "unreadable"),
    Row("unreadable empty pr", {"pr_paths": []}, "full", "unreadable"),
    Row("unreadable outside repo", {"pr_paths": ["../x"]}, "full", "unreadable"),
    Row("unreadable absolute", {"pr_paths": ["/etc/x"]}, "full", "unreadable"),
    Row("unreadable dot", {"pr_paths": ["."]}, "full", "unreadable"),
    Row("input_touched stack file", {"pr_paths": [STACK]}, "full", "input_touched"),
    Row("not_ancestor", {"is_ancestor": False}, "full", "not_ancestor"),
    Row("unreadable same shas", {"current_master": "green"}, "full", "unreadable"),
    Row("empty_gain", {"gain_paths": []}, "full", "empty_gain"),
    Row("input_touched gain", {"gain_paths": [".github/ci.yml"]}, "full", "input_touched"),
    Row("overlap", {"gain_paths": ["src/a.py"]}, "affected", "overlap"),
    Row("disjoint", {}, "trust", "disjoint"),
    Row(
        "disjoint same shas empty gain",
        {"current_master": "green", "gain_paths": []},
        "trust",
        "disjoint",
    ),
]


@pytest.mark.parametrize("row", CAUSES, ids=[row.name for row in CAUSES])
def test_each_cause(row: Row) -> None:
    verdict = _verdict(**row.overrides)
    assert (verdict.mode, verdict.cause) == (row.mode, row.cause)


def test_every_cause_has_a_row() -> None:
    assert {row.cause for row in CAUSES} == set(get_args(DeltaCause))


# Each row has both conditions of an adjacent pair of steps true: the earlier step wins.
_BOTH_DOCS_AND_PR = {
    "docs_paths": DOCS,
    "pr_paths": ["docs/reference/a.md"],
    "gain_paths": ["docs/reference/a.md"],
}
ORDER = [
    ("1-2", {"declared": False, "stacked": True}, "not_declared"),
    ("2-3", {"stacked": True, "pr_paths": None}, "stacked"),
    ("3-4", {"gain_paths": None, "pr_paths": [STACK]}, "unreadable"),
    ("4-5", {"pr_paths": [STACK], "is_ancestor": False}, "input_touched"),
    ("5-6", {"is_ancestor": False, "current_master": "green"}, "not_ancestor"),
    ("8-9", _BOTH_DOCS_AND_PR, "input_touched"),
]
# Pairs whose two conditions cannot both hold: 6 with 7 (a gain both empty and not), 7 with 8
# (an empty gain has no path to void) and 9 with 10 (the last step is the else of the rest).
IMPOSSIBLE = ("6-7", "7-8", "9-10")
ADJACENT = tuple(f"{n}-{n + 1}" for n in range(1, 10))


@pytest.mark.parametrize("pair, overrides, cause", ORDER, ids=[row[0] for row in ORDER])
def test_earlier_step_wins(pair: str, overrides: dict[str, Any], cause: DeltaCause) -> None:
    assert _verdict(**overrides).cause == cause


def test_every_adjacent_pair_is_exercised_or_impossible() -> None:
    exercised = {row[0] for row in ORDER}
    assert set(ADJACENT) == exercised | set(IMPOSSIBLE)
    assert not exercised & set(IMPOSSIBLE)


def test_pr_stack_file_with_empty_gain_is_input_touched_not_empty() -> None:
    assert _verdict(pr_paths=[STACK], gain_paths=[]).cause == "input_touched"


VOIDS = [
    ("lockfile", ["uv.lock"], [], [], "input_touched"),
    ("nested lockfile", ["sub/uv.lock"], [], [], "input_touched"),
    ("pyproject via fallback", ["pyproject.toml"], ["pyproject.toml"], [], "input_touched"),
    ("fallback root file", ["Makefile"], ["Makefile"], [], "input_touched"),
    ("fallback root file leaves a nested one", ["sub/Makefile"], ["Makefile"], [], "disjoint"),
    ("fallback star crosses slash", ["sub/x.toml"], ["*.toml"], [], "input_touched"),
    ("docs generated", ["docs/architecture/generated/x.md"], [], DOCS, "input_touched"),
    ("docs reference", ["docs/reference/stack-yaml.md"], [], DOCS, "input_touched"),
    ("docs adr is not owned", ["docs/adr/0001.md"], [], DOCS, "disjoint"),
    ("task document is not never-inert", [".agentic/tasks/GH-1.md"], [], [], "disjoint"),
    ("agentic dir", [".agentic/other.yaml"], [], [], "input_touched"),
    ("setup named file", ["bootstrap.sh"], [], [], "input_touched"),
]


@pytest.mark.parametrize(
    "gain, fallback, docs, cause", [row[1:] for row in VOIDS], ids=[row[0] for row in VOIDS]
)
def test_what_voids_trust(
    gain: list[str], fallback: list[str], docs: list[str], cause: str
) -> None:
    verdict = _verdict(
        gain_paths=gain,
        fallback_globs=fallback,
        docs_paths=docs,
        setup_commands=["sh bootstrap.sh"],
    )
    assert verdict.cause == cause


def test_a_void_in_the_gain_beats_overlap() -> None:
    assert _verdict(pr_paths=["uv.lock"], gain_paths=["uv.lock"]).cause == "input_touched"


def test_normalisation_makes_a_gain_path_overlap() -> None:
    assert _verdict(pr_paths=["x.py"], gain_paths=["./a/../x.py"]).cause == "overlap"


def test_normalisation_of_the_pr_side() -> None:
    assert _verdict(pr_paths=["./a/../x.py"], gain_paths=["x.py"]).cause == "overlap"


def test_a_pr_path_outside_the_repo_is_unreadable() -> None:
    assert _verdict(pr_paths=["../x"]).cause == "unreadable"


def test_a_normalised_pr_stack_file_is_input_touched() -> None:
    assert _verdict(pr_paths=["a/../" + STACK]).cause == "input_touched"


def test_a_rename_contributes_both_names() -> None:
    verdict = _verdict(pr_paths=["old.py"], gain_paths=["old.py", "new.py"])
    assert verdict.cause == "overlap"


def test_unreadable_gain_is_not_an_empty_gain() -> None:
    assert _verdict(gain_paths=None).cause == "unreadable"
    assert _verdict(gain_paths=[]).cause == "empty_gain"


def test_mode_is_derived_from_the_cause_table() -> None:
    assert set(get_args(DeltaCause)) == set(_MODE_OF)
    assert "mode" not in inspect.signature(DeltaVerdict).parameters
    assert list(inspect.signature(DeltaVerdict).parameters) == ["cause"]
    assert set(_MODE_OF.values()) == set(get_args(DeltaMode))
    for cause, mode in _MODE_OF.items():
        assert DeltaVerdict(cause).mode == mode


def test_only_disjoint_trusts_and_only_overlap_is_affected() -> None:
    trusting = [cause for cause, mode in _MODE_OF.items() if mode == "trust"]
    affected = [cause for cause, mode in _MODE_OF.items() if mode == "affected"]
    assert (trusting, affected) == (["disjoint"], ["overlap"])


def test_a_verdict_cannot_carry_a_mode() -> None:
    arguments: dict[str, Any] = {"cause": "disjoint", "mode": "full"}
    with pytest.raises(TypeError):
        DeltaVerdict(**arguments)
