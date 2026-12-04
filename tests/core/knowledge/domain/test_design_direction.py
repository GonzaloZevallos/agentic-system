import re
import unicodedata

import pytest

from agentic.core.knowledge.domain import design_direction, knowledge_index
from agentic.core.knowledge.domain.criteria_lines import CRITERIA_MAX_LINES, line_count
from agentic.core.knowledge.domain.design_direction import (
    DESIGN_DIRECTION,
    MOODBOARD_DIR,
    DecisionsHeading,
    DecisionsOverCap,
    DirectionEntry,
    cited,
    is_direction_path,
    reference_key,
    reference_keys,
    state,
    with_decisions,
)

BOARD = {"a.png", "dir/b.png", "Mayús.png"}


def direction(
    concepto="Cálido y sobrio.",
    referencias="- https://example.com/a — la home",
    tokens="Verde #1a3.",
    prohibidos="Sombras duras.",
    extra="",
):
    return (
        f"# Dirección\n\n## Concepto\n{concepto}\n\n## Referencias\n{referencias}\n\n"
        f"## Tokens\n{tokens}\n\n## Prohibidos\n{prohibidos}\n{extra}"
    )


# --- reference_keys ---


def test_reference_keys_are_the_keys_of_the_entries_url_and_moodboard():
    text = direction(
        referencias="- https://Example.com/a/#top — home\n- ./a.png\n- notes\n- dir/b.png"
    )
    assert reference_keys(text, BOARD) == {"https://example.com/a", "a.png", "dir/b.png"}


def test_no_file_has_no_reference_keys():
    assert reference_keys(None, BOARD) == frozenset()


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        direction() + "## Referencias\n- https://other.example/z\n",
        direction().replace("## Referencias", "<!-- ## Referencias -->"),
        direction().replace("## Referencias", "### Referencias"),
        direction().replace("\n", "\r\n"),
        direction().replace("\n", "\r"),
        direction(referencias="<!-- - https://example.com/a -->"),
        direction(referencias="- ghost.png"),
        direction(referencias="- a.png"),
    ],
    ids=[
        "none",
        "empty",
        "repeated-heading",
        "commented-heading",
        "h3-heading",
        "crlf",
        "lone-cr",
        "reference-in-comment",
        "not-in-moodboard",
        "moodboard-entry",
    ],
)
def test_referencias_is_filled_exactly_when_there_is_a_reference_key(text):
    filled = "Referencias" not in state(text, BOARD).unfilled
    assert filled == bool(reference_keys(text, BOARD))


# --- state ---


def test_none_is_absent():
    assert state(None, BOARD).state == "absent"


def test_empty_text_is_incomplete_with_the_four_required_unfilled():
    reading = state("", BOARD)
    assert reading.state == "incomplete"
    assert reading.unfilled == ("Concepto", "Referencias", "Tokens", "Prohibidos")


def test_a_full_direction_is_ready_with_nothing_unfilled():
    reading = state(direction(), BOARD)
    assert (reading.state, reading.unfilled) == ("ready", ())


def test_unfilled_headings_come_in_file_order():
    text = "## Tokens\nx\n## Concepto\n\n## Prohibidos\n\n## Referencias\n- a.png\n"
    assert state(text, BOARD).unfilled == ("Concepto", "Prohibidos")


def test_a_placeholder_only_section_counts_as_empty():
    reading = state(direction(concepto="<!-- escribí el concepto -->"), BOARD)
    assert (reading.state, reading.unfilled) == ("incomplete", ("Concepto",))


def test_optional_sections_never_block_ready_and_graficos_may_be_missing():
    text = direction(extra="\n## Componentes\n\n## Decisiones\n<!-- nada -->\n")
    assert "## Gráficos" not in text
    assert state(text, BOARD).state == "ready"


def test_referencias_needs_one_entry_with_a_key():
    prose = state(direction(referencias="Sitios que me gustan."), BOARD)
    assert prose.unfilled == ("Referencias",)
    broken = state(direction(referencias="- ../x.png\n- https://"), BOARD)
    assert broken.unfilled == ("Referencias",)
    assert state(direction(referencias="- ../x.png\n- a.png"), BOARD).state == "ready"


def test_an_unclosed_comment_covers_to_the_end():
    text = direction().replace("## Prohibidos", "<!-- sin cerrar\n## Prohibidos")
    assert state(text, BOARD).unfilled == ("Prohibidos",)


def test_text_outside_a_comment_on_the_same_line_counts():
    reading = state(direction(concepto="texto <!-- x --> más"), BOARD)
    assert reading.state == "ready"


def test_a_comment_spanning_sections_swallows_the_headings_inside_it():
    text = (
        direction()
        .replace("## Tokens\n", "<!--\n## Tokens\n")
        .replace("## Prohibidos", "-->\n## Prohibidos")
    )
    assert state(text, BOARD).unfilled == ("Tokens",)
    swallowed = (
        "## Concepto\nx\n<!--\n## Referencias\n- a.png\n-->\n## Tokens\nx\n## Prohibidos\ny\n"
    )
    assert state(swallowed, BOARD).unfilled == ("Referencias",)


def test_crlf_text_reads_like_lf():
    text = direction().replace("\n", "\r\n")
    assert state(text, BOARD).state == "ready"


def test_a_repeated_heading_is_content_of_the_previous_section():
    text = "## Concepto\n## Concepto\n## Referencias\n- a.png\n## Tokens\n## Prohibidos\nx\n"
    assert state(text, BOARD).unfilled == ("Tokens",)


def test_a_subheading_or_another_h2_fills_the_section_it_falls_in():
    text = (
        "## Concepto\n### Tokens\n## Referencias\n- a.png\n## Tokens\n## Otro\n## Prohibidos\nx\n"
    )
    assert state(text, BOARD).unfilled == ()


def test_a_heading_with_extra_text_is_not_a_heading():
    text = "## Concepto\nx\n## Referencias\n- a.png\n## Tokens (v2)\ny\n## Prohibidos\nz\n"
    assert state(text, BOARD).unfilled == ("Tokens",)


# --- reference_key ---


@pytest.mark.parametrize(
    ("entry", "key"),
    [
        ("- https://example.com/a — nota", "https://example.com/a"),
        ("- https://example.com/a", "https://example.com/a"),
        ("- https://example.com/a ", "https://example.com/a"),
        ("- HTTPS://Example.COM/Path", "https://example.com/Path"),
        ("- https://example.com/a#frag", "https://example.com/a"),
        ("- https://example.com/a/", "https://example.com/a"),
        ("- https://X.com/?q=1#a", "https://x.com?q=1"),
        ("- http://example.com", "http://example.com"),
        ("- https://Ana@X.com", "https://Ana@x.com"),
        ("- https://x.com:8080/p", "https://x.com:8080/p"),
        ("- a.png", "a.png"),
        ("- a.png — captura", "a.png"),
        ("- ./a.png", "a.png"),
        ("- dir/b.png ", "dir/b.png"),
        ("- Mayús.png", "Mayús.png"),
        (f"- {unicodedata.normalize('NFD', 'Mayús.png')}", "Mayús.png"),
    ],
)
def test_reference_key_forms_that_resolve(entry, key):
    assert reference_key(entry, BOARD) == key


def test_the_same_page_spelt_two_ways_has_one_key():
    one = reference_key("- https://Example.com/a/#top — uno", BOARD)
    two = reference_key("- https://example.com/a", BOARD)
    assert one == two is not None


def test_an_nfd_entry_in_the_moodboard_matches_an_nfc_reference():
    nfd = unicodedata.normalize("NFD", "Mayús.png")
    assert reference_key("- Mayús.png", {nfd}) == "Mayús.png"


@pytest.mark.parametrize(
    "entry",
    [
        "",
        "https://example.com/a",  # not an entry line
        "  - https://example.com/a",
        "-https://example.com/a",
        "- ",
        "- ftp://example.com/a",
        "- https://",
        "- https:///path",
        "- http://[::1",
        "- https://x.com:abc",
        "- https://exa mple.com",
        "- mailto:a@b.com",
        "- ../a.png",
        "- dir/../a.png",
        "- /a.png",
        "- /etc/passwd",
        "- a//b.png",
        "- a/./b.png",
        "- dir/",
        "- .",
        "- A.png",  # case-sensitive
        "- missing.png",
        "- — solo nota",
        "- a.png\n- b.png",
    ],
)
def test_reference_key_rejects(entry):
    assert reference_key(entry, BOARD) is None


# --- cited ---


TEXT = "## Concepto\nCálido y sobrio.\n  Dos espacios  \n<!-- Oculto -->\ntexto <!-- x --> más\n\n"
TOKENS = {"Design 1", "Design 2"}


def test_a_line_of_the_file_is_cited_whatever_its_position_or_padding():
    assert cited(TEXT, "Cálido y sobrio.", TOKENS)
    assert cited(TEXT, "  Cálido y sobrio.  ", TOKENS)
    assert cited(TEXT, "Dos espacios", TOKENS)
    assert cited(TEXT, "## Concepto", TOKENS)


def test_a_token_is_cited_exactly():
    assert cited(TEXT, "Design 2", TOKENS)
    assert not cited(TEXT, "Design 3", TOKENS)
    assert not cited(TEXT, "design 1", TOKENS)


def test_a_line_not_in_the_file_is_not_cited():
    assert not cited(TEXT, "Frío y agresivo.", TOKENS)
    assert not cited(TEXT, "Cálido", TOKENS)  # a part of a line is not a line


def test_a_line_inside_a_comment_is_not_cited():
    assert not cited(TEXT, "Oculto", TOKENS)
    assert not cited(TEXT, "<!-- Oculto -->", TOKENS)


def test_the_text_left_around_an_inline_comment_is_cited_as_it_reads():
    assert cited(TEXT, "texto  más", TOKENS)
    assert not cited(TEXT, "texto más", TOKENS)  # no space collapsing


def test_a_blank_line_is_never_cited():
    assert not cited(TEXT, "", TOKENS)
    assert not cited(TEXT, "   ", TOKENS)
    assert not cited(TEXT, "", {""})


def test_a_token_is_matched_stripped_on_both_sides():
    assert cited(TEXT, "Design 1 ", TOKENS)
    assert cited(TEXT, "Design 1", {" Design 1 "})
    assert cited(None, "Design 1 ", TOKENS)


def test_a_line_is_matched_stripped_on_both_sides():
    assert cited("  Dos espacios\t", "Dos espacios  ", set())
    assert not cited(None, "Dos espacios", set())  # no text: no line


def test_a_list_marker_is_dropped_from_the_cite_and_from_the_line_alike():
    text = "- Sin sombras\n2. Sin gradientes\n* Sin pills\nSin bordes\n"
    assert cited(text, "Sin sombras", set())
    assert cited(text, "- Sin sombras", set())
    assert cited(text, "+ Sin gradientes", set())
    assert cited(text, "1. Sin pills", set())
    assert cited(text, "- Sin bordes", set())
    assert not cited(text, "-Sin sombras", set())  # a marker needs the space after it
    assert not cited(text, "- - Sin sombras", set())  # only one marker goes


def test_case_punctuation_and_emphasis_stay_exact():
    text = "- **Sin sombras.**\n"
    assert cited(text, "**Sin sombras.**", set())
    assert not cited(text, "Sin sombras.", set())
    assert not cited(text, "**sin sombras.**", set())


# --- is_direction_path ---


@pytest.mark.parametrize(
    "path",
    [
        DESIGN_DIRECTION,
        f"{MOODBOARD_DIR}a.png",
        f"{MOODBOARD_DIR}sub/dir/note.md",
        "docs/product/../product/design-direction.md",
        f"{MOODBOARD_DIR}../moodboard/a.png",
        "docs//product/design-direction.md",
        "./docs/product/design-direction.md",
        unicodedata.normalize("NFD", f"{MOODBOARD_DIR}Mayús.png"),
    ],
)
def test_is_direction_path_true(path):
    assert is_direction_path(path)


@pytest.mark.parametrize(
    "path",
    [
        "",
        "docs/product/other.md",
        "docs/product/design-direction.md.bak",
        "docs/product/design-system/moodboard",
        "docs/product/design-system/other/a.png",
        "docs/product/design-system/moodboard-old/a.png",
        "/docs/product/design-direction.md",
        f"{MOODBOARD_DIR}../a.png",
    ],
)
def test_is_direction_path_false(path):
    assert not is_direction_path(path)


def test_the_four_functions_never_raise_on_odd_text():
    odd = "\x00<!--\ud800 -->\r"
    assert state(odd, BOARD).state == "incomplete"
    assert reference_key(odd, BOARD) is None
    assert reference_key("- https://[", BOARD) is None
    assert not cited(odd, odd, TOKENS)
    assert not is_direction_path(odd)
    assert design_direction.REQUIRED == ("Concepto", "Referencias", "Tokens", "Prohibidos")


# --- the capability index ---


def test_the_direction_and_a_moodboard_file_never_become_capabilities():
    built = knowledge_index.build_index(
        glossaries={},
        capabilities={
            "check-ins.md": "# Check-ins\n",
            "design-direction.md": "# Dirección\n",
            "design-system/moodboard/ref.md": "# Ref\n",
        },
        adrs={},
        brief=None,
        standards=None,
    )
    listing = built.files[f"{knowledge_index.INDEX_DIR}/product.md"]
    assert "check-ins.md" in listing
    assert "design-direction" not in listing
    assert "moodboard" not in listing
    assert "(1 entries)" in built.areas


@pytest.mark.parametrize("path", [DESIGN_DIRECTION, f"{MOODBOARD_DIR}a.md"])
def test_area_of_refuses_a_direction_path_before_anything_else(path):
    with pytest.raises(ValueError, match="not a knowledge area"):
        knowledge_index.area_of(path)


# --- with_decisions ---

ENTRY = DirectionEntry(number=1, issue=7, date="2026-12-04", text="Tono: A — cálido")
LINE = "- 2026-12-04 · Design 1 (GH-7): Tono: A — cálido"


def entry(number=1, text="Tono: A — cálido", issue=7):
    return DirectionEntry(number=number, issue=issue, date="2026-12-04", text=text)


def written(result):
    assert result.outcome == "written"
    return result.text


def padded(total, tail="## Decisiones\n"):
    """A text of exactly `total` lines whose last section is `## Decisiones`."""
    return "".join(f"filler {n}\n" for n in range(total - tail.count("\n"))) + tail


def test_299_lines_plus_one_entry_is_written_at_the_cap():
    result = with_decisions(padded(299), [ENTRY])
    assert line_count(written(result)) == CRITERIA_MAX_LINES


def test_300_lines_plus_one_entry_is_over_cap_and_writes_nothing():
    result = with_decisions(padded(300), [ENTRY])
    assert result == DecisionsOverCap(301)
    assert result.outcome == "over_cap"


def test_299_lines_plus_two_entries_is_over_cap_all_or_nothing():
    assert with_decisions(padded(299), [entry(1), entry(2)]) == DecisionsOverCap(301)


@pytest.mark.parametrize(
    "text", [None, "# Dirección\n\n## Concepto\nx\n", "## Decisiones\n## Decisiones\n"]
)
def test_no_single_visible_heading_is_the_heading_outcome(text):
    assert with_decisions(text, [ENTRY]) == DecisionsHeading()


def test_a_commented_out_heading_does_not_count():
    assert with_decisions("<!--\n## Decisiones\n-->\n", [ENTRY]) == DecisionsHeading()
    both = "<!-- ## Decisiones -->\n## Decisiones\n"
    assert written(with_decisions(both, [ENTRY])) == f"{both}{LINE}\n"


def test_the_same_entry_twice_is_one_line():
    text = written(with_decisions("## Decisiones\n", [ENTRY, ENTRY]))
    assert text == f"## Decisiones\n{LINE}\n"
    assert written(with_decisions(text, [ENTRY])) == text


def test_all_tokens_present_returns_the_very_same_object():
    text = f"## Decisiones\n{LINE}\n"
    assert written(with_decisions(text, [ENTRY])) is text


def test_a_new_entry_is_added_after_the_ones_already_there():
    text = f"## Decisiones\n{LINE}\n"
    result = written(with_decisions(text, [ENTRY, entry(2, issue=8)]))
    assert result == f"{text}- 2026-12-04 · Design 2 (GH-8): Tono: A — cálido\n"


def test_a_last_section_without_trailing_newline_gets_one():
    result = written(with_decisions("## Decisiones\n- previo", [ENTRY]))
    assert result == f"## Decisiones\n- previo\n{LINE}\n"


def test_trailing_blank_lines_stay_after_the_new_line():
    result = written(with_decisions("## Decisiones\n- previo\n\n\n", [ENTRY]))
    assert result == f"## Decisiones\n- previo\n{LINE}\n\n\n"


def test_an_empty_section_gets_the_line_right_after_the_heading():
    result = written(with_decisions("## Tokens\nx\n\n## Decisiones\n\n", [ENTRY]))
    assert result == f"## Tokens\nx\n\n## Decisiones\n{LINE}\n\n"


def test_a_heading_without_terminator_gets_one():
    assert written(with_decisions("## Decisiones", [ENTRY])) == f"## Decisiones\n{LINE}\n"


def test_a_fixed_heading_inside_a_fence_cuts_the_section():
    text = "## Decisiones\n- uno\n```\n## Gráficos\n```\n- dos\n"
    result = written(with_decisions(text, [ENTRY]))
    assert result == f"## Decisiones\n- uno\n```\n{LINE}\n## Gráficos\n```\n- dos\n"


def test_a_token_after_the_cut_is_not_in_the_section():
    text = f"## Decisiones\n- uno\n## Gráficos\n{LINE}\n"
    assert written(with_decisions(text, [ENTRY])).count(LINE) == 2


def test_a_long_text_is_cut_on_a_word_boundary_with_an_ellipsis():
    words = "palabra " * 60
    result = written(with_decisions("## Decisiones\n", [entry(text=words)]))
    body = result.splitlines()[1].split(": ", 1)[1]
    assert body.endswith("palabra…")
    assert len(body) <= 240


def test_a_long_word_is_cut_at_the_limit():
    body = written(with_decisions("## Decisiones\n", [entry(text="x" * 500)])).splitlines()[1]
    assert body.endswith("x…")
    assert len(body.split(": ", 1)[1]) == 240


def test_a_comment_token_in_the_text_cannot_hide_the_line_or_the_rest():
    text = "## Concepto\nc\n\n## Decisiones\n"
    result = written(with_decisions(text, [entry(text="a <!-- b --> c --->")]))
    assert "<!--" not in result.splitlines()[-1]
    assert "-->" not in result.splitlines()[-1]
    assert state(result, set()) == state(text, set())
    assert reference_keys(result, set()) == reference_keys(text, set())


@pytest.mark.parametrize("char", [" ", "\x85", "\x0b", "\r", "\x00", "\x1c"])
def test_a_line_separator_or_control_char_in_the_text_adds_exactly_one_line(char):
    text = "## Decisiones\n"
    result = written(with_decisions(text, [entry(text=f"a{char}b")]))
    assert line_count(result) == line_count(text) + 1
    assert result.splitlines()[-1].endswith("Design 1 (GH-7): a b")


def test_a_crlf_file_changes_only_the_new_line_which_ends_in_crlf():
    text = "## Concepto\r\nx\r\n## Decisiones\r\n- previo\r\n## Gráficos\r\ny\r\n"
    result = written(with_decisions(text, [ENTRY]))
    assert result == text.replace("- previo\r\n", f"- previo\r\n{LINE}\r\n")


def test_a_lone_cr_file_keeps_its_terminator():
    result = written(with_decisions("## Decisiones\r- previo\r", [ENTRY]))
    assert result == f"## Decisiones\r- previo\r{LINE}\r"


def test_a_placeholder_comment_under_the_heading_stays_in_place():
    text = "## Decisiones\n<!-- Decisiones del dueño -->\n"
    result = written(with_decisions(text, [ENTRY]))
    assert result == f"## Decisiones\n{LINE}\n<!-- Decisiones del dueño -->\n"


def test_a_multi_line_comment_before_the_insertion_point_is_kept():
    text = "## Decisiones\n<!-- a\nb\nc -->\n- previo\n"
    assert written(with_decisions(text, [ENTRY])) == f"{text}{LINE}\n"


def test_a_multi_line_comment_closing_on_the_last_non_blank_line():
    text = "## Decisiones\n- previo <!-- a\nb -->\n"
    assert written(with_decisions(text, [ENTRY])) == f"{text}{LINE}\n"


def test_a_comment_closing_on_the_last_line_without_terminator_gets_one():
    text = "## Decisiones\n- previo <!-- a\nb -->"
    assert written(with_decisions(text, [ENTRY])) == f"{text}\n{LINE}\n"


def test_an_unclosed_comment_after_the_last_entry_is_written_before_it():
    text = "## Decisiones\n- previo\n<!-- sin cerrar"
    result = written(with_decisions(text, [ENTRY]))
    assert result == f"## Decisiones\n- previo\n{LINE}\n<!-- sin cerrar"
    assert written(with_decisions(result, [ENTRY])) is result


def test_an_unclosed_comment_on_the_last_non_blank_line_is_the_heading_outcome():
    assert with_decisions("## Decisiones\n- previo <!-- x", [ENTRY]) == DecisionsHeading()
    assert with_decisions("## Decisiones <!-- x", [ENTRY]) == DecisionsHeading()


def test_an_unclosed_comment_before_the_heading_is_the_heading_outcome():
    assert with_decisions("<!-- x\n## Decisiones\n", [ENTRY]) == DecisionsHeading()


def test_visible_lines_keep_the_reading_of_the_old_scanner():
    cases = [
        "",
        "a\n",
        "a\r\nb\rc\n",
        "a <!-- x --> b\nc",
        "a <!-- x\ny --> b\n",
        "a <!-- sin cerrar\nb",
        "<!-->\nx\n-->\ny",
        "1 < 2 <! <!- ok",
    ]
    for text in cases:
        old = text.replace("\r\n", "\n").replace("\r", "\n")
        expected = re.sub(r"<!--.*?(-->|\Z)", "", old, flags=re.DOTALL).split("\n")
        assert design_direction._visible_lines(text) == expected


def test_visible_ends_are_offsets_in_the_raw_text():
    text = "a\r\nb <!-- x\ny --> c\rd"
    assert design_direction._visible(text) == [
        design_direction.VisibleLine("a", 3),
        design_direction.VisibleLine("b  c", 20),
        design_direction.VisibleLine("d", None),
    ]


def test_line_count_is_what_splitlines_counts():
    assert line_count("") == 0
    assert line_count("a\nb") == 2
    assert line_count("a\r\nb c\n") == 3


def test_a_comment_token_in_the_date_cannot_reach_the_line():
    odd = DirectionEntry(number=1, issue=7, date="2026 --> 12\n<!--", text="x")
    line = written(with_decisions("## Decisiones\n", [odd])).splitlines()[-1]
    assert "-->" not in line and "<!--" not in line
    assert line.endswith("Design 1 (GH-7): x")
