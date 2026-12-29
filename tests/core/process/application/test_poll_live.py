"""GH-1499: the round's gatherers read one `LiveTasks` snapshot. Same answers and writes as the
walk they replace, and a closed document costs no parse. Counts only, never wall time."""

from __future__ import annotations

import os
from collections import Counter
from pathlib import Path

import pytest
import yaml

from agentic import cli
from agentic.core.process.adapters.filesystem import FilesystemTaskDocuments
from agentic.core.process.application import poll, reflect_run
from agentic.core.process.application.dry_run import read_only_ports
from agentic.core.process.application.ports import IssueState, Ports, Upstream
from agentic.core.process.domain import document
from tests.core.process.application.test_format_release import _Locks as FreeLocks
from tests.core.process.application.test_poll import _cfg, _round
from tests.core.process.application.test_poll_arm import _declaration
from tests.core.process.application.test_poll_live_characterization import (
    CLOSED_AT,
    GATHERERS,
    NOW,
    changed,
    corpus,
    ports_over,
    pr,
    round_over,
    round_ports,
    texts,
)
from tests.fakes import FakeExperimentFile, FakeLauncher, MemoryRunRegistry, memory_ports
from tests.live_tasks_corpus import Counts, aged, build, counting


@pytest.mark.parametrize("name", GATHERERS)
def test_a_gatherer_answers_and_writes_the_same_with_a_snapshot(tmp_path, name):
    found = []
    for live in (False, True):
        root = tmp_path / str(live)
        documents = corpus(root)
        ports = ports_over(documents)
        before = texts(root)
        more = {"snapshot": documents.snapshot()} if live else {}
        answer = GATHERERS[name](ports, root, **more)
        written = changed(root, before)
        found.append((answer, {task_id: texts(root)[task_id] for task_id in written}))

    assert found[0] == found[1]


def test_a_closed_document_with_broken_yaml_is_skipped_only_with_a_snapshot(tmp_path):
    documents = FilesystemTaskDocuments(tmp_path, clock=aged)
    path = tmp_path / document.TASKS_SUBDIR / "GH-9.md"
    path.parent.mkdir(parents=True)
    path.write_text(f"---\nid: GH-9\ntitle: [unclosed\nclosed_at: {CLOSED_AT}\n---\n", "utf-8")
    ports = memory_ports(documents=documents)

    assert poll.gather_closes(ports, snapshot=documents.snapshot()) == []
    with pytest.raises(yaml.YAMLError):
        poll.gather_closes(ports)


def test_a_dry_round_takes_the_snapshot_without_being_refused(tmp_path):
    ports = round_ports(tmp_path)
    wrapped = read_only_ports(ports, MemoryRunRegistry(), FreeLocks(), None)
    ro_ports, registry, lock, _, log = wrapped

    _round(_cfg(tmp_path), ro_ports, registry, FakeLauncher(), NOW, lock=lock, dry_run=True)

    assert log.refused == []


@pytest.mark.parametrize("live", [False, True], ids=["walk", "snapshot"])
def test_a_closed_task_whose_hold_the_round_releases_is_retaken_in_that_round(tmp_path, live):
    # The release rewrites the document without `closed_at`, after the round's snapshot.
    ports = round_ports(tmp_path, numbers=(6,), live=live)

    lines, _ = round_over(tmp_path, ports)

    assert lines == [
        "agentic: poll: #6 format hold released (schema_invalid)",
        "agentic: poll: resume #6 -> pid 4242",
    ]


LIVE_IDS = 3


def _sized(root: Path, closed: int) -> Ports:
    """`closed` closed tasks (GH-1 on), then three live ones, two of them with a pull request."""
    build(root, live=LIVE_IDS, closed=closed, size=2_000)
    documents = FilesystemTaskDocuments(root, clock=aged)
    for number in (closed + 1, closed + 2):
        documents.save(
            {"id": f"GH-{number}", "title": "t", "description": "d", "pull_request": pr(2)}
        )
    # Old history: the lane record reads the documents written in the last days.
    for number in range(1, closed + 1):
        os.utime(documents.path_for(f"GH-{number}"), (0, 0))
    ports = ports_over(documents, live=documents, experiment=FakeExperimentFile(_declaration()))
    ports.workspace.upstream_answer = Upstream("origin/master", "a" * 40, None)
    ports.tracker.states[2] = IssueState("OPEN", "", (), None)
    return ports


def _split(counts: Counts, closed: int) -> tuple[list[int], int, list[int], list[int]]:
    """Opens per closed document and parses of them; opens and parses of each live one."""
    old = [f"GH-{n}" for n in range(1, closed + 1)]
    new = [f"GH-{n}" for n in range(closed + 1, closed + LIVE_IDS + 1)]

    def of(seen: Counter[str], ids: list[str]) -> list[int]:
        return [seen[task_id] for task_id in ids]

    return (
        of(counts.opens, old),
        sum(of(counts.parses, old)),
        of(counts.opens, new),
        of(counts.parses, new),
    )


@pytest.mark.parametrize("warm", [False, True], ids=["first round", "after a warm-up"])
def test_an_idle_round_costs_the_same_at_n_and_5n_closed(tmp_path, monkeypatch, warm):
    # `reflect_run.pending` loads every document: out of scope (GH-1499).
    monkeypatch.setattr(reflect_run, "pending", lambda *a, **k: [])
    live_costs = []
    for closed in (8, 40):
        root = tmp_path / str(closed)
        ports = _sized(root, closed)
        registry, launcher = MemoryRunRegistry(), FakeLauncher()
        if warm:
            _round(_cfg(root), ports, registry, launcher, NOW, lock=FreeLocks())

        with counting() as counts:
            _round(_cfg(root), ports, registry, launcher, NOW, lock=FreeLocks())

        opens, parses, live_opens, live_parses = _split(counts, closed)
        assert (opens, parses) == ([0 if warm else 1] * closed, 0)
        # Sorted: the ids sort as text, so which live task is visited first differs by size.
        live_costs.append((sorted(live_opens), sorted(live_parses)))

    assert live_costs[0] == live_costs[1]


def test_the_cli_eval_set_read_costs_the_same_at_n_and_5n_closed(tmp_path):
    live_costs = []
    for closed in (8, 40):
        root = tmp_path / str(closed)
        build(root, live=LIVE_IDS, closed=closed, size=2_000)
        documents = FilesystemTaskDocuments(root, clock=aged)
        ports = memory_ports(documents=documents, live=documents)

        for expected in (1, 0):  # cold, then warm
            with counting() as counts:
                assert cli._round_eval_set(ports, Upstream("HEAD", None, None)) == frozenset()

            opens, parses, live_opens, live_parses = _split(counts, closed)
            assert (opens, parses) == ([expected] * closed, 0)
            live_costs.append((sorted(live_opens), sorted(live_parses)))

    assert live_costs[:2] == live_costs[2:]
