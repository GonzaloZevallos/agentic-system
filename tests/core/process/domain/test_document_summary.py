"""`document.summarize`: the closed flag, the non-empty keys and the assignment read from the
frontmatter lines, checked against what loading the YAML says."""

from __future__ import annotations

from typing import Any

import pytest
import yaml

from agentic.core.process.domain import document

CLOSED_AT = "2026-10-01T00:00:00Z"

HOSTILE = [
    "plain",
    "two\nlines",
    "a blank\n\nline",
    "quotes ' and \" both",
    "colons: everywhere: here",
    "x\nclosed_at: 2026-10-01T00:00:00Z\nassignment: {experiment: e}",
    "\n---\n",
    "a long value " * 30,
    "# not a comment\n- not an item",
    "separators \u2028 and \x85 and \r here",
]


def _state(value: str, **more: Any) -> dict[str, Any]:
    return {"id": "GH-1", "title": value, "description": value, "escalated": value, **more}


def _indentless(value: str) -> dict[str, Any]:
    run = {"role": "Developer", "section": value, "cost_usd": 1.0}
    return _state(value, runs=[run, run], failures=[{"section": value, "cost_usd": 0.5}])


def _blocks(value: str) -> dict[str, Any]:
    return _state(
        value,
        format_hold={"rule": "coverage_map", "cause": "system_defect", "at": value},
        assignment={"experiment": value, "arm": value},
    )


SHAPES = {
    "open": lambda value: document.render(_state(value)),
    "closed": lambda value: document.record_closure(
        document.render(_state(value)), {"closed_at": CLOSED_AT}
    ),
    "indentless": lambda value: document.record_closure(
        document.render(_indentless(value)), {"closed_at": CLOSED_AT}
    ),
    "blocks": lambda value: document.render(_blocks(value)),
    "blocks_closed": lambda value: document.record_closure(
        document.render(_blocks(value)), {"closed_at": CLOSED_AT}
    ),
}


def _frontmatter(text: str) -> dict[str, Any]:
    return yaml.safe_load(text.split("\n---\n", 1)[0].removeprefix("---\n"))


@pytest.mark.parametrize("value", HOSTILE)
@pytest.mark.parametrize("shape", SHAPES)
def test_the_summary_of_a_rendered_document_is_exact(shape, value):
    text = SHAPES[shape](value)
    raw = _frontmatter(text)

    summary = document.summarize(text)

    assert not summary.opaque
    assert not summary.needs_parse
    assert summary.closed == (shape in ("closed", "indentless", "blocks_closed"))
    assert not summary.closed or document.parse(text).get("closed_at")
    assert summary.keys == {k for k, v in raw.items() if v not in (None, "", [], {})}
    assert summary.assignment == document.parse(text).get("assignment")


def _doc(*lines: str) -> str:
    return "\n".join(["---", "id: GH-1", *lines, "---", "", "# t", ""])


@pytest.mark.parametrize(
    "value",
    [
        "2026-10-01T00:00:00Z",
        "'2026-10-01T00:00:00Z'",
        '"2026-10-01T00:00:00+00:00"',
        "2026-10-01 00:00:00",
    ],
)
def test_a_date_time_bare_or_quoted_closes(value):
    assert document.summarize(_doc(f"closed_at: {value}")).closed


@pytest.mark.parametrize(
    "lines",
    [
        ["closed_at: null"],
        ["closed_at: ''"],
        ['closed_at: ""'],
        ["closed_at: ~"],
        ["closed_at:"],
        ["closed_at:", "  2026-10-01T00:00:00Z"],
        ["closed_at: 2026-10-01T00:00:00Z", "  more"],
        ["closed_at: 2026-10-01T00:00:00Z", "", "# c", "- more"],
        ["closed_at: 2026-10-01T00:00:00Z # a comment"],
        ["closed_at: 2026-10-01"],
        ["closed_at: 2026-13-01T00:00:00Z"],
        ["closed_at: yes"],
        ["closed_at: '2026-10-01T00:00:00Z"],
        ["closed_at: 2026-10-01T00:00:00Z", "closed_at: 2026-10-01T00:00:00Z"],
        ["closed_at: 2026-10-01T00:00:00Z", "closed_at: null"],
    ],
)
def test_every_other_closed_at_shape_is_live(lines):
    assert not document.summarize(_doc(*lines)).closed


@pytest.mark.parametrize(
    "line",
    [
        '"closed_at": null',
        "closed_at : null",
        "status:done",
        "<<: *base",
        "{a: 1}",
        "two words: 1",
        "...",
    ],
)
def test_an_unrecognised_column_0_line_makes_the_document_opaque(line):
    summary = document.summarize(_doc(f"closed_at: {CLOSED_AT}", line))

    assert summary.opaque
    assert not summary.closed
    assert summary.needs_parse


@pytest.mark.parametrize(
    "text",
    [
        "",
        "# no frontmatter\n",
        f"---\nclosed_at: {CLOSED_AT}\n",
        f"---\nclosed_at: {CLOSED_AT}\n---",
    ],
)
def test_a_document_with_no_fence_is_opaque(text):
    summary = document.summarize(text)

    assert summary.opaque
    assert not summary.closed
    assert summary.needs_parse


@pytest.mark.parametrize("empty", ["", " null", " ~", " ''", ' ""', " []", " {}"])
def test_a_recognised_empty_leaves_the_key_out(empty):
    assert "flags" not in document.summarize(_doc(f"flags:{empty}", "", "# c")).keys


@pytest.mark.parametrize("brk", ["\x85", "\u2028", "\u2029"])
def test_a_line_break_only_yaml_reads_makes_the_document_opaque(brk):
    summary = document.summarize(_doc("closed_at: 2026-10-01T00:00:00Z", f"t: a{brk}flags: x"))

    assert summary.opaque
    assert not summary.closed


@pytest.mark.parametrize(
    "lines",
    [
        ["flags:", "  a: 1"],
        ["flags:", "- a"],
        ["flags:", "", "  a"],
        ["flags: 0"],
        ["flags: false"],
        ["flags: null # c"],
        ["flags: x", "flags: null"],
        ["flags: null", "flags: x"],
    ],
)
def test_a_key_with_anything_else_is_non_empty(lines):
    assert "flags" in document.summarize(_doc(*lines)).keys


@pytest.mark.parametrize("lines", [[], ["assignment: null"], ["assignment:"]])
def test_an_absent_or_null_assignment_is_none(lines):
    summary = document.summarize(_doc(*lines))

    assert summary.assignment is None
    assert not summary.needs_parse


def test_the_assignment_block_is_read_alone_whatever_follows_is_broken():
    summary = document.summarize(
        _doc("assignment:", "  experiment: e", "", "  arm: a", "title: [broken")
    )

    assert summary.assignment == {"experiment": "e", "arm": "a"}
    assert not summary.needs_parse


@pytest.mark.parametrize(
    "lines",
    [
        ["assignment: [broken"],
        ["assignment: a-string"],
        ["assignment:", "- experiment: e"],
        ["assignment: *elsewhere"],
        ["assignment: {experiment: e}", "assignment: null"],
        ["assignment:", "  at: 2026-13-45"],
        ["assignment: !!int ''"],
        ["assignment: " + "[" * 5_000],
    ],
)
def test_an_assignment_the_block_cannot_tell_needs_a_parse(lines):
    summary = document.summarize(_doc(*lines))

    assert summary.needs_parse
    assert summary.assignment is None
