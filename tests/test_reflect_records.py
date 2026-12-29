"""What the `reflect` verb remembers and does by code (ADR-0056): the ledger keyed by door
with the decisions it read, a transient failure retried up to `REFLECT_ATTEMPTS`, a
candidate promoted keeping its `seen_in` and recorded as an `add`, and an item that
stopped applying archived, found by id, never when its pull request never merged. gh and
the runner are fakes; git, the files and the lock are real.

Seam: `reflect_run.reflect (with Ports of test and a fake model)`, `reflect_run.gather`."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from agentic.core.process.application import reflect_run
from agentic.core.process.application.ports import GitError, ListedPullRequest
from agentic.core.process.domain import playbook as pb
from agentic.core.process.domain import playbook_candidates as pc
from tests.core.process.application.test_reflect import reflection
from tests.fakes import ScriptedRunner, memory_ports
from tests.test_reflect_cli import add_delta, git, list_with_head, on_default, product, tracked

pytestmark = pytest.mark.anyio

SINCE = "2026-10-01"
LESSON = "Run every declared check before delivering, not only the single test file."


def summarise(documents, playbooks, applied, gained):
    return "summary", []


async def run(cfg, ports, since: str | None = SINCE, task_id: str | None = None):
    return await reflect_run.reflect(
        cfg,
        ports,
        now="2026-11-01T00:00:00.000+00:00",
        summarise=summarise,
        since=since,
        task_id=task_id,
    )


def at_branch(root: Path, relative: str) -> str:
    return git(root, "show", f"{reflect_run.BRANCH}:{relative}")


def ledger_of(root: Path) -> pc.Ledger:
    return pc.parse_ledger(at_branch(root, pc.LEDGER_FILE))


async def test_a_transient_failure_is_retried_three_times_and_then_stays_failed(tmp_path):
    root, cfg, ports, _tracker = product(tmp_path, 1)
    boom = RuntimeError("harness down")
    ports = memory_ports(
        ScriptedRunner(reflector=[boom] * 6),
        documents=ports.documents,
        prompts=ports.prompts,
        workspace=ports.workspace,
        tracker=ports.tracker,
    )
    await run(cfg, ports)
    first = ledger_of(root).tasks["GH-1@review"]
    assert first.attempts == 1 and not first.failed
    assert [d["id"] for d in reflect_run.pending(cfg, ports, since=SINCE)] == ["GH-1"]
    assert pc.reflected_tasks(ledger_of(root)) == 0

    await run(cfg, ports)
    assert ledger_of(root).tasks["GH-1@review"].attempts == 2
    await run(cfg, ports)
    last = ledger_of(root).tasks["GH-1@review"]
    assert last.attempts == pc.REFLECT_ATTEMPTS and "harness down" in last.failed
    assert pc.reflected_tasks(ledger_of(root)) == 1
    calls = len(ports.runner.calls)
    outcome = await run(cfg, ports)
    assert outcome.reflected == 0 and len(ports.runner.calls) == calls
    assert not reflect_run.pending(cfg, ports, since=SINCE)


async def test_the_ledger_keys_by_door_and_remembers_how_many_decisions_it_read(tmp_path):
    root, cfg, ports, _tracker = product(tmp_path, 1)
    doc = ports.documents.load("GH-1")
    assert doc is not None
    doc["sections"] = {
        **doc["sections"],
        "Human": "### Decision 1\n\nuse snake_case\n\n### Decision 2\n\nkeep it short",
    }
    ports.documents.save(doc)
    ports.documents.record_closure(
        "GH-1", {"closed_at": "2026-10-01T09:00:00.000+00:00", "delivery_outcome": "merged"}
    )
    await run(cfg, ports)
    assert ledger_of(root).tasks["GH-1@review"].decisions == 2


def _item_file() -> str:
    lesson = "A hand edited lesson about running every declared check."
    item = pb.Item("developer-1", lesson, "standard-other", "empty", ("GH-90",), "2026-09-01")
    return pb.render_file(pb.Playbook("developer", (item,)))


def _put_playbook(root: Path, message: str) -> str:
    directory = root / pc.PLAYBOOKS_DIR
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "developer.yaml").write_text(_item_file(), encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-qm", message)
    return git(root, "rev-parse", "HEAD")


def _aging_documents(ports, count: int, closed: int | None = None) -> None:
    for n in range(1, count + 1):
        doc = ports.documents.load(f"GH-{n}")
        assert doc is not None
        doc["change_history"] = []  # nothing backs the item
        doc["prompts"] = {"developer": "h1"}
        doc["runs"] = [
            {"role": "developer", "ended_at": f"2099-01-{n:02d}T00:00:00.000+00:00", "cost_usd": 0}
        ]
        if closed is not None and n > closed:  # ran the role, never closed: not reflected
            doc.pop("closed_at", None)
            doc.pop("delivery_outcome", None)
            ports.documents.save(doc)
            continue
        ports.documents.save(doc)
        ports.documents.record_closure(
            f"GH-{n}",
            {"closed_at": f"2026-10-{n:02d}T09:00:00.000+00:00", "delivery_outcome": "merged"},
        )


@pytest.mark.parametrize(
    "closed, archived", [(pb.ARCHIVE_AFTER, True), (pb.ARCHIVE_AFTER - 1, False)]
)
async def test_only_reflected_tasks_of_the_role_age_an_item(tmp_path, closed, archived):
    root, cfg, ports, tracker = product(tmp_path, 24)
    _aging_documents(ports, 24, closed)
    git(root, "add", "-A")
    git(root, "commit", "-qm", "documents with runs")
    cfg = cfg.model_copy(update={"reflect_max_tasks_per_run": closed - 1})
    ports.runner.queues["reflector"] = [reflection(cost=0.1) for _ in range(24)]
    await run(cfg, ports)
    _, _, body = tracker.pull_requests[-1]
    commit = _put_playbook(root, "merge the playbook PR")
    merged = ListedPullRequest(7, tracker.url, "MERGED", body, commit, reflect_run.BRANCH)
    list_with_head(root, tracker, merged)
    await run(cfg, ports)  # reflects the one task left, then ages the item
    developer = pb.parse(at_branch(root, pc.playbook_file("developer")), "developer")
    assert (developer.items == ()) is archived


@pytest.mark.parametrize("merged", [True, False])
async def test_an_item_that_stopped_applying_is_archived_only_after_its_pr_merged(tmp_path, merged):
    root, cfg, ports, tracker = product(tmp_path, 24)
    _aging_documents(ports, 24)
    git(root, "add", "-A")
    git(root, "commit", "-qm", "documents with runs")
    cfg = cfg.model_copy(update={"reflect_max_tasks_per_run": 23})
    ports.runner.queues["reflector"] = [reflection(cost=0.1) for _ in range(24)]
    await run(cfg, ports)
    _, _, body = tracker.pull_requests[-1]
    if merged:
        # The PR merged with a hand edited lesson: the block's text no longer matches.
        commit = _put_playbook(root, "merge the playbook PR")
        pull = ListedPullRequest(7, tracker.url, "MERGED", body, commit, reflect_run.BRANCH)
    else:
        # The item sits on the open PR's own branch and nowhere else.
        git(root, "checkout", "-q", reflect_run.BRANCH)
        _put_playbook(root, "item on the open branch")
        git(root, "checkout", "-q", "main")
        pull = ListedPullRequest(7, tracker.url, "OPEN", body, "", reflect_run.BRANCH)
    list_with_head(root, tracker, pull)
    await run(cfg, ports)
    developer = pb.parse(at_branch(root, pc.playbook_file("developer")), "developer")
    if merged:
        assert developer.items == ()
        [row] = pc.parse_archived(at_branch(root, pc.ARCHIVED_FILE))
        assert row.item.id == "developer-1" and row.reason == "stale"
    else:
        assert [i.id for i in developer.items] == ["developer-1"]
        assert developer.items[0].in_prompt_since == ""


async def test_a_candidate_promoted_keeps_its_seen_in_and_is_recorded_as_an_add(tmp_path):
    root, cfg, ports, tracker = product(tmp_path, 1)
    waiting = pb.Pending(
        "developer", "standard-other", LESSON, "low", ("GH-90",), ("return",), "2026-09-01"
    )
    directory = root / pc.PLAYBOOKS_DIR
    directory.mkdir(parents=True)
    (directory / "candidates.yaml").write_text(pc.render_candidates([waiting]), encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "a waiting candidate")
    ports.runner.queues["reflector"] = [reflection(add_delta("GH-1"), cost=0.1)]
    await run(cfg, ports)
    developer = pb.parse(at_branch(root, pc.playbook_file("developer")), "developer")
    [item] = developer.items
    assert item.seen_in == ("GH-90", "GH-1")
    assert pc.parse_candidates(at_branch(root, pc.CANDIDATES_FILE)) == []
    [(_, _, body)] = tracker.pull_requests
    record = pc.parse_block(body)
    assert record is not None
    assert [(a.slug, a.category) for a in record.adds] == [("developer", "standard-other")]


async def test_gather_refuses_a_ledger_it_cannot_read_instead_of_guessing(tmp_path):
    root, cfg, ports, _tracker = product(tmp_path, 1)
    directory = root / pc.PLAYBOOKS_DIR
    directory.mkdir(parents=True)
    (directory / "reflected.yaml").write_text("tasks: [not, a, mapping]", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "broken ledger")
    with pytest.raises(ValueError, match="reflected.yaml"):
        reflect_run.gather(cfg, ports)


def _ux_item() -> pb.Item:
    return pb.Item(
        "ux_designer-1",
        "Name the empty state of every screen the lead lists.",
        "design",
        "empty",
        ("GH-90",),
        "2026-09-01",
        in_prompt_since="2026-09-02T00:00:00.000+00:00",
    )


def _ux_documents(remark_in: int | None) -> list[dict]:
    docs = []
    for n in range(1, pb.ARCHIVE_AFTER + 2):
        docs.append(
            {
                "id": f"GH-{n}",
                "type": "feature",
                "prompts": {"ux_designer": "h1"},
                "runs": [{"ended_at": f"2026-10-{n:02d}T00:00:00.000+00:00"}],
                "design_items": [
                    {"role_slug": "ux_lead", "kind": "important", "step": "s", "text": "empty"}
                ]
                if n == remark_in
                else [],
            }
        )
    return docs


@pytest.mark.parametrize("remark_in", [None, 5])
def test_a_design_remark_in_the_items_category_no_longer_backs_it_only_a_merge_does(remark_in):
    playbooks = {"ux_designer": pb.Playbook("ux_designer", (_ux_item(),))}
    documents = _ux_documents(remark_in)
    reflected = {f"{d['id']}@review": pc.Entry(0.1) for d in documents}
    gone = reflect_run._archive_stale(documents, reflected, playbooks, (), "2026-11-01")
    assert [a.reason for a in gone] == [pb.ARCHIVE_STALE]
    assert playbooks["ux_designer"].items == ()


def test_a_merge_after_the_day_the_item_entered_the_prompt_still_backs_it():
    merged = replace(_ux_item(), last_applied="2026-10-15")
    playbooks = {"ux_designer": pb.Playbook("ux_designer", (merged,))}
    documents = _ux_documents(None)
    reflected = {f"{d['id']}@review": pc.Entry(0.1) for d in documents}
    assert reflect_run._archive_stale(documents, reflected, playbooks, (), "2026-11-01") == ()
    assert playbooks["ux_designer"].items == (merged,)


def test_a_human_decision_backing_of_the_category_without_a_merge_does_not_stop_the_archive():
    item = replace(_ux_item(), category="human-decision")
    playbooks = {"ux_designer": pb.Playbook("ux_designer", (item,))}
    documents = _ux_documents(None)
    for d in documents:
        d["sections"] = {"Human": "### Decision 1\n\nname the empty state of every screen"}
    reflected = {f"{d['id']}@review": pc.Entry(0.1) for d in documents}
    gone = reflect_run._archive_stale(documents, reflected, playbooks, (), "2026-11-01")
    assert [a.item.id for a in gone] == ["ux_designer-1"]


async def test_a_retry_of_a_decision_read_asks_again_for_the_decisions_that_failed(tmp_path):
    root, cfg, ports, _tracker = product(tmp_path, 1)
    doc = ports.documents.load("GH-1")
    assert doc is not None
    doc["sections"] = {**doc["sections"], "Human": "### Decision 1\n\nuse snake_case"}
    doc["prompts"] = {"developer": "h1"}
    ports.documents.save(doc)
    ports.documents.record_closure(
        "GH-1", {"closed_at": "2026-10-01T09:00:00.000+00:00", "delivery_outcome": "merged"}
    )
    ports = memory_ports(
        ScriptedRunner(reflector=[RuntimeError("down"), reflection(cost=0.1)]),
        documents=ports.documents,
        prompts=ports.prompts,
        workspace=ports.workspace,
        tracker=ports.tracker,
    )
    await run(cfg, ports)
    failed = ledger_of(root).tasks["GH-1@review"]
    assert failed.attempts == 1 and failed.decisions == 0  # nothing read for good yet
    await run(cfg, ports)
    assert ledger_of(root).tasks["GH-1@review"].decisions == 1
    assert "Decision 1" in ports.runner.calls[-1]["prompt"]


def test_noop_contradicts_and_a_wordless_merge_round_trip_through_the_ledger_record():
    deltas = [
        pb.noop("developer-1", "GH-1", slug="developer"),
        pb.contradicts("developer-1", "GH-2", slug="developer"),
        pb.merge_into("developer-1", "GH-3", slug="developer"),
    ]
    records = [reflect_run._delta_dict(d) for d in deltas]
    assert [r["op"] for r in records] == ["noop", "contradicts", "merge"]
    assert records[2]["lesson"] == ""
    assert [reflect_run._delta_of(r) for r in records] == deltas


# ---- skipped entries: named once, preserved, never absent (GH-1651) ----------------------

BROKEN = "Quote the failing command in `backticks` before delivering."


def _commit_records(root: Path, **files: str) -> str:
    """Write each `name.yaml` of the playbooks on the default branch and commit."""
    directory = root / pc.PLAYBOOKS_DIR
    directory.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (directory / f"{name}.yaml").write_text(text, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "records", "--allow-empty")
    return git(root, "rev-parse", "HEAD")


def _rows(root: Path, name: str, key: str) -> list:
    return yaml.safe_load(at_branch(root, f"{pc.PLAYBOOKS_DIR}/{name}.yaml"))[key]


async def test_a_skipped_entry_of_each_file_is_named_once_and_survives_the_rewrite(
    tmp_path, capsys
):
    root, cfg, ports, _tracker = product(tmp_path, 1)
    scored_out = pb.Item(
        "developer-1", "Old advice.", "spec-scope", "empty", ("GH-90",), "2026-09-01", harmful=2
    )
    bad_item = {**pb.item_data(scored_out), "id": "developer-2", "lesson": BROKEN}
    waiting = pb.Pending(
        "developer", "standard-other", LESSON, "low", ("GH-90",), ("return",), "2026-09-01"
    )
    bad_waiting = {"slug": "developer", "category": "vibes", "lesson": "A waiting one."}
    bad_waiting["confidence"] = "low"
    bad_shelved = {"id": "developer-9", "lesson": "A shelved one.", "bogus": True}
    _commit_records(
        root,
        developer=yaml.safe_dump({"items": [pb.item_data(scored_out), bad_item]}),
        candidates=yaml.safe_dump(
            {
                "candidates": [
                    *yaml.safe_load(pc.render_candidates([waiting]))["candidates"],
                    bad_waiting,
                ]
            }
        ),
        archived=yaml.safe_dump({"archived": [bad_shelved]}),
    )
    ports.runner.queues["reflector"] = [reflection(add_delta("GH-1"), cost=0.1)]
    assert reflect_run.pending(cfg, ports, since=SINCE)
    reflect_run.gather(cfg, ports)
    assert capsys.readouterr().err == ""

    assert (await run(cfg, ports)).reflected == 1

    err = capsys.readouterr().err
    assert [line for line in err.splitlines() if "skipped" in line] == [
        "agentic: playbook developer.yaml: item developer-2 skipped: lesson_refused",
        "agentic: playbook candidates.yaml: item at position 2 skipped: unknown_category",
        "agentic: playbook archived.yaml: item developer-9 skipped: unknown_key",
    ]
    promoted, kept = _rows(root, "developer", "items")
    assert promoted["id"] == "developer-10" and kept == bad_item
    assert _rows(root, "candidates", "candidates") == [bad_waiting]
    old, shelved = _rows(root, "archived", "archived")
    assert old["id"] == "developer-1" and shelved == bad_shelved


@pytest.mark.parametrize("still_there", [True, False])
@pytest.mark.parametrize("tasks", [1, 2])
async def test_a_lesson_invalid_at_the_merge_is_not_refused_and_is_named_with_where_it_is(
    tmp_path, capsys, tasks, still_there
):
    root, cfg, ports, tracker = product(tmp_path, tasks)
    cfg = cfg.model_copy(update={"reflect_max_tasks_per_run": 1})
    await run(cfg, ports)
    _, _, body = tracker.pull_requests[-1]
    item = {**pb.item_data(_ux_item()), "id": "developer-1", "lesson": LESSON, "bogus": 1}
    merge = _commit_records(root, developer=yaml.safe_dump({"items": [item]}))
    later = _commit_records(root)
    if not still_there:
        _commit_records(root, developer="items: []\n")
    pulls = [
        ListedPullRequest(n, tracker.url, "MERGED", body, commit, reflect_run.BRANCH)
        for n, commit in ((7, merge), (8, later))
    ]
    list_with_head(root, tracker, *pulls)
    capsys.readouterr()

    await run(cfg, ports)

    # With nothing due the run stops early, having read no current file.
    where = "" if still_there and tasks == 2 else f" at {merge}"
    assert [line for line in capsys.readouterr().err.splitlines() if "skipped" in line] == [
        f"agentic: playbook developer.yaml{where}: item developer-1 skipped: unknown_key"
    ]
    if tasks == 2:
        assert pc.parse_rejected(at_branch(root, pc.REJECTED_FILE)) == []


@pytest.mark.parametrize("name", ["developer", "candidates"])
async def test_a_broken_file_at_a_merge_commit_still_raises_and_names_the_commit(tmp_path, name):
    root, cfg, ports, tracker = product(tmp_path, 1)
    await run(cfg, ports)
    _, _, body = tracker.pull_requests[-1]
    merge = _commit_records(root, **{name: "items: [unclosed"})
    tracker.listed = [ListedPullRequest(7, tracker.url, "MERGED", body, merge, reflect_run.BRANCH)]
    with pytest.raises(ValueError, match=f"at commit {merge}: .*not valid YAML"):
        await run(cfg, ports)


async def test_the_outcome_says_which_return_it_took_and_how_many_tasks_failed(tmp_path):
    root, cfg, ports, _tracker = product(tmp_path, 1)
    assert isinstance(ports.runner, ScriptedRunner)
    ports.runner.queues["reflector"] = [RuntimeError("down")] * 6

    full = await run(cfg, ports)

    assert (full.read_playbooks, full.failed, full.reflected, full.stopped) == (True, 1, 1, "")


@pytest.mark.parametrize("failing", [{"GH-1", "GH-2"}, {"GH-1", "GH-2", "GH-3"}])
async def test_the_outcome_counts_every_failed_task_of_the_batch(tmp_path, monkeypatch, failing):
    _root, cfg, ports, _tracker = product(tmp_path, 3)
    real = reflect_run.reflect_task

    async def some_fail(cfg, ports, document, *args, **kwargs):
        result = await real(cfg, ports, document, *args, **kwargs)
        return replace(result, failed=document["id"] in failing)

    monkeypatch.setattr(reflect_run, "reflect_task", some_fail)

    outcome = await run(cfg, ports)

    assert (outcome.reflected, outcome.failed) == (3, len(failing))


async def test_a_return_that_never_loads_the_playbooks_says_so(tmp_path):
    root, cfg, ports, _tracker = product(tmp_path, 0)
    await run(cfg, ports)  # the first run only starts the clock

    nothing_due = await run(cfg, ports)

    assert nothing_due == reflect_run.Outcome(0, 0)
    assert (nothing_due.read_playbooks, nothing_due.failed, nothing_due.stopped) == (False, 0, "")


async def test_a_batch_default_already_holds_returns_without_loading_the_playbooks(tmp_path):
    root, cfg, ports, _tracker = tracked(tmp_path, 1)
    held = pc.Ledger("2026-09-01T00:00:00+00:00", {"GH-1@review": pc.Entry(0.2)})
    on_default(root, {pc.LEDGER_FILE: pc.render_ledger(held)})

    idle = await run(cfg, ports)

    assert (idle.read_playbooks, idle.failed, idle.stopped) == (False, 0, "")


@pytest.mark.parametrize("error", [OSError("/tmp/x"), GitError("secret")])
async def test_a_batch_stopped_after_a_task_succeeded_names_the_class(tmp_path, monkeypatch, error):
    _root, cfg, ports, _tracker = product(tmp_path, 2)
    real = reflect_run.reflect_task
    done: list[str] = []

    async def once(*args, **kwargs):
        if done:
            raise error
        done.append("GH-1")
        return await real(*args, **kwargs)

    monkeypatch.setattr(reflect_run, "reflect_task", once)

    outcome = await run(cfg, ports)

    assert (outcome.reflected, outcome.failed, outcome.stopped) == (1, 0, type(error).__name__)
    assert outcome.read_playbooks
