"""`merge_trust_gate`: the helper moved out of `poll.py` and the trust gate (GH-1442)."""

from __future__ import annotations

import ast
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, cast

import pytest

from agentic.core.process.application import merge_trust_gate
from agentic.core.process.application.merge_trust_gate import (
    UNCLOSED_READS_MAX,
    HeldResult,
    TrustDecision,
    held_by,
    ledger_documents,
    trust_gate,
)
from agentic.core.process.application.ports import (
    GitError,
    Inbox,
    Ports,
    TaskDocuments,
    TrackerCallFailed,
)
from agentic.core.process.domain.merge_trust import (
    DeltaVerdict,
    MasterHealth,
    delta_verdict,
    merge_record,
    trust_mapping,
)
from agentic.core.process.domain.task import PullRequest, TaskState
from agentic.core.process.domain.tracker_refs import pull_request_number


class _Documents:
    def __init__(self, loads: Mapping[str, Mapping[str, object] | None], calls: list[str]) -> None:
        self._loads = loads
        self._calls = calls

    def ids(self) -> list[str]:
        self._calls.append("ids")
        return list(self._loads)

    def load(self, task_id: str) -> Mapping[str, object] | None:
        self._calls.append(f"load:{task_id}")
        return self._loads[task_id]


class _Inbox:
    def __init__(self, issues: Mapping[str, int | None], calls: list[str]) -> None:
        self._issues = issues
        self._calls = calls

    def issue_of(self, task_id: str) -> int | None:
        self._calls.append(f"issue_of:{task_id}")
        return self._issues[task_id]


def _run(
    loads: Mapping[str, Mapping[str, object] | None], issues: Mapping[str, int | None]
) -> tuple[list[tuple[int, Mapping[str, object]]], list[str]]:
    calls: list[str] = []
    pairs = ledger_documents(
        cast(TaskDocuments, _Documents(loads, calls)), cast(Inbox, _Inbox(issues, calls))
    )
    return pairs, calls


def test_an_id_without_an_issue_is_skipped_and_never_loaded() -> None:
    pairs, calls = _run({"a": {"x": 1}, "b": {"y": 2}}, {"a": None, "b": 7})
    assert pairs == [(7, {"y": 2})]
    assert "load:a" not in calls


def test_a_load_returning_none_gives_an_empty_mapping() -> None:
    pairs, _ = _run({"a": None}, {"a": 3})
    assert pairs == [(3, {})]


def test_pairs_come_out_in_ids_order() -> None:
    pairs, _ = _run({"c": {}, "a": {}, "b": {}}, {"a": 1, "b": 2, "c": 3})
    assert [n for n, _ in pairs] == [3, 1, 2]


def test_the_exact_sequence_of_reads() -> None:
    _, calls = _run({"a": {}, "b": {}, "c": {}}, {"a": 1, "b": None, "c": 3})
    assert calls == ["ids", "issue_of:a", "load:a", "issue_of:b", "issue_of:c", "load:c"]


_ALLOWED_IMPORTS = (
    "__future__",
    "collections",
    "dataclasses",
    "datetime",
    "typing",
    "..domain",
    ".ports",
)


def _forbidden_imports(source: str) -> list[str]:
    """The imports of `source` outside the domain, the ports and the stdlib (and so `poll`)."""
    imported: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            base = "." * node.level + (node.module or "")
            imported += [base + alias.name if node.module is None else base for alias in node.names]
        elif isinstance(node, ast.Import):
            imported += [alias.name for alias in node.names]
    return [
        name
        for name in imported
        if name.split(".")[-1] == "poll" or not name.startswith(_ALLOWED_IMPORTS)
    ]


def test_the_module_never_imports_poll() -> None:
    source = Path(merge_trust_gate.__file__).read_text()
    assert "import" in source
    assert _forbidden_imports(source) == []


@pytest.mark.parametrize(
    "line",
    [
        "from .poll import x",
        "from . import poll",
        "import agentic.core.process.application.poll",
        "from ..adapters import y",
    ],
)
def test_the_import_guard_rejects_a_forbidden_import(line: str) -> None:
    assert _forbidden_imports(line) != []


@pytest.mark.parametrize(
    "line",
    [
        "from __future__ import annotations",
        "from ..domain import rules",
        "from .ports import Inbox",
    ],
)
def test_the_import_guard_accepts_the_allowed_layers(line: str) -> None:
    assert _forbidden_imports(line) == []


# --- trust_gate, held_by and TrustDecision (GH-1442) --------------------------------------------

A, B, C = "a" * 40, "b" * 40, "c" * 40  # recorded master, current master, a head
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
URL = "https://github.com/o/r/pull/9"


class _Stack:
    def __init__(self, disjoint: Mapping[str, bool | Exception], inputs: Exception | None) -> None:
        self._disjoint = disjoint
        self._inputs = inputs
        self.reads = 0

    def merge_disjoint(self, revision: str) -> bool:
        self.reads += 1
        value = self._disjoint.get(revision, False)
        if isinstance(value, Exception):
            raise value
        return value

    def docs(self, revision: str) -> None:
        if self._inputs is not None:
            raise self._inputs

    def affected_fallback(self, revision: str) -> tuple[str, ...]:
        return ()

    def setup(self, revision: str) -> dict[str, str]:
        return {}


class _Workspace:
    def __init__(
        self,
        contains: str,
        gain: tuple[str, ...] | Exception,
        commits: tuple[str, ...] | None,
        calls: list[str],
    ) -> None:
        self._contains = contains
        self._gain = gain
        self._commits = commits
        self._calls = calls

    def contains(self, head: str, master: str) -> str:
        self._calls.append("contains")
        return self._contains

    def gain_paths(self, older: str, newer: str) -> tuple[str, ...]:
        self._calls.append("gain_paths")
        if isinstance(self._gain, Exception):
            raise self._gain
        return self._gain

    def first_parent_since(self, last_green: str, tip: str, limit: int) -> tuple[str, ...] | None:
        self._calls.append("first_parent_since")
        return self._commits


class _Health:
    def __init__(self, health: MasterHealth | None, calls: list[str]) -> None:
        self._health = health
        self._calls = calls

    def load(self) -> MasterHealth | None:
        self._calls.append("health")
        return self._health


class _Tracker:
    def __init__(self, pulls: Mapping[str, PullRequest | Exception | None]) -> None:
        self._pulls = pulls
        self.reads: list[str] = []

    def pull_request(self, reference: str) -> PullRequest | None:
        pull_request_number(reference)
        self.reads.append(reference)
        value = self._pulls.get(reference)
        if isinstance(value, Exception):
            raise value
        return value


def _pull(state: Literal["OPEN", "MERGED", "CLOSED"]) -> PullRequest:
    merged = "2026-12-15T10:00:00Z" if state == "MERGED" else None
    return PullRequest(state, "2026-12-15T09:00:00Z", merged, ())


def _health(state: Literal["green", "red", "pending"] = "green", age_s: int = 60) -> MasterHealth:
    return MasterHealth(A, NOW - timedelta(seconds=age_s), state, B if state == "red" else None)


def _trust_doc(commit: str | None, **extra: object) -> dict[str, object]:
    record = merge_record(DeltaVerdict("disjoint"), (True, "open"), True, A, B, C, NOW)
    doc: dict[str, object] = {"merge_trust": trust_mapping(record), **extra}
    if commit is not None:
        doc["merge_commit"] = commit
    return doc


class _Setup:
    def __init__(
        self,
        *,
        contains: str = "yes",
        gain: tuple[str, ...] | Exception = ("other.md",),
        health: MasterHealth | None = None,
        commits: tuple[str, ...] | None = (),
        disjoint: Mapping[str, bool | Exception] | None = None,
        inputs: Exception | None = None,
        documents: Mapping[str, Mapping[str, object]] | None = None,
        pulls: Mapping[str, PullRequest | Exception | None] | None = None,
    ) -> None:
        self.calls: list[str] = []
        self.logs: list[str] = []
        docs = documents or {}
        self.stack = _Stack({B: True, C: True} if disjoint is None else disjoint, inputs)
        self.tracker = _Tracker(pulls or {})
        self.ports = SimpleNamespace(
            stack=self.stack,
            workspace=_Workspace(contains, gain, commits, self.calls),
            master_health=_Health(health or _health(), self.calls),
            documents=_Documents(docs, self.calls),
            inbox=_Inbox({task: index + 1 for index, task in enumerate(docs)}, self.calls),
            tracker=self.tracker,
        )

    def gate(
        self,
        *,
        document: Mapping[str, object] | None = None,
        recorded: str = A,
        current: str = B,
        touched: tuple[str, ...] | None = ("src/x.py",),
        gains: dict[str, tuple[str, ...] | None] | None = None,
        number: int = 99,
    ) -> TrustDecision | None:
        return trust_gate(
            cast(Ports, self.ports),
            cast(TaskState, document or {}),
            number,
            C,
            recorded,
            current,
            touched,
            {} if gains is None else gains,
            NOW,
            self.logs.append,
        )


def _decision(setup: _Setup, **kwargs: Any) -> TrustDecision:
    decision = setup.gate(**kwargs)
    assert decision is not None
    return decision


def test_a_disjoint_delta_with_fresh_green_health_trusts() -> None:
    decision = _decision(_Setup())
    assert (decision.verdict.cause, decision.opened, decision.mode) == (
        "disjoint",
        (True, "open"),
        "trust",
    )
    assert decision.green_master == A


@pytest.mark.parametrize(
    ("health", "cause"),
    [(_health(age_s=5000), "stale"), (_health("red"), "red")],
)
def test_a_closed_opening_gives_full_with_its_cause(health: MasterHealth, cause: str) -> None:
    decision = _decision(_Setup(health=health))
    assert (decision.verdict.mode, decision.opened, decision.mode) == (
        "trust",
        (False, cause),
        "full",
    )


def test_three_unverified_trust_merges_close_the_opening() -> None:
    commits = ("1" * 40, "2" * 40, "3" * 40)
    documents = {f"t{i}": _trust_doc(commit) for i, commit in enumerate(commits)}
    decision = _decision(_Setup(commits=commits, documents=documents))
    assert (decision.opened, decision.mode) == ((False, "unverified_cap"), "full")


def test_an_overlap_is_affected_and_full() -> None:
    decision = _decision(_Setup(gain=("src/x.py",)))
    assert (decision.verdict.cause, decision.verdict.mode, decision.mode) == (
        "overlap",
        "affected",
        "full",
    )
    assert decision.opened is None


def test_a_stacked_document_is_full_stacked() -> None:
    decision = _decision(_Setup(), document={"stack_parent": {"issue": 3, "branch": "x"}})
    assert (decision.verdict.cause, decision.mode) == ("stacked", "full")


def test_the_key_only_at_the_head_is_not_declared() -> None:
    decision = _decision(_Setup(disjoint={B: True, C: False}))
    assert (decision.verdict.cause, decision.mode) == ("not_declared", "full")
    decision = _decision(_Setup(disjoint={B: True, C: ValueError("broken")}))
    assert decision.verdict.cause == "not_declared"


@pytest.mark.parametrize(
    "failure", [False, ValueError("x"), OSError("x"), KeyError("x"), GitError("x")]
)
def test_a_product_without_the_key_at_the_tip_returns_none_and_reads_nothing(
    failure: bool | Exception,
) -> None:
    setup = _Setup(disjoint={B: failure, C: True})
    assert setup.gate() is None
    assert setup.calls == []


def test_the_same_master_opens_nothing_and_reads_nothing() -> None:
    setup = _Setup()
    decision = _decision(setup, recorded=B, current=B)
    assert (decision.verdict.cause, decision.opened, decision.mode) == ("disjoint", None, "full")
    assert setup.calls == []
    assert setup.stack.reads == 2


def test_the_same_master_with_unknown_touched_is_unreadable_and_never_raises() -> None:
    decision = _decision(_Setup(), recorded=B, current=B, touched=None)
    assert (decision.verdict.cause, decision.opened, decision.mode) == ("unreadable", None, "full")


def test_touched_empty_is_judged_like_delta_verdict() -> None:
    expected = delta_verdict((), ("other.md",), A, B, True, False, True, (), (), ())
    assert _decision(_Setup(), touched=()).verdict == expected
    assert expected.cause == "unreadable"


def test_the_recorded_gain_is_reused_and_not_read_again() -> None:
    setup = _Setup(gain=GitError("never read"))
    decision = _decision(setup, gains={A: ("other.md",)})
    assert decision.mode == "trust"
    assert "gain_paths" not in setup.calls


@pytest.mark.parametrize("contains", ["yes", "no", "unknown"])
@pytest.mark.parametrize("gain", [("other.md",), None, GitError("x")])
def test_the_grid_of_ancestry_and_gain_trusts_only_when_both_are_readable(
    contains: str, gain: tuple[str, ...] | None | Exception
) -> None:
    setup = _Setup(contains=contains, gain=gain if gain is not None else GitError("none"))
    decision = _decision(setup, gains={} if isinstance(gain, Exception) else {A: gain})
    assert (decision.mode == "trust") == (contains == "yes" and gain == ("other.md",))
    if contains == "no":
        assert decision.verdict.cause == "not_ancestor"
    elif contains == "unknown" or gain is None:
        assert decision.verdict.cause == "unreadable"


def test_an_unreadable_stack_input_makes_the_gain_unreadable() -> None:
    decision = _decision(_Setup(inputs=ValueError("broken")))
    assert (decision.verdict.cause, decision.mode) == ("unreadable", "full")


@pytest.mark.parametrize(
    "setup",
    [
        _Setup(health=None, commits=None),
        _Setup(commits=None),
    ],
)
def test_an_unreadable_ledger_reads_as_unread(setup: _Setup) -> None:
    decision = _decision(setup)
    assert (decision.opened, decision.mode) == ((False, "unread"), "full")


def test_a_naive_now_is_the_only_raise() -> None:
    setup = _Setup()
    with pytest.raises(ValueError, match="aware"):
        trust_gate(
            cast(Ports, setup.ports),
            cast(TaskState, {}),
            99,
            C,
            A,
            B,
            ("x",),
            {},
            datetime(2026, 1, 1),
            print,
        )


def test_trust_decision_mode_follows_effective_mode() -> None:
    assert TrustDecision(DeltaVerdict("disjoint"), (True, "open"), A).mode == "trust"
    assert TrustDecision(DeltaVerdict("disjoint"), (True, "stale"), A).mode == "full"
    assert TrustDecision(DeltaVerdict("overlap"), (True, "open"), A).mode == "full"
    assert TrustDecision(DeltaVerdict("disjoint"), None, A).mode == "full"


# --- the unclosed-trust rule ---------------------------------------------------------------------

_UNCLOSED = {"auto_merge_head": C, "pull_request": URL}
_MERGED_LINE = "agentic: merge: GH-99: trust held: GH-1 merged without merge_commit"


def _unread(setup: _Setup) -> None:
    decision = _decision(setup)
    assert (decision.opened, decision.mode) == ((False, "unread"), "full")


def test_a_closed_pull_request_without_a_merge_does_not_block() -> None:
    setup = _Setup(documents={"t": _trust_doc(None, **_UNCLOSED)}, pulls={URL: _pull("CLOSED")})
    assert _decision(setup).mode == "trust"
    assert setup.logs == []
    assert setup.tracker.reads == [URL]


def test_an_open_pull_request_does_not_block() -> None:
    setup = _Setup(documents={"t": _trust_doc(None, **_UNCLOSED)}, pulls={URL: _pull("OPEN")})
    assert _decision(setup).mode == "trust"


def test_auto_merged_at_without_a_merge_commit_blocks_without_a_read() -> None:
    setup = _Setup(documents={"t": _trust_doc(None, auto_merged_at="2026-12-15T10:00:00Z")})
    _unread(setup)
    assert setup.logs == [_MERGED_LINE]
    assert setup.tracker.reads == []


def test_a_merged_pull_request_blocks() -> None:
    setup = _Setup(documents={"t": _trust_doc(None, **_UNCLOSED)}, pulls={URL: _pull("MERGED")})
    _unread(setup)
    assert setup.logs == [_MERGED_LINE]


@pytest.mark.parametrize("failure", [TrackerCallFailed("x"), ValueError("x"), OSError("x"), None])
def test_a_failed_pull_request_read_is_unread(failure: Exception | None) -> None:
    setup = _Setup(documents={"t": _trust_doc(None, **_UNCLOSED)}, pulls={URL: failure})
    _unread(setup)


def test_a_kept_record_with_an_empty_auto_merge_head_is_read_and_an_open_pull_request_releases() -> (
    None
):
    setup = _Setup(
        documents={"t": _trust_doc(None, auto_merge_head="", pull_request=URL)},
        pulls={URL: _pull("OPEN")},
    )
    assert _decision(setup).mode == "trust"
    assert setup.tracker.reads == [URL]


def test_a_kept_record_with_an_empty_pull_request_holds() -> None:
    setup = _Setup(documents={"t": _trust_doc(None, auto_merge_head="", pull_request="")})
    assert _decision(setup).opened == (False, "unread")
    assert setup.tracker.reads == []


def test_a_kept_record_whose_pull_request_read_raises_holds() -> None:
    setup = _Setup(
        documents={"t": _trust_doc(None, auto_merge_head="", pull_request=URL)},
        pulls={URL: TrackerCallFailed("boom")},
    )
    assert _decision(setup).opened == (False, "unread")


def test_a_kept_record_whose_pull_request_was_closed_without_a_merge_releases() -> None:
    setup = _Setup(
        documents={"t": _trust_doc(None, auto_merge_head="", pull_request=URL)},
        pulls={URL: _pull("CLOSED")},
    )
    assert _decision(setup).mode == "trust"


def test_the_own_document_is_skipped_while_another_of_the_same_shape_holds() -> None:
    documents = {
        "own": _trust_doc(None, auto_merged_at="2026-12-15T10:00:00Z"),
        "other": _trust_doc(None, auto_merged_at="2026-12-15T10:00:00Z"),
    }
    setup = _Setup(documents=documents)
    decision = _decision(setup, number=1)
    assert decision.opened == (False, "unread")
    assert setup.logs == ["agentic: merge: GH-1: trust held: GH-2 merged without merge_commit"]
    setup = _Setup(documents={"own": documents["own"]})
    assert _decision(setup, number=1).mode == "trust"


def test_the_reads_are_capped_and_the_next_document_holds_over_the_cap() -> None:
    documents = {f"t{i}": _trust_doc(None, **_UNCLOSED) for i in range(UNCLOSED_READS_MAX + 1)}
    setup = _Setup(documents=documents, pulls={URL: _pull("OPEN")})
    _unread(setup)
    assert len(setup.tracker.reads) == UNCLOSED_READS_MAX
    assert setup.logs == ["agentic: merge: GH-99: trust held: unclosed reads over cap"]


def test_held_by_reads_each_pull_request_through_the_given_reader() -> None:
    reads: list[str] = []

    def reader(reference: str) -> PullRequest | None:
        reads.append(reference)
        return _pull("MERGED")

    assert held_by([(4, _trust_doc(None, **_UNCLOSED))], 1, reader) == HeldResult(4, "merged")
    assert reads == [URL]
    assert held_by([(4, _trust_doc(None, auto_merge_head=C))], 1, reader) == HeldResult(4, "merged")
    assert held_by([(4, _trust_doc("d" * 40, **_UNCLOSED))], 1, reader) is None
