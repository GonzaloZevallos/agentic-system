"""GH-1296, subtask checkouts-landing: the heal of the product checkout's git objects, where a
run first touches the checkout (`task_checkout`, `detached_checkout`) and where a landing does
(`landing.land`), on in-memory ports and a fake `Workspace.heal_objects`. What cannot be
healed escalates as `setup`; nothing here writes a landing entry."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agentic.core.process.application import checkouts, landing, landing_fix
from agentic.core.process.application.define import define
from agentic.core.process.application.escalate import NEEDS_HUMAN
from agentic.core.process.application.ports import CheckoutCorrupt, HealReport, Upstream
from agentic.core.process.application.resume import state_from
from agentic.core.process.domain import git_objects, rules
from agentic.shared.configuration import Configuration
from tests.core.process.application.test_poll import _cfg
from tests.core.process.application.test_poll_merge import MASTER, _HeldLocks, _ports
from tests.fakes import MemoryWorkspace, ScriptedRunner, memory_ports

TASK = {"id": "GH-12", "title": "Dashboard", "description": "d", "type": "feature"}
BRANCH = "agentic/GH-12"
GIT_DIR = Path("/product/.git")
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
TAIL = "missing blob 1\nmissing blob 2"


def _corrupt() -> CheckoutCorrupt:
    return CheckoutCorrupt(GIT_DIR, TAIL, "refetch_failed")


def _ports_at(now: datetime = NOW, **more):
    ports = memory_ports(ScriptedRunner(), now=lambda: now.isoformat(timespec="seconds"), **more)
    return ports


@pytest.fixture
def cfg(tmp_path):
    return Configuration(product_dir=tmp_path)


def test_a_corrupt_checkout_raises_the_objects_setup_failure_before_any_workspace_call(cfg):
    ports = _ports_at()
    ports.workspace.heal_error = _corrupt()

    with pytest.raises(checkouts.SetupFailed) as caught:
        checkouts.task_checkout(TASK, cfg, ports)

    failed = caught.value
    assert (failed.branch, failed.step) == (BRANCH, rules.OBJECTS_STEP)
    assert failed.command == "git fsck --connectivity-only"
    assert failed.output.splitlines()[0] == f"checkout: {GIT_DIR}"
    assert failed.output.endswith(TAIL)
    assert ports.workspace.journal_heal == ["heal_objects"]
    assert ports.workspace.checkouts_made == []  # nothing was made on a store that cannot heal


def test_a_corrupt_checkout_also_stops_a_detached_checkout(cfg):
    ports = _ports_at()
    ports.workspace.heal_error = _corrupt()

    with pytest.raises(checkouts.SetupFailed) as caught:
        checkouts.detached_checkout(TASK, "shadow", "abc", "base0", cfg, ports)

    assert caught.value.step == rules.OBJECTS_STEP
    assert ports.workspace.detached == []


@pytest.mark.anyio
async def test_a_node_escalates_the_corrupt_checkout_as_setup_with_the_typed_pause(cfg):
    ports = _ports_at()
    ports.workspace.heal_error = _corrupt()

    patch = await define(TASK, cfg, ports)

    assert patch["escalation_class"] == "setup" and patch["status"] == "waiting_on_human"
    assert "power cut" in patch["escalated"] and TAIL in patch["escalated"]
    assert patch["objects_pause"] == {
        "common_dir": str(GIT_DIR),
        "at": NOW.isoformat(timespec="seconds"),
    }
    assert patch.get("cost_usd", 0.0) == 0.0


@pytest.mark.parametrize("outcome", ["none", "healed", "wait", "unreachable", "no_space"])
def test_a_checkout_that_is_not_corrupt_is_made_as_it_always_was(cfg, outcome):
    ports = _ports_at()
    ports.workspace.heal_answer = HealReport(outcome, 0, "")

    checkout = checkouts.task_checkout(TASK, cfg, ports)

    assert checkout.path == MemoryWorkspace.ROOT / "GH-12"
    assert ports.workspace.journal_heal == ["heal_objects"]


def _paused(at: datetime) -> dict:
    return {**TASK, "objects_pause": {"common_dir": str(GIT_DIR), "at": at.isoformat()}}


@pytest.mark.parametrize("outcome", ["wait", "unreachable", "no_space"])
def test_a_resume_inside_the_window_that_cannot_look_raises_again_and_keeps_the_stamp(cfg, outcome):
    stamped = NOW - timedelta(seconds=git_objects.HEAL_CORRUPT_RETRY_S - 1)
    ports = _ports_at()
    ports.workspace.heal_answer = HealReport(outcome, 0, "")

    with pytest.raises(checkouts.SetupFailed) as caught:
        checkouts.task_checkout(_paused(stamped), cfg, ports)

    assert caught.value.step == rules.OBJECTS_STEP and caught.value.at == stamped
    assert f"objects still unhealed ({outcome})" in caught.value.output
    assert caught.value.output.splitlines()[0] == f"checkout: {GIT_DIR}"


def test_the_window_is_the_corrupt_retry_window_to_the_second(cfg):
    stamped = NOW - timedelta(seconds=git_objects.HEAL_CORRUPT_RETRY_S)
    ports = _ports_at()
    ports.workspace.heal_answer = HealReport("wait", 0, "")

    assert checkouts.task_checkout(_paused(stamped), cfg, ports).path.name == "GH-12"


def test_a_resume_inside_the_window_that_found_it_sound_goes_on(cfg):
    ports = _ports_at()
    ports.workspace.heal_answer = HealReport("healed", 3, "")

    assert checkouts.task_checkout(_paused(NOW), cfg, ports).path.name == "GH-12"


def test_subtask_checkout_heals_through_the_task_checkout_only(cfg):
    ports = _ports_at()
    state = {**TASK, "subtasks": {"a": {"id": "a"}, "b": {"id": "b"}}}

    checkouts.subtask_checkout(state, "a", cfg, ports)

    assert ports.workspace.journal_heal == ["heal_objects"]


# `landing.land`: the guard after the lock and before anything is read.


def _land(ports, tmp_path):
    lines: list[str] = []
    result = landing.land(
        "GH-5",
        _cfg(tmp_path),
        ports,
        _HeldLocks(),
        Upstream("origin/master", MASTER, None),
        frozenset(),
        lines.append,
        clock=lambda: NOW.isoformat(),
        argv0="agentic",
        turn="head",
    )
    return result, lines


@pytest.mark.parametrize("outcome", ["healed", "wait", "unreachable", "no_space"])
def test_land_skips_the_round_on_an_outcome_that_is_not_none_and_writes_nothing(tmp_path, outcome):
    ports = _ports(5)
    before = ports.documents.load("GH-5")
    ports.workspace.heal_answer = HealReport(outcome, 0, "")

    result, lines = _land(ports, tmp_path)

    assert (result.kind, result.reason) == ("skipped", f"{outcome}: next round")
    assert ports.documents.load("GH-5") == before and not ports.documents.closures
    assert not ports.tracker.comments and len(lines) == 1


def test_land_escalates_an_unhealable_checkout_as_setup_and_keeps_the_task_delivered(tmp_path):
    ports = _ports(5)
    before = ports.documents.load("GH-5")
    ports.workspace.heal_error = _corrupt()

    result, _ = _land(ports, tmp_path)

    doc = ports.documents.load("GH-5")
    assert (result.kind, result.reason) == ("stopped", "objects unhealable: escalated")
    assert doc["status"] == "ready_for_review" and doc["escalation_class"] == "setup"
    assert doc.get("landing") == before.get("landing")  # no entry, no pass, no sync
    assert doc["objects_pause"]["common_dir"] == str(GIT_DIR)
    assert TAIL in doc["escalated"] and "power cut" in doc["escalated"]
    assert rules.resume_target(doc) is None
    assert ("GH-5", NEEDS_HUMAN) in ports.tracker.labels
    assert len(ports.tracker.comments) == 1
    stamped = datetime.fromisoformat(doc["objects_pause"]["at"])  # the ports' own clock
    assert rules.objects_escalated(doc, stamped + timedelta(hours=1))
    assert not rules.objects_escalated(doc, stamped + timedelta(hours=7))


def test_land_with_a_healthy_checkout_goes_on_as_it_did(tmp_path):
    ports = _ports(5)

    result, _ = _land(ports, tmp_path)

    assert result.reason != "none: next round" and result.kind != "stopped"
    assert ports.workspace.journal_heal == ["heal_objects"]


def test_escalate_document_saves_labels_and_comments_once(tmp_path):
    ports = _ports(5)
    lines: list[str] = []

    landing_fix.escalate_document(
        "GH-5",
        rules.logged(rules.escalation("failure", "boom"), at=ports.now()),
        _cfg(tmp_path),
        ports,
        lines.append,
    )

    doc = ports.documents.load("GH-5")
    assert doc["escalated"] == "boom" and doc["pause_log"][-1]["kind"] == "escalation"
    assert ("GH-5", NEEDS_HUMAN) in ports.tracker.labels
    assert len(ports.tracker.comments) == 1


def test_escalate_document_leaves_the_same_comment_and_label_with_or_without_the_document(
    tmp_path,
):
    """`_escalate` hands the document it already read, `land`'s guard lets it be loaded: the
    tracker must see the same label and the same comment either way."""
    seen = []
    for use_current in (True, False):
        ports = _ports(5)
        patch = rules.logged(rules.escalation("setup", "same text"), at=ports.now())
        current = state_from(ports.documents.load("GH-5")) if use_current else None
        landing_fix.escalate_document(
            "GH-5", patch, _cfg(tmp_path), ports, lambda _line: None, current
        )
        seen.append((ports.tracker.labels, ports.tracker.comments))

    assert seen[0] == seen[1]
