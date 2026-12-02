"""Footprint domain (glossary: Huella de tarea): the body parser, `ignored`, `normalise`,
`overlaps` and the `Admission` value with its blockers."""

from __future__ import annotations

import pytest

from agentic.core.process.domain import footprint, master_gain
from agentic.core.process.domain.footprint import (
    Admission,
    Blocker,
    Holder,
    admitted,
    blocker,
    blockers,
    ignored,
    normalise,
    overlaps,
    parse_body,
)


def fs(*paths: str) -> frozenset[str]:
    return frozenset(paths)


# --- parse_body -------------------------------------------------------------------------


def test_files_list_is_read_under_its_heading() -> None:
    body = "Intro\n\nFiles:\n- `agentic/a.py`\n- tests/b.py extra words\n* c.md\n"
    assert parse_body(body) == ("agentic/a.py", "tests/b.py", "c.md")


@pytest.mark.parametrize("heading", ["Files", "Files:", "## Files", "**Files:**", "### **Files**"])
def test_files_heading_variants(heading: str) -> None:
    assert parse_body(f"{heading}\n- a.py\n") == ("a.py",)


def test_files_heading_is_case_sensitive_and_exact() -> None:
    assert parse_body("files\n- a.py\n") is None
    assert parse_body("Files touched\n- a.py\n") is None


def test_list_ends_at_blank_line_and_later_bullet_is_not_read() -> None:
    assert parse_body("Files\n- a.py\n\n- b.py\n") == ("a.py",)


def test_list_ends_at_next_heading() -> None:
    assert parse_body("Files\n- a.py\n## Other\n- b.py\n") == ("a.py",)


def test_heading_inside_a_fence_is_ignored() -> None:
    assert parse_body("```\nFiles\n- a.py\n```\n") is None


def test_backtick_inside_a_fence_is_ignored() -> None:
    assert parse_body("~~~\nsee `pyproject.toml`\n~~~\nand `Makefile`\n") == ("Makefile",)


def test_a_fence_marker_of_the_other_kind_does_not_close_a_fence() -> None:
    assert parse_body("```\n~~~\n`pyproject.toml`\n```\n") is None


def test_quoted_files_heading_is_ignored() -> None:
    assert parse_body("> Files\n- a.py\n") is None


def test_listed_path_without_extension_is_kept() -> None:
    assert parse_body("Files\n- `scripts/deploy`\n") == ("scripts/deploy",)


@pytest.mark.parametrize(
    "token", ["scripts/deploy", "size_budget.classify", "frozenset()", "uv run pytest"]
)
def test_prose_span_that_is_not_a_file_is_rejected(token: str) -> None:
    assert parse_body(f"Use `{token}` here.") is None


def test_listed_path_with_line_number_is_dropped_and_the_rest_kept() -> None:
    body = "Files\n- `pyproject.toml:12`\n- a.py\n- b.py\n"
    assert parse_body(body) == ("a.py", "b.py")


@pytest.mark.parametrize(
    "token", ["pyproject.toml", "Makefile", ".config/app.yaml", "src/app/page.tsx"]
)
def test_prose_span_that_is_a_file_is_accepted(token: str) -> None:
    assert parse_body(f"Touches `{token}` only.") == (token,)


@pytest.mark.parametrize("token", ["agentic/core/process/domain", "agentic/", "md", "gitignore"])
def test_prose_directories_and_bare_words_are_rejected(token: str) -> None:
    assert parse_body(f"See `{token}`.") is None


@pytest.mark.parametrize("token", ["src/*.py", "a?.py", "a[1].py", "/etc/x.conf", "a/../b.py"])
def test_globs_absolute_and_parent_are_rejected_listed_or_in_prose(token: str) -> None:
    assert parse_body(f"Files\n- `{token}`\nand `{token}`\n") is None


def test_paths_are_cleaned() -> None:
    assert parse_body("Files\n- ./a.py\n- b//c.py\n- d/./e.py\n") == ("a.py", "b/c.py", "d/e.py")


def test_forty_paths_give_a_footprint_and_forty_one_none() -> None:
    forty = "Files\n" + "".join(f"- f{i}.py\n" for i in range(40))
    assert len(parse_body(forty) or ()) == 40
    assert parse_body(forty + "- f40.py\n") is None


def test_cap_counts_after_the_dedupe() -> None:
    spellings = "Files\n" + "".join(f"- f{i}.py\n- ./f{i}.py\n- f{i}//f.py\n" for i in range(20))
    assert len(parse_body(spellings) or ()) == 40
    twenty = "Files\n" + "".join(f"- f{i}.py\n- ./f{i}.py\n- f{i}.py\n" for i in range(20))
    assert len(parse_body(twenty) or ()) == 20


def test_files_list_comes_before_prose_and_dedupes() -> None:
    body = "Edit `z.md` and `a.py`.\n\nFiles\n- a.py\n- b.py\n"
    assert parse_body(body) == ("a.py", "b.py", "z.md")


def test_none_accepted_gives_none() -> None:
    assert parse_body("nothing to see\n\nFiles\n- `dir/`\n") is None
    assert parse_body("") is None


# --- ignored / normalise ----------------------------------------------------------------


def test_ignored_by_path_kind() -> None:
    generated = ["gen/**"]
    assert ignored("gen/out.txt", generated, []) is True  # generated through a glob
    assert ignored("agentic/a.py", generated, []) is False  # hand
    assert ignored("tests/test_a.py", generated, []) is False  # test paths stay
    assert ignored("manual/guide.md", [], []) is False  # written docs stay unless passed
    assert ignored("manual/guide.md", ["manual/**"], []) is True


def test_ignored_lockfile_by_basename() -> None:
    assert ignored("web/package-lock.json", [], []) is True
    assert ignored("uv.lock", [], []) is True


def test_ignored_by_footprint_ignore_glob() -> None:
    assert ignored("vendor/x/y.py", [], ["vendor/**"]) is True
    assert ignored("src/y.py", [], ["vendor/**"]) is False


def test_normalise_cleans_dedupes_and_drops_ignored() -> None:
    result = normalise(
        ["./a.py", "a.py", "a/./b.py", "uv.lock", "gen/x", "vendor/q.py"],
        ["gen/**"],
        ["vendor/**"],
    )
    assert result == fs("a.py", "a/b.py")


def test_normalise_empty_result_is_none() -> None:
    assert normalise([], [], []) is None
    assert normalise(["uv.lock", "/abs", "dir/", "../x"], [], []) is None


def test_normalise_refused_ignore_glob_raises_naming_glob_and_reason() -> None:
    with pytest.raises(ValueError, match=r"\*\*.*wildcard_root"):
        normalise(["a.py"], [], ["**"])


def test_normalise_does_not_validate_generated_globs() -> None:
    assert normalise(["a.py"], ["**"], []) is None


# --- overlaps ---------------------------------------------------------------------------


def test_overlaps_by_shared_path() -> None:
    assert overlaps(fs("a.py", "b.py"), fs("b.py"), []) is True
    assert overlaps(fs("a.py"), fs("b.py"), []) is False


def test_overlaps_by_hotspot() -> None:
    hot = ["agentic/cli/**"]
    assert overlaps(fs("agentic/cli/a.py"), fs("agentic/cli/b.py"), hot) is True
    assert overlaps(fs("agentic/cli/a.py"), fs("agentic/core/b.py"), hot) is False


def test_overlaps_unknown_is_false() -> None:
    assert overlaps(None, fs("a.py"), ["a.py"]) is False
    assert overlaps(fs("a.py"), None, []) is False


# --- Admission --------------------------------------------------------------------------


def test_empty_admission_is_valid() -> None:
    admission = Admission()
    assert blockers(admission, 1) == ()
    assert admitted(admission, 1) == admission


def test_rows_dedupe_by_precedence_and_union_paths() -> None:
    rows: list[tuple[int, Holder, frozenset[str] | None]] = [
        (7, "human", fs("a.py")),
        (7, "landing", fs("b.py")),
        (7, "external", None),
    ]
    admission = Admission(rows, {1: fs("a.py")})
    assert [(r.issue, r.holder, r.paths) for r in admission.rows] == [
        (7, "landing", fs("a.py", "b.py"))
    ]


def test_same_holder_twice_unions_paths() -> None:
    admission = Admission([(7, "live", fs("a.py")), (7, "live", fs("b.py"))])
    assert [(r.holder, r.paths) for r in admission.rows] == [("live", fs("a.py", "b.py"))]


def test_row_order_does_not_change_the_result() -> None:
    rows: list[tuple[int, Holder, frozenset[str] | None]] = [
        (7, "human", fs("a.py")),
        (3, "live", fs("c.py")),
        (7, "landing", fs("b.py")),
    ]
    forward = Admission(rows, {1: fs("a.py")}, hotspots=["h/**"])
    backward = Admission(list(reversed(rows)), {1: fs("a.py")}, hotspots=["h/**"])
    assert forward == backward
    assert hash(forward) == hash(backward)


def test_none_footprints_leave_no_row() -> None:
    assert Admission([(7, "live", None), (7, "human", fs("a.py"))]).rows[0].holder == "human"
    assert Admission([(7, "live", None), (7, "human", None)]).rows == ()


def test_empty_frozenset_is_rejected_anywhere() -> None:
    with pytest.raises(ValueError, match="empty"):
        Admission([(1, "live", frozenset())])
    with pytest.raises(ValueError, match="empty"):
        Admission(candidates={1: frozenset()})


def test_non_canonical_path_is_rejected() -> None:
    with pytest.raises(ValueError, match="not clean"):
        Admission([(1, "live", fs("./a.py"))])
    with pytest.raises(ValueError, match="not clean"):
        Admission(candidates={1: fs("a//b.py")})


def test_refused_hotspot_is_rejected_naming_glob_and_reason() -> None:
    with pytest.raises(ValueError, match=r"\*\.md.*wildcard_root"):
        Admission(hotspots=["*.md"])


def test_unknown_parent_key_and_self_parent_are_rejected() -> None:
    with pytest.raises(ValueError, match="not a candidate"):
        Admission(candidates={1: fs("a.py")}, parents={2: 1})
    with pytest.raises(ValueError, match="own"):
        Admission(candidates={1: fs("a.py")}, parents={1: 1})


def test_parent_key_with_unknown_footprint_is_a_known_candidate() -> None:
    assert Admission(candidates={1: None}, parents={1: 2}).parent_of(1) == 2


def test_admission_is_frozen() -> None:
    admission = Admission()
    with pytest.raises(AttributeError):
        setattr(admission, "rows", ())


# --- blockers ---------------------------------------------------------------------------


def test_blockers_are_sorted_by_issue_and_carry_their_holder() -> None:
    admission = Admission(
        [(9, "human", fs("a.py")), (4, "live", fs("a.py")), (6, "landing", fs("z.py"))],
        {1: fs("a.py")},
    )
    assert blockers(admission, 1) == (Blocker(4, "live"), Blocker(9, "human"))


def test_candidate_never_waits_for_itself() -> None:
    admission = Admission([(1, "live", fs("a.py"))], {1: fs("a.py")})
    assert blockers(admission, 1) == ()


def test_direct_parent_is_exempt_but_grandparent_and_sibling_are_not() -> None:
    admission = Admission(
        [(2, "live", fs("a.py")), (3, "live", fs("a.py")), (4, "live", fs("a.py"))],
        {1: fs("a.py"), 2: fs("a.py"), 4: fs("a.py")},
        {1: 2, 2: 3, 4: 2},
    )
    # #2 is #1's parent: exempt. #3 is #1's grandparent and #4 a sibling (also stacked on
    # #2, in flight): both count.
    assert [b.issue for b in blockers(admission, 1)] == [3, 4]


def test_parent_loop_exempts_each_side_but_a_third_task_blocks_both() -> None:
    admission = Admission(
        [(1, "live", fs("a.py")), (2, "live", fs("a.py")), (3, "live", fs("a.py"))],
        {1: fs("a.py"), 2: fs("a.py")},
        {1: 2, 2: 1},
    )
    assert [b.issue for b in blockers(admission, 1)] == [3]
    assert [b.issue for b in blockers(admission, 2)] == [3]


def test_hotspot_overlap_blocks_without_a_shared_path() -> None:
    admission = Admission(
        [(5, "external", fs("agentic/cli/x.py"))],
        {1: fs("agentic/cli/y.py"), 2: fs("agentic/core/y.py")},
        hotspots=["agentic/cli/**"],
    )
    assert blockers(admission, 1) == (Blocker(5, "external"),)
    assert blockers(admission, 2) == ()


def test_unknown_footprint_or_unknown_candidate_is_blocked_by_nobody() -> None:
    admission = Admission([(5, "live", fs("a.py"))], {1: None})
    assert blockers(admission, 1) == ()
    assert blockers(admission, 99) == ()


def test_blocker_is_the_first_issue_and_none_iff_no_overlap() -> None:
    admission = Admission(
        [(8, "live", fs("a.py")), (3, "live", fs("a.py"))], {1: fs("a.py"), 2: fs("b.py")}
    )
    assert blocker(admission, 1) == 3
    assert blocker(admission, 2) is None
    assert (blocker(admission, 1) is None) == (blockers(admission, 1) == ())


# --- admitted ---------------------------------------------------------------------------


def test_admitted_adds_the_candidate_as_live() -> None:
    admission = Admission([(5, "live", fs("z.py"))], {1: fs("a.py"), 2: fs("a.py")})
    after = admitted(admission, 1)
    assert [(r.issue, r.holder, r.paths) for r in after.rows] == [
        (1, "live", fs("a.py")),
        (5, "live", fs("z.py")),
    ]
    assert blockers(after, 2) == (Blocker(1, "live"),)
    assert blockers(admission, 2) == ()  # the original is untouched


def test_admitted_on_an_existing_row_unions_and_goes_live() -> None:
    admission = Admission([(1, "human", fs("b.py"))], {1: fs("a/x.py")}, hotspots=["a/**", "b/**"])
    (row,) = admitted(admission, 1).rows
    assert (row.holder, row.paths, row.touched) == ("live", fs("a/x.py", "b.py"), frozenset({0}))


def test_admitted_unknown_footprint_adds_nothing() -> None:
    admission = Admission([(5, "live", fs("z.py"))], {1: None})
    assert admitted(admission, 1) == admission
    assert admitted(admission, 77) == admission


def test_admitted_makes_no_matches_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []
    real = master_gain.matches

    def counting(glob: str, path: str) -> bool:
        calls.append((glob, path))
        return real(glob, path)

    monkeypatch.setattr(master_gain, "matches", counting)
    admission = Admission(
        [(5, "live", fs("a/x.py")), (6, "landing", fs("b/y.py"))],
        {1: fs("a/z.py"), 2: fs("c/w.py")},
        hotspots=["a/**", "b/**", "c/**"],
    )
    built = len(calls)
    assert built > 0
    after = admitted(admitted(admission, 1), 2)
    assert len(calls) == built
    assert [r.issue for r in after.rows] == [1, 2, 5, 6]
    assert footprint.blockers(after, 1) == (Blocker(5, "live"),)
    assert len(calls) == built


# --- issue_number -----------------------------------------------------------------------


def test_issue_number_reads_the_last_segment_with_or_without_a_trailing_slash() -> None:
    assert footprint.issue_number("https://github.com/o/r/issues/12") == 12
    assert footprint.issue_number("https://github.com/o/r/issues/12/") == 12


def test_issue_number_is_none_for_a_non_numeric_tail_or_an_empty_string() -> None:
    assert footprint.issue_number("https://github.com/o/r/issues/new") is None
    assert footprint.issue_number("https://github.com/o/r/issues/12x") is None
    assert footprint.issue_number("") is None
