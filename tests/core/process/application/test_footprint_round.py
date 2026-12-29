"""The pre-lock reads of footprint admission (GH-1290): `read_round`, the diff memo of
`FootprintCarry` and `prune`. The signature of `read_round` takes no tracker: that is the
proof it makes no gh call. Seams: `footprint_round.read_round`, `FootprintCarry.prune`; and,
from GH-1292, `footprint_round.holder_of`, `footprint_round.assemble` and `footprint.blockers`."""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from typing import get_type_hints

import pytest

from agentic.core.process.application import footprint_round, ports
from agentic.core.process.application.footprint_round import (
    FOOTPRINT_DOCS_MAX,
    FootprintCarry,
    FootprintCause,
    FootprintDocuments,
    FootprintStack,
    FootprintWorkspace,
    HolderFacts,
    RoundFootprints,
    StackKeys,
    TaskPaths,
    assemble,
    holder_of,
    read_round,
)
from agentic.core.process.domain.docs import Docs as ProductDocs
from agentic.core.process.domain.footprint import Admission, blockers
from agentic.core.process.domain.landing import IssueRef
from tests.fakes import FakeFootprintStack, MemoryWorkspace

UP = "a" * 40
UP2 = "b" * 40


def head(letter: str) -> str:
    return letter * 40


def ref(issue: int, body: str = "") -> IssueRef:
    return IssueRef(f"https://github.com/o/r/issues/{issue}", "t", body)


class Docs:
    """Documents by task id; a value that is an exception is raised on load."""

    def __init__(self, docs: Mapping[str, object] | None = None) -> None:
        self.docs: dict[str, object] = dict(docs or {})
        self.loads: list[str] = []

    def ids(self) -> list[str]:
        return sorted(self.docs)

    def load(self, task_id: str) -> Mapping[str, object] | None:
        self.loads.append(task_id)
        value = self.docs.get(task_id)
        if isinstance(value, Exception):
            raise value
        assert value is None or isinstance(value, dict)
        return value


def doc(
    reviewed: str | None = None,
    subtasks: Mapping[str, str] | None = None,
    required: tuple[str, ...] = (),
    unreviewed: tuple[str, ...] = (),
    **extra: object,
) -> dict[str, object]:
    units: dict[str, object] = {}
    if reviewed is not None:
        units["integration"] = {"reviewed_head": reviewed}
    units.update({name: {"reviewed_head": h} for name, h in (subtasks or {}).items()})
    units.update({name: {"status": "pending"} for name in unreviewed})
    return {
        "status": "ready_for_review",
        "subtasks": units,
        "required_paths": list(required),
    } | extra


def run(
    docs: Docs,
    workspace: MemoryWorkspace | None = None,
    carry: FootprintCarry | None = None,
    refs: tuple[IssueRef, ...] = (),
    cut: bool = False,
    failed: bool = False,
    candidates: tuple[int, ...] = (),
    upstream: str = UP,
    stack: FakeFootprintStack | None = None,
    docs_max: int = FOOTPRINT_DOCS_MAX,
    diffs_max: int = footprint_round.FOOTPRINT_DIFFS_MAX,
) -> RoundFootprints:
    return read_round(
        carry if carry is not None else FootprintCarry(),
        workspace or MemoryWorkspace(),
        stack or FakeFootprintStack(),
        docs,
        upstream,
        refs,
        cut,
        failed,
        candidates,
        docs_max,
        diffs_max,
    )


def workspace(**by_head: tuple[str, ...]) -> MemoryWorkspace:
    ws = MemoryWorkspace()
    ws.diff_paths_by_head = {head(letter): paths for letter, paths in by_head.items()}
    return ws


def test_finished_statuses_are_the_ones_the_finished_patch_names() -> None:
    assert footprint_round._FINISHED == {
        "discarded",
        "split",
        "tracker_only",
        "evaluated",
        "rerooted",
    }


# --- the memo -------------------------------------------------------------------------------


def test_one_diff_per_upstream_and_head_across_two_rounds() -> None:
    ws, carry = workspace(c=("x.py",)), FootprintCarry()
    docs = Docs({"GH-1": doc(reviewed=head("c"))})
    first = run(docs, ws, carry, refs=(ref(1),))
    second = run(docs, ws, carry, refs=(ref(1),))
    assert ws.diff_reads == [(UP, head("c"))]
    assert first.in_flight == second.in_flight == {1: TaskPaths(("x.py",), (), False)}


def test_a_diff_that_fails_in_round_one_is_read_again_in_round_two() -> None:
    ws, carry = workspace(c=("x.py",)), FootprintCarry()
    ws.diff_error_heads = {head("c")}
    docs = Docs({"GH-1": doc(reviewed=head("c"), required=("req.py",))})
    first = run(docs, ws, carry, refs=(ref(1, "`n/b.py` here"),))
    assert first.in_flight[1] == TaskPaths((), ("req.py",), False)
    assert first.bodies[1] == ("n/b.py",)
    assert first.notes == {FootprintCause.DIFF_UNREADABLE}
    assert carry.memo == {}
    carry.prune(first.seen_keys or frozenset())
    ws.diff_error_heads = set()
    second = run(docs, ws, carry, refs=(ref(1),))
    assert len(ws.diff_reads) == 2
    assert second.in_flight[1].diff_paths == ("x.py",)
    assert second.notes == frozenset()


def test_a_failure_is_not_read_twice_in_its_own_round_nor_kept_after_it() -> None:
    ws, carry = workspace(), FootprintCarry()
    ws.diff_error_heads = {head("c")}
    docs = Docs({"GH-1": doc(reviewed=head("c")), "GH-2": doc(subtasks={"s": head("c")})})
    run(docs, ws, carry, refs=(ref(1), ref(2)))
    assert len(ws.diff_reads) == 1
    carry.prune(frozenset({(UP, head("c"))}))
    assert carry.failed == set() and carry.memo == {}


def test_prune_drops_keys_not_seen_this_round() -> None:
    ws, carry = workspace(c=("x.py",), d=("y.py",)), FootprintCarry()
    docs = Docs({"GH-1": doc(reviewed=head("c")), "GH-2": doc(reviewed=head("d"))})
    first = run(docs, ws, carry, refs=(ref(1), ref(2)))
    assert first.seen_keys == {(UP, head("c")), (UP, head("d"))}
    carry.prune(frozenset({(UP, head("d"))}))
    assert set(carry.memo) == {(UP, head("d"))}


def test_a_new_upstream_sha_is_a_new_key() -> None:
    ws, carry = workspace(c=("x.py",)), FootprintCarry()
    docs = Docs({"GH-1": doc(reviewed=head("c"))})
    run(docs, ws, carry, refs=(ref(1),))
    run(docs, ws, carry, refs=(ref(1),), upstream=UP2)
    assert ws.diff_reads == [(UP, head("c")), (UP2, head("c"))]


def test_two_spellings_of_one_commit_are_two_keys_with_the_same_paths() -> None:
    short = head("c")[:12]
    ws = MemoryWorkspace()
    ws.diff_paths_by_head = {head("c"): ("x.py",), short: ("x.py",)}
    docs = Docs({"GH-1": doc(reviewed=head("c")), "GH-2": doc(reviewed=short)})
    result = run(docs, ws, refs=(ref(1), ref(2)))
    assert result.seen_keys == {(UP, head("c")), (UP, short)}
    assert result.in_flight[1].diff_paths == result.in_flight[2].diff_paths == ("x.py",)


# --- the paths read -----------------------------------------------------------------------


def test_paths_are_returned_exactly_as_read_and_a_synced_head_gives_only_its_own() -> None:
    ws = workspace(c=("./own.py", "a//b.py", "docs/", "uv.lock"))
    result = run(Docs({"GH-1": doc(reviewed=head("c"))}), ws, refs=(ref(1),))
    assert result.in_flight[1].diff_paths == ("./own.py", "a//b.py", "docs/", "uv.lock")
    assert ws.diff_reads == [(UP, head("c"))]


def test_the_union_covers_the_integration_head_and_every_reviewed_subtask() -> None:
    ws = workspace(c=("i.py",), d=("a.py", "i.py"), e=("b.py",))
    raw = doc(reviewed=head("c"), subtasks={"a": head("d"), "b": head("e")}, unreviewed=("z",))
    result = run(Docs({"GH-1": raw}), ws, refs=(ref(1),))
    assert result.in_flight[1].diff_paths == ("i.py", "a.py", "b.py")
    assert [h for _, h in ws.diff_reads] == [head("c"), head("d"), head("e")]


def test_a_live_task_with_no_commits_still_holds_its_required_paths() -> None:
    ws = MemoryWorkspace()
    result = run(Docs({"GH-1": doc(required=("a.py", "b.py"))}), ws, refs=(ref(1),))
    assert result.in_flight[1] == TaskPaths((), ("a.py", "b.py"), False)
    assert ws.diff_reads == []


def test_the_only_diff_failing_keeps_required_paths_and_the_body() -> None:
    ws = MemoryWorkspace()
    ws.diff_error_heads = {head("c")}
    result = run(
        Docs({"GH-1": doc(reviewed=head("c"), required=("r.py",))}),
        ws,
        refs=(ref(1, "Files\n\n- `n/body.py`"),),
    )
    assert result.in_flight[1] == TaskPaths((), ("r.py",), False)
    assert result.bodies[1] == ("n/body.py",)
    assert FootprintCause.DIFF_UNREADABLE in result.notes


# --- unreadable documents ---------------------------------------------------------------


def test_a_truncated_document_is_forced_live_with_its_body_then_read_whole() -> None:
    carry = FootprintCarry()
    docs = Docs({"GH-1": ValueError("missing frontmatter")})
    first = run(docs, carry=carry, refs=(ref(1, "`a/b.py` is it"),))
    assert first.in_flight[1] == TaskPaths((), (), True)
    assert first.bodies[1] == ("a/b.py",)
    assert first.notes == {FootprintCause.DOC_UNREADABLE}
    docs.docs["GH-1"] = doc(required=("r.py",))
    second = run(docs, carry=carry, refs=(ref(1),))
    assert second.in_flight[1] == TaskPaths((), ("r.py",), False)
    assert second.notes == frozenset()


def test_a_document_of_a_shape_it_cannot_read_is_unreadable() -> None:
    result = run(Docs({"GH-1": {"subtasks": ["nope"]}}), refs=(ref(1),))
    assert result.in_flight[1].forced_live is True


# --- the refs and the in-flight set -------------------------------------------------------


def test_complete_refs_drop_an_absent_document_and_cut_refs_keep_it() -> None:
    docs = Docs({"GH-1": doc(required=("a.py",)), "GH-2": doc(required=("n/b.py",))})
    complete = run(docs, refs=(ref(1),))
    assert set(complete.in_flight) == {1}
    assert "GH-2" not in docs.loads
    cut = run(docs, refs=(ref(1),), cut=True)
    assert set(cut.in_flight) == {1, 2}
    assert cut.bodies == {1: None, 2: None}
    assert cut.notes == {FootprintCause.REFS_CUT}
    unread = run(docs, refs=(), failed=True)
    assert set(unread.in_flight) == {1, 2}
    assert unread.notes == {FootprintCause.REFS_UNREAD}


def test_a_delivered_or_finished_document_is_not_in_flight_whatever_the_refs_say() -> None:
    docs = Docs(
        {
            "GH-1": doc(auto_merged_at="2026-11-30T00:00:00Z"),
            "GH-2": doc(delivery_outcome="merged"),
            "GH-3": doc(),
            "GH-4": doc(status="discarded"),
            "GH-5": doc(status="split"),
            "GH-6": doc(status="evaluated"),
            "GH-7": doc(closed_by_slices=["#9"]),
            "GH-8": doc(closed_at="2026-11-30T00:00:00Z"),
        }
    )
    result = run(docs, refs=tuple(ref(n) for n in range(1, 9)), cut=True)
    assert set(result.in_flight) == {3}


def test_an_unreadable_url_gives_no_body_footprint() -> None:
    bad = IssueRef("https://github.com/o/r/issues/new", "t", "`a/b.py`")
    result = run(Docs({"GH-1": doc()}), refs=(bad, ref(1, "`c/d.py`")))
    assert result.bodies == {1: ("c/d.py",)}


# --- the caps and the candidates --------------------------------------------------------


def test_with_41_candidates_the_41st_keeps_only_its_body() -> None:
    docs = Docs({f"GH-{n}": doc(required=(f"p{n}.py",)) for n in range(1, 42)})
    refs = tuple(ref(n, f"`n/b{n}.py`") for n in range(1, 42))
    result = run(docs, refs=refs, candidates=tuple(range(41, 0, -1)))
    assert FOOTPRINT_DOCS_MAX == 40
    assert set(result.candidates) == set(range(1, 41))
    assert result.candidates[1] == ("p1.py",)
    assert result.bodies[41] == ("n/b41.py",)
    assert result.notes == {FootprintCause.DOCS_CAPPED}


def test_a_queued_candidate_is_not_in_flight_and_without_document_has_only_a_body() -> None:
    docs = Docs({"GH-1": doc(required=("a.py",))})
    result = run(docs, refs=(ref(1), ref(2, "`x/y.py`")), candidates=(1, 2))
    assert result.in_flight == {}
    assert result.candidates == {1: ("a.py",)}
    assert result.bodies == {1: None, 2: ("x/y.py",)}


def test_diffs_max_spreads_the_reads_over_rounds_and_reads_no_key_twice() -> None:
    letters = "cdefg"
    ws = workspace(**{letter: (f"{letter}.py",) for letter in letters})
    docs = Docs({f"GH-{n}": doc(reviewed=head(letter)) for n, letter in enumerate(letters, 1)})
    refs = tuple(ref(n) for n in range(1, 6))
    carry = FootprintCarry()
    first = run(docs, ws, carry, refs=refs, diffs_max=2)
    assert len(ws.diff_reads) == 2 and FootprintCause.DIFFS_CAPPED in first.notes
    carry.prune(first.seen_keys or frozenset())
    second = run(docs, ws, carry, refs=refs, diffs_max=2)
    third = run(docs, ws, carry, refs=refs, diffs_max=2)
    assert len(ws.diff_reads) == 5 == len(set(ws.diff_reads))
    assert FootprintCause.DIFFS_CAPPED in second.notes
    assert FootprintCause.DIFFS_CAPPED not in third.notes
    assert third.in_flight[5].diff_paths == ("g.py",)


# --- the stack ----------------------------------------------------------------------------


def test_the_switch_off_reads_nothing_and_leaves_the_carry_alone() -> None:
    ws, carry = MemoryWorkspace(), FootprintCarry()
    carry.memo[(UP, head("c"))] = ("x.py",)
    docs = Docs({"GH-1": doc(reviewed=head("c"))})
    result = run(docs, ws, carry, refs=(ref(1),), stack=FakeFootprintStack(admission=False))
    assert result.admission_off and result.seen_keys is None
    assert result.notes == frozenset() and result.stack is None
    assert ws.diff_reads == [] and docs.loads == []
    assert carry.memo == {(UP, head("c")): ("x.py",)} and carry.failed == set()


def test_a_stack_that_raises_turns_admission_off_with_the_closed_cause() -> None:
    ws, docs = MemoryWorkspace(), Docs({"GH-1": doc(reviewed=head("c"))})
    stack = FakeFootprintStack(error=ValueError("broken key"))
    result = run(docs, ws, refs=(ref(1),), candidates=(1,), stack=stack)
    assert result.admission_off and result.seen_keys is None
    assert result.notes == {FootprintCause.STACK_UNREADABLE}
    assert ws.diff_reads == [] and docs.loads == []


def test_the_stack_is_read_at_the_upstream_sha() -> None:
    stack = FakeFootprintStack(hotspots=("a/**",), footprint_ignore=("x",), generated=("g",))
    result = run(Docs(), upstream=UP2, stack=stack)
    assert set(stack.revisions) == {UP2}
    assert result.stack is not None
    assert (result.stack.hotspots, result.stack.footprint_ignore, result.stack.generated) == (
        ("a/**",),
        ("x",),
        ("g",),
    )


# --- holder_of and assemble (GH-1292) -------------------------------------------------------
# Seams: `footprint_round.holder_of`, `footprint_round.assemble` and `footprint.blockers`
# (read-only, over the Admission `assemble` returns).


NEEDS_HUMAN = frozenset({"needs-human"})
OTHER_LABEL = frozenset({"agentic"})


@pytest.mark.parametrize(
    ("facts", "holder"),
    [
        (HolderFacts(running=True), "live"),
        (HolderFacts(forced_live=True), "live"),
        (HolderFacts(delivered_judged=True), "landing"),
        (HolderFacts(waits_on_human=True), "human"),
        (HolderFacts(pause_kind="human"), "human"),
        (HolderFacts(labels=NEEDS_HUMAN), "human"),
        (HolderFacts(pause_kind="external"), "external"),
        (HolderFacts(), None),
        # overlapping rows: the first of the ordered chain wins
        (HolderFacts(running=True, labels=NEEDS_HUMAN), "live"),
        (HolderFacts(forced_live=True, waits_on_human=True), "live"),
        (HolderFacts(running=True, delivered_judged=True), "live"),
        (HolderFacts(delivered_judged=True, pause_kind="external"), "landing"),
        (HolderFacts(delivered_judged=True, labels=NEEDS_HUMAN), "landing"),
        (HolderFacts(delivered_judged=True, waits_on_human=True), "human"),
        (HolderFacts(pause_kind="human", labels=OTHER_LABEL), "human"),
        (HolderFacts(waits_on_human=True, pause_kind="external"), "human"),
        (HolderFacts(labels=NEEDS_HUMAN, pause_kind="external"), "human"),
        # an unestablished fact never makes a task human
        (HolderFacts(labels=None), None),
        (HolderFacts(labels=OTHER_LABEL), None),
        (HolderFacts(labels=None, pause_kind="external"), "external"),
        (HolderFacts(labels=OTHER_LABEL, pause_kind="external"), "external"),
        (HolderFacts(labels=None, pause_kind="human"), "human"),
    ],
)
def test_holder_of_table(facts: HolderFacts, holder: str | None) -> None:
    assert holder_of(facts) == holder


def keys(
    hotspots: tuple[str, ...] = (),
    ignore: tuple[str, ...] = (),
    generated: tuple[str, ...] = (),
) -> StackKeys:
    return StackKeys(hotspots, ignore, generated, ())


def rnd(
    in_flight: Mapping[int, TaskPaths] | None = None,
    candidates: Mapping[int, tuple[str, ...]] | None = None,
    bodies: Mapping[int, tuple[str, ...] | None] | None = None,
    stack: StackKeys | None = None,
    off: bool = False,
    notes: frozenset[FootprintCause] = frozenset(),
) -> RoundFootprints:
    return RoundFootprints(
        admission_off=off,
        stack=stack if stack is not None or off else keys(),
        in_flight=in_flight or {},
        candidates=candidates or {},
        bodies=bodies or {},
        notes=notes,
        seen_keys=None if off else frozenset(),
    )


def built(
    round_footprints: RoundFootprints,
    running: tuple[str, ...] = (),
    holders: Mapping[int, HolderFacts] | None = None,
    parents: Mapping[int, int] | None = None,
    docs: tuple[str, ...] = (),
) -> Admission:
    admission, cause = assemble(round_footprints, running, holders or {}, parents or {}, docs)
    assert cause is None and admission is not None
    return admission


def blocked_by(admission: Admission, issue: int) -> tuple[tuple[int, str], ...]:
    return tuple((b.issue, b.holder) for b in blockers(admission, issue))


def test_assemble_unites_prelock_documents_with_running_tasks() -> None:
    admission = built(
        rnd(
            in_flight={1: TaskPaths(("a.py",), (), False)},
            bodies={1: None, 2: ("b.py",), 3: ("a.py",), 4: ("b.py",)},
        ),
        running=("GH-2", "eval-root", "GH-x"),
    )
    assert [(row.issue, row.holder, row.paths) for row in admission.rows] == [
        (1, "live", frozenset({"a.py"})),
        (2, "live", frozenset({"b.py"})),
    ]
    assert blocked_by(admission, 3) == ((1, "live"),)
    assert blocked_by(admission, 4) == ((2, "live"),)
    assert [c.issue for c in admission.candidates] == [2, 3, 4]


def test_a_running_task_never_read_pre_lock_with_no_body_holds_nothing() -> None:
    admission = built(rnd(bodies={5: ("a.py",)}), running=("GH-9",))
    assert admission.rows == ()
    assert blocked_by(admission, 5) == ()


def test_a_row_is_the_union_of_diff_required_and_body() -> None:
    admission = built(
        rnd(
            in_flight={1: TaskPaths(("d.py",), ("r.py",), False)},
            bodies={1: ("./b.py",), 2: ("d.py",), 3: ("r.py",), 4: ("b.py",), 5: ("z.py",)},
        )
    )
    assert admission.rows[0].paths == frozenset({"d.py", "r.py", "b.py"})
    assert [blocked_by(admission, n) for n in (2, 3, 4, 5)] == [((1, "live"),)] * 3 + [()]


def test_a_running_task_that_is_also_queued_holds_and_is_not_its_own_blocker() -> None:
    admission = built(
        rnd(candidates={1: ("r.py",)}, bodies={1: ("a.py",), 2: ("a.py",), 3: ("r.py",)}),
        running=("GH-1",),
    )
    assert [(r.issue, r.holder, r.paths) for r in admission.rows] == [
        (1, "live", frozenset({"a.py", "r.py"}))
    ]
    assert blocked_by(admission, 2) == ((1, "live"),)
    assert blocked_by(admission, 3) == ((1, "live"),)
    assert blocked_by(admission, 1) == ()


def test_holders_come_from_the_facts_and_none_is_read_as_live() -> None:
    admission = built(
        rnd(
            in_flight={
                1: TaskPaths(("a.py",), (), False),
                2: TaskPaths(("a.py",), (), False),
                3: TaskPaths(("a.py",), (), False),
                4: TaskPaths(("a.py",), (), False),
            },
            bodies={9: ("a.py",)},
        ),
        holders={
            1: HolderFacts(delivered_judged=True),
            2: HolderFacts(pause_kind="external"),
            3: HolderFacts(pause_kind="human"),
        },
    )
    assert blocked_by(admission, 9) == ((1, "landing"), (2, "external"), (3, "human"), (4, "live"))


def test_a_task_with_unestablished_facts_is_never_human_nor_dropped() -> None:
    admission = built(
        rnd(in_flight={1: TaskPaths(("a.py",), (), False)}, bodies={2: ("a.py",)}),
        holders={1: HolderFacts(labels=None)},
    )
    assert blocked_by(admission, 2) == ((1, "live"),)


def test_a_running_task_with_facts_not_marked_running_is_still_live() -> None:
    admission = built(
        rnd(in_flight={1: TaskPaths(("a.py",), (), False)}, bodies={2: ("a.py",)}),
        running=("GH-1",),
        holders={1: HolderFacts(labels=NEEDS_HUMAN, pause_kind="human")},
    )
    assert blocked_by(admission, 2) == ((1, "live"),)


def test_a_forced_live_task_with_no_body_holds_nothing() -> None:
    admission = built(
        rnd(in_flight={1: TaskPaths((), (), True)}, bodies={1: None, 2: ("a.py",)}),
        holders={1: HolderFacts(forced_live=True)},
    )
    assert admission.rows == ()
    assert blocked_by(admission, 2) == ()


def test_a_forced_live_task_with_a_body_holds_it_as_live() -> None:
    admission = built(
        rnd(in_flight={1: TaskPaths((), (), True)}, bodies={1: ("a.py",), 2: ("a.py",)}),
        holders={1: HolderFacts(forced_live=True)},
    )
    assert blocked_by(admission, 2) == ((1, "live"),)


def test_paths_under_docs_generated_or_lockfiles_give_a_row_that_blocks_nobody() -> None:
    admission = built(
        rnd(
            in_flight={1: TaskPaths(("site/a.md", "gen/x.py", "uv.lock"), ("site/b.md",), False)},
            bodies={2: ("site/a.md", "gen/x.py", "uv.lock", "ok.py")},
            stack=keys(generated=("gen/**",)),
        ),
        docs=("site/**",),
    )
    assert admission.rows == ()
    assert admission.candidates[0].paths == frozenset({"ok.py"})
    assert blocked_by(admission, 2) == ()


def test_a_footprint_ignore_glob_drops_its_paths() -> None:
    admission = built(
        rnd(
            in_flight={1: TaskPaths(("skip/a.py", "a.py"), (), False)},
            bodies={2: ("skip/a.py",)},
            stack=keys(ignore=("skip/**",)),
        )
    )
    assert admission.rows[0].paths == frozenset({"a.py"})
    assert admission.candidates[0].paths is None


def test_a_hotspot_overlap_blocks_without_a_shared_path() -> None:
    admission = built(
        rnd(
            in_flight={1: TaskPaths(("pkg/a.py",), (), False)},
            bodies={2: ("pkg/b.py",), 3: ("other/c.py",)},
            stack=keys(hotspots=("pkg/*.py",)),
        )
    )
    assert blocked_by(admission, 2) == ((1, "live"),)
    assert blocked_by(admission, 3) == ()


def test_stack_parents_keep_candidates_only_and_a_parent_is_not_a_blocker() -> None:
    admission = built(
        rnd(
            in_flight={1: TaskPaths(("a.py",), (), False)},
            bodies={2: ("a.py",), 3: ("a.py",)},
        ),
        parents={2: 1, 77: 1},
    )
    assert admission.parents == ((2, 1),)
    assert blocked_by(admission, 2) == ()
    assert blocked_by(admission, 3) == ((1, "live"),)


def test_a_parent_for_a_non_candidate_still_builds_the_admission() -> None:
    admission = built(rnd(bodies={2: ("a.py",)}), parents={5: 6})
    assert admission.parents == ()


@pytest.mark.parametrize(
    "round_footprints",
    [
        rnd(bodies={2: ("a.py",)}, stack=keys(hotspots=("**/x",))),
        rnd(bodies={2: ("a.py",)}, stack=keys(ignore=("../x",))),
        rnd(
            in_flight={1: TaskPaths(("a.py",), (), False)},
            bodies={2: ("a.py",)},
            stack=keys(ignore=("/abs",)),
        ),
    ],
)
def test_a_refused_glob_gives_admission_refused_not_an_exception(
    round_footprints: RoundFootprints,
) -> None:
    assert assemble(round_footprints, (), {}, {}, ()) == (None, FootprintCause.ADMISSION_REFUSED)


def test_a_self_parent_gives_admission_refused() -> None:
    result = assemble(rnd(bodies={2: ("a.py",)}), (), {}, {2: 2}, ())
    assert result == (None, FootprintCause.ADMISSION_REFUSED)


@pytest.mark.parametrize(
    ("notes", "cause"),
    [
        (frozenset({FootprintCause.STACK_UNREADABLE}), FootprintCause.STACK_UNREADABLE),
        (frozenset(), None),
        (frozenset({FootprintCause.REFS_CUT}), None),
    ],
)
def test_admission_off_gives_no_admission(
    notes: frozenset[FootprintCause], cause: FootprintCause | None
) -> None:
    result = assemble(rnd(off=True, notes=notes), ("GH-1",), {}, {}, ())
    assert result == (None, cause)


def test_no_parameter_of_the_two_functions_is_a_port() -> None:
    forbidden = (
        FootprintWorkspace,
        FootprintStack,
        FootprintDocuments,
        *(
            cls
            for _, cls in inspect.getmembers(ports, inspect.isclass)
            if cls.__module__ == ports.__name__
        ),
    )
    for function in (holder_of, assemble):
        hints = get_type_hints(function)
        assert hints
        for name in inspect.signature(function).parameters:
            assert hints[name] not in forbidden, (function.__name__, name)


def test_a_round_with_no_stack_keys_gives_no_admission_and_no_cause() -> None:
    round_footprints = RoundFootprints(
        admission_off=False,
        stack=None,
        in_flight={},
        candidates={},
        bodies={2: ("a.py",)},
        notes=frozenset(),
        seen_keys=None,
    )
    assert assemble(round_footprints, ("GH-1",), {}, {}, ()) == (None, None)


def test_the_docs_globs_are_read_with_the_other_keys_at_the_upstream_sha() -> None:
    stack = FakeFootprintStack(docs=ProductDocs("regen", ("docs/ref/**", "docs/gen/**")))
    result = run(Docs(), upstream=UP2, stack=stack)
    assert result.stack is not None
    assert result.stack.docs_globs == ("docs/ref/**", "docs/gen/**")
    assert set(stack.revisions) == {UP2}


def test_a_product_with_no_docs_block_has_no_docs_globs() -> None:
    result = run(Docs(), stack=FakeFootprintStack(docs=None))
    assert result.stack is not None and result.stack.docs_globs == ()


def test_a_docs_read_that_raises_makes_the_stack_unreadable() -> None:
    class BrokenDocs(FakeFootprintStack):
        def docs(self, revision: str) -> ProductDocs | None:
            raise ValueError("broken docs block")

    result = run(Docs(), refs=(ref(1),), candidates=(1,), stack=BrokenDocs())
    assert result.admission_off and result.stack is None
    assert result.notes == {FootprintCause.STACK_UNREADABLE}
