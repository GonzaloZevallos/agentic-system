"""The pure rules of re-rooting a split leaf: the lineage marker, the root body, who is
refused and the successor substitution."""

import pytest

from agentic.core.process.domain import pull_request, reroot, rules

ONE = "<!-- agentic-reroot: #40 count 1 -->"
TWO = "<!-- agentic-reroot: #41 count 2 -->"


def test_count_is_zero_without_a_marker_and_the_highest_with_several() -> None:
    assert reroot.count("Build it.") == 0
    assert reroot.count(f"Build it.\n\n{ONE}") == 1
    assert reroot.count(f"{TWO}\n\n{ONE}") == 2


def test_carry_repeats_the_highest_marker_and_is_empty_without_one() -> None:
    assert reroot.carry("Build it.") == ""
    assert reroot.carry(f"Build it.\n\n{ONE}") == ONE
    assert reroot.carry(f"{ONE}\n{TWO}\n{ONE}") == TWO


ORIGIN = ("GH-9", 2, 2)
CONTEXT = (
    "Re-rooted from #77 (part 2 of GH-9 at split depth 2). "
    "The plan and its interview are in `.agentic/tasks/GH-77.md`"
)


@pytest.mark.parametrize("stale", [ONE, f"{ONE}\n\n<!-- agentic-reroot: #12 count 1 -->"])
def test_root_body_writes_exactly_one_marker_with_the_next_count(stale: str) -> None:
    body = reroot.root_body(f"Build it.\n\n{stale}", 77, ORIGIN)
    assert body.count("<!-- agentic-reroot") == 1
    assert "<!-- agentic-reroot: #77 count 2 -->" in body
    assert reroot.count(body) == 2
    assert CONTEXT in body.splitlines()


@pytest.mark.parametrize(
    "markers",
    [
        rules.split_marker("GH-9", 2, 1),
        rules.split_marker("GH-9", 2, 2),
        "<!-- agentic-split: GH-9 part 2 -->",
        "<!-- agentic-split: GH-9 -->",
        f"{rules.split_marker('GH-1', 1, 1)}\n\n{rules.split_marker('GH-9', 2, 2)}",
        pull_request.closes_marker(60),
        f"See {rules.split_marker('GH-9', 2, 2)} and {pull_request.closes_marker(60)} here.",
        f"```\n{rules.split_marker('GH-9', 2, 2)}\n{pull_request.closes_marker(60)}\n```",
    ],
)
def test_root_body_removes_every_marker_the_real_writers_make(markers: str) -> None:
    source = f"Blocked by: #5, #6\n\nBuild it.\n\n{markers}"

    result = reroot.root_body(source, 77, ORIGIN)

    assert rules.split_part_of(result) is None
    assert rules.split_marker_ids(result) == ()
    assert pull_request.closing_numbers(result, None) == []
    assert rules.blockers_from_body(result) == rules.blockers_from_body(source) == (5, 6)
    assert "<!-- agentic-split" not in result
    assert "<!-- agentic-closes" not in result
    assert "Build it." in result


@pytest.mark.parametrize(
    ("part_of", "body", "fit_question", "cause"),
    [
        (None, "", True, "not_a_part"),
        (("GH-9", 2, 1), "", True, "not_at_depth_cap"),
        (ORIGIN, "", False, "not_fit_question"),
        (ORIGIN, ONE, True, "reroot_capped"),
        (ORIGIN, "", True, None),
        # The causes are checked in order.
        (None, ONE, False, "not_a_part"),
        (("GH-9", 2, 1), ONE, False, "not_at_depth_cap"),
        (ORIGIN, ONE, False, "not_fit_question"),
    ],
)
def test_refusal_names_one_closed_cause_or_none(
    part_of: tuple[str, int, int] | None, body: str, fit_question: bool, cause: str | None
) -> None:
    assert reroot.refusal(part_of, body, rules.MAX_SPLIT_DEPTH, fit_question) == cause


def test_substituted_is_the_identity_without_records() -> None:
    assert reroot.substituted([3, 1, 2], []) == [3, 1, 2]


def test_substituted_puts_each_successor_in_place_in_one_pass() -> None:
    replaced = [{"issue": 1, "by": 2}, {"issue": 2, "by": 9}]
    assert reroot.substituted([3, 1, 2], replaced) == [3, 2, 9]


def test_substituted_keeps_the_first_record_of_an_issue_as_the_document_reader_does() -> None:
    replaced = [{"issue": 1, "by": 7}, {"issue": 1, "by": 8}]
    assert reroot.substituted([1], replaced) == [7]


@pytest.mark.parametrize(
    "record",
    [
        {},
        {"issue": 1},
        {"by": 7},
        {"issue": "1", "by": 7},
        {"issue": 1, "by": None},
        {"issue": True, "by": 7},
        {"issue": 1, "by": True},
    ],
)
def test_substituted_ignores_a_malformed_record(record: dict[str, object]) -> None:
    assert reroot.substituted([1, 2], [record, {"issue": 2, "by": 8}]) == [1, 8]
