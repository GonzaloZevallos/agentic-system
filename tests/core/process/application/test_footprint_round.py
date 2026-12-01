"""The pre-lock reads of footprint admission (GH-1290): `read_round`, the diff memo of
`FootprintCarry` and `prune`. The signature of `read_round` takes no tracker: that is the
proof it makes no gh call. Seams: `footprint_round.read_round`, `FootprintCarry.prune`."""

from __future__ import annotations

from collections.abc import Mapping

from agentic.core.process.application import footprint_round
from agentic.core.process.application.footprint_round import (
    FOOTPRINT_DOCS_MAX,
    FootprintCarry,
    FootprintCause,
    RoundFootprints,
    TaskPaths,
    read_round,
)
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


def test_finished_statuses_are_the_four_the_plan_names() -> None:
    assert footprint_round._FINISHED == {"discarded", "split", "tracker_only", "evaluated"}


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
