"""GH-375, ADR-0073: the board mirror's pure core. `card` maps the facts the poller reads to
the stage a Project card shows; `fingerprint`, `due`, `writes` and `retry_due` decide what is
sent and when."""

import itertools
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta, timezone
from typing import get_args

import pytest

from agentic.core.process.domain import board, rules
from agentic.core.process.domain.board import Card, IssueFacts
from agentic.core.process.domain.task import Status

TE_NECESITA, EN_CURSO, PROXIMO, EN_PAUSA, HECHO = get_args(board.Etapa)

AGENTIC = frozenset({"agentic"})
TODAY = date(2026, 11, 27)


def _facts(**kwargs) -> IssueFacts:
    base = {
        "number": 7,
        "closed": False,
        "closed_at": None,
        "labels": AGENTIC,
        "live": False,
        "blocker": None,
        "document": None,
        "today": TODAY,
        "resumes_itself": False,
    }
    return IssueFacts(**{**base, **kwargs})


def _doc(status, **extra) -> dict:
    return {"status": status, **extra}


def _got(**kwargs) -> tuple[str | None, str | None]:
    got = board.card(_facts(**kwargs))
    return got.etapa, got.motivo


BLOCKED = rules.BlockerReport(
    open=(12,), unknown=(5,), closed_unresolved=((9, "no_merge_recorded"),)
)
NEEDS_HUMAN = AGENTIC | {"needs-human"}
WAITING = _doc("waiting_on_human", escalated="needs a decision\nsecond line")

# -- the request's table, one row each ---------------------------------------------------

ROWS = [
    ({"live": True}, (EN_CURSO, board.RUNNING)),
    ({"document": _doc("ready_for_review")}, (EN_CURSO, board.IN_PR)),
    (
        {"document": WAITING},
        (TE_NECESITA, f"{board.WAITING_ANSWER}: needs a decision"),
    ),
    ({"document": WAITING, "resumes_itself": True}, (TE_NECESITA, board.RETAKES_ITSELF)),
    ({"document": _doc("waiting_on_human")}, (TE_NECESITA, board.NEEDS_ATTENTION)),
    ({"labels": NEEDS_HUMAN}, (TE_NECESITA, board.NEEDS_ATTENTION)),
    (
        {"labels": NEEDS_HUMAN, "document": _doc("developing", escalated="stuck\nmore")},
        (TE_NECESITA, f"{board.WAITING_ANSWER}: stuck"),
    ),
    (
        {"labels": NEEDS_HUMAN, "resumes_itself": True},
        (TE_NECESITA, board.RETAKES_ITSELF),
    ),
    ({"labels": AGENTIC | {"ready-for-human"}}, (TE_NECESITA, board.READY_FOR_REVIEW)),
    ({"document": _doc("discarded")}, (TE_NECESITA, board.DISCARDED)),
    ({"document": _doc("tracker_only")}, (TE_NECESITA, board.TRACKER_ONLY)),
    ({"document": _doc("from-the-future")}, (TE_NECESITA, board.UNKNOWN_STATUS)),
    ({"document": _doc("evaluated")}, (TE_NECESITA, board.UNKNOWN_STATUS)),
    ({"document": _doc("developing")}, (TE_NECESITA, board.NO_LIVE_PROCESS)),
    ({"blocker": BLOCKED}, (PROXIMO, f"{board.BLOCKER_PREFIX}#5, #9, #12")),
    (
        {"document": _doc("definition_ready"), "blocker": rules.BlockerReport(open=(12,))},
        (PROXIMO, f"{board.BLOCKER_PREFIX}#12"),
    ),
    ({}, (PROXIMO, board.WAITING_PLACE)),
    ({"blocker": rules.BlockerReport()}, (PROXIMO, board.WAITING_PLACE)),
    ({"labels": AGENTIC | {"agentic-hold"}}, (EN_PAUSA, board.HELD)),
    ({"labels": AGENTIC | {"needs-triage"}}, (EN_PAUSA, board.NEEDS_TRIAGE)),
    ({"labels": frozenset()}, (EN_PAUSA, board.OUTSIDE)),
    ({"closed": True, "closed_at": TODAY - timedelta(days=7)}, (HECHO, None)),
    ({"closed": True}, (HECHO, None)),
    ({"closed": True, "closed_at": TODAY - timedelta(days=8)}, (None, None)),
    ({"document": _doc("split")}, (None, None)),
]


@pytest.mark.parametrize(("kwargs", "expected"), ROWS)
def test_each_row_of_the_table_has_the_facts_that_put_a_card_there(kwargs, expected):
    assert _got(**kwargs) == expected


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        # cleared > Hecho
        ({"closed": True, "closed_at": TODAY, "document": _doc("split")}, (None, None)),
        # Hecho outranks live
        ({"closed": True, "live": True, "labels": NEEDS_HUMAN}, (HECHO, None)),
        # live outranks needs-human
        ({"live": True, "labels": NEEDS_HUMAN}, (EN_CURSO, board.RUNNING)),
        ({"document": _doc("ready_for_review"), "labels": NEEDS_HUMAN}, (EN_CURSO, board.IN_PR)),
        # needs-human outranks paused
        ({"labels": NEEDS_HUMAN | {"agentic-hold"}}, (TE_NECESITA, board.NEEDS_ATTENTION)),
        ({"document": _doc("discarded"), "labels": frozenset()}, (TE_NECESITA, board.DISCARDED)),
        # paused outranks queued
        ({"labels": AGENTIC | {"agentic-hold"}, "blocker": BLOCKED}, (EN_PAUSA, board.HELD)),
        ({"labels": frozenset(), "blocker": BLOCKED}, (EN_PAUSA, board.OUTSIDE)),
    ],
)
def test_the_precedence_is_cleared_hecho_en_curso_te_necesita_en_pausa_proximo(kwargs, expected):
    assert _got(**kwargs) == expected


def test_a_closed_issue_is_hecho_with_its_close_day_as_fin():
    got = board.card(_facts(closed=True, closed_at=date(2026, 11, 20)))
    assert (got.etapa, got.finished) == (HECHO, date(2026, 11, 20))


def test_the_reason_is_cut_to_200_characters_and_one_line():
    got = board.card(_facts(document=_doc("waiting_on_human", escalated="\n" + "x" * 500)))
    assert got.motivo == f"{board.WAITING_ANSWER}: " + "x" * 200


@pytest.mark.parametrize(
    "issue",
    [{}, {"closed": True, "closed_at": date(2026, 11, 20)}, {"labels": NEEDS_HUMAN}],
    ids=["open", "closed", "needs-human"],
)
def test_a_rerooted_task_has_no_card_whatever_the_issue_says(issue):
    assert board.card(_facts(document=_doc("rerooted"), **issue)).etapa is None


def test_every_status_is_handled_by_the_tables_or_by_name():
    named = {"waiting_on_human", "ready_for_review", "split", "rerooted"}
    assert set(get_args(Status)) == named | board._IN_FLIGHT | set(board._ENDS)


def test_the_hecho_day_is_the_last_one_inclusive_and_expiry_has_one_comparison():
    until = board.hecho_until(date(2026, 11, 20))
    assert until == date(2026, 11, 27)
    assert not board.hecho_expired(until, until)
    assert board.hecho_expired(until, until + timedelta(days=1))


def test_last_hecho_day_is_set_only_on_a_hecho_card_with_a_close_day():
    closed = date(2026, 11, 20)
    assert board.last_hecho_day(board.card(_facts(closed=True, closed_at=closed))) == date(
        2026, 11, 27
    )
    assert board.last_hecho_day(board.card(_facts(closed=True, closed_at=None))) is None
    assert board.last_hecho_day(board.card(_facts())) is None
    assert (
        board.last_hecho_day(board.card(_facts(closed=True, closed_at=date(2026, 11, 1)))) is None
    )


def test_the_motivo_fallbacks_are_non_empty_and_cover_every_etapa_but_hecho():
    assert set(board.FALLBACK_MOTIVO) == set(get_args(board.Etapa)) - {HECHO}
    assert all(board.FALLBACK_MOTIVO.values())


# -- one Etapa and a Motivo on every card that is not Hecho ---------------------------------


def test_every_combination_of_facts_gives_an_etapa_or_none_and_a_motivo_unless_hecho():
    labels = [
        AGENTIC,
        frozenset(),
        NEEDS_HUMAN,
        AGENTIC | {"ready-for-human"},
        AGENTIC | {"agentic-hold"},
        AGENTIC | {"needs-triage"},
    ]
    reports = [None, rules.BlockerReport(), rules.BlockerReport(open=(3,))]
    documents = [
        None,
        _doc("from-the-future"),
        *(_doc(s, escalated="why") for s in get_args(Status)),
    ]
    closings = [
        (False, None),
        (True, None),
        (True, TODAY - timedelta(days=7)),
        (True, TODAY - timedelta(days=8)),
    ]
    count = 0
    for (closed, closed_at), live, label, report, document, resumes in itertools.product(
        closings, [False, True], labels, reports, documents, [False, True]
    ):
        facts = _facts(
            closed=closed,
            closed_at=closed_at,
            live=live,
            labels=label,
            blocker=report,
            document=document,
            resumes_itself=resumes,
        )
        got = board.card(facts)
        marked = board.card(replace(facts, labels=label | {"mvp"}))
        if got.etapa is None:
            expected = None
        elif got.etapa == HECHO:
            expected = "MVP"
        else:
            expected = f"MVP · {got.motivo}"
        assert marked == replace(got, motivo=expected)
        assert got.etapa in (*get_args(board.Etapa), None)
        if got.etapa not in (HECHO, None):
            assert got.motivo
        else:
            assert got.motivo is None
        if closed and got.etapa is not None:
            assert got.etapa == HECHO
        count += 1
    assert count == 4 * 2 * len(labels) * len(reports) * len(documents) * 2


def test_identical_facts_give_an_identical_card_and_fingerprint():
    facts = _facts(document=_doc("developing", cost_usd=1.0), blocker=BLOCKED)
    first, again = board.card(facts), board.card(facts)
    assert first == again and board.fingerprint(first) == board.fingerprint(again)


# -- the MVP mark (GH-1505) ----------------------------------------------------------------

MVP = AGENTIC | {"mvp"}


def test_a_hecho_card_of_the_mvp_part_says_mvp_and_no_other_hecho_card_has_a_motivo():
    closed = {"closed": True, "closed_at": TODAY}
    assert _got(labels=MVP, **closed) == (HECHO, "MVP")
    assert _got(**closed) == (HECHO, None)


def test_a_proximo_card_of_the_mvp_part_prefixes_its_motivo():
    assert _got(labels=MVP) == (PROXIMO, f"MVP · {board.WAITING_PLACE}")


# fingerprints taken with the code from before the mark: an unlabelled card must not change
@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"closed": True, "closed_at": date(2026, 11, 25)}, "d5d25ba31cac4fba"),
        ({"blocker": rules.BlockerReport(open=(12,))}, "f5680d32b6376e4c"),
    ],
    ids=["hecho", "proximo"],
)
def test_an_unlabelled_card_keeps_the_fingerprint_it_had_before_the_mark(kwargs, expected):
    runs = [{"started_at": "2026-11-20T10:00:00Z"}]
    document = _doc("definition_ready", cost_usd=1.5, runs=runs)
    assert board.fingerprint(board.card(_facts(document=document, **kwargs))) == expected


# -- cost, start, finish -----------------------------------------------------------------


def test_cost_is_the_task_spend_rounded_to_cents_and_carried_cost_counts():
    document = _doc("developing", cost_usd=1.234, landing_cost_carried=2.0)
    got = board.card(_facts(document=document)).cost_usd
    assert got == round(rules.task_spent(document), 2) == 3.23


def test_cost_is_none_without_a_document():
    assert board.card(_facts()).cost_usd is None


def test_inicio_is_the_earliest_run_start_as_a_utc_date():
    runs = [
        {"started_at": "2026-10-21T10:30:00.000-03:00"},
        {"started_at": "2026-10-20T10:00:00Z"},
        {"role": "no start"},
        {"started_at": "garbage"},
    ]
    assert board.card(_facts(document=_doc("developing", runs=runs))).started == date(2026, 10, 20)


def test_inicio_converts_to_utc_before_taking_the_day():
    runs = [{"started_at": "2026-10-21T23:30:00-03:00"}]
    assert board.card(_facts(document=_doc("developing", runs=runs))).started == date(2026, 10, 22)


def test_inicio_is_none_when_no_run_has_a_start():
    assert board.card(_facts(document=_doc("developing", runs=[]))).started is None


# -- what is sent -------------------------------------------------------------------------


def _card(**kwargs) -> Card:
    base = {
        "number": 7,
        "etapa": PROXIMO,
        "motivo": None,
        "cost_usd": None,
        "started": None,
        "finished": None,
    }
    return Card(**{**base, **kwargs})


def test_the_fingerprint_is_stable_and_changes_with_any_of_the_five_fields():
    base = _card()
    assert board.fingerprint(base) == board.fingerprint(_card())
    changed = [
        _card(etapa=EN_PAUSA),
        _card(motivo="x"),
        _card(cost_usd=0.01),
        _card(started=date(2026, 1, 1)),
        _card(finished=date(2026, 1, 1)),
        _card(etapa=None),
    ]
    assert len({board.fingerprint(c) for c in [base, *changed]}) == 7


def test_due_returns_only_the_cards_that_differ_from_what_was_sent():
    same, different, new = _card(number=1), _card(number=2, etapa=HECHO), _card(number=3)
    sent = {1: board.fingerprint(same), 2: board.fingerprint(_card(number=2))}
    assert board.due([same, different, new], sent) == [different, new]


def test_nothing_is_due_when_everything_was_sent():
    cards = [_card(number=n) for n in range(4)]
    assert board.due(cards, {c.number: board.fingerprint(c) for c in cards}) == []


def test_present_reports_etapa_only_when_there_is_one():
    assert "etapa" in board.present(_card())
    assert "etapa" not in board.present(_card(etapa=None, finished=date(2026, 1, 1)))


def test_a_new_card_sets_only_the_fields_it_has_and_clears_nothing():
    got = board.writes(_card(cost_usd=1.5), None)
    assert [(w.field, w.value) for w in got] == [("etapa", PROXIMO), ("costo", 1.5)]


def test_a_field_that_lost_its_value_is_cleared_only_if_the_last_send_had_one():
    now = _card(etapa=PROXIMO)
    had = board.present(_card(etapa=EN_PAUSA, motivo="x"))
    assert [(w.field, w.value) for w in board.writes(now, had)] == [
        ("etapa", PROXIMO),
        ("motivo", None),
    ]
    assert [w.field for w in board.writes(now, board.present(now))] == ["etapa"]


def test_a_card_with_no_etapa_never_adds_an_item():
    cleared = _card(etapa=None, finished=date(2026, 1, 1), cost_usd=2.0)
    assert board.writes(cleared, None) == []
    assert board.writes(cleared, frozenset({"costo", "fin"})) == []


def test_a_hecho_that_expires_clears_only_etapa_and_what_the_card_no_longer_carries():
    cleared = _card(etapa=None, finished=date(2026, 1, 1), cost_usd=2.0)
    previous = frozenset({"etapa", "motivo", "costo", "fin"})
    assert [(w.field, w.value) for w in board.writes(cleared, previous)] == [
        ("etapa", None),
        ("motivo", None),
    ]


def test_the_system_writes_no_field_outside_the_five():
    assert set(board.FIELDS) == {"etapa", "motivo", "costo", "inicio", "fin"}
    everything = _card(
        motivo="b", cost_usd=1.0, started=date(2026, 1, 1), finished=date(2026, 1, 2)
    )
    assert {w.field for w in board.writes(everything, None)} == set(board.FIELDS)


def test_the_retry_wait_is_fifteen_minutes_after_a_whole_failure():
    now = datetime(2026, 10, 27, 12, 0, tzinfo=UTC)
    assert board.retry_due(None, now)
    assert not board.retry_due(now - timedelta(minutes=14), now)
    assert board.retry_due(now - timedelta(minutes=15), now)
    assert not board.retry_due(now + timedelta(minutes=1), now)


def test_the_document_deliver_leaves_with_one_human_item_needs_you_with_its_motivo():
    from agentic.core.process.domain import tracker_items

    item = {"kind": "human", "question": "Ship the flag?", "recommendation": "Yes"}
    state = {"id": "GH-12", "tracker_items": [item], "status": "ready_for_review"}
    patch = tracker_items.escalate_human(state, "2026-11-13T00:00:00+00:00")
    got = board.card(_facts(document={**state, **patch, "pull_request": "https://x/pull/7"}))
    assert got.etapa == TE_NECESITA
    assert got.motivo == f"{board.WAITING_ANSWER}: the plan leaves 1 decision(s) to the owner"


# -- the remembered Hecho cards that expire ----------------------------------------------


@dataclass(frozen=True)
class _Entry:
    hecho_until: date | None
    unread: int = 0


def test_expiry_due_lists_only_the_expired_oldest_first_then_by_number():
    entries = {
        5: _Entry(TODAY - timedelta(days=1)),
        3: _Entry(TODAY - timedelta(days=1)),
        9: _Entry(TODAY - timedelta(days=4)),
        1: _Entry(TODAY),  # last day: not due yet
        2: _Entry(None),  # not a Hecho card
    }
    assert board.expiry_due(entries, TODAY) == [9, 3, 5]


def test_fifteen_due_entries_are_read_ten_then_the_other_five():
    entries = {n: _Entry(TODAY - timedelta(days=n)) for n in range(1, 16)}
    first = board.expiry_due(entries, TODAY)
    assert first == list(range(15, 5, -1)) and len(first) == board.EXPIRY_READS_MAX
    rest = {n: e for n, e in entries.items() if n not in first}
    assert board.expiry_due(rest, TODAY) == [5, 4, 3, 2, 1]


def test_an_entry_that_failed_to_read_goes_last():
    entries = {1: _Entry(TODAY - timedelta(days=9), unread=1), 2: _Entry(TODAY - timedelta(days=1))}
    assert board.expiry_due(entries, TODAY) == [2, 1]


def test_an_issue_leaves_the_memory_at_three_failed_reads():
    assert [board.dropped(n) for n in (0, 1, 2, 3, 4)] == [False, False, False, True, True]


# -- a stacked child held by its parent (ADR-0103) -------------------------------------------

PAUSED_ROWS = [
    ("parent_escalated", (PROXIMO, f"{board.BLOCKER_PREFIX}#40")),
    ("parent_not_ready", (PROXIMO, f"{board.BLOCKER_PREFIX}#40")),
    ("parent_stopped", (TE_NECESITA, board.STACK_STOPPED.format(40))),
    ("parent_abandoned", (TE_NECESITA, board.STACK_ABANDONED.format(40))),
    ("unreadable", (TE_NECESITA, board.STACK_UNREADABLE)),
]


def _stacked(cause, parent=40, **kwargs):
    return _got(document=_doc("developing"), stack_pause=(cause, parent), **kwargs)


@pytest.mark.parametrize(("cause", "expected"), PAUSED_ROWS)
def test_each_stack_cause_puts_the_child_on_its_row(cause, expected):
    assert _stacked(cause) == expected


def test_the_stack_causes_tested_are_every_cause_but_none():
    from agentic.core.process.domain.stacking import PauseCause

    assert {cause for cause, _ in PAUSED_ROWS} == set(get_args(PauseCause)) - {"none"}


def test_the_motivo_names_the_link_that_caused_the_hold_not_the_direct_parent():
    # the chain is 7 -> 30 -> 40: the culprit is the grandparent #40
    assert _stacked("parent_stopped", 40) == (TE_NECESITA, board.STACK_STOPPED.format(40))
    assert _stacked("parent_escalated", 31) == (PROXIMO, f"{board.BLOCKER_PREFIX}#31")


@pytest.mark.parametrize(
    "cause", ["parent_escalated", "parent_not_ready", "parent_stopped", "parent_abandoned"]
)
def test_a_cause_that_needs_a_number_and_has_none_reads_as_unreadable(cause):
    assert _stacked(cause, None) == (TE_NECESITA, board.STACK_UNREADABLE)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"live": True},
        {"closed": True, "closed_at": TODAY},
        {"labels": NEEDS_HUMAN},
        {"labels": AGENTIC | {"ready-for-human"}},
        {"labels": AGENTIC | {"agentic-hold"}},
        {"labels": AGENTIC | {"needs-triage"}},
        {"labels": frozenset()},
    ],
)
def test_a_live_process_a_label_or_a_closed_issue_beats_a_stack_pause(kwargs):
    for cause, _ in PAUSED_ROWS:
        paused = board.card(_facts(document=_doc("developing"), stack_pause=(cause, 40), **kwargs))
        plain = board.card(_facts(document=_doc("developing"), **kwargs))
        assert paused == plain


@pytest.mark.parametrize("status", get_args(Status))
def test_only_the_in_flight_statuses_show_the_stack_pause(status):
    document = _doc(status, escalated="why")
    paused = board.card(_facts(document=document, stack_pause=("parent_stopped", 40)))
    plain = board.card(_facts(document=document))
    if status in board._IN_FLIGHT:
        assert (paused.etapa, paused.motivo) == (TE_NECESITA, board.STACK_STOPPED.format(40))
    else:
        assert paused == plain


def test_a_child_without_a_document_ignores_the_stack_pause():
    assert _got(stack_pause=("parent_stopped", 40)) == (PROXIMO, board.WAITING_PLACE)


def test_a_stack_pause_beats_the_childs_own_open_blockers():
    got = _stacked("parent_stopped", blocker=rules.BlockerReport(open=(12,)))
    assert got == (TE_NECESITA, board.STACK_STOPPED.format(40))


def test_a_pause_that_ends_leaves_no_residue_on_the_card():
    document = _doc("developing")
    before = board.card(_facts(document=document, blocker=BLOCKED))
    board.card(_facts(document=document, blocker=BLOCKED, stack_pause=("unreadable", None)))
    after = board.card(_facts(document=document, blocker=BLOCKED, stack_pause=None))
    assert after == before


@pytest.mark.parametrize("row", [kwargs for kwargs, _ in ROWS], ids=range(len(ROWS)))
def test_no_stack_pause_gives_every_card_it_had_before(row):
    assert board.card(_facts(**row)) == board.card(_facts(**row, stack_pause=None))


def test_a_delivered_task_with_a_recorded_conflict_shows_the_conflict_motivo():
    delivered = _doc("ready_for_review", runs=[{"cost": 1.5, "started_at": "2026-11-20T10:00:00Z"}])
    plain = board.card(_facts(document=delivered))
    conflicting = board.card(_facts(document=delivered, conflicts_with_master=True))
    assert plain.motivo == board.IN_PR
    assert (conflicting.etapa, conflicting.motivo) == (EN_CURSO, board.CONFLICT_MOTIVO)
    assert board.CONFLICT_MOTIVO == "conflicto con master"
    assert replace(conflicting, motivo=board.IN_PR) == plain
    assert board.fingerprint(conflicting) != board.fingerprint(plain)


def test_a_live_process_beats_the_conflict_motivo():
    document = _doc("ready_for_review")
    got = board.card(_facts(document=document, live=True, conflicts_with_master=True))
    assert (got.etapa, got.motivo) == (EN_CURSO, board.RUNNING)


@pytest.mark.parametrize("row", [kwargs for kwargs, _ in ROWS], ids=range(len(ROWS)))
def test_no_conflict_fact_gives_every_card_it_had_before(row):
    assert board.card(_facts(**row)) == board.card(_facts(**row, conflicts_with_master=False))


@pytest.mark.parametrize("status", [s for s in get_args(Status) if s != "ready_for_review"])
def test_only_a_delivered_task_shows_the_conflict_motivo(status):
    document = _doc(status, escalated="why")
    assert board.card(_facts(document=document, conflicts_with_master=True)) == board.card(
        _facts(document=document)
    )


# -- GH-1455: an account-limit pause with a stated reset ahead is En pausa until it ---------

UNTIL = datetime(2026, 12, 21, 12, 0, tzinfo=timezone(timedelta(hours=-3)))
UNTIL_DOC = _doc("waiting_on_human", escalated="limit")


def test_a_paused_until_card_is_en_pausa_with_the_reset_as_motivo():
    assert _got(paused_until=UNTIL, document=UNTIL_DOC) == (EN_PAUSA, "hasta 21/12 12:00")


def test_the_motivo_is_in_the_offset_the_reset_carries_not_utc():
    assert _got(paused_until=UNTIL.astimezone(UTC), document=UNTIL_DOC) == (
        EN_PAUSA,
        "hasta 21/12 15:00",
    )


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        pytest.param(
            {"labels": NEEDS_HUMAN},
            (TE_NECESITA, f"{board.WAITING_ANSWER}: limit"),
            id="needs-human-keeps-te-necesita",
        ),
        pytest.param({"live": True}, (EN_CURSO, board.RUNNING), id="live-wins"),
        pytest.param(
            {"document": _doc("ready_for_review")}, (EN_CURSO, board.IN_PR), id="in-review-wins"
        ),
        pytest.param({"closed": True, "closed_at": TODAY}, (HECHO, None), id="closed-wins"),
    ],
)
def test_a_paused_until_card_yields_to_the_rows_above_it(kwargs, expected):
    assert _got(**{"paused_until": UNTIL, "document": UNTIL_DOC, **kwargs}) == expected


def test_a_hold_outranks_a_paused_until_because_the_poller_will_not_retake_it():
    held = _got(labels=AGENTIC | {"agentic-hold"}, paused_until=UNTIL, document=UNTIL_DOC)
    assert held == (EN_PAUSA, board.HELD)


def test_a_held_pause_that_needs_the_person_stays_te_necesita():
    labels = NEEDS_HUMAN | {"agentic-hold"}
    assert _got(labels=labels, paused_until=UNTIL, document=UNTIL_DOC) == (
        TE_NECESITA,
        f"{board.WAITING_ANSWER}: limit",
    )


def test_the_fingerprint_does_not_change_with_the_clock_before_the_reset():
    # `paused_until` is computed from `now` upstream, so the same document at two instants
    # before the reset gives the same facts and the same card.
    document = {
        "status": "waiting_on_human",
        "escalated": "limit",
        "pause_log": [
            {
                "kind": "failure",
                "value": "account_limit",
                "section": "Developer",
                "resets_at": UNTIL.isoformat(),
            },
            {"kind": "escalation", "value": "failure"},
        ],
    }
    cards = [
        board.card(_facts(document=document, paused_until=rules.limit_paused_until(document, now)))
        for now in (UNTIL - timedelta(hours=9), UNTIL - timedelta(minutes=1))
    ]
    assert cards[0].motivo == "hasta 21/12 12:00"
    assert board.fingerprint(cards[0]) == board.fingerprint(cards[1])
