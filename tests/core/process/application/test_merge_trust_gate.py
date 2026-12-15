"""`merge_trust_gate.ledger_documents`, the helper moved out of `poll.py` (GH-1442)."""

from __future__ import annotations

import ast
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from agentic.core.process.application import merge_trust_gate
from agentic.core.process.application.merge_trust_gate import ledger_documents
from agentic.core.process.application.ports import Inbox, TaskDocuments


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


def test_the_module_never_imports_poll() -> None:
    tree = ast.parse(Path(merge_trust_gate.__file__).read_text())
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            imported.append("." * node.level + (node.module or ""))
        elif isinstance(node, ast.Import):
            imported += [alias.name for alias in node.names]
    assert imported, "the module imports something"
    assert not [name for name in imported if name.split(".")[-1] == "poll"]
    assert all(
        name == "__future__" or name.startswith((".ports", "..domain", "collections"))
        for name in imported
    )
