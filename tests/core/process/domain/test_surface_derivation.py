"""Which security areas a unit touches: the plan's declaration joined with what the paths hit."""

import pytest

from agentic.core.process.domain.security_surface import SECURITY_AREAS
from agentic.core.process.domain.surface_derivation import derive, union

EVERY = list(SECURITY_AREAS)


def test_the_declaration_alone_is_returned_in_the_closed_order_without_repeats():
    declared = ["secrets", "sign-in", "secrets"]

    assert derive(declared, ["docs/readme.md"]) == ["sign-in", "secrets"]


def test_the_paths_alone_derive_their_areas():
    assert derive([], ["uv.lock", "auth/token.py"]) == ["sign-in", "dependencies"]


def test_the_declaration_and_the_paths_are_joined():
    assert derive(["permissions"], ["uv.lock"]) == ["permissions", "dependencies"]


def test_neither_a_declaration_nor_a_hit_is_no_area():
    assert derive([], ["docs/readme.md"]) == []
    assert derive([], []) == []


def test_an_unreadable_diff_is_every_area():
    assert derive([], None) == EVERY


def test_an_extra_glob_hits_its_area():
    assert derive([], ["billing/roles.py"], {"permissions": ["*/roles.py"]}) == ["permissions"]


@pytest.mark.parametrize("glob", ["src/[", ""], ids=["unclosed", "empty"])
def test_an_invalid_extra_glob_is_every_area(glob):
    assert derive([], ["docs/readme.md"], {"secrets": [glob]}) == EVERY


@pytest.mark.parametrize(
    "declared",
    [None, "", "secrets", {}, {"secrets": True}, ("secrets",), ["billing"], ["secrets", 3]],
    ids=["null", "empty-string", "string", "empty-map", "map", "tuple", "unknown-id", "non-string"],
)
def test_a_malformed_declaration_is_every_area(declared):
    assert derive(declared, ["docs/readme.md"]) == EVERY


def test_a_union_joins_both_declarations_in_the_closed_order():
    stored = ["secrets", "sign-in"]
    declared = ["dependencies", "secrets", "permissions"]

    assert union(stored, declared) == ["sign-in", "permissions", "secrets", "dependencies"]
    assert union([], []) == []


@pytest.mark.parametrize(
    ("stored", "declared"),
    [(None, []), ([], "secrets"), (["billing"], ["secrets"]), (["secrets"], None)],
)
def test_a_union_with_a_malformed_side_is_every_area(stored, declared):
    assert union(stored, declared) == EVERY
