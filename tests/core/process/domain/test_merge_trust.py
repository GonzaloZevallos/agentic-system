"""The pure delta rule: one row per cause, the order of its checks, the paths that void trust,
normalisation, renames and the closed cause/mode table. No git, no file, no clock."""

from __future__ import annotations

import ast
import copy
import inspect
import subprocess
import sys
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, NamedTuple, get_args

import pytest

from agentic.core.process.domain import merge_trust
from agentic.core.process.domain.ci import CiCheck, JobLog
from agentic.core.process.domain.merge_trust import (
    _MODE_OF,
    DeltaCause,
    DeltaMode,
    DeltaVerdict,
    TrustCause,
    delta_verdict,
)
from agentic.core.process.domain.presubmit import FAILED_IDS_MAX, FAILED_IDS_TAIL_BYTES, RerunForm
from agentic.core.process.domain.task import JobLogCause

DOCS = ["docs/architecture/generated/**", "docs/reference/**"]
STACK = ".agentic/stack.yaml"


def _verdict(**overrides: Any) -> DeltaVerdict:
    """A verdict whose every condition is the quiet one (-> trust/disjoint), with changes."""
    arguments: dict[str, Any] = {
        "pr_paths": ["src/a.py"],
        "gain_paths": ["src/b.py"],
        "green_master": "green",
        "current_master": "current",
        "is_ancestor": True,
        "stacked": False,
        "declared": True,
        "fallback_globs": [],
        "docs_paths": [],
        "setup_commands": [],
    }
    arguments.update(overrides)
    return delta_verdict(**arguments)


class Row(NamedTuple):
    name: str
    overrides: dict[str, Any]
    mode: DeltaMode
    cause: DeltaCause


CAUSES = [
    Row("not_declared", {"declared": False}, "full", "not_declared"),
    Row("stacked", {"stacked": True}, "full", "stacked"),
    Row("unreadable pr", {"pr_paths": None}, "full", "unreadable"),
    Row("unreadable gain", {"gain_paths": None}, "full", "unreadable"),
    Row("unreadable empty pr", {"pr_paths": []}, "full", "unreadable"),
    Row("unreadable outside repo", {"pr_paths": ["../x"]}, "full", "unreadable"),
    Row("unreadable absolute", {"pr_paths": ["/etc/x"]}, "full", "unreadable"),
    Row("unreadable dot", {"pr_paths": ["."]}, "full", "unreadable"),
    Row("input_touched stack file", {"pr_paths": [STACK]}, "full", "input_touched"),
    Row("not_ancestor", {"is_ancestor": False}, "full", "not_ancestor"),
    Row("unreadable same shas", {"current_master": "green"}, "full", "unreadable"),
    Row("empty_gain", {"gain_paths": []}, "full", "empty_gain"),
    Row("input_touched gain", {"gain_paths": [".github/ci.yml"]}, "full", "input_touched"),
    Row("overlap", {"gain_paths": ["src/a.py"]}, "affected", "overlap"),
    Row("disjoint", {}, "trust", "disjoint"),
    Row(
        "disjoint same shas empty gain",
        {"current_master": "green", "gain_paths": []},
        "trust",
        "disjoint",
    ),
]


@pytest.mark.parametrize("row", CAUSES, ids=[row.name for row in CAUSES])
def test_each_cause(row: Row) -> None:
    verdict = _verdict(**row.overrides)
    assert (verdict.mode, verdict.cause) == (row.mode, row.cause)


def test_every_cause_has_a_row() -> None:
    assert {row.cause for row in CAUSES} == set(get_args(DeltaCause))


# Each row has both conditions of an adjacent pair of steps true: the earlier step wins.
_BOTH_DOCS_AND_PR = {
    "docs_paths": DOCS,
    "pr_paths": ["docs/reference/a.md"],
    "gain_paths": ["docs/reference/a.md"],
}
ORDER = [
    ("1-2", {"declared": False, "stacked": True}, "not_declared"),
    ("2-3", {"stacked": True, "pr_paths": None}, "stacked"),
    ("3-4", {"gain_paths": None, "pr_paths": [STACK]}, "unreadable"),
    ("4-5", {"pr_paths": [STACK], "is_ancestor": False}, "input_touched"),
    ("5-6", {"is_ancestor": False, "current_master": "green"}, "not_ancestor"),
    ("8-9", _BOTH_DOCS_AND_PR, "input_touched"),
]
# Pairs whose two conditions cannot both hold: 6 with 7 (a gain both empty and not), 7 with 8
# (an empty gain has no path to void) and 9 with 10 (the last step is the else of the rest).
IMPOSSIBLE = ("6-7", "7-8", "9-10")
ADJACENT = tuple(f"{n}-{n + 1}" for n in range(1, 10))


@pytest.mark.parametrize("pair, overrides, cause", ORDER, ids=[row[0] for row in ORDER])
def test_earlier_step_wins(pair: str, overrides: dict[str, Any], cause: DeltaCause) -> None:
    assert _verdict(**overrides).cause == cause


def test_every_adjacent_pair_is_exercised_or_impossible() -> None:
    exercised = {row[0] for row in ORDER}
    assert set(ADJACENT) == exercised | set(IMPOSSIBLE)
    assert not exercised & set(IMPOSSIBLE)


def test_pr_stack_file_with_empty_gain_is_input_touched_not_empty() -> None:
    assert _verdict(pr_paths=[STACK], gain_paths=[]).cause == "input_touched"


VOIDS = [
    ("lockfile", ["uv.lock"], [], [], "input_touched"),
    ("nested lockfile", ["sub/uv.lock"], [], [], "input_touched"),
    ("pyproject via fallback", ["pyproject.toml"], ["pyproject.toml"], [], "input_touched"),
    ("fallback root file", ["Makefile"], ["Makefile"], [], "input_touched"),
    ("fallback root file leaves a nested one", ["sub/Makefile"], ["Makefile"], [], "disjoint"),
    ("fallback star crosses slash", ["sub/x.toml"], ["*.toml"], [], "input_touched"),
    ("docs generated", ["docs/architecture/generated/x.md"], [], DOCS, "input_touched"),
    ("docs reference", ["docs/reference/stack-yaml.md"], [], DOCS, "input_touched"),
    ("docs adr is not owned", ["docs/adr/0001.md"], [], DOCS, "disjoint"),
    ("task document is not never-inert", [".agentic/tasks/GH-1.md"], [], [], "disjoint"),
    ("agentic dir", [".agentic/other.yaml"], [], [], "input_touched"),
    ("setup named file", ["bootstrap.sh"], [], [], "input_touched"),
]


@pytest.mark.parametrize(
    "gain, fallback, docs, cause", [row[1:] for row in VOIDS], ids=[row[0] for row in VOIDS]
)
def test_what_voids_trust(
    gain: list[str], fallback: list[str], docs: list[str], cause: str
) -> None:
    verdict = _verdict(
        gain_paths=gain,
        fallback_globs=fallback,
        docs_paths=docs,
        setup_commands=["sh bootstrap.sh"],
    )
    assert verdict.cause == cause


def test_a_void_in_the_gain_beats_overlap() -> None:
    assert _verdict(pr_paths=["uv.lock"], gain_paths=["uv.lock"]).cause == "input_touched"


def test_normalisation_makes_a_gain_path_overlap() -> None:
    assert _verdict(pr_paths=["x.py"], gain_paths=["./a/../x.py"]).cause == "overlap"


def test_normalisation_of_the_pr_side() -> None:
    assert _verdict(pr_paths=["./a/../x.py"], gain_paths=["x.py"]).cause == "overlap"


def test_a_pr_path_outside_the_repo_is_unreadable() -> None:
    assert _verdict(pr_paths=["../x"]).cause == "unreadable"


def test_a_normalised_pr_stack_file_is_input_touched() -> None:
    assert _verdict(pr_paths=["a/../" + STACK]).cause == "input_touched"


def test_a_rename_contributes_both_names() -> None:
    verdict = _verdict(pr_paths=["old.py"], gain_paths=["old.py", "new.py"])
    assert verdict.cause == "overlap"


def test_unreadable_gain_is_not_an_empty_gain() -> None:
    assert _verdict(gain_paths=None).cause == "unreadable"
    assert _verdict(gain_paths=[]).cause == "empty_gain"


def test_mode_is_derived_from_the_cause_table() -> None:
    assert set(get_args(DeltaCause)) == set(_MODE_OF)
    assert "mode" not in inspect.signature(DeltaVerdict).parameters
    assert list(inspect.signature(DeltaVerdict).parameters) == ["cause"]
    assert set(_MODE_OF.values()) == set(get_args(DeltaMode))
    for cause, mode in _MODE_OF.items():
        assert DeltaVerdict(cause).mode == mode


def test_only_disjoint_trusts_and_only_overlap_is_affected() -> None:
    trusting = [cause for cause, mode in _MODE_OF.items() if mode == "trust"]
    affected = [cause for cause, mode in _MODE_OF.items() if mode == "affected"]
    assert (trusting, affected) == (["disjoint"], ["overlap"])


def test_a_verdict_cannot_carry_a_mode() -> None:
    arguments: dict[str, Any] = {"cause": "disjoint", "mode": "full"}
    with pytest.raises(TypeError):
        DeltaVerdict(**arguments)


# ---------------------------------------------------------------------------------------------
# Master health, trust record: strict readers and the only writers.

GREEN = "a" * 40
MASTER = "b" * 40
HEAD = "c" * 40
NOW = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)


def _health_raw(**overrides: object) -> dict[str, object]:
    raw: dict[str, object] = {
        "last_green": GREEN,
        "last_seen": NOW.isoformat(),
        "state": "green",
        "red_sha": None,
    }
    raw.update(overrides)
    return raw


def _record_raw(**overrides: object) -> dict[str, object]:
    raw: dict[str, object] = {
        "mode": "trust",
        "verdict": "trust",
        "cause": "disjoint",
        "open": True,
        "open_cause": "open",
        "green_master": GREEN,
        "master": MASTER,
        "head": HEAD,
        "at": NOW.isoformat(),
    }
    raw.update(overrides)
    return raw


def test_sha_ok_is_exactly_forty_lowercase_hex() -> None:
    assert merge_trust._sha_ok(GREEN)
    for bad in ("a" * 39, "a" * 41, "A" * 40, "g" * 40, GREEN + "\n", " " + GREEN, "", None, 7):
        assert not merge_trust._sha_ok(bad)


def test_constants() -> None:
    assert merge_trust.HEALTH_MAX_AGE_S == 900
    assert merge_trust.TRUST_UNVERIFIED_MAX == 3


@pytest.mark.parametrize(
    "overrides",
    [
        {},
        {"state": "red", "red_sha": MASTER},
        {"state": "red", "red_sha": MASTER, "last_green": None},
        {"state": "pending"},
        {"state": "pending", "last_green": None},
    ],
)
def test_health_round_trips_through_its_only_writer(overrides: dict[str, object]) -> None:
    health = merge_trust.parse_master_health(_health_raw(**overrides))
    assert health is not None
    mapping = merge_trust.health_mapping(health)
    assert merge_trust.parse_master_health(mapping) == health
    assert set(mapping) == {"last_green", "last_seen", "state", "red_sha"}
    assert mapping["last_seen"] == "2026-11-28T12:00:00+00:00"


def test_health_writer_converts_an_offset_to_utc() -> None:
    seen = datetime(2026, 11, 28, 9, 0, tzinfo=timezone(timedelta(hours=-3)))
    health = merge_trust.MasterHealth(GREEN, seen, "green", None)
    assert merge_trust.health_mapping(health)["last_seen"] == "2026-11-28T12:00:00+00:00"


@pytest.mark.parametrize(
    "overrides",
    [
        {"state": "green", "red_sha": MASTER},
        {"state": "green", "last_green": None},
        {"state": "red", "red_sha": None},
        {"state": "red", "red_sha": "b" * 7},
        {"state": "pending", "red_sha": MASTER},
        {"state": "unknown"},
        {"state": None},
        {"last_green": "A" * 40},
        {"last_green": "a" * 12},
        {"last_seen": "2026-11-28T12:00:00"},
        {"last_seen": "yesterday"},
        {"last_seen": None},
        {"last_seen": 1.0},
    ],
)
def test_health_parser_rejects_what_is_doubtful(overrides: dict[str, object]) -> None:
    assert merge_trust.parse_master_health(_health_raw(**overrides)) is None


def test_health_parser_rejects_extra_missing_and_non_mappings() -> None:
    assert merge_trust.parse_master_health({**_health_raw(), "extra": 1}) is None
    missing = _health_raw()
    del missing["red_sha"]
    assert merge_trust.parse_master_health(missing) is None
    for raw in (None, "x", [("state", "green")], 3):
        assert merge_trust.parse_master_health(raw) is None


def test_health_parser_reads_an_offset_instant() -> None:
    health = merge_trust.parse_master_health(_health_raw(last_seen="2026-11-28T09:00:00-03:00"))
    assert health is not None and health.last_seen == NOW


def test_record_round_trips_and_relied_is_the_trust_predicate() -> None:
    record = merge_trust.parse_trust_record(_record_raw())
    assert record is not None and record.relied
    assert merge_trust.parse_trust_record(merge_trust.trust_mapping(record)) == record
    assert set(merge_trust.trust_mapping(record)) == set(_record_raw())
    for mode in ("affected", "full"):
        other = merge_trust.parse_trust_record(_record_raw(mode=mode, open=False, open_cause=None))
        assert other is not None and not other.relied
        assert merge_trust.parse_trust_record(merge_trust.trust_mapping(other)) == other


@pytest.mark.parametrize(
    "overrides",
    [
        {"mode": "skip"},
        {"verdict": None},
        {"cause": "because"},
        {"open": 1},
        {"open": "true"},
        {"open_cause": "maybe"},
        {"green_master": "a" * 12},
        {"master": "B" * 40},
        {"head": None},
        {"at": "2026-11-28T12:00:00"},
        {"at": "noon"},
    ],
)
def test_record_parser_rejects_what_is_doubtful(overrides: dict[str, object]) -> None:
    assert merge_trust.parse_trust_record(_record_raw(**overrides)) is None


def test_record_parser_rejects_extra_missing_and_non_mappings() -> None:
    assert merge_trust.parse_trust_record({**_record_raw(), "subject": "x"}) is None
    missing = _record_raw()
    del missing["head"]
    assert merge_trust.parse_trust_record(missing) is None
    assert merge_trust.parse_trust_record(None) is None
    assert merge_trust.parse_trust_record([1]) is None


def test_parsers_do_not_mutate_their_input() -> None:
    raw: Mapping[str, object] = _health_raw()
    before = copy.deepcopy(raw)
    merge_trust.parse_master_health(raw)
    assert raw == before


# ---------------------------------------------------------------------------------------------
# The ledger, `trust_open`, the marker and the fixed-phrase builders.

C1, C2, C3 = "1" * 40, "2" * 40, "3" * 40
PRODUCT = "apostrophe"
NASTY = ("{{x}}", "http://evil.example/x", "@someone", "line\nbreak")
_MARKER = f"<!-- agentic-master-red: {PRODUCT} {MASTER} -->"


def _trust_record(mode: str = "trust") -> merge_trust.TrustRecord:
    record = merge_trust.parse_trust_record(_record_raw(mode=mode))
    assert record is not None
    return record


def _entry(
    commit: str, issue: int = 10, pr: int | None = 20, trusted: bool = False
) -> merge_trust.LedgerEntry:
    return merge_trust.LedgerEntry(issue, pr, commit, _trust_record() if trusted else None)


def _ledger(
    commits: list[str], entries: list[merge_trust.LedgerEntry], last_green: str = GREEN
) -> merge_trust.Ledger:
    built = merge_trust.ledger(commits, entries, last_green)
    assert built is not None
    return built


def _health(state: str = "green", **overrides: object) -> merge_trust.MasterHealth:
    raw = _health_raw(state=state, **overrides)
    if state == "red":
        raw["red_sha"] = MASTER
    health = merge_trust.parse_master_health(raw)
    assert health is not None
    return health


def test_ledger_orders_culprits_oldest_first_and_counts_trusted_in_the_same_walk() -> None:
    built = _ledger([C3, C2, C1], [_entry(C2, 7, 8, trusted=True)])
    assert built == merge_trust.Ledger(
        GREEN,
        (
            merge_trust.Culprit(C1, None, None, False),
            merge_trust.Culprit(C2, 7, 8, True),
            merge_trust.Culprit(C3, None, None, False),
        ),
        1,
    )


def test_ledger_of_an_empty_window_is_empty() -> None:
    assert merge_trust.ledger([], [], GREEN) == merge_trust.Ledger(GREEN, (), 0)


def test_ledger_a_checked_document_is_not_trusted() -> None:
    built = _ledger([C1], [_entry(C1, trusted=False)])
    assert built.culprits == (merge_trust.Culprit(C1, 10, 20, False),)
    assert built.unverified == 0
    affected = merge_trust.LedgerEntry(10, 20, C1, _trust_record("affected"))
    assert _ledger([C1], [affected]).unverified == 0


def test_ledger_matches_an_abbreviated_merge_commit() -> None:
    built = _ledger([C1], [_entry(C1[:12], 5, None, trusted=True)])
    assert built.culprits == (merge_trust.Culprit(C1, 5, None, True),)
    assert built.unverified == 1


def test_ledger_prefix_matching_needs_seven_characters() -> None:
    assert _ledger([C1], [_entry(C1[:6], trusted=True)]).culprits == (
        merge_trust.Culprit(C1, None, None, False),
    )
    assert _ledger([C1], [_entry(C1[:7], trusted=True)]).culprits == (
        merge_trust.Culprit(C1, 10, 20, True),
    )


def test_ledger_two_entries_for_one_commit_are_ambiguous() -> None:
    built = _ledger([C1], [_entry(C1, 1, 2), _entry(C1[:9], 3, 4, trusted=True)])
    assert built.culprits == (merge_trust.Culprit(C1, None, None, True),)
    assert built.unverified == 1


def test_ledger_one_short_entry_matching_two_commits_is_ambiguous_and_trusted() -> None:
    twin_a, twin_b = "abcdef1" + "1" * 33, "abcdef1" + "2" * 33
    built = _ledger([twin_b, twin_a], [_entry("abcdef1", 99, 98, trusted=True)])
    assert built.culprits == (
        merge_trust.Culprit(twin_a, None, None, True),
        merge_trust.Culprit(twin_b, None, None, True),
    )
    assert built.unverified == 2
    body = merge_trust.fix_issue_body(built, _health("red"), PRODUCT)
    assert body is not None and "#99" not in body and "#98" not in body


@pytest.mark.parametrize(
    ("commits", "last_green"),
    [
        (None, GREEN),
        ([C1], None),
        ([C1], "a" * 12),
        ([C1, "b" * 7], GREEN),
        ([C1, "C" * 40], GREEN),
        ([C1, GREEN], GREEN),
    ],
)
def test_ledger_doubtful_history_is_none(commits: list[str] | None, last_green: str | None) -> None:
    assert merge_trust.ledger(commits, [], last_green) is None


def test_trust_open_each_cause() -> None:
    fresh = _ledger([], [])
    assert merge_trust.trust_open(_health(), NOW, fresh) == (True, "open")
    assert merge_trust.trust_open(_health("pending"), NOW, fresh) == (True, "open")
    assert merge_trust.trust_open(None, NOW, fresh) == (False, "unread")
    no_green = _health("pending", last_green=None)
    assert merge_trust.trust_open(no_green, NOW, fresh) == (False, "unread")
    assert merge_trust.trust_open(_health(), NOW, None) == (False, "unread")
    other = _ledger([], [], last_green=C1)
    assert merge_trust.trust_open(_health(), NOW, other) == (False, "unread")
    assert merge_trust.trust_open(_health("red"), NOW, fresh) == (False, "red")


def test_trust_open_matches_an_abbreviated_ledger_green() -> None:
    abbreviated = merge_trust.Ledger(GREEN[:12], (), 0)
    assert merge_trust.trust_open(_health(), NOW, abbreviated) == (True, "open")


@pytest.mark.parametrize(
    ("age", "expected"),
    [(0, (True, "open")), (900, (True, "open")), (901, (False, "stale")), (-1, (False, "stale"))],
)
def test_trust_open_age(age: int, expected: tuple[bool, str]) -> None:
    seen = (NOW - timedelta(seconds=age)).isoformat()
    health = _health(last_seen=seen)
    assert merge_trust.trust_open(health, NOW, _ledger([], [])) == expected


def test_trust_open_stale_comes_before_red_and_unread_before_stale() -> None:
    old = (NOW - timedelta(hours=2)).isoformat()
    assert merge_trust.trust_open(_health("red", last_seen=old), NOW, _ledger([], [])) == (
        False,
        "stale",
    )
    assert merge_trust.trust_open(None, NOW, None) == (False, "unread")


def test_trust_open_unverified_cap() -> None:
    two = _ledger([C2, C1], [_entry(C1, trusted=True), _entry(C2, 11, 21, trusted=True)])
    assert two.unverified == 2
    assert merge_trust.trust_open(_health(), NOW, two) == (True, "open")
    three = _ledger(
        [C3, C2, C1],
        [_entry(C1, 1, 2, True), _entry(C2, 3, 4, True), _entry(C3, 5, 6, True)],
    )
    assert merge_trust.trust_open(_health(), NOW, three) == (False, "unverified_cap")
    assert merge_trust.trust_open(_health("red"), NOW, three) == (False, "red")


def test_trust_open_raises_on_a_naive_now() -> None:
    with pytest.raises(ValueError, match="aware"):
        merge_trust.trust_open(_health(), datetime(2026, 11, 28, 12, 0), _ledger([], []))


def test_marker_is_written_and_matched_only_here() -> None:
    marker = merge_trust.master_red_marker(PRODUCT, MASTER)
    assert marker == f"<!-- agentic-master-red: {PRODUCT} {MASTER} -->"
    assert merge_trust.marker_matches(f"text\n\n{marker}\n\n", PRODUCT, MASTER)
    assert merge_trust.marker_matches(marker, PRODUCT, MASTER)
    assert not merge_trust.marker_matches(f"{marker}\nmore", PRODUCT, MASTER)
    assert not merge_trust.marker_matches(f"x {marker}", PRODUCT, MASTER)
    assert not merge_trust.marker_matches(marker, "other", MASTER)
    assert not merge_trust.marker_matches(marker, PRODUCT, GREEN)
    assert not merge_trust.marker_matches("", PRODUCT, MASTER)


@pytest.mark.parametrize("product", ["", "Bad", "a b", "a--b", "-a", "a\n", *NASTY])
def test_marker_rejects_a_non_slug_product(product: str) -> None:
    with pytest.raises(ValueError, match="slug"):
        merge_trust.master_red_marker(product, MASTER)
    assert not merge_trust.marker_matches(
        f"<!-- agentic-master-red: {product} {MASTER} -->", product, MASTER
    )


def test_marker_rejects_a_bad_sha() -> None:
    for sha in ("b" * 7, "B" * 40, MASTER + "\n"):
        with pytest.raises(ValueError, match="40-hex"):
            merge_trust.master_red_marker(PRODUCT, sha)
        assert not merge_trust.marker_matches("x", PRODUCT, sha)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (f"text\r\n\r\n{_MARKER}\r\n", True),
        (f"text\n{_MARKER}\n\n   \n\t\n", True),
        (f"{_MARKER}\r\n   \r\n", True),
        (f"{_MARKER}\nother text", False),
        (f"before\n{_MARKER}\nafter\n", False),
        (f"{_MARKER} ", False),
        (f"{_MARKER}  \nmore", False),
        ("", False),
        ("  \n\r\n", False),
    ],
)
def test_marker_matches_decides_on_the_last_non_empty_line(body: str, expected: bool) -> None:
    assert merge_trust.marker_matches(body, PRODUCT, MASTER) is expected


def test_marker_matches_refuses_a_non_slug_product_and_a_short_sha() -> None:
    forged = f"<!-- agentic-master-red: Bad {MASTER} -->"
    assert not merge_trust.marker_matches(forged, "Bad", MASTER)
    short = f"<!-- agentic-master-red: {PRODUCT} {MASTER[:7]} -->"
    assert not merge_trust.marker_matches(short, PRODUCT, MASTER[:7])


def test_fix_issue_body_is_fixed_phrases_shas_and_integers() -> None:
    built = _ledger([C2, C1], [_entry(C1, 7, 8, trusted=True)])
    body = merge_trust.fix_issue_body(built, _health("red"), PRODUCT)
    assert body == "\n".join(
        [
            f"Master is red at {MASTER}.",
            f"Last green master: {GREEN}.",
            "Merges relying on trust since then: 1.",
            "",
            "Merges since the last green, oldest first:",
            f"- {C1} issue #7 PR #8 (trusted)",
            f"- {C2} (manual)",
            "",
            f"<!-- agentic-master-red: {PRODUCT} {MASTER} -->",
        ]
    )
    assert merge_trust.marker_matches(body, PRODUCT, MASTER)


def test_fix_issue_body_of_an_empty_ledger_and_a_checked_merge() -> None:
    body = merge_trust.fix_issue_body(_ledger([], []), _health("red"), PRODUCT)
    assert body is not None and "- none" in body
    checked = merge_trust.fix_issue_body(_ledger([C1], [_entry(C1)]), _health("red"), PRODUCT)
    assert checked is not None and f"- {C1} issue #10 PR #20 (checked)" in checked


def test_fix_issue_body_labels_an_ambiguous_untrusted_commit_manual_without_a_number() -> None:
    # Known limit (review observation): `Culprit` does not tell an ambiguous commit from an
    # unmatched one, so both read "manual" and neither carries an issue or PR number.
    built = _ledger([C1], [_entry(C1, 1, 2), _entry(C1[:9], 3, 4)])
    body = merge_trust.fix_issue_body(built, _health("red"), PRODUCT)
    assert body is not None and f"- {C1} (manual)" in body
    assert "#1" not in body and "#3" not in body


def test_fix_issue_body_refuses_a_health_that_is_not_red() -> None:
    assert merge_trust.fix_issue_body(_ledger([], []), _health("green"), PRODUCT) is None
    assert merge_trust.fix_issue_body(_ledger([], []), _health("pending"), PRODUCT) is None


@pytest.mark.parametrize("product", ["", "Bad", *NASTY])
def test_fix_issue_body_refuses_a_non_slug_product(product: str) -> None:
    assert merge_trust.fix_issue_body(_ledger([], []), _health("red"), product) is None


def test_fix_issue_body_refuses_unvalidated_shas_and_numbers() -> None:
    red = _health("red")
    bad_green = merge_trust.Ledger("x{{y", (), 0)
    assert merge_trust.fix_issue_body(bad_green, red, PRODUCT) is None
    bad_sha = merge_trust.Ledger(GREEN, (merge_trust.Culprit("@someone", None, None, False),), 0)
    assert merge_trust.fix_issue_body(bad_sha, red, PRODUCT) is None
    hostile: Any = "{{1}}"
    text_issue = merge_trust.Culprit(C1, hostile, None, False)
    bad_issue = merge_trust.Ledger(GREEN, (text_issue,), 0)
    assert merge_trust.fix_issue_body(bad_issue, red, PRODUCT) is None
    bad_red = merge_trust.MasterHealth(GREEN, NOW, "red", "http://evil.example/x")
    assert merge_trust.fix_issue_body(_ledger([], []), bad_red, PRODUCT) is None


def test_no_third_party_text_reaches_the_body_or_the_line() -> None:
    # Every slot a hostile string could occupy: the entry commit, the parser's extra fields.
    entries = [_entry(text) for text in NASTY]
    built = _ledger([C1], entries)
    body = merge_trust.fix_issue_body(built, _health("red"), PRODUCT)
    assert body is not None
    for text in NASTY:
        assert text not in body
        assert merge_trust.parse_master_health(_health_raw(extra=text)) is None
        assert merge_trust.parse_trust_record(_record_raw(subject=text)) is None
        assert merge_trust.parse_trust_record(_record_raw(head=text)) is None
        assert merge_trust.parse_master_health(_health_raw(last_green=text)) is None
    line = merge_trust.relied_on_line(_trust_record())
    assert line == f"CI relied on: green master {GREEN}, master {MASTER}, head {HEAD}."


def test_relied_on_line_only_for_a_record_that_relied() -> None:
    for mode in ("affected", "full"):
        assert merge_trust.relied_on_line(_trust_record(mode)) is None
    hostile = merge_trust.TrustRecord(
        "trust", "trust", "disjoint", True, "open", "{{x}}", MASTER, HEAD, NOW
    )
    assert merge_trust.relied_on_line(hostile) is None


# ---------------------------------------------------------------------------------------------
# Import order: `rules` may import this module later, so this module never imports it at module
# level.

RULES = "agentic.core.process.domain.rules"
MERGE_TRUST = "agentic.core.process.domain.merge_trust"


def _run(code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)


@pytest.mark.parametrize("order", [(RULES, MERGE_TRUST), (MERGE_TRUST, RULES)])
def test_either_import_order_works(order: tuple[str, str]) -> None:
    result = _run(f"import {order[0]}\nimport {order[1]}")
    assert result.returncode == 0, result.stderr


def test_rules_is_loaded_only_when_a_function_needs_it() -> None:
    code = (
        f"import sys, {MERGE_TRUST} as m\n"
        f"assert {RULES!r} not in sys.modules\n"
        f"assert m.ledger([], [], {GREEN!r}) is not None\n"
        f"assert {RULES!r} in sys.modules\n"
    )
    result = _run(code)
    assert result.returncode == 0, result.stderr


def _module_level_rules_imports(source: str) -> list[str]:
    """Every import of `rules` that runs at import time: anywhere outside a function body,
    including inside module-level `if`, `try`, `with` and class blocks."""
    found: list[str] = []

    def visit(node: ast.AST) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            return
        if isinstance(node, ast.Import | ast.ImportFrom):
            names = [alias.name for alias in node.names]
            if isinstance(node, ast.ImportFrom):
                names.append(node.module or "")
            if any("rules" in name.split(".") for name in names):
                found.append(ast.unparse(node))
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(ast.parse(source))
    return found


@pytest.mark.parametrize(
    "source",
    [
        "import agentic.core.process.domain.rules",
        "from agentic.core.process.domain import rules",
        "from agentic.core.process.domain.rules import same_commit",
        "from . import rules",
        "if TYPE_CHECKING:\n    from agentic.core.process.domain import rules",
        "try:\n    import agentic.core.process.domain.rules\nexcept ImportError:\n    pass",
        "class K:\n    from agentic.core.process.domain.rules import same_commit",
    ],
)
def test_the_rules_import_guard_rejects_a_module_level_import(source: str) -> None:
    assert _module_level_rules_imports(source)


@pytest.mark.parametrize(
    "source",
    [
        "def f():\n    from agentic.core.process.domain import rules\n    return rules",
        "async def f():\n    import agentic.core.process.domain.rules",
        "from agentic.core.process.domain import docs, instant",
    ],
)
def test_the_rules_import_guard_accepts_a_function_body_import(source: str) -> None:
    assert not _module_level_rules_imports(source)


def test_the_module_never_imports_rules_at_module_level() -> None:
    assert _module_level_rules_imports(Path(merge_trust.__file__).read_text()) == []


# ---------------------------------------------------------------------------------------------
# `fix_issue_body` without a ledger, `master_red_open`, `ledger_entries`.

OTHER_SHA = "d" * 40


def test_fix_issue_body_without_a_ledger_says_unread_and_ends_with_the_marker() -> None:
    body = merge_trust.fix_issue_body(None, _health("red"), PRODUCT)
    assert body == "\n".join(
        [
            f"Master is red at {MASTER}.",
            f"Last green master: {GREEN}.",
            "",
            "Merges since the last green: unread.",
            "",
            f"<!-- agentic-master-red: {PRODUCT} {MASTER} -->",
        ]
    )
    assert merge_trust.master_red_open(body, PRODUCT)
    assert merge_trust.marker_matches(body, PRODUCT, MASTER)


@pytest.mark.parametrize("green", [None, "a" * 7, "A" * 40, "x\n" + _MARKER])
def test_fix_issue_body_without_a_ledger_reads_unknown_for_an_unknown_green(
    green: str | None,
) -> None:
    health = merge_trust.MasterHealth(green, NOW, "red", MASTER)
    body = merge_trust.fix_issue_body(None, health, PRODUCT)
    assert body is not None
    assert "Last green master: unknown." in body.split("\n")
    assert [line for line in body.split("\n") if "agentic-master-red:" in line] == [_MARKER]


def test_fix_issue_body_without_a_ledger_still_refuses_what_it_refused_before() -> None:
    assert merge_trust.fix_issue_body(None, _health("green"), PRODUCT) is None
    assert merge_trust.fix_issue_body(None, _health("red"), "Bad") is None
    bad_red = merge_trust.MasterHealth(GREEN, NOW, "red", "http://evil.example/x")
    assert merge_trust.fix_issue_body(None, bad_red, PRODUCT) is None


def test_fix_issue_body_with_a_ledger_takes_the_green_from_the_ledger() -> None:
    built = _ledger([C2, C1], [_entry(C1, 7, 8)], last_green=OTHER_SHA)
    body = merge_trust.fix_issue_body(built, _health("red"), PRODUCT)
    assert body == "\n".join(
        [
            f"Master is red at {MASTER}.",
            f"Last green master: {OTHER_SHA}.",
            "Merges relying on trust since then: 0.",
            "",
            "Merges since the last green, oldest first:",
            f"- {C1} issue #7 PR #8 (checked)",
            f"- {C2} (manual)",
            "",
            _MARKER,
        ]
    )


def test_master_red_open_matches_any_sha_of_the_same_product() -> None:
    body = f"text\n\n<!-- agentic-master-red: {PRODUCT} {OTHER_SHA} -->\r\n\n"
    assert merge_trust.master_red_open(body, PRODUCT)
    assert merge_trust.master_red_open(_MARKER, PRODUCT)


def test_master_red_open_refuses_what_is_not_this_products_last_line() -> None:
    assert not merge_trust.master_red_open(_MARKER, "other")
    assert not merge_trust.master_red_open(_MARKER, "Bad")
    assert not merge_trust.master_red_open(f"{_MARKER}\nmore", PRODUCT)
    assert not merge_trust.master_red_open(f"x {_MARKER}", PRODUCT)
    assert not merge_trust.master_red_open(f"{_MARKER} ", PRODUCT)
    assert not merge_trust.master_red_open("", PRODUCT)
    for sha in ("b" * 7, "B" * 40, "b" * 41):
        assert not merge_trust.master_red_open(
            f"<!-- agentic-master-red: {PRODUCT} {sha} -->", PRODUCT
        )


def test_the_marker_text_has_one_writer() -> None:
    source = Path(merge_trust.__file__).read_text()
    assert source.count("agentic-master-red:") == 1


def _document(**fields: object) -> Mapping[str, object]:
    return {"merge_commit": C1, **fields}


def test_ledger_entries_over_mixed_documents() -> None:
    record = _record_raw()
    documents: list[tuple[int, Mapping[str, object]]] = [
        (1, _document(pull_request="https://github.com/o/r/pull/12", merge_trust=record)),
        (2, _document(merge_commit="abc1234")),
        (3, _document(merge_commit="ABC1234")),
        (4, _document(merge_commit="")),
        (5, _document(merge_commit=None)),
        (6, _document(merge_commit=12)),
        (7, _document(merge_commit="zz")),
        (8, {}),
        (0, _document()),
        (-1, _document()),
        (True, _document()),
        (9, _document(merge_trust={"mode": "trust"})),
    ]
    entries = merge_trust.ledger_entries(documents)
    assert [entry.issue for entry in entries] == [1, 2, 9]
    assert entries[0] == merge_trust.LedgerEntry(1, 12, C1, merge_trust.parse_trust_record(record))
    assert entries[1] == merge_trust.LedgerEntry(2, None, "abc1234", None)
    assert entries[2] == merge_trust.LedgerEntry(9, None, C1, None)


@pytest.mark.parametrize(
    "value",
    [
        "x/pull/7",
        "https://github.com/o/r/pull/7\n",
        "https://github.com/o/r/pull/٣",
        "https://github.com/o/r/pull/0",
        "https://github.com/o/r/pull/07",
        "https://github.com/o/r/pull/7/files",
        42,
        None,
    ],
)
def test_ledger_entries_reads_no_pull_request_from_a_bad_value(value: object) -> None:
    (entry,) = merge_trust.ledger_entries([(1, _document(pull_request=value))])
    assert entry.pr is None


def test_ledger_entries_reads_the_pull_request_number() -> None:
    document = _document(pull_request="https://github.com/o/r/pull/12")
    assert merge_trust.ledger_entries([(1, document)])[0].pr == 12


def test_ledger_of_three_commits_and_one_document_has_one_checked_and_two_manual() -> None:
    entries = merge_trust.ledger_entries(
        [
            (5, _document(merge_commit=C2, pull_request="https://github.com/o/r/pull/6")),
            (6, {"title": "no merge yet"}),
        ]
    )
    built = _ledger([C3, C2, C1], list(entries))
    assert built.culprits == (
        merge_trust.Culprit(C1, None, None, False),
        merge_trust.Culprit(C2, 5, 6, False),
        merge_trust.Culprit(C3, None, None, False),
    )
    body = merge_trust.fix_issue_body(built, _health("red"), PRODUCT)
    assert body is not None
    assert [line.rsplit("(", 1)[-1] for line in body.split("\n") if line.startswith("- ")] == [
        "manual)",
        "checked)",
        "manual)",
    ]


# --- flake_covered (GH-1344): one row per rule of the cover -------------------------------------

_STEP = "Run tests"
_FORMS = {"tests": RerunForm("pytest --lf", r"(?m)^FAILED (\S[^\n]*?)(?= - |$)")}
_LINK = "https://github.com/o/r/actions/runs/1/job/2"


def _red(conclusion: str = "FAILURE", name: str = "check", link: str = _LINK) -> CiCheck:
    return CiCheck(name, "COMPLETED", conclusion, link)


def _log(
    text: str | None = None,
    *,
    ids: tuple[str, ...] = ("t::a",),
    steps: tuple[str, ...] = (_STEP,),
    name: str = "check",
    link: str = _LINK,
    cause: JobLogCause = "read",
    truncated: int = 0,
) -> JobLog:
    if text is None:
        lines = [f"{name}\t{step}\t2026-12-02T18:00:00Z start" for step in steps]
        lines += [f"{name}\t{steps[0]}\t2026-12-02T18:00:01Z FAILED {i} - boom" for i in ids]
        text = "\n".join(lines)
    return JobLog(name, link, text, len(text), cause, truncated)


_BLOCKS = {"check": {"tests": ["t::a", "t::z"]}}


def _covered(**over: Any) -> bool:
    args: dict[str, Any] = {
        "red": (_red(),),
        "logs": [_log()],
        "blocks": _BLOCKS,
        "forms": _FORMS,
    }
    args.update(over)
    return merge_trust.flake_covered(**args)


def test_a_red_whose_ids_are_all_in_its_jobs_flake_block_is_covered() -> None:
    assert _covered() is True


@pytest.mark.parametrize(
    ("what", "over"),
    [
        ("no red run", {"red": ()}),
        ("no log of the job", {"logs": []}),
        ("a second log of the job", {"logs": [_log(), _log()]}),
        ("a log of another job", {"logs": [_log(name="other", link="x")]}),
        ("a log that was not read", {"logs": [_log(cause="timed_out")]}),
        ("a truncated log", {"logs": [_log(truncated=1)]}),
        ("a timed out job", {"red": (_red("TIMED_OUT"),)}),
        ("a cancelled job", {"red": (_red("CANCELLED"),)}),
        ("two failed steps", {"logs": [_log(steps=(_STEP, "Other"))]}),
        ("no step column", {"logs": [_log("FAILED t::a - boom")]}),
        (
            "an ERROR id line",
            {"logs": [_log(_log().text + "\n=== short test summary info ===\nERROR t::e\n")]},
        ),
        ("no id at all", {"logs": [_log(ids=())]}),
        ("an id outside the block", {"logs": [_log(ids=("t::a", "t::other"))]}),
        ("no block for the job", {"blocks": {}}),
        ("a block of another job", {"blocks": {"other": {"tests": ["t::a"]}}}),
        ("a block naming no check with a form", {"blocks": {"check": {"e2e": ["t::a"]}}}),
        ("no form", {"forms": {}}),
        (
            "ids at the cap (maybe more)",
            {
                "logs": [_log(ids=tuple(f"t::{n}" for n in range(FAILED_IDS_MAX)))],
                "blocks": {"check": {"tests": [f"t::{n}" for n in range(FAILED_IDS_MAX)]}},
            },
        ),
        ("one red run without log among two", {"red": (_red(), _red(name="e2e", link="y"))}),
    ],
)
def test_flake_covered_refuses(what: str, over: dict[str, object]) -> None:
    assert _covered(**over) is False, what


def test_a_log_longer_than_the_tail_is_not_covered() -> None:
    pad = "x" * (FAILED_IDS_TAIL_BYTES + 1)
    assert (
        _covered(logs=[_log(_log().text + "\n" + f"check\t{_STEP}\t2026-12-02T18:00:02Z {pad}")])
        is False
    )


def test_every_red_run_must_be_covered() -> None:
    other = _red(name="e2e", link="https://github.com/o/r/actions/runs/1/job/3")
    logs = [_log(), _log(name="e2e", link=other.link)]
    blocks = {**_BLOCKS, "e2e": {"tests": ["t::a"]}}
    assert _covered(red=(_red(), other), logs=logs, blocks=blocks) is True
    assert _covered(red=(_red(), other), logs=logs, blocks=_BLOCKS) is False


def test_the_ids_of_every_check_the_block_names_are_read() -> None:
    forms = {**_FORMS, "e2e": RerunForm("e2e", r"(?m)^FAILED (\S[^\n]*?)(?= - |$)")}
    blocks = {"check": {"tests": ["t::a"], "e2e": ["t::b"]}}
    logs = [_log(ids=("t::a", "t::b"))]
    assert _covered(forms=forms, blocks=blocks, logs=logs) is True
    assert _covered(forms=forms, blocks={"check": {"tests": ["t::a"]}}, logs=logs) is False


def test_cover_in_force_lasts_master_red_cover_seconds() -> None:
    at = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    s = merge_trust.MASTER_RED_COVER_S
    assert s == 3600
    assert merge_trust.cover_in_force(at, at) is True
    assert merge_trust.cover_in_force(at, at + timedelta(seconds=s - 1)) is True
    assert merge_trust.cover_in_force(at, at + timedelta(seconds=s)) is False
    assert (
        merge_trust.cover_in_force(at, at - timedelta(seconds=1)) is False
    )  # a clock that went back


# --- merge_record, effective_mode, unclosed_trust ---------------------------------------------

_TRUST_V = delta_verdict(
    pr_paths=["src/a.py"],
    gain_paths=["src/b.py"],
    green_master="g",
    current_master="c",
    is_ancestor=True,
    stacked=False,
    declared=True,
    fallback_globs=[],
    docs_paths=[],
    setup_commands=[],
)
_OPEN: tuple[bool, TrustCause] = (True, "open")


def _record(**overrides: Any) -> merge_trust.TrustRecord:
    arguments: dict[str, Any] = {
        "verdict": _TRUST_V,
        "opened": _OPEN,
        "skipped": True,
        "green_master": GREEN,
        "master": MASTER,
        "head": HEAD,
        "at": NOW,
    }
    arguments.update(overrides)
    return merge_trust.merge_record(**arguments)


def test_merge_record_skipped_trust_gives_mode_trust() -> None:
    record = _record()
    assert (record.mode, record.verdict, record.cause) == ("trust", "trust", "disjoint")
    assert (record.open, record.open_cause) == (True, "open")
    assert (record.green_master, record.master, record.head, record.at) == (
        GREEN,
        MASTER,
        HEAD,
        NOW,
    )
    assert record.relied is True


def test_merge_record_not_skipped_is_full_and_copies_verdict_and_cause() -> None:
    overlap = _verdict(gain_paths=["src/a.py"])
    record = _record(verdict=overlap, opened=(False, "stale"), skipped=False)
    assert (record.mode, record.verdict, record.cause) == ("full", "affected", "overlap")
    assert (record.open, record.open_cause) == (False, "stale")
    assert _record(skipped=False).mode == "full"


def test_merge_record_without_opened_has_open_false_and_no_cause() -> None:
    record = _record(opened=None, skipped=False)
    assert (record.open, record.open_cause) == (False, None)


@pytest.mark.parametrize(
    "overrides",
    [
        {"verdict": _verdict(gain_paths=["src/a.py"])},
        {"opened": (False, "stale")},
        {"opened": None},
    ],
)
def test_merge_record_skipped_without_a_trust_verdict_and_open_raises(
    overrides: dict[str, Any],
) -> None:
    with pytest.raises(ValueError):
        _record(**overrides)


@pytest.mark.parametrize("field", ["green_master", "master", "head"])
@pytest.mark.parametrize("bad", ["", "a" * 39, "A" * 40, "g" * 40, "a" * 41])
def test_merge_record_rejects_a_bad_sha(field: str, bad: str) -> None:
    with pytest.raises(ValueError):
        _record(skipped=False, **{field: bad})


def test_merge_record_goes_through_the_only_writer_and_reader() -> None:
    record = _record()
    assert merge_trust.parse_trust_record(merge_trust.trust_mapping(record)) == record


@pytest.mark.parametrize(
    ("cause_overrides", "opened", "expected"),
    [
        ({}, _OPEN, "trust"),
        ({}, (False, "stale"), "full"),
        ({}, (False, "red"), "full"),
        ({}, None, "full"),
        ({"gain_paths": ["src/a.py"]}, _OPEN, "full"),
        ({"stacked": True}, _OPEN, "full"),
    ],
)
def test_effective_mode_truth_table(
    cause_overrides: dict[str, Any], opened: tuple[bool, TrustCause] | None, expected: str
) -> None:
    assert merge_trust.effective_mode(_verdict(**cause_overrides), opened) == expected


def _doc(**overrides: object) -> dict[str, object]:
    doc: dict[str, object] = {
        "merge_trust": _record_raw(),
        "auto_merged_at": "2026-11-28T12:00:00+00:00",
        "auto_merge_head": HEAD,
    }
    doc.update(overrides)
    return doc


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({}, "held"),
        ({"auto_merged_at": None}, "read"),
        ({"auto_merged_at": ""}, "read"),
        ({"auto_merged_at": None, "auto_merge_head": ""}, "read"),
        ({"auto_merged_at": None, "auto_merge_head": None}, "read"),
        ({"auto_merged_at": "", "auto_merge_head": ""}, "read"),
        (
            {
                "merge_trust": _record_raw(mode="full", verdict="full", cause="stacked"),
                "auto_merged_at": None,
                "auto_merge_head": "",
            },
            None,
        ),
        ({"merge_commit": HEAD}, None),
        ({"merge_commit": ""}, "held"),
        ({"merge_commit": 7}, "held"),
        ({"merge_trust": _record_raw(mode="full", verdict="full", cause="stacked")}, None),
        ({"merge_trust": {"mode": "trust"}}, None),
        ({"merge_trust": None}, None),
    ],
)
def test_unclosed_trust(overrides: dict[str, object], expected: str | None) -> None:
    assert merge_trust.unclosed_trust(_doc(**overrides)) == expected
