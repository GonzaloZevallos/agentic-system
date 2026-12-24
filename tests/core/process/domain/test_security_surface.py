"""The closed security vocabulary and the one text published about a security finding."""

from typing import get_args

import pytest

from agentic.core.process.domain import security_surface as ss
from agentic.core.process.domain import task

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
