import os
import threading
import time
from pathlib import Path

import pytest

from agentic import composition
from agentic.core.process.adapters.filesystem import FilesystemTaskDocuments
from agentic.core.process.adapters.filesystem import documents as filesystem_documents
from agentic.core.process.adapters.filesystem.documents import system_commit
from agentic.core.process.domain import document, task


def test_save_then_load_in_the_product_repo(tmp_path):
    documents = FilesystemTaskDocuments(tmp_path)
    state = {"id": "T-1", "title": "t", "description": "d", "sections": {"PjM": "ok"}}
    path = documents.save(state)
    assert path == tmp_path / ".agentic/tasks/T-1.md" == documents.path_for("T-1")
    loaded = documents.load("T-1")
    assert loaded["id"] == "T-1" and loaded["sections"] == {"PjM": "ok"}
    # The system's own commit goes into the frontmatter (ADR-0005).
    assert loaded["system_commit"] == system_commit()
    assert documents.load("T-2") is None  # no document yet: nothing to resume from


def test_a_custom_subdir_is_isolated_from_the_default_tasks_corpus(tmp_path):
    """The stack review's own corpus (`.agentic/stack-reviews/`, ADR-0034) lives beside
    `.agentic/tasks/`, never inside it: a document saved under one `subdir` must not
    show up in `ids()` of a documents port scoped to the other, which is what keeps
    `close --all`, `eval score` and `_bucket_documents` blind to it."""
    tasks = FilesystemTaskDocuments(tmp_path)
    reviews = FilesystemTaskDocuments(tmp_path, subdir=Path(".agentic/stack-reviews"))
    tasks.save({"id": "T-1", "title": "t", "description": "d"})
    reviews.save({"id": "stack-2026-09-24", "title": "s", "description": "d"})

    assert tasks.ids() == ["T-1"]
    assert reviews.ids() == ["stack-2026-09-24"]
    expected = tmp_path / ".agentic/stack-reviews/stack-2026-09-24.md"
    assert reviews.path_for("stack-2026-09-24") == expected
    assert tasks.load("stack-2026-09-24") is None
    assert reviews.load("T-1") is None


def test_system_commit_is_a_short_hash_or_none():
    commit = system_commit()
    assert commit is None or (len(commit) >= 7 and commit.isalnum())


def test_record_closure_writes_the_values_and_leaves_the_rest_of_the_document_untouched(tmp_path):
    documents = FilesystemTaskDocuments(tmp_path)
    state = {"id": "T-1", "title": "t", "description": "d", "sections": {"Developer": "Built."}}
    path = documents.save(state)
    before = path.read_text(encoding="utf-8")

    written = documents.record_closure("T-1", {"closed_at": "2026-09-21T10:00:00Z"})

    assert written == path
    after = path.read_text(encoding="utf-8")
    assert after != before
    loaded = documents.load("T-1")
    assert loaded["closed_at"] == "2026-09-21T10:00:00Z"
    # Nothing `save` itself would have rewritten changed: not a `save` round-trip.
    assert loaded["id"] == "T-1" and loaded["sections"] == {"Developer": "Built."}


def test_record_closure_after_save_can_rewrite_the_landing_list(tmp_path):
    """GH-242, the literal `_reopened` crash sequence: `save` a state that carries a
    `landing` list, then `record_closure` a longer one."""
    documents = FilesystemTaskDocuments(tmp_path)
    entry = {"head": "a" * 40, "step": "re_review", "refusal": "head_not_reviewed", "at": "t"}
    state = {"id": "T-1", "title": "t", "description": "d", "landing": [entry]}
    documents.save(state)
    longer = [{**entry, "cost_base": 2.5}, {**entry, "step": "rerun"}]

    documents.record_closure("T-1", {"landing": longer})

    loaded = documents.load("T-1")
    assert loaded["landing"] == longer


def test_save_writes_system_version_when_a_producer_is_given(tmp_path):
    documents = FilesystemTaskDocuments(tmp_path, system_version=lambda: "abc123+dirty")
    state = {"id": "T-1", "title": "t", "description": "d", "sections": {}}
    documents.save(state)
    assert documents.load("T-1")["system_version"] == "abc123+dirty"


def test_save_without_a_producer_writes_no_system_version_key(tmp_path):
    """A bare-constructed adapter -- the graph regression's own -- produces today's
    document plus nothing."""
    documents = FilesystemTaskDocuments(tmp_path)
    state = {"id": "T-1", "title": "t", "description": "d", "sections": {}}
    documents.save(state)
    assert "system_version" not in documents.load("T-1")


def test_write_into_copies_the_document_without_touching_where_save_keeps_it(tmp_path):
    """ADR-0011, sixth addendum: archiving commits the document on the archived task
    branch's worktree, never wherever `save` itself writes it."""
    documents = FilesystemTaskDocuments(tmp_path)
    other_root = tmp_path / "worktree"
    other_root.mkdir()
    assert documents.write_into("T-1", other_root) is None  # nothing to write yet

    state = {"id": "T-1", "title": "t", "description": "d", "sections": {"PjM": "ok"}}
    documents.save(state)
    written = documents.write_into("T-1", other_root)
    assert written == other_root / ".agentic/tasks/T-1.md"
    assert written.read_text() == documents.path_for("T-1").read_text()
    # `save`'s own file is untouched: still where it always lived.
    assert documents.path_for("T-1") == tmp_path / ".agentic/tasks/T-1.md"


def test_ids_touched_since_returns_only_documents_whose_mtime_is_in_range(tmp_path):
    import os
    from datetime import UTC, datetime

    documents = FilesystemTaskDocuments(tmp_path)
    for task_id in ("T-old", "T-new", "T-edge"):
        documents.save({"id": task_id, "title": "t", "description": "d"})
    since = datetime(2026, 10, 6, 12, 0, tzinfo=UTC)
    stamp = since.timestamp()
    os.utime(documents.path_for("T-old"), (stamp - 3600, stamp - 3600))
    os.utime(documents.path_for("T-new"), (stamp + 60, stamp + 60))
    os.utime(documents.path_for("T-edge"), (stamp, stamp))
    assert documents.ids_touched_since(since) == ["T-edge", "T-new"]


def test_ids_touched_since_never_parses_a_document_outside_the_range(tmp_path):
    import os
    from datetime import UTC, datetime

    documents = FilesystemTaskDocuments(tmp_path)
    garbage = documents.path_for("T-garbage")
    garbage.parent.mkdir(parents=True)
    garbage.write_text("\x00 not a document", encoding="utf-8")
    since = datetime(2026, 10, 6, 12, 0, tzinfo=UTC)
    os.utime(garbage, (since.timestamp() - 10, since.timestamp() - 10))
    assert documents.ids_touched_since(since) == []


def test_ids_touched_since_stays_inside_the_documents_subdir_and_with_no_dir(tmp_path):
    from datetime import UTC, datetime

    tasks = FilesystemTaskDocuments(tmp_path)
    reviews = FilesystemTaskDocuments(tmp_path, subdir=Path(".agentic/stack-reviews"))
    long_ago = datetime(2000, 1, 1, tzinfo=UTC)
    assert tasks.ids_touched_since(long_ago) == []
    reviews.save({"id": "stack-1", "title": "s", "description": "d"})
    assert tasks.ids_touched_since(long_ago) == []
    assert reviews.ids_touched_since(long_ago) == ["stack-1"]


def test_load_reads_the_product_copy_not_the_one_a_delivery_committed_on_the_branch(tmp_path):
    """GH-203: a bounded delivery commits a snapshot of the document on the task branch.
    The resume reads the product checkout's own copy, which has the status and the later
    fields, never the branch's."""
    product = tmp_path / "product"
    branch = tmp_path / "product/.agentic/worktrees/GH-1"
    state = {"id": "GH-1", "title": "t", "description": "d", "status": "integrating"}
    FilesystemTaskDocuments(product).save(state)
    FilesystemTaskDocuments(branch).save({**state, "status": "branch snapshot"})

    loaded = FilesystemTaskDocuments(product).load("GH-1")
    assert loaded is not None and loaded["status"] == "integrating"


# --- the parse cache (ADR-0063) ---------------------------------------------------------

HOUR_NS = 3_600 * 1_000_000_000


def _aged():
    """A clock an hour ahead of the filesystem's: every file written now is old enough to
    be cached, the way a closed document is for a poller that has run for a while."""
    return time.time_ns() + HOUR_NS


@pytest.fixture
def parses(monkeypatch):
    """Every `document.parse` call, in order, by the source path it was handed."""
    calls: list[object] = []
    real = document.parse

    def spy(raw, source="document"):
        calls.append(source)
        return real(raw, source)

    monkeypatch.setattr(document, "parse", spy)
    return calls


def _doc(task_id="T-1", description="d", **more):
    return {"id": task_id, "title": "t", "description": description, **more}


def _touch_later():
    time.sleep(0.02)  # past the filesystem's coarse timestamp tick


def test_an_unchanged_aged_document_is_parsed_once(tmp_path, parses):
    documents = FilesystemTaskDocuments(tmp_path, clock=_aged)
    documents.save(_doc())

    first = documents.load("T-1")
    second = documents.load("T-1")

    assert first == second and len(parses) == 1


def test_a_rewrite_of_the_same_size_with_the_mtime_restored_is_seen(tmp_path, parses):
    documents = FilesystemTaskDocuments(tmp_path, clock=_aged)
    path = documents.save(_doc(description="aaaa"))
    assert documents.load("T-1")["description"] == "aaaa"
    before = path.stat()
    _touch_later()

    path.write_text(path.read_text(encoding="utf-8").replace("aaaa", "bbbb"), encoding="utf-8")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))

    assert path.stat().st_size == before.st_size
    assert documents.load("T-1")["description"] == "bbbb"
    assert len(parses) == 2


def test_record_closure_after_a_cached_load_is_visible(tmp_path):
    documents = FilesystemTaskDocuments(tmp_path, clock=_aged)
    documents.save(_doc())
    assert "closed_at" not in documents.load("T-1")
    _touch_later()

    documents.record_closure("T-1", {"closed_at": "2026-09-21T10:00:00Z"})

    assert documents.load("T-1")["closed_at"] == "2026-09-21T10:00:00Z"


def test_a_file_inside_the_racy_window_is_parsed_on_every_load(tmp_path, parses):
    path = FilesystemTaskDocuments(tmp_path).save(_doc())
    ctime = path.stat().st_ctime_ns
    documents = FilesystemTaskDocuments(tmp_path, clock=lambda: ctime + 1_000_000_000)

    documents.load("T-1")
    documents.load("T-1")

    assert len(parses) == 2


def test_a_file_exactly_at_the_window_is_cached(tmp_path, parses):
    path = FilesystemTaskDocuments(tmp_path).save(_doc())
    ctime = path.stat().st_ctime_ns
    documents = FilesystemTaskDocuments(tmp_path, clock=lambda: ctime + 2_000_000_000)

    documents.load("T-1")
    documents.load("T-1")

    assert len(parses) == 1


def test_a_ctime_in_the_future_is_never_cached(tmp_path, parses):
    path = FilesystemTaskDocuments(tmp_path).save(_doc())
    ctime = path.stat().st_ctime_ns
    documents = FilesystemTaskDocuments(tmp_path, clock=lambda: ctime - HOUR_NS)

    documents.load("T-1")
    documents.load("T-1")

    assert len(parses) == 2


def test_mutating_what_load_returned_changes_nothing_for_the_next_load(tmp_path):
    documents = FilesystemTaskDocuments(tmp_path, clock=_aged)
    entry = {"head": "a" * 40, "step": "re_review", "refusal": "head_not_reviewed", "at": "t"}
    documents.save(_doc(sections={"PjM": "ok"}, landing=[entry]))

    for _ in range(2):  # the miss that stores, then the hit that copies
        loaded = documents.load("T-1")
        loaded["sections"]["PjM"] = "mutated"
        loaded["landing"][0]["step"] = "mutated"
        loaded["landing"].append({})
        loaded["extra"] = 1
        assert documents.load("T-1")["sections"] == {"PjM": "ok"}
        assert documents.load("T-1")["landing"] == [entry]
        assert "extra" not in documents.load("T-1")


def test_a_missing_file_is_none_until_it_is_written(tmp_path):
    documents = FilesystemTaskDocuments(tmp_path, clock=_aged)

    assert documents.load("T-1") is None
    documents.save(_doc())

    assert documents.load("T-1")["id"] == "T-1"


def test_a_malformed_file_raises_on_every_load(tmp_path, parses):
    documents = FilesystemTaskDocuments(tmp_path, clock=_aged)
    path = documents.path_for("T-1")
    path.parent.mkdir(parents=True)
    path.write_text("no frontmatter here", encoding="utf-8")

    for _ in range(2):
        with pytest.raises(ValueError, match="missing frontmatter"):
            documents.load("T-1")

    assert len(parses) == 2


def test_a_document_over_the_remaining_budget_is_returned_but_not_admitted(
    tmp_path, parses, monkeypatch
):
    documents = FilesystemTaskDocuments(tmp_path, clock=_aged)
    big = documents.save(_doc("BIG", description="x" * 2000))
    small = documents.save(_doc("SMALL"))
    monkeypatch.setattr(filesystem_documents, "BUDGET", small.stat().st_size + 10)

    assert documents.load("SMALL")["id"] == "SMALL"
    assert documents.load("BIG")["description"] == "x" * 2000
    assert documents.load("BIG")["description"] == "x" * 2000
    assert documents.load("SMALL")["id"] == "SMALL"

    # BIG parsed on both loads (never admitted) and never evicted SMALL, parsed once.
    assert [Path(str(source)).stem for source in parses] == ["SMALL", "BIG", "BIG"]
    assert big.stat().st_size > small.stat().st_size + 10


def test_a_deleted_document_is_pruned_by_ids_and_gives_its_bytes_back(tmp_path, parses):
    documents = FilesystemTaskDocuments(tmp_path, clock=_aged)
    gone = documents.save(_doc("GONE"))
    documents.save(_doc("KEPT"))
    documents.load("GONE")
    documents.load("KEPT")
    admitted = documents._admitted
    size = gone.stat().st_size

    gone.unlink()

    assert documents.ids() == ["KEPT"]
    assert documents._admitted == admitted - size
    assert set(documents._entries) == {"KEPT"}


def test_load_of_a_vanished_file_drops_its_entry(tmp_path):
    documents = FilesystemTaskDocuments(tmp_path, clock=_aged)
    path = documents.save(_doc())
    documents.load("T-1")
    path.unlink()

    assert documents.load("T-1") is None
    assert documents._entries == {} and documents._admitted == 0


def test_eight_threads_saving_loading_and_listing_see_their_own_writes(tmp_path):
    documents = FilesystemTaskDocuments(tmp_path, clock=_aged)
    errors: list[BaseException] = []

    def work(n: int) -> None:
        try:
            for i in range(25):
                # Another size each time: the aged clock bypasses the racy window, so
                # the key alone must tell the rewrites apart.
                text = "y" * (i + 1)
                documents.save(_doc(f"T-{n}", description=text))
                assert documents.load(f"T-{n}")["description"] == text
                assert f"T-{n}" in documents.ids()
                try:
                    documents.load(f"T-{(n + 1) % 8}")
                except ValueError:
                    pass  # `save` truncates in place: a neighbour caught mid-write, as before
        except BaseException as exc:  # reported on the main thread
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert documents._admitted == sum(entry.size for entry in documents._entries.values())


class _OsProxy:
    """The `os` the adapter sees, with `fstat` interposed for one descriptor: the second
    `fstat` of the file under test fires `between` first. The global `os.fstat` is never
    touched."""

    def __init__(self, target: Path, between):
        self._target = str(target)
        self._between = between
        self._fd: int | None = None
        self.calls = 0
        self.fired = False

    def __getattr__(self, name):
        return getattr(os, name)

    def open(self, path, *args, **kwargs):
        fd = os.open(path, *args, **kwargs)
        if str(path) == self._target and self._fd is None:
            self._fd = fd
        return fd

    def fstat(self, fd):
        if fd == self._fd:
            self.calls += 1
            if self.calls == 2 and not self.fired:
                self.fired = True
                self._between()
        return os.fstat(fd)


def test_a_write_between_the_two_fstats_is_not_cached(tmp_path, monkeypatch, parses):
    documents = FilesystemTaskDocuments(tmp_path, clock=_aged)
    path = documents.save(_doc(description="old"))

    def rewrite():
        path.write_text(path.read_text(encoding="utf-8").replace("old", "newer"), encoding="utf-8")

    proxy = _OsProxy(path, rewrite)
    monkeypatch.setattr(filesystem_documents, "os", proxy)

    documents.load("T-1")  # raced: must not be stored
    assert proxy.fired
    assert documents._entries == {}
    assert documents.load("T-1")["description"] == "newer"
    assert documents.load("T-1")["description"] == "newer"
    assert len(parses) == 2  # the raced read, then one that did store


def _adapter_call(source: str) -> str:
    """The text of the `FilesystemTaskDocuments(...)` construction in `source`."""
    call = source[source.index("FilesystemTaskDocuments(") :]
    return call[: call.index("),\n")]


def _passes_clock(source: str) -> bool:
    return "clock" in _adapter_call(source)


def test_composition_builds_the_adapter_without_a_clock():
    assert not _passes_clock(Path(composition.__file__).read_text(encoding="utf-8"))


def test_the_clock_guard_rejects_a_construction_that_passes_one():
    source = "documents=FilesystemTaskDocuments(\n    cfg.product_dir,\n    clock=lambda: 0,\n),\n"

    assert _passes_clock(source)


def _failure(target="comment", cls="transient", at="2026-10-28T10:00:00Z"):
    return {"target": target, "cls": cls, "at": at}


def test_tracker_failures_round_trip_as_rows_with_no_free_text(tmp_path):
    """GH-389: the document keeps a closed class, the target and a time, nothing else."""
    documents = FilesystemTaskDocuments(tmp_path)
    rows = [_failure(), _failure("label", "refused", "2026-10-28T10:01:00Z")]
    path = documents.save({"id": "T-1", "title": "t", "description": "d", "tracker_failures": rows})

    assert documents.load("T-1")["tracker_failures"] == rows
    saved = path.read_text(encoding="utf-8")
    assert "stderr" not in saved and "HTTP 502" not in saved


def test_a_document_without_tracker_failures_writes_none_and_loads_as_empty(tmp_path):
    documents = FilesystemTaskDocuments(tmp_path)
    path = documents.save({"id": "T-1", "title": "t", "description": "d"})

    assert "tracker_failures" not in path.read_text(encoding="utf-8")
    assert documents.load("T-1").get("tracker_failures", []) == []


def test_record_closure_replaces_the_tracker_failures_list_whole(tmp_path):
    """A merge child owns no state: it writes the reduced list through `record_closure`."""
    documents = FilesystemTaskDocuments(tmp_path)
    documents.save(
        {"id": "T-1", "title": "t", "description": "d", "tracker_failures": [_failure()]}
    )
    longer = [_failure(), _failure("label", "timed_out")]

    documents.record_closure("T-1", {"tracker_failures": longer})

    assert documents.load("T-1")["tracker_failures"] == longer


def test_record_closure_adds_tracker_failures_to_a_document_that_had_none(tmp_path):
    documents = FilesystemTaskDocuments(tmp_path)
    documents.save({"id": "T-1", "title": "t", "description": "d"})

    documents.record_closure("T-1", {"tracker_failures": [_failure()]})

    assert documents.load("T-1")["tracker_failures"] == [_failure()]


def _restoration(cut=3, archive="archive/run1-93e1891"):
    return {
        "archive": archive,
        "head": "a" * 40,
        "upstream": "b" * 40,
        "at": "2026-10-28T10:00:00Z",
        "landing_cut": cut,
    }


def test_restorations_round_trip_with_their_cut(tmp_path):
    """GH-406: the marker survives the document, `landing_cut` an int."""
    documents = FilesystemTaskDocuments(tmp_path)
    rows = [_restoration(), _restoration(5, "archive/run2-8e8d229")]
    documents.save({"id": "T-1", "title": "t", "description": "d", "restorations": rows})

    assert documents.load("T-1")["restorations"] == rows


def test_a_document_without_restorations_writes_none_and_loads_as_empty(tmp_path):
    documents = FilesystemTaskDocuments(tmp_path)
    path = documents.save({"id": "T-1", "title": "t", "description": "d", "restorations": []})

    assert "restorations" not in path.read_text(encoding="utf-8")
    assert documents.load("T-1").get("restorations", []) == []


# --- flakes_since (GH-464) --------------------------------------------------------------


def _flake(check="tests", at="2026-11-01T10:00:00+00:00", tests=("test_a",)):
    return {"check": check, "head": "abc", "gate": "merge", "tests": list(tests), "at": at}


def test_flakes_since_reads_the_flakes_of_the_documents_touched_since_the_cutoff(tmp_path):
    import os
    from datetime import UTC, datetime

    documents = FilesystemTaskDocuments(tmp_path)
    base = {"title": "t", "description": "d"}
    documents.save({**base, "id": "T-new", "flakes": [_flake()]})
    documents.save({**base, "id": "T-old", "flakes": [_flake("lint")]})
    documents.save({**base, "id": "T-none"})
    cutoff = datetime(2026, 10, 6, 12, 0, tzinfo=UTC)
    os.utime(documents.path_for("T-new"), (cutoff.timestamp() + 60,) * 2)
    os.utime(documents.path_for("T-none"), (cutoff.timestamp() + 60,) * 2)
    os.utime(documents.path_for("T-old"), (cutoff.timestamp() - 60,) * 2)
    assert documents.flakes_since(cutoff) == {"T-new": [_flake()]}


def test_flakes_since_skips_an_old_file_before_parsing_and_an_unreadable_one_after(tmp_path):
    import os
    from datetime import UTC, datetime

    documents = FilesystemTaskDocuments(tmp_path)
    cutoff = datetime(2026, 10, 6, 12, 0, tzinfo=UTC)
    stamp = cutoff.timestamp()
    garbage_old = documents.path_for("T-garbage-old")
    garbage_old.parent.mkdir(parents=True)
    garbage_old.write_text("\x00 not a document", encoding="utf-8")
    os.utime(garbage_old, (stamp - 10, stamp - 10))
    garbage_new = documents.path_for("T-garbage-new")
    garbage_new.write_text("---\n: : [unclosed\n---\n", encoding="utf-8")
    os.utime(garbage_new, (stamp + 10, stamp + 10))
    wrong_shape = documents.path_for("T-shape")
    wrong_shape.write_text("---\nid: T-shape\nflakes: not-a-list\n---\n", encoding="utf-8")
    os.utime(wrong_shape, (stamp + 10, stamp + 10))
    assert documents.flakes_since(cutoff) == {}


def test_flakes_since_with_no_documents_dir_is_empty(tmp_path):
    from datetime import UTC, datetime

    assert FilesystemTaskDocuments(tmp_path).flakes_since(datetime(2000, 1, 1, tzinfo=UTC)) == {}


def test_a_restarted_task_whose_live_document_lost_the_old_flakes_contributes_nothing(tmp_path):
    """ADR-0078: a restart archives the old run and the live document starts without its
    `flakes`: the count is local to what is on disk now, so it under-counts, never over."""
    from datetime import UTC, datetime

    documents = FilesystemTaskDocuments(tmp_path)
    base = {"title": "t", "description": "d", "id": "T-1"}
    documents.save({**base, "flakes": [_flake()]})
    documents.save(base)  # the restart rewrote the document without the old run's flakes
    assert documents.flakes_since(datetime(2000, 1, 1, tzinfo=UTC)) == {}


# --- status (GH-1554) -------------------------------------------------------------------


def test_status_reads_the_status_of_a_document(tmp_path):
    documents = FilesystemTaskDocuments(tmp_path)
    documents.save(_doc(status="split"))

    assert documents.status("T-1") == "split"


def test_status_of_a_missing_document_is_none(tmp_path):
    assert FilesystemTaskDocuments(tmp_path).status("T-1") is None


@pytest.mark.parametrize(
    "text",
    ["---\n: : [unclosed\n---\n", "---\n- status\n- split\n---\n"],
    ids=["broken yaml", "frontmatter is a list"],
)
def test_status_of_a_document_that_cannot_be_parsed_is_none(tmp_path, text):
    documents = FilesystemTaskDocuments(tmp_path)
    path = documents.path_for("T-1")
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")

    assert documents.status("T-1") is None


def test_status_that_is_not_a_string_is_none(tmp_path):
    documents = FilesystemTaskDocuments(tmp_path)
    path = documents.path_for("T-1")
    path.parent.mkdir(parents=True)
    path.write_text("---\nid: T-1\nstatus: 7\n---\n", encoding="utf-8")

    assert documents.status("T-1") is None


def test_a_ci_escalation_entry_with_its_timing_and_jobs_round_trips_unchanged(tmp_path):
    """GH-467: the CI timing of a `no_verdict` escalation (jobs included) survives a save and a
    load, and a record carrying one writes back exactly what it was given."""
    timing = {
        "pushed_at": "2026-11-06T10:00:00+00:00",
        "node_started_at": "2026-11-06T09:59:00+00:00",
        "run_started_at": None,
        "run_ended_at": None,
        "verdict": "no_verdict",
        "jobs": [{"name": "check", "duration_s": 12.5}],
    }
    log = [
        {"kind": "escalation", "value": "ci", "at": "2026-11-06T10:30:00+00:00", "ci": timing},
        {"kind": "escalation", "value": "cap"},
    ]
    documents = FilesystemTaskDocuments(tmp_path)
    state = {"id": "T-1", "title": "t", "description": "d", "pause_log": log}
    documents.save(state)

    loaded = documents.load("T-1")
    assert loaded["pause_log"] == log
    documents.save(loaded)
    assert documents.load("T-1")["pause_log"] == log


def test_format_issue_round_trips_through_the_document_and_resume(tmp_path):
    """GH-1011: the records survive `save`/`load`, `format_issue_for` finds each url on the
    resumed state, whole rows only are kept, and an old document without `value_len` loads."""
    from agentic.core.process.application.resume import state_from
    from agentic.core.process.domain.task import format_issue_for

    documents = FilesystemTaskDocuments(tmp_path)
    at = "2026-11-20T00:00:00+00:00"
    failure = {"role": "r", "attempt": 1, "error": "e", "cost_usd": 0.0, "session_id": "s"}
    state = {
        "id": "T-9",
        "title": "t",
        "description": "d",
        "sections": {},
        "failures": [failure],
        "format_issue": [
            {"rule": "unmapped", "url": "https://github.com/o/r/issues/3", "at": at},
            {"rule": "output_missing", "url": "https://github.com/o/r/issues/4", "at": at},
            {"rule": "not_a_rule", "url": "https://github.com/o/r/issues/5", "at": at},
            {"rule": "schema_invalid", "url": 7, "at": at},
            {"rule": "part_over_budget", "url": "https://github.com/o/r/issues/6", "at": ""},
        ],
    }
    documents.save(state)
    loaded = documents.load("T-9")
    assert loaded is not None
    assert [r["rule"] for r in loaded["format_issue"]] == ["unmapped", "output_missing"]
    resumed = state_from(loaded)
    unmapped = format_issue_for(resumed["format_issue"], "unmapped")
    missing = format_issue_for(resumed["format_issue"], "output_missing")
    assert unmapped is not None and unmapped["url"].endswith("/3")
    assert missing is not None and missing["url"].endswith("/4")
    assert format_issue_for(resumed["format_issue"], "schema_invalid") is None
    assert "value_len" not in resumed["failures"][0]


def _run(**extra):
    return {
        "role": "Developer",
        "section": "Developer",
        "version": 1,
        "session_id": "s",
        "model": "m",
        "cost_usd": 0.5,
        "cost_by_model": {"m": 0.5},
        "turns": 3,
        **extra,
    }


def test_the_forms_of_a_run_round_trip_and_a_document_saved_without_them_still_loads(tmp_path):
    """ADR-0041: `forms` and `forms_dropped` are optional on read."""
    documents = FilesystemTaskDocuments(tmp_path)
    form = {"check": "tests", "mode": "full", "cause": "fallback_glob", "via": "gate"}
    with_forms = _run(forms=[form], forms_dropped=2)
    documents.save({"id": "T-1", "title": "t", "description": "d", "runs": [with_forms]})
    assert documents.load("T-1")["runs"][0]["forms"] == [form]
    assert documents.load("T-1")["runs"][0]["forms_dropped"] == 2

    path = documents.save({"id": "T-2", "title": "t", "description": "d", "runs": [_run()]})
    assert "forms" not in path.read_text(encoding="utf-8")
    loaded = documents.load("T-2")["runs"][0]
    assert "forms" not in loaded and "forms_dropped" not in loaded


def test_the_green_heads_of_a_run_survive_a_save_and_a_document_without_them_loads_empty(tmp_path):
    """GH-1126: `RoleRun.green_heads` round trips through `save`; an older run reads empty."""
    documents = FilesystemTaskDocuments(tmp_path)
    greens = {"tests": "a" * 40, "lint": "b" * 40}
    documents.save(
        {"id": "T-1", "title": "t", "description": "d", "runs": [_run(green_heads=greens)]}
    )
    assert documents.load("T-1")["runs"][0]["green_heads"] == greens

    documents.save({"id": "T-2", "title": "t", "description": "d", "runs": [_run()]})
    loaded = documents.load("T-2")
    assert "green_heads" not in loaded["runs"][0]
    older = {**loaded["runs"][0], "section": "Developer: a", "slug": "developer"}
    assert task.green_heads_for({**loaded, "runs": [older]}, "a") == {}


def test_two_concurrent_closures_on_different_keys_both_survive(tmp_path, monkeypatch):
    documents = FilesystemTaskDocuments(tmp_path)
    documents.save({"id": "T-1", "title": "t", "description": "d"})
    real = document.record_closure
    first_has_read, second_done = threading.Event(), threading.Event()

    def held(raw, values):
        if "closed_at" in values:
            first_has_read.set()
            # Without the lock the second call finishes here; with it, this times out.
            second_done.wait(timeout=0.5)
        return real(raw, values)

    monkeypatch.setattr(document, "record_closure", held)

    def second():
        documents.record_closure("T-1", {"split_closed_at": "2026-11-19T11:00:00Z"})
        second_done.set()

    one = threading.Thread(
        target=documents.record_closure, args=("T-1", {"closed_at": "2026-11-19T10:00:00Z"})
    )
    other = threading.Thread(target=second)
    one.start()
    assert first_has_read.wait(timeout=10)
    other.start()
    one.join(timeout=10)
    other.join(timeout=10)

    loaded = documents.load("T-1")
    assert loaded["closed_at"] == "2026-11-19T10:00:00Z"
    assert loaded["split_closed_at"] == "2026-11-19T11:00:00Z"
    assert documents.ids() == ["T-1"]


def test_record_closure_on_a_missing_document_raises_and_leaves_no_sidecar(tmp_path):
    documents = FilesystemTaskDocuments(tmp_path)

    with pytest.raises(FileNotFoundError):
        documents.record_closure("T-1", {"closed_at": "2026-11-19T10:00:00Z"})

    assert list(tmp_path.iterdir()) == []
