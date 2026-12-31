"""A repeated return that holds a `security` finding names its area, never its file (GH-1580).
Seam: `domain.rules.return_repeated`."""

from agentic.core.process.domain import rules
from agentic.core.process.domain.roles import pair_for

PAIR = pair_for("api")
AREA_TEXT = "security (secrets): detail in the task document of GH-7"
MARKERS = ("CLAIM-MARK", "EVIDENCE-MARK", "LOCATION-MARK", "PROPOSED-MARK")


def secret_row(area="secrets", location="LOCATION-MARK.py:3"):
    return {
        "category": "security",
        "security_area": area,
        "location": location,
        "claim": "CLAIM-MARK",
        "evidence": "EVIDENCE-MARK",
        "proposed": "PROPOSED-MARK",
    }


def test_a_repeated_security_finding_names_the_area_and_never_the_file():
    text = rules.return_repeated(
        PAIR,
        [("LOCATION-MARK.py", "security")],
        "safe reason",
        rows=[secret_row()],
        task_id="GH-7",
    )

    assert text == f"{PAIR.key} returned the same findings again: {AREA_TEXT}. safe reason"
    assert not [mark for mark in MARKERS if mark in text]


def test_ordinary_pairs_print_first_as_today_then_each_security_text_once():
    keys = [
        ("LOCATION-MARK.py", "security"),
        ("a.py", "spec-behaviour"),
        ("LOCATION-MARK2.py", "security"),
        ("a.py", "spec-behaviour"),
        ("b.py", "standard-other"),
    ]
    rows = [
        secret_row(),
        secret_row(location="LOCATION-MARK2.py:1"),
        {"category": "spec-behaviour", "location": "a.py:1", "claim": "ordinary"},
        secret_row(area="sign-in"),
    ]

    text = rules.return_repeated(PAIR, keys, "safe reason", rows=rows, task_id="GH-7")

    assert text == (
        f"{PAIR.key} returned the same findings again: a.py (spec-behaviour), "
        f"b.py (standard-other), {AREA_TEXT}, "
        "security (sign-in): detail in the task document of GH-7. safe reason"
    )


def test_a_security_key_with_no_row_still_never_prints_its_file():
    text = rules.return_repeated(
        PAIR, [("LOCATION-MARK.py", "security")], "safe reason", task_id="GH-7"
    )

    assert "LOCATION-MARK" not in text
    assert "security (unknown area): detail in the task document of GH-7" in text


def test_a_security_text_still_resolves_to_its_pair():
    text = rules.return_repeated(
        PAIR, [("a.py", "security")], "safe reason", rows=[secret_row()], task_id="GH-7"
    )

    assert rules.returns_pair({"escalated": text, "escalation_class": "returns"}) == PAIR.key
