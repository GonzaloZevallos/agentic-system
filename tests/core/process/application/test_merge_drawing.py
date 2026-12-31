"""The drawing record's readers outside the decision (GH-766 part 5): the merge verb's
`drawing_unsettled` refusal carries one fixed evidence line (`merge._drawing_evidence`), the
poller's and the landing's `MergeFacts` builders read the same three facts off one state
(`rules.drawing_merge_facts`), and the delivery's body block is `rules.drawing_body_lines`.
Pure or on the in-memory ports; never a published pull request."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, cast

import pytest

from agentic.core.process.application import deliver, landing_plan, merge, poll
from agentic.core.process.application.ports import Upstream
from agentic.core.process.domain import rules
from agentic.core.process.domain.design import Capture, Design
from agentic.core.process.domain.task import TaskState
from tests.core.process.application.test_poll import _cfg
from tests.core.process.application.test_poll_merge import HEAD, MASTER, URL, _ports
from tests.core.process.domain.test_landing_slice import SLICE_HEAD, _slice_facts, _state

OTHER = "c" * 40
CLOSE = "d" * 40


@pytest.fixture(autouse=True)
def _no_live_landing_step(monkeypatch):
    monkeypatch.setattr(landing_plan, "LIVE_STEPS", frozenset())


def _record(head: Any = HEAD, rows: Any = None, open: Any = 1) -> dict[str, Any]:
    rows = (
        [{"subject": "Home", "ref": "home.png", "verdict": "unverified"}] if rows is None else rows
    )
    return {"head": head, "rows": rows, "open": open}


def _facts(**over: Any) -> rules.MergeFacts:
    base = rules.MergeFacts(
        open_escalation=False,
        task_id="GH-9",
        status="ready_for_review",
        reviewed_unit_approved=True,
        reviewed_head=HEAD,
        open_blocking=0,
        open_important=0,
        pr_state="OPEN",
        pr_head=HEAD,
        in_eval_set=False,
        touched_paths=(),
        attempts=0,
        checks_head=None,
        checks_master=None,
        checks_passed=None,
        current_master=MASTER,
    )
    return replace(base, **over)


@pytest.mark.parametrize(
    ("over", "line"),
    [
        ({"drawing_head": HEAD, "drawing_open": 2}, "open=2 head=current"),
        ({"drawing_head": OTHER, "drawing_open": 0}, "open=0 head=moved"),
        ({"drawing_head": HEAD[:10], "drawing_open": 1}, "open=1 head=unreadable"),
        ({"drawing_head": None, "drawing_open": 1}, "open=1 head=unreadable"),
        (
            {
                "drawing_head": HEAD,
                "pr_head": CLOSE,
                "close_docs": {"parent": HEAD, "head": CLOSE, "paths": ["docs/product/a.md"]},
            },
            "open=0 head=current",
        ),
        (
            {
                "drawing_head": HEAD,
                "pr_head": CLOSE,
                "close_docs": {"parent": HEAD, "head": CLOSE, "paths": ["agentic/x.py"]},
            },
            "open=0 head=moved",
        ),
    ],
)
def test_the_evidence_is_one_fixed_line(over, line):
    assert merge._drawing_evidence(_facts(drawing_checked=True, **over)) == line


def test_the_verb_refuses_a_moved_drawing_head_with_the_evidence_and_the_hand_off(tmp_path):
    ports = _ports(5, drawing_checks=_record(OTHER, rows=[], open=0))

    result = merge.merge_task(
        "GH-5",
        5,
        _cfg(tmp_path),
        ports,
        Upstream("origin/master", MASTER, None),
        frozenset(),
        lambda _line: None,
    )

    assert (result.kind, result.reason) == ("refused", "drawing_unsettled")
    [(_, comment)] = ports.tracker.comments
    assert comment.splitlines()[0] == f"Auto-merge refused: {HEAD} drawing_unsettled"
    # GH-1400: an empty record on a moved head names the fact it could not read (no design here).
    assert "open=0 head=moved screens_due=unread" in comment.splitlines()


def test_the_poller_and_the_landing_read_the_same_three_facts_off_one_state():
    record = _record(HEAD, rows=[{"subject": "A", "ref": "a", "verdict": "departs"}], open=0)
    ports = _ports(5, drawing_checks=record)
    raw = ports.documents.load("GH-5")
    polled = poll._merge_facts(
        "GH-5",
        raw,
        ports.tracker.prs[URL.format(5)],
        frozenset(),
        5,
        MASTER,
        comments=[],
        now=None,
    )
    sliced = _slice_facts({**_state(), "drawing_checks": record}, pr_head=SLICE_HEAD)

    expected = (True, HEAD, 1)
    assert rules.drawing_merge_facts(raw) == rules.DrawingRecordFacts(True, HEAD, 1, False)
    assert (polled.drawing_checked, polled.drawing_head, polled.drawing_open) == expected
    assert (sliced.drawing_checked, sliced.drawing_head, sliced.drawing_open) == expected


def test_both_builders_read_no_record_as_unchecked():
    ports = _ports(5)
    polled = poll._merge_facts(
        "GH-5",
        ports.documents.load("GH-5"),
        ports.tracker.prs[URL.format(5)],
        frozenset(),
        5,
        MASTER,
        comments=[],
        now=None,
    )
    sliced = _slice_facts()
    for facts in (polled, sliced):
        assert (facts.drawing_checked, facts.drawing_head, facts.drawing_open) == (False, None, 0)


def test_the_delivery_block_is_the_body_lines_and_empty_without_a_record():
    state = cast(TaskState, {"drawing_checks": _record()})
    assert deliver._drawing_preface(state) == "Drawing not verified: Home home.png"
    assert deliver._drawing_preface(cast(TaskState, {})) == ""


# GH-1400: an empty record on a moved head, the three evidence lines, and the verb's own read.
SCREENS = Design(
    prototype="docs/design",
    entry="home.png",
    sample_app="run app",
    compare="uv run compare",
    captures=(Capture(image="docs/design/home.png", screen="Home", paths=("web/home*",)),),
)
EMPTY_MOVED = {"drawing_head": OTHER, "drawing_open": 0, "drawing_empty": True}


@pytest.mark.parametrize(
    ("due", "line"),
    [
        (None, "open=0 head=moved screens_due=unread"),
        (0, "open=0 head=moved screens_due=0"),
        (2, "open=0 head=moved screens_due=2 the drawing check must run again on this head"),
    ],
)
def test_an_empty_record_on_a_moved_head_names_the_screens_due(due, line):
    facts = _facts(drawing_checked=True, drawing_screens_due=due, **EMPTY_MOVED)
    assert merge._drawing_evidence(facts) == line


def test_every_other_evidence_line_has_no_screens_due():
    for over in (
        {**EMPTY_MOVED, "drawing_empty": False},
        {**EMPTY_MOVED, "drawing_head": HEAD},
        {**EMPTY_MOVED, "drawing_open": 1, "drawing_empty": False},
    ):
        assert "screens_due" not in merge._drawing_evidence(
            _facts(drawing_checked=True, drawing_screens_due=3, **over)
        )


def _verb(tmp_path, touched):
    ports = _ports(5, drawing_checks=_record(OTHER, rows=[], open=0))
    ports.stack.declared_design = SCREENS
    ports.workspace.touched_by[(MASTER, HEAD)] = touched
    result = merge.merge_task(
        "GH-5",
        5,
        _cfg(tmp_path),
        ports,
        Upstream("origin/master", MASTER, None),
        frozenset(),
        lambda _line: None,
    )
    return ports, result


def test_the_verb_refuses_an_empty_record_whose_head_owes_a_screen(tmp_path):
    ports, result = _verb(tmp_path, ("web/home.tsx",))
    assert (result.kind, result.reason) == ("refused", "drawing_unsettled")
    [(_, comment)] = ports.tracker.comments
    line = "open=0 head=moved screens_due=1 the drawing check must run again on this head"
    assert line in comment.splitlines()


def test_the_verb_does_not_refuse_drawing_when_the_empty_record_owes_no_screen(tmp_path):
    ports, result = _verb(tmp_path, ("README.md",))
    assert result.reason != "drawing_unsettled"
    assert ports.workspace.touched_reads.count((MASTER, HEAD)) >= 1


def _assess(ports, carry=None):
    raw = ports.documents.load("GH-5")
    return poll.assess_merge(
        ports, "GH-5", raw, 5, frozenset(), MASTER, cfg=None, memo=poll.StackMemo(), drawing=carry
    )


def _polled(touched, record=None, design=SCREENS):
    ports = _ports(5, drawing_checks=record or _record(OTHER, rows=[], open=0))
    ports.stack.declared_design = design
    ports.workspace.touched_by[(MASTER, HEAD)] = touched
    return ports


def test_the_poller_does_not_hold_an_empty_record_whose_head_owes_no_screen():
    from agentic.core.process.application.drawing_probe import DrawingCarry
    from agentic.core.process.domain import landing

    ports = _polled(("README.md",))
    carry = DrawingCarry()
    first = _assess(ports, carry)
    assert first.decision.reason != "drawing_unsettled"
    assert "drawing_unsettled" in landing.HUMAN_OWNED_REFUSALS
    # the second round on the same pair serves from the memo: no new diff
    reads = len(ports.workspace.touched_reads)
    again = _assess(ports, carry)
    assert again.decision.reason != "drawing_unsettled"
    assert len(ports.workspace.touched_reads) == reads


def test_the_poller_keeps_holding_an_empty_record_whose_head_owes_a_screen():
    from agentic.core.process.application.drawing_probe import DrawingCarry

    ports = _polled(("web/home.tsx",))
    assert _assess(ports, DrawingCarry()).decision.reason == "drawing_unsettled"


def test_the_poller_keeps_holding_a_record_with_an_open_row_and_reads_nothing():
    from agentic.core.process.application.drawing_probe import DrawingCarry

    ports = _polled(("README.md",), _record(OTHER, open=1))
    assert _assess(ports, DrawingCarry()).decision.reason == "drawing_unsettled"
    assert ports.workspace.touched_reads == []


def test_an_unread_pair_is_not_read_again_before_its_ttl():
    from agentic.core.process.application.drawing_probe import DrawingCarry

    ports = _polled(("README.md",), design=None)
    carry = DrawingCarry()
    assert _assess(ports, carry).decision.reason == "drawing_unsettled"
    assert _assess(ports, carry).decision.reason == "drawing_unsettled"
    assert ports.workspace.touched_reads == []
