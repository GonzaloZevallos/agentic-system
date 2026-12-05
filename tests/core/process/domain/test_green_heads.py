"""`RoleRun.green_heads` (GH-1126): what a run keeps of the delivery gate's green heads, and which
earlier run of the same unit seeds the next one. Pure; one table per function."""

from __future__ import annotations

from typing import Any

import pytest

from agentic.core.process.domain.task import INTEGRATION, green_heads_for, recorded_green_heads

A, B, C = "a" * 40, "b" * 40, "c" * 40


def run(section: str, version: int, greens: dict[str, str] | None, **extra: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "role": "Developer",
        "section": section,
        "version": version,
        "session_id": "s",
        "model": "m",
        "cost_usd": 0.0,
        "cost_by_model": {},
        "turns": 1,
        "slug": "developer",
        **extra,
    }
    if greens is not None:
        entry["green_heads"] = greens
    return entry


def state(*runs: dict[str, Any], floor: dict[str, int] | None = None) -> dict[str, Any]:
    document: dict[str, Any] = {"runs": list(runs)}
    if floor is not None:
        document["session_floor"] = floor
    return document


# (name, state, unit, expected)
CASES = [
    ("no run at all", state(), "api", {}),
    (
        "a failed attempt is no run: its pause_log entry is the only trace",
        {**state(), "pause_log": [{"kind": "failure", "role": "Developer: api"}]},
        "api",
        {},
    ),
    (
        "an unmergeable run is a delivered run and seeds",
        state(run("Developer: api", 1, {"tests": A}, role="Developer")),
        "api",
        {"tests": A},
    ),
    (
        "an archived restart: the floor covers the old versions",
        state(
            run("Developer: api", 1, {"tests": A}),
            run("Developer: api", 2, {"tests": B}),
            floor={"Developer: api": 2},
        ),
        "api",
        {},
    ),
    (
        "a run past the floor seeds, the archived one does not",
        state(
            run("Developer: api", 2, {"tests": A}),
            run("Developer: api", 3, {"tests": B}),
            floor={"Developer: api": 2},
        ),
        "api",
        {"tests": B},
    ),
    (
        "two eligible runs: the highest version wins, whatever the order",
        state(run("Developer: api", 2, {"tests": B}), run("Developer: api", 1, {"tests": A})),
        "api",
        {"tests": B},
    ),
    (
        "the winner without the field gives empty, not an older run's heads",
        state(run("Developer: api", 1, {"tests": A}), run("Developer: api", 2, None)),
        "api",
        {},
    ),
    (
        "another unit's run never seeds",
        state(run("Developer: api", 1, {"tests": A}), run("Developer: domain", 1, {"tests": B})),
        "domain",
        {"tests": B},
    ),
    (
        "the integrator's run seeds the integration, a subtask's does not",
        state(
            run(f"Developer: {INTEGRATION}", 1, {"tests": C}, slug="developer_integrator"),
            run("Developer: api", 1, {"tests": A}),
        ),
        INTEGRATION,
        {"tests": C},
    ),
    (
        "another role in the same section is not a Developer",
        state(run("Developer: api", 1, {"tests": A}, role="Code Reviewer", slug="code_reviewer")),
        "api",
        {},
    ),
    (
        "a run with no slug falls back to the role name",
        state({k: v for k, v in run("Developer: api", 1, {"tests": A}).items() if k != "slug"}),
        "api",
        {"tests": A},
    ),
    (
        "an older document without the field reads empty",
        state(run("Developer: api", 1, None)),
        "api",
        {},
    ),
]


@pytest.mark.parametrize(("name", "document", "unit", "expected"), CASES, ids=[c[0] for c in CASES])
def test_green_heads_for(name, document, unit, expected):
    assert green_heads_for(document, unit) == expected


def test_the_selector_does_not_hand_out_the_stored_dict():
    document = state(run("Developer: api", 1, {"tests": A}))
    green_heads_for(document, "api")["tests"] = B
    assert green_heads_for(document, "api") == {"tests": A}


RECORDED = [
    ("a declared name with a full sha stays", {"tests": A}, ["tests"], {"tests": A}),
    ("an undeclared name is dropped", {"tests": A, "other": B}, ["tests"], {"tests": A}),
    ("a short sha is dropped", {"tests": A[:7], "lint": B}, ["tests", "lint"], {"lint": B}),
    ("an uppercase sha is dropped", {"tests": "A" * 40}, ["tests"], {}),
    ("a 41-hex value is dropped", {"tests": A + "a"}, ["tests"], {}),
    ("nothing declared keeps nothing", {"tests": A}, [], {}),
]


@pytest.mark.parametrize(
    ("name", "heads", "declared", "expected"), RECORDED, ids=[c[0] for c in RECORDED]
)
def test_recorded_green_heads(name, heads, declared, expected):
    assert recorded_green_heads(heads, declared) == expected
