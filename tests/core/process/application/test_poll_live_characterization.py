"""GH-1499: what the round's gatherers answer and write over a mixed corpus of real documents.
Recorded before they read the `LiveTasks` snapshot: these tests stay unedited after it."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from agentic.core.process.adapters.filesystem import FilesystemTaskDocuments
from agentic.core.process.adapters.filesystem.documents import RACY_WINDOW_NS
from agentic.core.process.application import format_release, poll
from agentic.core.process.application.format_release import FormatReleaseCarry
from agentic.core.process.application.ports import (
    IssueComment,
    IssueState,
    LaunchAttempt,
    Ports,
    PullRequest,
    Upstream,
)
from agentic.core.process.domain import document, experiment, rate_limit
from agentic.shared.configuration import Configuration
from tests.core.process.application.test_format_release import _Locks as FreeLocks
from tests.core.process.application.test_poll import _round, _TrackerWithPullRequest
from tests.core.process.application.test_poll_arm import _declaration
from tests.fakes import (
    FakeExperimentFile,
    FakeFormatFixReads,
    FakeLauncher,
    MemoryRunRegistry,
    memory_ports,
)

T0 = datetime(2026, 11, 22, 10, 0, tzinfo=UTC)
NOW = T0 + timedelta(days=1)
STAMP = "2026-11-23T10:00:00Z"
CLOSED_AT = "2026-10-01T00:00:00Z"
URL = "https://github.com/o/r/issues/50"
SHA = "a" * 40
RULE = "schema_invalid"
HOLD = {"rule": RULE, "cause": "rule_spent", "at": "2026-11-22T10:00:00Z"}
NOTED = {**HOLD, "noted_at": "2026-11-22T10:01:00Z", "issue_url": URL}
EXPERIMENT = "light-vs-default"


def pr(number: int) -> str:
    return f"https://github.com/o/r/pull/{number}"


def _pull_request(state: str) -> PullRequest:
    merged = state == "MERGED"
    return PullRequest(
        state=state,
        created_at="2026-10-01T00:00:00Z",
        merged_at="2026-10-02T00:00:00Z" if merged else None,
        commits=(),
        merge_commit="c0ffee" if merged else None,
    )


def _format_pause(**more: Any) -> dict[str, Any]:
    log: list[dict[str, Any]] = [
        {"kind": "resumed", "at": "2026-11-22T09:00:00Z"},
        {"kind": "failure", "value": "schema", "section": "S0", "rule": RULE},
        {"kind": "escalation", "value": "failure"},
    ]
    return {"escalated": "Tech Lead failed", "pause_log": log, **more}


def _limited() -> dict[str, Any]:
    patch = rate_limit.rate_limit_pause_patch({"pause_log": []}, resets_at=None, at=T0.isoformat())
    return dict(patch)


def _given(arm: str) -> dict[str, Any]:
    return {"experiment": EXPERIMENT, "arm": arm, "switches": {}}


CORPUS: dict[int, dict[str, Any]] = {
    1: {"pull_request": pr(1), "assignment": _given("control")},  # live, merged
    2: {"status": "ready_for_review", "pull_request": pr(2)},
    3: _format_pause(),  # escalated, a retake left
    4: _format_pause(format_retakes={RULE: 2}, format_hold=NOTED),
    5: _format_pause(format_retakes={RULE: 2}, pull_request=pr(5), closed_at=CLOSED_AT),
    6: _format_pause(format_retakes={RULE: 2}, format_hold=NOTED, closed_at=CLOSED_AT),
    7: {"assignment": _given("light"), "closed_at": CLOSED_AT},
    10: _format_pause(format_retakes={RULE: 2}),  # escalated, the hold is due
    11: _limited(),
    12: {**_limited(), "closed_at": CLOSED_AT},
    8: {"pull_request": pr(8)},  # written last: the one inside the racy window
}
UNREADABLE = "---\nid: GH-9\ntitle: [unclosed\n---\n\nbody\n"


def corpus(
    root: Path, *, numbers: tuple[int, ...] = tuple(CORPUS), unreadable: bool = False
) -> FilesystemTaskDocuments:
    """The documents of `numbers` on disk, GH-8 alone inside the racy window of the clock."""
    documents = FilesystemTaskDocuments(root)
    for number in (n for n in CORPUS if n in numbers):
        if number == 8:
            time.sleep(0.05)  # so the others' ctime is older than GH-8's
        state = dict(CORPUS[number])
        closed_at = state.pop("closed_at", None)
        documents.save({"id": f"GH-{number}", "title": "t", "description": "d", **state})
        if closed_at is not None:
            documents.record_closure(f"GH-{number}", {"closed_at": closed_at})
    if unreadable:
        (root / document.TASKS_SUBDIR / "GH-9.md").write_text(UNREADABLE, encoding="utf-8")
    if 8 in numbers:
        young = documents.path_for("GH-8").stat().st_ctime_ns + RACY_WINDOW_NS - 1
        documents.clock = lambda: young
    return documents


def ports_over(documents: FilesystemTaskDocuments, **over: Any) -> Ports:
    states = {"1": "MERGED", "2": "OPEN", "5": "MERGED", "8": "OPEN"}
    tracker = _TrackerWithPullRequest({pr(int(n)): _pull_request(s) for n, s in states.items()})
    for number in (3, 4, 5, 6, 10):
        tracker.timestamped[f"GH-{number}"] = [_comment("Escalated: Tech Lead failed")]
    ports = memory_ports(
        tracker=tracker,
        documents=documents,
        now=lambda: STAMP,
        format_fixes=FakeFormatFixReads(
            {URL: IssueState("CLOSED", "COMPLETED", (), SHA)}, {SHA: True}
        ),
        **over,
    )
    ports.workspace.upstream_answer = Upstream("HEAD", None, None)
    return ports


def _comment(body: str) -> IssueComment:
    return IssueComment(body, "2026-11-22T10:00:00Z")


def texts(root: Path) -> dict[str, str]:
    return {p.stem: p.read_text("utf-8") for p in (root / document.TASKS_SUBDIR).glob("*.md")}


def changed(root: Path, before: dict[str, str]) -> set[str]:
    return {task_id for task_id, text in texts(root).items() if before.get(task_id) != text}


def _cfg(root: Path) -> Configuration:
    return Configuration(product_dir=root)


def _registry() -> MemoryRunRegistry:
    registry = MemoryRunRegistry()
    registry.attempts[("product", 20)] = LaunchAttempt(T0, 1, "light")
    return registry


def arms(ports: Ports, **more: Any) -> dict[str, int]:
    declaration = experiment.parse_experiment(_declaration(), "experiment")
    queued = {1: {**CORPUS[1], "assignment": _given("light")}, 20: None}
    return poll._arm_counts(declaration, ports, _registry(), "product", queued, **more)


# Each gatherer over a corpus: what it answers, `more` handed through to it (`snapshot=` once
# it takes one).
def _rate_limits(ports: Ports, root: Path, **more: Any) -> list[str]:
    out: list[str] = []
    poll.rate_limit_escalations(_cfg(root), ports, NOW, lambda _: False, out, **more)
    return out


def _candidates(ports: Ports, **more: Any) -> list[tuple[str, int, bool]]:
    found = poll._landing_candidates(
        ports, frozenset({5}), frozenset({"GH-2"}), FreeLocks(), **more
    )
    return [(task_id, number, assessable) for task_id, number, _, assessable in found]


GATHERERS: dict[str, Callable[..., Any]] = {
    "gather_closes": lambda ports, root, **more: poll.gather_closes(ports, **more),
    "awaiting_merge": lambda ports, root, **more: poll.awaiting_merge(ports, **more),
    "_landing_candidates": lambda ports, root, **more: _candidates(ports, **more),
    "gather_resumes": lambda ports, root, **more: [
        (r.issue, r.reason) for r in poll.gather_resumes(ports, NOW, **more)
    ],
    "hold_format_failures": lambda ports, root, **more: poll.hold_format_failures(
        ports, FreeLocks(), set(), **more
    ),
    "rate_limit_escalations": _rate_limits,
    "release_fixed_holds": lambda ports, root, **more: format_release.release_fixed_holds(
        ports, FreeLocks(), lambda _: True, FormatReleaseCarry(), **more
    ),
    "_arm_counts": lambda ports, root, **more: arms(ports, **more),
}

# The answer and the documents written, as recorded.
RECORDED: dict[str, tuple[Any, set[str]]] = {
    "gather_closes": ([1], set()),
    "awaiting_merge": (True, set()),
    "_landing_candidates": ([("GH-1", 1, True), ("GH-2", 2, False), ("GH-8", 8, True)], set()),
    "gather_resumes": ([(3, "schema")], set()),
    "hold_format_failures": (["agentic: poll: #10 format hold (schema_invalid)"], {"GH-10"}),
    "rate_limit_escalations": (
        ["agentic: poll: #11 github rate limit persisted -> left to the human"],
        {"GH-11"},
    ),
    "release_fixed_holds": (
        [
            "agentic: poll: #4 format hold released (schema_invalid)",
            "agentic: poll: #6 format hold released (schema_invalid)",
        ],
        {"GH-4", "GH-6"},
    ),
    "_arm_counts": ({"light": 3}, set()),
}


@pytest.mark.parametrize("name", GATHERERS)
def test_each_gatherer_answers_and_writes_as_recorded(tmp_path, name):
    ports = ports_over(corpus(tmp_path))
    before = texts(tmp_path)

    answer = GATHERERS[name](ports, tmp_path)

    assert (answer, changed(tmp_path, before)) == RECORDED[name]


def test_closed_pull_requests_alone_await_no_merge(tmp_path):
    ports = ports_over(corpus(tmp_path, numbers=(5, 7)))

    assert poll.awaiting_merge(ports) is False


def test_release_fixed_holds_releases_a_closed_document_with_a_noted_hold(tmp_path):
    ports = ports_over(corpus(tmp_path, numbers=(6,)))

    assert ports.documents.load("GH-6")["closed_at"] == CLOSED_AT

    lines = GATHERERS["release_fixed_holds"](ports, tmp_path)

    assert lines == ["agentic: poll: #6 format hold released (schema_invalid)"]
    assert not ports.documents.load("GH-6").get("format_hold")


@pytest.mark.parametrize("name", GATHERERS)
def test_a_live_unreadable_document_raises(tmp_path, name):
    ports = ports_over(corpus(tmp_path, numbers=(7,), unreadable=True))

    with pytest.raises(yaml.YAMLError):
        GATHERERS[name](ports, tmp_path)


def round_over(root: Path, ports: Ports, **more: Any) -> tuple[list[str], FakeLauncher]:
    launcher = FakeLauncher()
    lines = _round(_cfg(root), ports, _registry(), launcher, NOW, lock=FreeLocks(), **more)
    return lines, launcher


def round_ports(root: Path, *, live: bool = True, **over: Any) -> Ports:
    documents = corpus(root, **over)
    return ports_over(
        documents,
        live=documents if live else None,
        experiment=FakeExperimentFile(_declaration()),
    )


def test_a_round_over_the_corpus_says_and_writes_as_recorded(tmp_path):
    ports = round_ports(tmp_path)
    before = texts(tmp_path)

    lines, launcher = round_over(tmp_path, ports)

    assert lines == [
        "agentic: poll: #4 format hold released (schema_invalid)",
        "agentic: poll: #6 format hold released (schema_invalid)",
        "agentic: poll: #10 format hold (schema_invalid)",
        "agentic: poll: #11 github rate limit persisted -> left to the human",
        "agentic: poll: close #1 -> pid 4242",
        "agentic: poll: resume #3 -> pid 4242",
    ]
    assert [argv[1:4] for argv in launcher.spawned] == [
        ["close", "--issue", "1"],
        ["resume", "--issue", "3"],
    ]
    assert changed(tmp_path, before) == {"GH-3", "GH-4", "GH-6", "GH-10", "GH-11"}


def test_a_round_counts_a_closed_documents_assignment_for_the_next_arm(tmp_path):
    ports = round_ports(tmp_path, numbers=(1, 7))
    ports.tracker._queue = [21]
    ports.tracker.states[21] = IssueState("OPEN", "", (), None)
    ports.inbox.unseeded_body = "a plain description, no blockers"

    lines, launcher = round_over(tmp_path, ports)

    assert lines == [
        "agentic: poll: close #1 -> pid 4242",
        "agentic: poll: launch #21 -> pid 4242",
    ]
    assert launcher.spawned[1][4:6] == ["--arm", "control"]


def test_a_round_over_a_live_unreadable_document_raises(tmp_path):
    ports = round_ports(tmp_path, numbers=(1,), unreadable=True)

    with pytest.raises(yaml.YAMLError):
        round_over(tmp_path, ports)
