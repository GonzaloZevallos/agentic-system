"""The `internal_paths` declaration: which paths a product lets the internal path touch."""

import pytest

from agentic.core.knowledge.domain.internal_declaration import (
    CLOSED,
    InternalDeclaration,
    InvalidInternalPaths,
    internal_paths,
)


def declared(value: object) -> dict[str, object]:
    return {"checks": {"tests": "pytest"}, "internal_paths": value}


def test_an_absent_key_reads_both_lists_empty():
    assert internal_paths({"checks": {"tests": "pytest"}}, "stack.yaml") == CLOSED
    assert CLOSED == InternalDeclaration((), ())


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ({"tests": ["tests/**"]}, InternalDeclaration(("tests/**",), ())),
        ({"other": ["notes/*.md"]}, InternalDeclaration((), ("notes/*.md",))),
        (
            {"tests": ["tests/**", "web/e2e/**"], "other": ["notes/**"]},
            InternalDeclaration(("tests/**", "web/e2e/**"), ("notes/**",)),
        ),
        ({"tests": ["  tests/**  "]}, InternalDeclaration(("tests/**",), ())),
    ],
)
def test_a_valid_declaration_reads_each_list_with_its_globs_stripped(value, expected):
    assert internal_paths(declared(value), "stack.yaml") == expected


TOP, TESTS, OTHER = "internal_paths", "internal_paths.tests", "internal_paths.other"


@pytest.mark.parametrize(
    ("value", "key", "reason"),
    [
        (None, TOP, "not_a_mapping"),
        (["tests/**"], TOP, "not_a_mapping"),
        ({}, TOP, "empty_declaration"),
        ({"tests": ["tests/**"], "notes": ["notes/**"]}, TOP, "unknown_key"),
        ({1: ["notes/**"]}, TOP, "unknown_key"),
        ({"tests": "tests/**"}, TESTS, "not_a_list"),
        ({"tests": []}, TESTS, "not_a_list"),
        ({"other": None}, OTHER, "not_a_list"),
        ({"other": ["notes/**", 7]}, OTHER, "not_a_list"),
        ({"tests": ["  "]}, TESTS, "empty"),
        ({"tests": ["tests\\**"]}, TESTS, "backslash"),
        ({"other": ["/notes/**"]}, OTHER, "absolute"),
        ({"other": ["notes/../**"]}, OTHER, "parent"),
        ({"tests": ["tests/[ab"]}, TESTS, "unclosed_bracket"),
        ({"tests": ["**/*"]}, TESTS, "matches_all"),
        ({"other": ["*.md"]}, OTHER, "wildcard_root"),
        ({"other": [" /notes/** "]}, OTHER, "absolute"),
        ({"tests": ["tests/**", " tests/** "]}, TESTS, "duplicate"),
        ({"tests": ["tests/**"], "other": ["tests/**"]}, OTHER, "duplicate"),
    ],
)
def test_an_invalid_declaration_is_refused_with_its_key_and_reason(value, key, reason):
    with pytest.raises(InvalidInternalPaths) as raised:
        internal_paths(declared(value), "abc123:stack.yaml")
    assert type(raised.value) is InvalidInternalPaths
    assert (raised.value.key, raised.value.reason) == (key, reason)
    assert str(raised.value) == f"abc123:stack.yaml: `{key}` is refused: {reason}"
