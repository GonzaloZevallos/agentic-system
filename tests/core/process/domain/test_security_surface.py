"""The closed security vocabulary and the one text published about a security finding."""

from typing import get_args

import pytest

from agentic.core.process.domain import security_surface as ss
from agentic.core.process.domain import task
from agentic.core.process.domain.surface_derivation import derive
from agentic.core.process.domain.task_path import RiskNone, risk_hits

AREAS = (
    "sign-in",
    "permissions",
    "tenant-data",
    "route-or-input",
    "external-content",
    "secrets",
    "dependencies",
    "ci-permissions",
)
DETAIL = {
    "claim": "any tenant reads every invoice",
    "evidence": "curl /invoices returned 200",
    "location": "api/invoices.py:41",
    "attack_path": "an anonymous caller sends an id and gets the invoice",
}


def test_the_eight_areas_and_their_order_are_closed():
    assert ss.SECURITY_AREAS == AREAS


@pytest.mark.parametrize("area", AREAS)
def test_a_security_row_reads_as_its_area_and_the_task_id_only(area):
    row = {"category": "security", "security_area": area, **DETAIL}

    assert ss.public_text(row, "GH-7") == f"security ({area}): detail in the task document of GH-7"


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"security_area": "path/file.py:12"},
        {"security_area": ["secrets"]},
        {"security_area": None},
    ],
    ids=["missing", "unknown", "list", "none"],
)
def test_a_row_without_a_valid_area_renders_the_placeholder_and_no_raw_value(extra):
    row = {"category": "security", **DETAIL, **extra}

    assert ss.public_text(row, "GH-7") == (
        "security (unknown area): detail in the task document of GH-7"
    )


def test_a_row_of_another_category_has_no_public_text():
    assert ss.public_text({"category": "spec-scope", "security_area": "secrets"}, "GH-7") is None


def test_rows_have_security_only_when_one_of_them_is_a_security_row():
    other = {"category": "spec-scope"}

    assert ss.has_security([other, {"category": "security"}])
    assert not ss.has_security([other])
    assert not ss.has_security([])


def test_the_reason_names_each_area_once_in_vocabulary_order_and_the_placeholder_last():
    rows = [
        {"category": "security", "security_area": "path/file.py:12", **DETAIL},
        {"category": "security", "security_area": "secrets", **DETAIL},
        {"category": "security", "security_area": "sign-in", **DETAIL},
        {"category": "security", "security_area": "secrets"},
        {"category": "security"},
        {"category": "spec-scope", "security_area": "dependencies"},
    ]

    assert ss.security_reason(rows) == "security findings in: sign-in, secrets, unknown area"


def test_rows_without_a_security_row_have_no_reason():
    assert ss.security_reason([{"category": "spec-scope"}]) is None
    assert ss.security_reason([]) is None


def test_the_security_category_is_a_finding_category_no_role_is_offered_yet():
    assert ss.SECURITY_CATEGORY in get_args(task.FindingCategory)
    assert task.UNOFFERED_CATEGORIES == frozenset({ss.SECURITY_CATEGORY})
    assert ss.SECURITY_CATEGORY not in task.SYSTEM_CATEGORIES


def test_a_security_finding_returns_a_subtask():
    assert task.returns(ss.SECURITY_CATEGORY)


# For each area: a path at the root, a nested one and a near miss that no area takes.
HITS = {
    "sign-in": ("auth/token.py", "src/web/Login.tsx", "docs/authors.md"),
    "permissions": (
        "policies/invoice.py",
        "app/rbac_rules.py",
        "agentic/core/process/domain/roles.py",
    ),
    "tenant-data": ("migrations/0001_init.sql", "src/db/tenants.py", "docs/tenant-guide.md"),
    "route-or-input": ("cli.py", "src/web/routes/invoices.py", "docs/routes-overview.md"),
    "external-content": ("report.jinja", "web/templates/mail.html", "docs/template-notes.md"),
    "secrets": (".env.example", "deploy/certs/server.pem", "src/envelope.py"),
    "dependencies": ("pyproject.toml", "web/package.json", "docs/package.json.md"),
    "ci-permissions": (".github/workflows/ci.yml", "tools/setup/action.yml", ".github/readme.md"),
}


def test_the_glob_table_has_the_eight_areas_in_their_order():
    assert tuple(ss.SECURITY_GLOBS) == ss.SECURITY_AREAS
    assert tuple(HITS) == ss.SECURITY_AREAS


@pytest.mark.parametrize("area", AREAS)
def test_an_area_takes_its_paths_at_the_root_and_nested_and_no_area_takes_the_near_miss(area):
    root, nested, near_miss = HITS[area]

    assert derive([], [root]) == [area]
    assert derive([], [nested]) == [area]
    assert derive([], [near_miss]) == []


def test_every_built_in_glob_is_usable():
    every = [(area, globs) for area, globs in ss.SECURITY_GLOBS.items()]

    assert risk_hits(every, []) == RiskNone()
