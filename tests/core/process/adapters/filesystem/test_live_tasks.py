"""`LiveTasks` over `FilesystemTaskDocuments`: what a snapshot answers, and what it costs in
opens, parses and stats (counts, never seconds)."""

from __future__ import annotations

import os
import time
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
import yaml

from agentic.core.process.adapters.filesystem import FilesystemTaskDocuments
from agentic.core.process.application.ports import LiveTasks
from agentic.core.process.domain import document
from tests.live_tasks_corpus import aged, build, counting

CLOSED_AT = "2026-10-01T00:00:00Z"


def _documents(root: Path, clock=aged) -> FilesystemTaskDocuments:
    return FilesystemTaskDocuments(root, clock=clock)


def _write(root: Path, task_id: str, text: str) -> Path:
    path = root / document.relative_path(task_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _task(root: Path, task_id: str, *, closed: bool = False, **more: Any) -> Path:
    state = {"id": task_id, "title": "t", "description": "d", **more}
    text = document.render(state)
    if closed:
        text = document.record_closure(text, {"closed_at": CLOSED_AT})
    return _write(root, task_id, text)


def _by_hand(root: Path, task_id: str, *lines: str) -> Path:
    return _write(root, task_id, "\n".join(["---", *lines, "---", "", "# t", ""]))


def _arm(experiment: str, arm: str) -> dict[str, str]:
    return {"experiment": experiment, "arm": arm}


def test_a_snapshot_answers_the_live_ids_the_keys_and_the_assignments(tmp_path):
    _task(tmp_path, "GH-1", closed=True, assignment=_arm("e", "a"), pull_request="u")
    _task(tmp_path, "GH-2", assignment=_arm("e", "b"))
    _task(tmp_path, "GH-3", assignment=_arm("other", "a"))
    _task(tmp_path, "GH-4", closed=True)
    live: LiveTasks = _documents(tmp_path)

    snapshot = live.snapshot()

    assert snapshot.live_ids() == ("GH-2", "GH-3")
    assert snapshot.ids_with("pull_request") == ("GH-1",)
    assert snapshot.ids_with("closed_at") == ("GH-1", "GH-4")
    assert snapshot.assignments("e") == {"GH-1": _arm("e", "a"), "GH-2": _arm("e", "b")}


def test_no_documents_directory_is_an_empty_snapshot(tmp_path):
    snapshot = _documents(tmp_path).snapshot()

    assert snapshot.live_ids() == ()
    assert snapshot.assignments("e") == {}


@pytest.mark.parametrize("closed", [4, 20])
def test_a_cold_snapshot_opens_once_and_a_steady_one_only_stats(tmp_path, closed):
    build(tmp_path, live=2, closed=closed, size=2_000)
    documents = _documents(tmp_path)
    once = Counter({f"GH-{n}": 1 for n in range(1, closed + 3)})

    with counting() as cold:
        documents.snapshot()
    with counting() as steady:
        snapshot = documents.snapshot()

    assert (cold.opens, cold.stats, cold.parses) == (once, once, Counter())
    assert (steady.opens, steady.stats, steady.parses) == (Counter(), once, Counter())
    assert snapshot.live_ids() == (f"GH-{closed + 1}", f"GH-{closed + 2}")


def test_a_rewritten_document_is_read_again(tmp_path):
    _task(tmp_path, "GH-1", closed=True)
    documents = _documents(tmp_path)
    assert documents.snapshot().live_ids() == ()

    _task(tmp_path, "GH-1")
    with counting() as counts:
        snapshot = documents.snapshot()

    assert counts.opens == Counter({"GH-1": 1})
    assert snapshot.live_ids() == ("GH-1",)


def test_a_racy_document_is_read_every_time(tmp_path):
    _task(tmp_path, "GH-1", closed=True)
    documents = _documents(tmp_path, clock=time.time_ns)  # just written: inside the window
    documents.snapshot()

    with counting() as counts:
        documents.snapshot()

    assert counts.opens == Counter({"GH-1": 1})


def test_a_document_written_while_it_is_read_is_not_memoized(tmp_path, monkeypatch):
    path = _task(tmp_path, "GH-1", closed=True)
    documents = _documents(tmp_path)
    fstat = os.fstat
    calls: list[int] = []

    def writing(fd: int) -> os.stat_result:
        calls.append(fd)
        if len(calls) == 2:
            path.write_text(path.read_text(encoding="utf-8") + "more\n", encoding="utf-8")
        return fstat(fd)

    monkeypatch.setattr(os, "fstat", writing)
    documents.snapshot()

    assert len(calls) == 2
    assert documents._summaries == {}


def test_a_deleted_document_leaves_the_snapshot_and_the_memo(tmp_path):
    path = _task(tmp_path, "GH-1", closed=True)
    documents = _documents(tmp_path)
    documents.snapshot()

    path.unlink()
    snapshot = documents.snapshot()

    assert snapshot.ids_with("id") == ()
    assert documents._summaries == {}


def test_a_vanished_or_non_regular_file_is_left_out(tmp_path):
    _task(tmp_path, "GH-1")
    (tmp_path / document.relative_path("GH-2")).mkdir()
    (tmp_path / document.relative_path("GH-3")).symlink_to(tmp_path / "gone")
    snapshot = _documents(tmp_path).snapshot()

    assert snapshot.live_ids() == ("GH-1",)
    assert snapshot.ids_with("anything") == ()
    assert snapshot.assignments("e") == {}


def _broken_assignment(root: Path) -> None:
    _by_hand(root, "GH-1", "id: GH-1", f"closed_at: {CLOSED_AT}", "assignment: [broken")


def _tag_over_nothing(root: Path) -> None:
    _by_hand(root, "GH-1", "assignment: !!int ''")


def _not_a_mapping(root: Path) -> None:
    _by_hand(root, "GH-1", "id: GH-1", f"closed_at: {CLOSED_AT}", "assignment: a-string")


def _no_fence(root: Path) -> None:
    _write(root, "GH-1", f"closed_at: {CLOSED_AT}\n")


def _not_utf8(root: Path) -> None:
    _write(root, "GH-1", "").write_bytes(b"---\n\xff\n---\n")


@pytest.mark.parametrize(
    ("make", "error"),
    [
        (_broken_assignment, yaml.YAMLError),
        (_not_a_mapping, ValueError),
        (_no_fence, ValueError),
        (_not_utf8, UnicodeDecodeError),
        (_tag_over_nothing, IndexError),
        (lambda root: _by_hand(root, "GH-1", "assignment: " + "[" * 5_000), RecursionError),
        (lambda root: _by_hand(root, "GH-1", "assignment: &a {self: *a}"), RecursionError),
    ],
)
def test_a_document_that_cannot_be_summarized_is_in_every_answer(tmp_path, make, error):
    make(tmp_path)
    documents = _documents(tmp_path)

    snapshot = documents.snapshot()
    with counting() as again:
        documents.snapshot()

    assert snapshot.live_ids() == ("GH-1",)
    assert snapshot.ids_with("pull_request") == snapshot.ids_with("zz") == ("GH-1",)
    with pytest.raises(error):
        snapshot.assignments("e")
    assert again.opens == Counter({"GH-1": 1})


def test_a_file_that_cannot_be_opened_is_in_every_answer(tmp_path, monkeypatch):
    _task(tmp_path, "GH-1", closed=True)

    def refuse(*args: Any, **kwargs: Any) -> int:
        raise PermissionError("no")

    monkeypatch.setattr(os, "open", refuse)
    snapshot = _documents(tmp_path).snapshot()

    assert snapshot.live_ids() == snapshot.ids_with("zz") == ("GH-1",)
    with pytest.raises(PermissionError):
        snapshot.assignments("e")


def test_assignments_raises_the_failure_of_the_first_id(tmp_path):
    _by_hand(tmp_path, "GH-2", "assignment: a-string")
    _write(tmp_path, "GH-1", "no frontmatter")

    with pytest.raises(ValueError, match="GH-1.md: missing frontmatter"):
        _documents(tmp_path).snapshot().assignments("e")


def test_an_opaque_document_is_parsed_once_and_stays_in_every_answer(tmp_path):
    _by_hand(
        tmp_path,
        "GH-1",
        "id: GH-1",
        f"closed_at: {CLOSED_AT}",
        '"assignment": {experiment: e, arm: a}',
    )
    documents = _documents(tmp_path)

    with counting() as cold:
        documents.snapshot()
    with counting() as steady:
        snapshot = documents.snapshot()

    assert cold.parses == Counter({"GH-1": 1})
    assert (steady.opens, steady.parses) == (Counter(), Counter())
    assert snapshot.live_ids() == snapshot.ids_with("zz") == ("GH-1",)
    assert snapshot.assignments("e") == {"GH-1": _arm("e", "a")}


def test_a_repeated_assignment_is_the_one_parse_gives(tmp_path):
    _by_hand(
        tmp_path,
        "GH-1",
        "id: GH-1",
        "title: t",
        "assignment: {experiment: e, arm: a}",
        "assignment: {experiment: e, arm: b}",
    )
    documents = _documents(tmp_path)

    assert documents.snapshot().assignments("e") == {"GH-1": documents.load("GH-1")["assignment"]}


def test_mutating_a_returned_assignment_changes_no_later_answer(tmp_path):
    _task(tmp_path, "GH-1", assignment={**_arm("e", "a"), "extra": {"list": [1]}})
    documents = _documents(tmp_path)
    first = documents.snapshot()

    given = first.assignments("e")["GH-1"]
    given["arm"] = "z"
    given["extra"]["list"].append(2)

    expected = {"GH-1": {**_arm("e", "a"), "extra": {"list": [1]}}}
    assert first.assignments("e") == expected
    assert documents.snapshot().assignments("e") == expected
