"""Baseline of what `landing_sync.sync_master` does today (GH-1463), with every expected value
written as a literal. It is a record of today's behaviour, not a statement of what is right: the
next part of the split moves a mechanical re-integration into the step, and these literals show
what moved.

The three scenes are driven through `landing.land`, so the step choice is pinned too: a
conflict-lane member whose conflict is only under the product's `docs.paths`, over two successive
upstream shas; a clean merge where both the branch and master's gain touched `docs.paths`; and a
clean merge with nothing docs-owned on either side."""

from __future__ import annotations

from agentic.core.process.application import landing
from agentic.core.process.application.ports import Upstream, UpstreamMerge
from agentic.core.process.domain import landing as landing_rules
from agentic.core.process.domain.docs import Docs
from tests.core.process.application.test_landing_sync import (
    LIVE,
    NEW,
    _behind,
    _diffs,
    _document,
    _redeliver,
    _reviewed_again,
    _unit,
    _World,
)
from tests.core.process.application.test_poll import _cfg
from tests.core.process.application.test_poll_merge import HEAD, MASTER, _ports
from tests.fakes import MERGE_BASE

MASTER_2 = "9" * 40
NEW_2 = "8" * 40
CLOCK = "2026-10-14T00:00:00+00:00"
"""The clock `land` is given; the stamps the step takes from the wall clock are only asserted
to be there (`_stable`)."""
WALL_CLOCK_KEYS = ("resolved_at", "resume_spawned_at")
DOCS = Docs("make docs", ("docs/gen/**",), mode="commit")


def _land(ports, world, tmp_path, *, master: str, turn) -> landing.LandResult:
    return landing.land(
        "GH-5",
        _cfg(tmp_path),
        ports,
        world.locks,
        Upstream("origin/master", master, None),
        frozenset(),
        world.lines.append,
        clock=lambda: CLOCK,
        live=LIVE,
        resume=world.resume,
        turn=turn,
    )


def _heads_pushed(ports) -> list[str]:
    """Makes the fake worktree's head move with each clean merge and answers the list each push
    appends the head it published to."""
    workspace = ports.workspace
    merge, push = workspace.merge_upstream_into, workspace.push
    at = [HEAD]
    published: list[str] = []

    def merged(path, sha):
        result = merge(path, sha)
        if result.clean:
            at[0] = result.head
        return result

    def pushed(branch, *, lease=None):
        push(branch, lease=lease)
        published.append(at[0])

    workspace.full_head = lambda path: at[0]
    workspace.merge_upstream_into = merged
    workspace.push = pushed
    return published


def _stable(entries) -> list[dict]:
    """The `landing` entries without their wall-clock stamps, each of which must be set."""
    assert all(entry[key] for entry in entries for key in WALL_CLOCK_KEYS if key in entry)
    return [{k: v for k, v in entry.items() if k not in WALL_CLOCK_KEYS} for entry in entries]


def _sessions(ports, upstream: str) -> tuple[int, int]:
    counted = landing_rules.conflict_lane_sessions(_document(ports).get("landing", []), upstream)
    return counted.on_sha, counted.total


def test_a_lane_member_with_a_docs_only_conflict_spends_a_session_on_each_upstream_sha(tmp_path):
    ports = _ports(5, checks=False)
    ports.stack.declared_docs = DOCS
    ports.workspace.upstream_merges[MASTER] = UpstreamMerge(False, ("docs/gen/a.md",), HEAD)
    ports.workspace.conflict_answers[(HEAD, MASTER)] = True
    ports.workspace.conflict_probe_paths[(HEAD, MASTER)] = ("docs/gen/a.md",)
    world = _World(ports, tmp_path)

    first = _land(ports, world, tmp_path, master=MASTER, turn="conflict_lane")

    assert (first.kind, first.step) == ("dispatched", "sync_master")
    [entry] = _document(ports)["landing"]
    assert "resume_spawned_at" in entry and "resolved_at" not in entry
    assert _stable([entry]) == [
        {
            "head": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "step": "sync_master",
            "refusal": "merge_conflict",
            "at": "2026-10-14T00:00:00+00:00",
            "upstream": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            "conflict_lane": True,
            "cost_base": 0.0,
            "runs_base": 0,
            "resume_spawns": 1,
        }
    ]
    assert _sessions(ports, MASTER) == (1, 1)
    assert _sessions(ports, MASTER_2) == (0, 1)
    assert _unit(ports)["status"] == "returned"
    assert "docs/gen/a.md" in _unit(ports)["reason"]
    assert ports.workspace.pushes == []
    assert ports.workspace.path_commits == []
    assert ports.commands.ran == []
    assert world.resumed == [5]
    assert "reintegrations" not in _document(ports)

    # The Developer pass the resume would run: reviewed again on `NEW` and re-delivered.
    ports.workspace.ancestors.add(MASTER)
    _reviewed_again(ports)
    _redeliver(ports, tmp_path)
    ports.workspace.pushes.clear()  # the delivery's own push, not the step's
    ports.workspace.upstream_merges[MASTER_2] = UpstreamMerge(False, ("docs/gen/a.md",), NEW)
    ports.workspace.conflict_answers[(NEW, MASTER_2)] = True
    ports.workspace.conflict_probe_paths[(NEW, MASTER_2)] = ("docs/gen/a.md",)

    second = _land(ports, world, tmp_path, master=MASTER_2, turn="conflict_lane")

    assert (second.kind, second.step) == ("dispatched", "sync_master")
    entries = _document(ports)["landing"]
    assert [e["step"] for e in entries] == ["sync_master", "sync_master"]
    assert "resolved_at" in entries[0] and "resolved_at" not in entries[1]
    assert (entries[1]["head"], entries[1]["upstream"], entries[1]["conflict_lane"]) == (
        "dddddddddddddddddddddddddddddddddddddddd",
        "9999999999999999999999999999999999999999",
        True,
    )
    assert _sessions(ports, MASTER) == (1, 2)
    assert _sessions(ports, MASTER_2) == (1, 2)
    assert _unit(ports)["status"] == "returned"
    assert "9999999999999999999999999999999999999999" in _unit(ports)["reason"]
    assert ports.workspace.pushes == []
    assert ports.workspace.path_commits == []
    assert ports.commands.ran == []
    assert world.resumed == [5, 5]
    assert "reintegrations" not in _document(ports)


def test_a_clean_merge_over_docs_on_both_sides_is_pushed_as_merged_with_no_regeneration(
    tmp_path,
):
    ports, world = _behind(tmp_path)
    ports.stack.declared_docs = DOCS
    _diffs(ports, merged=("docs/gen/a.md",), own=("docs/gen/b.md",))
    ports.workspace.gains[(MERGE_BASE, MASTER)] = ("docs/gen/a.md",)
    ports.workspace.touched_by[(MASTER, HEAD)] = ("docs/gen/b.md",)
    published = _heads_pushed(ports)

    result = _land(ports, world, tmp_path, master=MASTER, turn="head")

    assert (result.kind, result.step) == ("dispatched", "sync_master")
    _assert_carried_and_pushed(ports, world, published)


def test_a_clean_merge_with_nothing_docs_owned_is_pushed_as_merged(tmp_path):
    ports, world = _behind(tmp_path)
    ports.stack.declared_docs = DOCS
    _diffs(ports, merged=("upstream.py",), own=("feature.py",))
    published = _heads_pushed(ports)

    result = _land(ports, world, tmp_path, master=MASTER, turn="head")

    assert (result.kind, result.step) == ("dispatched", "sync_master")
    _assert_carried_and_pushed(ports, world, published)


def _assert_carried_and_pushed(ports, world, published: list[str]) -> None:
    """What both clean scenes do today: one resolved `sync_master` entry, one push of the merge
    commit with no lease, the verdict carried, nothing regenerated and no row."""
    [entry] = _document(ports)["landing"]
    assert "resolved_at" in entry
    assert _stable([entry]) == [
        {
            "head": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "step": "sync_master",
            "refusal": "attempts_exhausted",
            "at": "2026-10-14T00:00:00+00:00",
            "upstream": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            "cost_usd": 0.0,
        }
    ]
    [scope] = _document(ports)["review_scopes"]
    assert (scope["scope"], scope["cause"]) == ("carried", "clean")
    assert published == ["dddddddddddddddddddddddddddddddddddddddd"]
    assert ports.workspace.pushes == [("agentic/GH-5", None)]
    assert _unit(ports)["reviewed_head"] == "dddddddddddddddddddddddddddddddddddddddd"
    assert ports.workspace.path_commits == []
    assert ports.workspace.commits == []
    assert ports.commands.ran == []
    assert world.resumed == []
    assert "reintegrations" not in _document(ports)
    assert _sessions(ports, MASTER) == (0, 0)
