"""The design direction gate node (GH-1356, #1376) over fake ports: what it reads from the
upstream, what it records and how it pauses the owner. The graph does not route to it here."""

import dataclasses

import pytest

from agentic.core.process.application import design_gate, escalate
from agentic.core.process.application.ports import Upstream
from agentic.core.process.domain import design_answer, escalation_prompts, rules
from agentic.core.process.domain.task import DirectionVerdict
from agentic.shared.configuration import Configuration
from tests.fakes import (
    FakeDesignDirectionJudge,
    FakeDesignDirectionReader,
    MemoryWorkspace,
    memory_ports,
)

pytestmark = pytest.mark.anyio

SHA = "c" * 40
TEXT = "## Concepto\nsomething"


@pytest.fixture
def cfg(tmp_path):
    return Configuration(product_dir=tmp_path)


def build(*, upstream=None, verdict=None, reader=None):
    workspace = MemoryWorkspace()
    workspace.upstream_answer = upstream or Upstream("origin/main", SHA, None)
    return memory_ports(
        workspace=workspace,
        design_direction_reader=reader or FakeDesignDirectionReader({SHA: (TEXT, ("a.png",))}),
        design_direction_judge=FakeDesignDirectionJudge({TEXT: verdict} if verdict else None),
    )


def asked(n):
    return [rules.escalation_entry("questions", design_cause="design_direction")] * n


async def run(ports, cfg, state=None):
    return await design_gate.design_gate({"id": "GH-12", **(state or {})}, cfg, ports)


async def test_a_ready_direction_returns_only_the_record(cfg):
    ports = build()

    patch = await run(ports, cfg)

    assert patch == {"design_direction": {"commit": SHA, "state": "ready", "runs": 0}}
    assert ports.design_direction_judge.calls == [(TEXT, ("a.png",))]
    assert ports.workspace.upstream_calls == 1


async def test_an_absent_direction_asks_the_owner_with_no_questions(cfg):
    ports = build(verdict=DirectionVerdict("absent", ()))

    patch = await run(ports, cfg)

    assert patch["design_direction"] == {"commit": SHA, "state": "absent", "runs": 0}
    assert patch["escalation_class"] == "questions"
    assert patch["design_cause"] == "design_direction"
    assert patch["escalation_cause"] is None
    assert "no design direction yet" in patch["escalated"]
    assert "questions_for_human" not in patch
    assert [e["kind"] for e in patch["pause_log"]] == ["escalation"]
    assert patch["pause_log"][0]["design_cause"] == "design_direction"


async def test_an_incomplete_direction_lists_its_headings(cfg):
    ports = build(verdict=DirectionVerdict("incomplete", ("Concepto", "Tokens")))

    patch = await run(ports, cfg)

    assert patch["design_direction"]["state"] == "incomplete"
    assert "`Concepto`, `Tokens`" in patch["escalated"]


@pytest.mark.parametrize(
    ("upstream", "cause", "commit"),
    [
        (Upstream("HEAD", None, None), "no upstream commit could be read", None),
        (
            Upstream("origin/main", SHA, "fetch failed", fetch_failed=True),
            "the fetch of the upstream failed",
            SHA,
        ),
        (
            Upstream("origin/main", SHA, "2 commits left out", left_out=("abc1234", "def5678")),
            "has commits the upstream lacks (2 not pushed)",
            SHA,
        ),
        (
            Upstream("HEAD", SHA, "any text at all"),
            "the upstream is not a fetched remote branch",
            SHA,
        ),
    ],
)
async def test_an_upstream_that_is_not_a_clean_tip_is_unread_by_its_cause(
    cfg, upstream, cause, commit
):
    ports = build(upstream=upstream)

    patch = await run(ports, cfg)

    assert patch["design_direction"] == {"commit": commit, "state": "unread", "runs": 0}
    assert cause in patch["escalated"]
    assert "missing" not in patch["escalated"]
    assert ports.design_direction_reader.calls == []


async def test_a_fetch_failure_wins_over_the_note_text(cfg):
    upstream = Upstream("origin/main", SHA, "1 commits left out", fetch_failed=True)

    patch = await run(build(upstream=upstream), cfg)

    assert "the fetch of the upstream failed" in patch["escalated"]


async def test_a_reader_that_raises_is_unread_with_its_cause_and_keeps_the_sha(cfg):
    ports = build(reader=FakeDesignDirectionReader({}))

    patch = await run(ports, cfg)

    assert patch["design_direction"] == {"commit": SHA, "state": "unread", "runs": 0}
    assert "could not be read (commit)" in patch["escalated"]
    assert "missing" not in patch["escalated"]


@pytest.mark.parametrize("missing", ["design_direction_reader", "design_direction_judge"])
async def test_an_unwired_port_is_unread_and_keeps_the_sha(cfg, missing):
    ports = dataclasses.replace(build(), **{missing: None})

    patch = await run(ports, cfg)

    assert patch["design_direction"] == {"commit": SHA, "state": "unread", "runs": 0}
    assert "is not wired" in patch["escalated"]


async def test_the_fourth_escalation_is_the_cap(cfg):
    ports = build(verdict=DirectionVerdict("absent", ()))

    third = await run(ports, cfg, {"pause_log": asked(2)})
    fourth = await run(ports, cfg, {"pause_log": asked(3)})

    assert third["design_cause"] == "design_direction"
    assert fourth["design_cause"] == "design_direction_cap"
    assert fourth["pause_log"][0]["design_cause"] == "design_direction_cap"


async def test_the_record_replaces_an_earlier_one_whole(cfg):
    state = {"design_direction": {"commit": "d" * 40, "state": "absent"}}

    patch = await run(build(), cfg, state)

    assert patch["design_direction"] == {"commit": SHA, "state": "ready", "runs": 0}


@pytest.mark.parametrize("cause", ["design_direction", "design_direction_cap"])
def test_the_escalation_block_shows_the_design_direction_row(cfg, cause):
    state = {
        "id": "GH-12",
        "escalated": "the design direction is incomplete",
        "escalation_class": "questions",
        "escalation_cause": None,
        "design_cause": cause,
    }

    text = escalate.comment(state, cfg, memory_ports())

    question, _, _ = escalation_prompts.prompt_for("questions", cause)
    assert f"Question: {question}" in text.splitlines()
    assert question != escalation_prompts.prompt_for("questions")[0]


@pytest.mark.parametrize(
    ("verdict", "reader", "state"),
    [
        (None, None, "ready"),
        (DirectionVerdict("incomplete", ("Concepto",)), None, "incomplete"),
        (None, FakeDesignDirectionReader({}), "unread"),
    ],
    ids=["ready", "incomplete", "unread"],
)
async def test_every_path_records_the_runs_mark_in_the_one_direction_patch(
    cfg, verdict, reader, state
):
    runs = [{"role": "UX Designer"}, {"role": "UI Designer"}, {"role": "UI Lead"}]

    patch = await run(build(verdict=verdict, reader=reader), cfg, {"runs": runs})

    assert patch["design_direction"]["state"] == state
    assert patch["design_direction"]["runs"] == design_answer.runs_mark({"runs": runs}) == 3
