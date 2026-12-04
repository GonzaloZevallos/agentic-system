"""The path end to end through the compiled graph: routing, loops, fan-out,
escalation, with a scripted runner, the real filesystem adapters in a temporary
product, and git and GitHub in memory."""

import asyncio
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agentic import composition
from agentic.composition import default_ports
from agentic.core.measurement.adapters.otel import semconv, telemetry
from agentic.core.process.adapters.filesystem import FilesystemPrompts, FilesystemTaskDocuments
from agentic.core.process.adapters.langgraph.graph import (
    _PortsPerRun,
    build_graph,
    configuration_from,
)
from agentic.core.process.adapters.telemetry import NoTelemetry
from agentic.core.process.application import resume
from agentic.core.process.application.final_validation import _verdict_patch
from agentic.core.process.application.ports import AttemptFailed
from agentic.core.process.application.preflight import UNKNOWN_PRODUCT
from agentic.core.process.domain import plan_revision, rules
from agentic.core.process.domain.design import NO_DESIGN_NOTE, NO_SAMPLE_APP_NOTE, Design
from agentic.core.process.domain.roles import (
    FINDINGS,
    PAIR_PM_PA,
    PJM,
    PM,
    PRODUCT_ANALYST,
    PROMPTS_DIR,
    prompt_hash,
)
from agentic.core.process.domain.task import INTEGRATION, WAITING_ON_HUMAN
from agentic.shared.configuration import Configuration
from tests.fakes import (
    READY_DIRECTION_TEXT,
    REPORTS,
    BlockingRunner,
    FakeDesignDirectionJudge,
    FakeDesignDirectionReader,
    Measured,
    MemoryCommands,
    MemoryInbox,
    MemoryKnowledge,
    MemorySampleApp,
    MemoryStack,
    MemoryTracker,
    MemoryWorkspace,
    ScriptedRunner,
    answers,
    classified,
    consolidation,
    defined,
    delivered,
    design_draft,
    design_findings,
    diagnosed,
    early_sized,
    final_validation,
    finding,
    memory_ports,
    planned,
    planned_parts,
    questions,
    reviewed,
    ruled,
    unstamped,
    verdict,
)

pytestmark = pytest.mark.anyio

TASK = {
    "id": "GH-1",
    "title": "Export report",
    "description": "Users want CSV.\n\n## Why\n\nAudits.",
}
DEFINITION = "Interview: Product Analyst→PM"
SOLUTION = "Interview: Tech Lead efímero→Tech Lead"


@pytest.fixture
def config(tmp_path):
    return {"configurable": {"product_dir": str(tmp_path), "thread_id": "GH-1"}}


def saved(documents: FilesystemTaskDocuments) -> dict:
    """The document as last saved, for a test reading it while the graph runs: a read that
    lands in the middle of a write (the turn writes from a worker thread) finds a truncated
    file, and the next read finds the whole one."""
    for _ in range(100):
        try:
            return documents.load("GH-1") or {}
        except ValueError:
            time.sleep(0.01)
    return documents.load("GH-1") or {}


def script_for(**queues) -> ScriptedRunner:
    """A runner with the definition stage scripted unless overridden: PjM classifies,
    the Product Analyst asks one round and closes, PM answers, then the rest."""
    defaults = dict(
        pjm=[classified()],
        product_analyst_interviewer=[questions(1), questions(done=True)],
        pm_interviewee=[answers(1)],
        product_analyst=[defined()],
        pm=[verdict("approved")],
    )
    return ScriptedRunner(**{**defaults, **queues})


def technical(**queues) -> dict:
    """The technical stage scripted for one subtask, `api`, approved first time."""
    defaults = dict(
        tech_lead_ephemeral=[questions(done=True)],
        tech_lead=[planned()],
        developer=[delivered()],
        tech_lead_review=[reviewed("approved")],
    )
    return {**defaults, **queues}


class Fakes:
    def __init__(self):
        self.workspace = MemoryWorkspace()
        self.tracker = MemoryTracker()


async def run_graph(
    script: ScriptedRunner,
    config,
    telemetry=NoTelemetry(),
    fakes=None,
    stack=None,
    sample_app=None,
    inbox=None,
    design_ports=None,
):
    graph = compiled(
        script,
        telemetry,
        fakes,
        stack=stack,
        sample_app=sample_app,
        inbox=inbox,
        design_ports=design_ports,
    )
    return await graph.ainvoke(TASK, config=config)


def compiled(
    script: ScriptedRunner,
    telemetry=NoTelemetry(),
    fakes=None,
    saver=None,
    stack=None,
    sample_app=None,
    inbox=None,
    prompts_for=None,
    now=None,
    early_check=False,
    design_ports=None,
):
    """The graph with the real ports over the temporary product, the scripted runner in
    place of the SDK, git and GitHub in memory, and a checkpointer, as the CLI compiles
    it. `default_ports` is what the exported graph uses."""
    fakes = fakes or Fakes()
    sample_app = sample_app or MemorySampleApp()
    # Every checkout "moved": Developers commit. The knowledge is read and written in
    # the memory worktree paths, which do not exist: point them at the product.
    fakes.workspace.moved.update({MemoryWorkspace.ROOT / "GH-1", MemoryWorkspace.ROOT / "GH-1.api"})
    fakes.workspace.moved.update({MemoryWorkspace.ROOT / "GH-1.domain"})

    def ports_for(cfg):
        real = default_ports(cfg)
        knowledge = real.knowledge
        knowledge.product_dir = cfg.product_dir
        return replace(
            real,
            runner=script,
            # These tests pin the flow, not the draft Spec: no validator, so no draft is owed.
            spec_validator=None,
            workspace=fakes.workspace,
            tracker=fakes.tracker,
            knowledge=_Rooted(knowledge, cfg.product_dir),
            # The product is no repository and the checkouts are names: nothing to run.
            stack=stack or MemoryStack(),
            commands=MemoryCommands(),
            # These tests pin the flow, not the reuse of a pass: no machine store, so a
            # pass one run stored cannot show up as a reused row in the next run's prompt.
            check_results=None,
            sample_app=sample_app,
            # The gate reads the fakes' ready direction: these tests pin the flow, not the file.
            **{
                "design_direction_reader": FakeDesignDirectionReader(
                    {}, default=(READY_DIRECTION_TEXT, ())
                ),
                "design_direction_judge": FakeDesignDirectionJudge(),
                **(design_ports or {}),
            },
            # GH-1104: delivery reads the issue body now; the default inbox answers one.
            inbox=inbox if inbox is not None else MemoryInbox(unseeded_body="Issue body."),
            **({"prompts": prompts_for(cfg)} if prompts_for is not None else {}),
            **({"now": now} if now is not None else {}),
        )

    graph = build_graph(ports_for, telemetry, arm_for=composition._arm_for).compile(
        checkpointer=saver or InMemorySaver()
    )
    # The early size check is answered unless the test is about it (`early_check=True`).
    return graph if early_check else Measured(graph)


class _Rooted:
    """The filesystem knowledge, ignoring the memory checkout paths: everything reads
    and writes in the temporary product."""

    def __init__(self, inner, root):
        self.inner, self.root = inner, root

    def read(self, root=None):
        return self.inner.read(self.root)

    def index_files(self, root, families):
        return self.inner.index_files(self.root, families)

    def design(self, root=None, direction=None):
        return self.inner.design(self.root, direction=direction)

    def writing(self, root=None):
        return self.inner.writing(self.root)

    def criteria_files(self):
        return self.inner.criteria_files()

    def over_cap(self, texts):
        return self.inner.over_cap(texts)

    def owner_files(self):
        return self.inner.owner_files()

    def owner_over_cap(self, texts):
        return self.inner.owner_over_cap(texts)

    @property
    def direction_path(self):
        return self.inner.direction_path

    def direction_decisions(self, text, entries):
        return self.inner.direction_decisions(text, entries)

    def regressions(self, base_texts, head_texts):
        return self.inner.regressions(base_texts, head_texts)

    def standards(self, root=None, whole=True):
        return self.inner.standards(self.root, whole)

    def brief(self, root=None):
        return self.inner.brief(self.root)

    def approval_check(self, task_type):
        return self.inner.approval_check(task_type)

    def clarification_check(self):
        return self.inner.clarification_check()

    def consolidate(self, verdict, root=None):
        return self.inner.consolidate(verdict, self.root)


async def test_definition_stage_then_delivery(config, tmp_path):
    fakes = Fakes()
    script = script_for(**technical())
    final = await run_graph(script, config, fakes=fakes)

    assert final["status"] == "ready_for_review"
    assert script.slugs == [
        "pjm",
        "product_analyst_interviewer",
        "pm_interviewee",
        "product_analyst_interviewer",
        "product_analyst",
        "pm",
        "tech_lead_ephemeral",
        "tech_lead",
        "developer",
        "tech_lead_review",
    ]
    assert list(final["sections"]) == [
        PJM.name,
        DEFINITION,
        PRODUCT_ANALYST.name,
        PM.name,
        SOLUTION,
        "Tech Lead",
        FINDINGS,  # written by the fan-in, before the wave it hands the table to
        "Developer: api",
        "Tech Lead: review api",
        "Owner rules",  # the step notes that no owner login is configured
    ]
    assert final["flags"] == {"touches_ui": False, "touches_copy": False}  # PM replaces PA's set
    assert unstamped(final["failures"]) == []
    assert final["branch"] == "agentic/GH-1" and final["pull_request"].endswith("/pull/7")
    # A single subtask builds on the task branch itself (ADR-0011).
    assert final["subtasks"]["api"]["branch"] == "agentic/GH-1"
    assert final["subtasks"]["api"]["status"] == "approved" and INTEGRATION not in final["subtasks"]
    assert fakes.workspace.pushed == ["agentic/GH-1"] and fakes.workspace.cleaned == ["GH-1"]
    assert [m for _, m in fakes.workspace.commits] == [
        "GH-1: definition interview",
        "GH-1: product definition",
        "GH-1: solution interview",
    ]
    assert fakes.tracker.labels == [] and len(fakes.tracker.comments) == 1

    pm_input = script.calls[5]["prompt"]
    assert "## Original request" in pm_input and "Users want CSV." in pm_input
    assert f"## {DEFINITION}\n\n### Round 1: questions" in pm_input  # PM checks fidelity
    assert "## Product Analyst\n\n### Behaviour\n\nv1" in pm_input  # the full section
    assert "## PjM" not in pm_input  # PM does not declare it
    assert "You have 2 left" in script.calls[5]["system_prompt"]
    assert script.calls[0]["cwd"] == tmp_path  # PjM runs in the product dir
    assert script.calls[1]["cwd"] == MemoryWorkspace.ROOT / "GH-1"  # the rest, in the task checkout

    doc = FilesystemTaskDocuments(tmp_path).load("GH-1")
    assert doc["status"] == "ready_for_review"
    assert doc["sections"][PM.name].startswith("### Verdict")
    assert doc["pull_request"] == final["pull_request"]


async def _seeded_at_plan(script, config, fakes, inbox=None, **more):
    """The graph holding a plan written by an earlier version, as if the `plan` node had just
    run: the legacy `tracker_checklist` is no longer something a fresh plan can write, so the
    legacy readers keep their proof from a stored state (GH-663)."""
    graph = compiled(script, fakes=fakes, inbox=inbox)
    state = {
        **TASK,
        "type": "feature",
        "status": "planned",
        "sections": {"Tech Lead": "### Solution\n\nHex."},
        "invariants": [],
        "integration_brief": "",
        "estimate": {"cost_usd": 20.0, "files": 5},
        **more,
    }
    await graph.aupdate_state(config, state, as_node="plan")
    return graph


async def test_a_stored_tracker_checklist_delivers_through_the_graph_with_an_empty_start(config):
    """GH-342: the reducer channel starts at `{}`, which the delivery used to subscript.
    The checklist comes from a document stored before GH-663; no plan writes it any more."""
    items = ["Post the verdict table on #1", "Close the follow-ups"]
    fakes = Fakes()
    script = script_for(**technical())
    api = {"id": "api", "title": "API", "brief": "Build it.", "seams": ["GET /x"], "depends_on": []}
    graph = await _seeded_at_plan(
        script,
        config,
        fakes,
        subtasks={"api": plan_revision.pending(api)},
        tracker_checklist=items,
    )
    final = await graph.ainvoke(None, config=config)

    assert final["status"] == "ready_for_review"
    assert final["pull_request"].endswith("/pull/7")
    assert fakes.tracker.closes_issue_calls == [True]  # GH-344: was [False] (ADR-0062 §4)
    posted = [t for _, t in fakes.tracker.comments if t.startswith("Tracker work for you: ")]
    assert len(posted) == 1
    assert final["tracker_checklist_posted"]["hash"] == rules.tracker_hash(items)


async def test_a_stored_plan_with_parts_and_a_checklist_ends_in_a_split_that_posts_it(config):
    """GH-350, the apostrophe #378 shape, from a document stored before GH-663 (a fresh plan
    cannot carry items next to parts): parts plus a checklist item, and an open issue that waits
    on this task. No Tech Lead run, no escalation; both parts open; the waiting issue
    re-pointed by the system; one checklist comment with the stored item only; then `Split:`."""
    parts = planned_parts().structured_output["parts"]
    blocked = ("https://github.com/o/r/issues/379", "Blocked by: #1\n\nThe next cut.")
    fakes = Fakes()
    fakes.tracker.issue_numbers_from = 101
    script = script_for(**technical())
    inbox = MemoryInbox(
        open_issues=[blocked],
        **{"379": {"id": "GH-379", "title": "Next", "description": blocked[1]}},
    )
    graph = await _seeded_at_plan(
        script, config, fakes, inbox, parts=parts, tracker_checklist=["Close #12 as superseded"]
    )
    final = await graph.ainvoke(None, config=config)

    assert final["status"] == "split" and not final.get("escalated")
    assert fakes.tracker.updated_bodies == [(379, "Blocked by: #102\n\nThe next cut.")]
    assert [title for title, _ in fakes.tracker.opened_issues] == ["Catalogue", "Screens"]
    assert not [c for c in script.calls if c["slug"] == "tech_lead"]
    comments = [text for _, text in fakes.tracker.comments]
    assert [c.split(":")[0] for c in comments] == ["Tracker work for you", "Split"]
    checklist = comments[0]
    assert "- [ ] Close #12 as superseded" in checklist
    assert checklist.count("- [ ]") == 1 and "re-point" not in checklist
    assert final["tracker_checklist_posted"]["hash"] == rules.tracker_hash(
        final["tracker_checklist"]
    )


# The early size check (GH-999, ADR-0110): between PM's approval and the design branch.

BRIEF = "Exports must be reachable from the reports page."
EARLY_PARTS = [
    {"title": "Catalogue", "body": f"Export, #1.\n\n> {BRIEF}", "depends_on": []},
    {"title": "Screens", "body": f"Pick, #1.\n\n> {BRIEF}", "depends_on": [1]},
]
CLEARLY_OVER = {"hand_files": 100, "hand_lines": 5000, "test_lines": 100}


def test_the_graph_builds_with_early_size_among_validates_targets():
    graph = compiled(ScriptedRunner(), early_check=True).get_graph()
    edges = {(e.source, e.target) for e in graph.edges}
    assert {("validate", "early_size"), ("early_size", "split"), ("early_size", "plan")} <= edges


async def test_a_clearly_oversized_feature_splits_before_the_design_branch_or_the_plan(config):
    fakes = Fakes()
    fakes.tracker.issue_numbers_from = 101
    script = script_for(
        pm=[
            verdict(
                "approved",
                reason=BRIEF,
                flags={"touches_ui": True, "touches_copy": False},
            )
        ],
        definition_sizer=[early_sized(parts=EARLY_PARTS, **CLEARLY_OVER)],
    )
    graph = compiled(script, fakes=fakes, inbox=MemoryInbox(open_issues=[]), early_check=True)
    final = await graph.ainvoke(TASK, config=config)

    assert final["status"] == "split" and not final.get("escalated")
    assert [r["verdict"] for r in final["early_split"]] == ["split"]
    assert [title for title, _ in fakes.tracker.opened_issues] == ["Catalogue", "Screens"]
    assert script.slugs.count("definition_sizer") == 1
    assert not {"ux_designer", "tech_lead_ephemeral", "tech_lead"} & set(script.slugs)


async def test_the_early_check_runs_once_across_a_returned_prd(config):
    script = script_for(
        product_analyst=[defined(1), defined(2)],
        pm=[verdict("returned", "missing empty state"), verdict("approved")],
        definition_sizer=[early_sized()],
        **technical(),
    )
    final = await compiled(script, early_check=True).ainvoke(TASK, config=config)

    assert final["status"] == "ready_for_review"
    assert script.slugs.count("definition_sizer") == 1
    assert script.slugs.index("definition_sizer") > script.slugs.index("pm", 6)
    assert [r["cause"] for r in final["early_split"]] == ["fits"]


# The definition-side design branch (ADR-0040): only reached when PM validates with
# `touches_ui` set, between PM's own validation and the plan.

DESIGN_SLUGS = ["ux_designer", "ux_lead", "ui_designer", "ui_lead", "pm_consolidator"]


async def test_a_touches_ui_feature_passes_the_five_design_steps_in_order_then_plan(config):
    fakes = Fakes()
    script = script_for(
        pm=[verdict("approved", flags={"touches_ui": True, "touches_copy": False})],
        ux_designer=[design_draft()],
        ux_lead=[design_findings("approved")],
        ui_designer=[design_draft()],
        ui_lead=[design_findings("approved")],
        pm_consolidator=[consolidation("approved")],
        ux_lead_final=[design_findings("approved")],
        ui_lead_final=[design_findings("approved")],
        pm_final=[final_validation("approved")],
        **technical(),
    )
    final = await run_graph(script, config, fakes=fakes)
    assert final["status"] == "ready_for_review"
    i = script.slugs.index("ux_designer")
    assert script.slugs[i : i + len(DESIGN_SLUGS)] == DESIGN_SLUGS
    # Straight on into the plan once consolidation approves.
    assert script.slugs[i + len(DESIGN_SLUGS)] == "tech_lead_ephemeral"
    # No `design` block declared (the default `MemoryStack`): both leads' sections
    # carry the note instead of a rendered screen or a comparison (ADR-0040).
    assert final["sections"]["UX Lead"].startswith(f"_{NO_DESIGN_NOTE}_")
    assert final["sections"]["UI Lead"].startswith(f"_{NO_DESIGN_NOTE}_")
    # No `design` block either, at final validation: the same system-written note,
    # naming the narrower absence (no `sample_app`, not no block at all).
    assert final["sections"]["UX Lead: final walk"].startswith(f"_{NO_SAMPLE_APP_NOTE}_")


async def test_pm_final_validation_returns_to_the_developer_then_runs_again(config):
    """PM's early final validation (ADR-0040): a `returned` verdict reopens the single
    subtask under `PAIR_PM_TECH_LEAD`, with PM's blocking claim entered into the
    findings table as `spec-behaviour`/`plan`/`open`; the Developer resumes over a
    delta built from PM's own section (`rules.return_section`), never the stale
    `Tech Lead: review api`, which still reads approved. Once the incremental review
    approves again, final validation runs a second time and this time approves,
    straight on to delivery -- `final_validation_due`'s own table, end to end."""
    fakes = Fakes()
    script = script_for(
        pm=[verdict("approved", flags={"touches_ui": True, "touches_copy": False})],
        ux_designer=[design_draft()],
        ux_lead=[design_findings("approved")],
        ui_designer=[design_draft()],
        ui_lead=[design_findings("approved")],
        pm_consolidator=[consolidation("approved")],
        ux_lead_final=[design_findings("approved"), design_findings("approved")],
        ui_lead_final=[design_findings("approved"), design_findings("approved")],
        pm_final=[
            final_validation(
                "returned", "still 1037px wide", blocking=["Nueva venta is 1037px wide"]
            ),
            final_validation("approved"),
        ],
        **technical(
            developer=[delivered(), delivered("fixed the width")],
            tech_lead_review=[reviewed("approved"), reviewed("approved")],
        ),
    )
    final = await run_graph(script, config, fakes=fakes)
    assert final["status"] == "ready_for_review"
    assert script.slugs.count("pm_final") == 2
    assert script.slugs.count("ux_lead_final") == 2
    assert script.slugs.count("tech_lead_review") == 2

    rerun = [c for c in script.calls if c["slug"] == "developer"][1]
    assert rerun["resume"] == "dev"  # the same Developer session, not a fresh one
    assert "## PM: final validation" in rerun["prompt"]
    assert "**Returned:** still 1037px wide" in rerun["prompt"]
    assert "## Tech Lead: review api" not in rerun["prompt"]  # stale: it still reads approved

    claims = [f for f in final["findings"] if f["location"] == "PM: final validation"]
    assert claims == [
        {
            "subtask": "api",
            "version": 1,
            "location": "PM: final validation",
            "claim": "Nueva venta is 1037px wide",
            "severity": "blocking",
            "scope": "plan",
            "category": "spec-behaviour",
            "status": "open",
        }
    ]
    assert final["changes_requested"] == {"PM→Tech Lead": 1}


FINAL_DESIGN = Design(
    prototype="pantallas", entry="Home", sample_app="npm run sample", compare=None
)


async def test_a_declared_sample_app_reaches_ux_lead_final_and_is_stopped_after(config):
    """A `design` block with `sample_app` declared (ADR-0040): the handle's own printed
    lines reach UX Lead's final walk verbatim, its design items land with step `final`
    (never the item's own, narrower `step`), and the app is stopped once the node ends,
    whatever PM's verdict was."""
    fakes = Fakes()
    app = MemorySampleApp()
    script = script_for(
        pm=[verdict("approved", flags={"touches_ui": True, "touches_copy": False})],
        ux_designer=[design_draft()],
        ux_lead=[design_findings("approved")],
        ui_designer=[design_draft()],
        ui_lead=[design_findings("approved")],
        pm_consolidator=[consolidation("approved")],
        ux_lead_final=[
            design_findings(
                "approved", items=[{"kind": "observation", "step": "Home", "text": "slow"}]
            )
        ],
        ui_lead_final=[
            design_findings(
                "approved",
                items=[
                    {
                        "kind": "blocking",
                        "step": "Home",
                        "text": "off palette",
                        "criterion": "other",
                    }
                ],
            )
        ],
        pm_final=[final_validation("approved")],
        **technical(),
    )
    final = await run_graph(
        script, config, fakes=fakes, stack=MemoryStack(design=FINAL_DESIGN), sample_app=app
    )
    assert final["status"] == "ready_for_review"
    ux_lead_final_call = next(c for c in script.calls if c["slug"] == "ux_lead_final")
    assert app.result.lines[0] in ux_lead_final_call["prompt"]
    assert not final["sections"]["UX Lead: final walk"].startswith("_")  # no system note
    assert final["design_items"] == [
        {"role_slug": "ux_lead_final", "kind": "observation", "step": "final", "text": "slow"},
        {
            "role_slug": "ui_lead_final",
            "kind": "blocking",
            "step": "final",
            "text": "off palette",
        },
    ]
    assert app.stopped == [app.result]


async def test_a_sample_app_refusal_is_written_into_the_section_without_escalating(config):
    fakes = Fakes()
    refusal = "`npm run sample` exited 1:\nboom"
    script = script_for(
        pm=[verdict("approved", flags={"touches_ui": True, "touches_copy": False})],
        ux_designer=[design_draft()],
        ux_lead=[design_findings("approved")],
        ui_designer=[design_draft()],
        ui_lead=[design_findings("approved")],
        pm_consolidator=[consolidation("approved")],
        ux_lead_final=[design_findings("approved")],
        ui_lead_final=[design_findings("approved")],
        pm_final=[final_validation("approved")],
        **technical(),
    )
    final = await run_graph(
        script,
        config,
        fakes=fakes,
        stack=MemoryStack(design=FINAL_DESIGN),
        sample_app=MemorySampleApp(result=refusal),
    )
    assert final["status"] == "ready_for_review"
    assert not final.get("escalated")
    assert final["sections"]["UX Lead: final walk"].startswith(f"_{refusal}_")


async def test_a_pm_final_return_past_its_limit_escalates_by_returns(config):
    fakes = Fakes()
    script = script_for(
        pm=[verdict("approved", flags={"touches_ui": True, "touches_copy": False})],
        ux_designer=[design_draft()],
        ux_lead=[design_findings("approved")],
        ui_designer=[design_draft()],
        ui_lead=[design_findings("approved")],
        pm_consolidator=[consolidation("approved")],
        ux_lead_final=[design_findings("approved")],
        ui_lead_final=[design_findings("approved")],
        pm_final=[final_validation("returned", "too narrow", blocking=["still 1037px"])],
        **technical(),
    )
    config["configurable"]["max_changes_requested_per_pair"] = 0
    final = await run_graph(script, config, fakes=fakes)
    assert final["status"] == WAITING_ON_HUMAN
    assert final["escalation_class"] == "returns"


async def test_a_bug_or_a_feature_without_touches_ui_never_runs_a_design_step(config):
    """The invariant the rest of this task leans on: a bug, and a feature PM did not
    flag `touches_ui`, go through exactly today's nodes -- no design slug is ever
    called, whatever the product's `design` block says."""
    script = script_for(**technical())  # `verdict()`'s own default: touches_ui False
    final = await run_graph(script, config)
    assert final["status"] == "ready_for_review"
    assert not set(script.slugs) & set(DESIGN_SLUGS)


async def test_a_consolidation_with_a_question_pauses_with_the_questions_class(config):
    """What UX marked as impeding the job becomes a question for the human, escalated
    under the existing `questions` class -- never `returns`, since nothing here is a
    pair at its limit (ADR-0040)."""
    fakes = Fakes()
    script = script_for(
        pm=[verdict("approved", flags={"touches_ui": True, "touches_copy": False})],
        ux_designer=[design_draft()],
        ux_lead=[design_findings("approved")],
        ui_designer=[design_draft()],
        ui_lead=[design_findings("approved")],
        pm_consolidator=[
            consolidation("approved", questions=["Can checkout proceed with no card on file?"])
        ],
    )
    final = await run_graph(script, config, fakes=fakes)
    assert final["status"] == WAITING_ON_HUMAN
    assert final["escalation_class"] == "questions"
    assert final["questions_for_human"] == ["Can checkout proceed with no card on file?"]
    # The branch never reached the plan: consolidation itself paused the task.
    assert "tech_lead_ephemeral" not in script.slugs


async def test_two_subtasks_fan_out_loop_on_a_return_and_integrate(config):
    fakes = Fakes()
    plan = planned({"id": "domain", "title": "Domain", "brief": "b", "seams": ["x"]})
    script = script_for(
        **technical(
            tech_lead=[plan],
            developer__api=[delivered("api")],
            developer__domain=[delivered("domain"), delivered("domain again")],
            developer_integrator=[delivered("merged")],
            tech_lead_review__api=[reviewed("approved")],
            tech_lead_review__domain=[
                reviewed("returned", "no test at the seam"),
                reviewed("approved"),
            ],
            tech_lead_review=[reviewed("approved")],  # the integration, on the task branch
        )
    )
    final = await run_graph(script, config, fakes=fakes)

    assert final["status"] == "ready_for_review"
    # Wave one builds and reviews both subtasks; wave two is only the one that came
    # back; wave three is the integration. A review belongs to its own Developer's
    # branch, so it no longer waits for the slowest of the wave. Which of two branches
    # runs first inside a wave is the event loop's business, hence the sets.
    built, reviews = script.ran("developer"), script.ran("tech_lead_review")
    assert set(built[:2]) == {"api", "domain"} and built[2:] == ["domain"]
    assert set(reviews[:2]) == {"api", "domain"} and reviews[2:] == ["domain", ""]
    # Every branch merged cleanly and the plan declared no integration work, so no
    # integrator runs: the fan-in already joined them. The integration review does.
    assert script.ran("developer_integrator") == []
    subtasks = final["subtasks"]
    assert {s["status"] for s in subtasks.values()} == {"approved"}
    assert subtasks["api"]["branch"] == "agentic/GH-1.api"
    assert subtasks[INTEGRATION]["branch"] == "agentic/GH-1"
    assert final["changes_requested"] == {"Tech Lead→Developer:domain": 1}
    assert "Developer: domain (v1)" in final["sections"]
    assert "Tech Lead: review domain (v1)" in final["sections"]
    rerun = script.calls[8 + 4]
    assert rerun["cwd"] == MemoryWorkspace.ROOT / "GH-1.domain"
    # The return goes back to the same Developer session, over a delta: not the whole
    # context again (ADR-0004, sixth addendum).
    assert rerun["resume"] == "dev"
    assert "## Tech Lead: review domain" in rerun["prompt"]
    assert "**Returned:** no test at the seam" in rerun["prompt"]
    assert "### Verdict\n\n**returned** (`spec-behaviour`)" in rerun["prompt"]
    assert "## Developer: api" not in rerun["prompt"]  # not its subtask
    assert "## PM" not in rerun["prompt"]  # its session already has it
    assert "## Original request" not in rerun["prompt"]
    # The integration review reads the whole task branch from where it started.
    integration = script.calls[-1]
    assert integration["slug"] == "tech_lead_review"
    assert integration["cwd"] == MemoryWorkspace.ROOT / "GH-1"


async def test_approval_writes_the_product_knowledge(config, tmp_path):
    (tmp_path / "CONTEXT.md").write_text("# Product\n\n## Language\n\n**Gym**:\nA business.\n")
    (tmp_path / "docs/product").mkdir(parents=True)
    (tmp_path / "docs/product/members.md").write_text("# Members\n\nOld.\n")
    script = script_for(
        pm=[
            verdict(
                "approved",
                definitions=[{"capability": "reports", "content": REPORTS}],
                glossary=[{"term": "Report", "definition": "A CSV file.", "avoid": "export"}],
            )
        ],
        **technical(),
    )
    final = await run_graph(script, config)
    assert final["status"] == "ready_for_review"

    # Product roles read the glossary whole and an index of the rest (ADR-0001 of the
    # knowledge module) before the task document; PjM does not.
    assert "## Product knowledge" not in script.calls[0]["prompt"]
    # The request's own headings never look like sections, in context or in the file.
    assert "### Why" in script.calls[0]["prompt"] and "\n## Why" not in script.calls[0]["prompt"]
    assert "\n## Why" not in (tmp_path / ".agentic/tasks/GH-1.md").read_text()
    for call in script.calls[1:6]:
        if call["resume"]:  # a resumed session already holds the context
            continue
        assert "## Product knowledge" in call["prompt"]
        assert "A business." in call["prompt"] and "Old." not in call["prompt"]
        assert ".agentic/index/product.md" in call["prompt"]
        assert "## Original request" in call["prompt"]
    # The roles that build read the standards first, then the knowledge.
    assert script.calls[6]["prompt"].startswith("## Engineering standards")
    assert "## Product knowledge" in script.calls[6]["prompt"]

    assert (tmp_path / "docs/product/reports.md").read_text() == REPORTS + "\n"
    assert (tmp_path / "docs/product/members.md").read_text() == "# Members\n\nOld.\n"
    glossary = (tmp_path / "CONTEXT.md").read_text()
    assert "**Gym**:\nA business." in glossary
    assert glossary.rstrip().endswith("**Report**:\nA CSV file.\n_Avoid_: export")


async def test_return_writes_nothing_and_escalation_reaches_the_issue(config, tmp_path):
    # No returns allowed: the first one escalates, and the knowledge stays untouched.
    config["configurable"]["max_changes_requested_per_pair"] = 0
    fakes = Fakes()
    script = script_for(pm=[verdict("returned", "gap")])
    final = await run_graph(script, config, fakes=fakes)
    assert final["status"] == WAITING_ON_HUMAN and "hit 0 returns: gap" in final["escalated"]
    assert not (tmp_path / "docs/product").exists()
    assert not (tmp_path / "CONTEXT.md").exists()
    assert fakes.tracker.labels == [("GH-1", "needs-human")]
    assert fakes.tracker.comments[0][1].startswith("Escalated: PM→Product Analyst hit 0 returns")


async def test_questions_for_the_human_escalate_with_the_list(config):
    fakes = Fakes()
    script = script_for(pm_interviewee=[answers(1, for_human=["Which currency?"])])
    final = await run_graph(script, config, fakes=fakes)
    assert final["status"] == WAITING_ON_HUMAN
    assert final["questions_for_human"] == ["Which currency?"]
    assert script.slugs[-1] == "product_analyst_interviewer"  # the interview ran to its end
    assert "1. Which currency?" in fakes.tracker.comments[0][1]


async def test_approving_a_feature_without_definitions_is_retried_then_escalated(config, tmp_path):
    empty = verdict("approved", definitions=[])
    script = script_for(pm=[empty, empty, empty])
    final = await run_graph(script, config)
    assert final["status"] == WAITING_ON_HUMAN
    assert "without `definitions`" in final["escalated"]
    assert "without `definitions`" in script.calls[6]["prompt"]  # the error went back to PM
    assert not (tmp_path / "docs/product").exists()


async def test_models_follow_kind(config):
    script = script_for(**technical())
    await run_graph(script, config)
    models = {c["slug"]: c["model"] for c in script.calls}
    actor_model = Configuration.model_fields["actor_model"].default
    verifier_model = Configuration.model_fields["verifier_model"].default
    assert models["pjm"] == models["product_analyst"] == actor_model
    assert models["product_analyst_interviewer"] == models["developer"] == actor_model
    assert models["pm"] == models["pm_interviewee"] == verifier_model
    # The efímero (interviewer) runs on the actor model (ADR-0014, addendum
    # 2026-10-05); Tech Lead (who plans and reviews) stays on the verifier model.
    assert models["tech_lead_ephemeral"] == actor_model
    assert models["tech_lead"] == verifier_model
    assert models["tech_lead_review"] == verifier_model


async def test_low_confidence_continues_on_the_feature_path_instead_of_escalating(config):
    # GH-239 edits the case that asserted a low confidence stopped at PjM: the platform
    # guess now routes as a feature, so the next role asked is the Product Analyst's
    # interview. The script holds nothing for it, which is how the test stops there.
    script = ScriptedRunner(pjm=[classified(type_="platform_enhancement", confidence="low")])
    with pytest.raises(AssertionError, match="no scripted result left for product_analyst"):
        await run_graph(script, config)
    assert len(script.calls) == 2  # PjM, then the Product Analyst's interview was asked for


def bug(**queues) -> ScriptedRunner:
    """A runner with the bug path scripted unless overridden: PjM classifies a bug, the
    Product Analyst reproduces and rules it one, PM approves, then the rest."""
    defaults = dict(
        pjm=[classified(type_="bug")], product_analyst_bug=[diagnosed()], pm_bug=[ruled()]
    )
    return ScriptedRunner(**{**defaults, **queues})


async def test_a_bug_is_diagnosed_validated_and_built_like_a_feature(config, tmp_path):
    """The bug path (README.md, 2; issue #65): the diagnosis in place of the definition
    stage, no interview and no flags, then the same technical stage as a feature, PM
    consultant included, up to the pull request."""
    fakes = Fakes()
    script = bug(**technical())
    final = await run_graph(script, config, fakes=fakes)

    assert final["status"] == "ready_for_review" and final["type"] == "bug"
    assert script.slugs == [
        "pjm",
        "product_analyst_bug",
        "pm_bug",
        "tech_lead_ephemeral",
        "tech_lead",
        "developer",
        "tech_lead_review",
    ]
    assert list(final["sections"]) == [
        PJM.name,
        PRODUCT_ANALYST.name,
        PM.name,
        SOLUTION,
        "Tech Lead",
        FINDINGS,
        "Developer: api",
        "Tech Lead: review api",
        "Owner rules",  # the step notes that no owner login is configured
    ]
    assert "flags" not in final  # nobody proposed any: a bug changes no scope
    assert final["pull_request"].endswith("/pull/7")
    # PM ruled against a written definition, so nothing was consolidated: the only
    # commit before the Developer's is the solution interview's.
    assert [m for _, m in fakes.workspace.commits] == ["GH-1: solution interview"]
    assert not (tmp_path / "docs/product").exists()
    # The Product Analyst reproduces in the task's checkout, with the product's checks.
    diagnosis = script.calls[1]
    assert diagnosis["cwd"] == MemoryWorkspace.ROOT / "GH-1"
    assert "## PjM\n\nClear." in diagnosis["prompt"]
    assert "Bash(pytest:*)" in diagnosis["role"].allowed
    # PM reads the diagnosis whole; the Tech Leads read PM's ruling, as on a feature.
    assert "## Product Analyst\n\n### Reproduction\n\nRan it." in script.calls[2]["prompt"]
    assert "## PM\n\n### Verdict\n\napproved: bug" in script.calls[3]["prompt"]
    assert fakes.tracker.comments[-1][1].startswith("Ready for review")
    doc = FilesystemTaskDocuments(tmp_path).load("GH-1")
    assert doc["type"] == "bug" and doc["status"] == "ready_for_review"


async def test_a_bug_whose_behaviour_is_expected_is_discarded(config, tmp_path):
    """PM ruled the product right: no plan, no pull request, no label. The issue is
    told why, and the human closes it (README.md, 3, "Cierre")."""
    fakes = Fakes()
    script = bug(pm_bug=[ruled("approved", "expected_behaviour", "weekly by definition")])
    final = await run_graph(script, config, fakes=fakes)

    assert final["status"] == "discarded" and final["type"] == "bug"
    assert len(script.calls) == 3
    assert "pull_request" not in final and "escalated" not in final
    assert fakes.tracker.pull_requests == [] and fakes.workspace.pushed == []
    assert fakes.tracker.labels == [] and fakes.workspace.cleaned == ["GH-1"]
    assert len(fakes.tracker.comments) == 1
    text = fakes.tracker.comments[0][1]
    assert text.startswith("Discarded: weekly by definition")
    assert "Task document: `.agentic/tasks/GH-1.md`" in text
    assert final["discard_reason"] == "weekly by definition"
    assert final["current_role"] == PJM.name
    doc = FilesystemTaskDocuments(tmp_path).load("GH-1")
    assert doc["status"] == "discarded" and doc["discard_reason"] == "weekly by definition"
    assert not (tmp_path / "docs/product").exists()


async def test_a_returned_diagnosis_goes_back_to_the_product_analyst_then_approves(config):
    script = bug(
        product_analyst_bug=[
            diagnosed("undefined", "", for_pm=["Is weekly the default?"]),
            diagnosed(),
        ],
        pm_bug=[ruled("returned", reason="not reproduced"), ruled()],
        **technical(),
    )
    final = await run_graph(script, config)

    assert final["status"] == "ready_for_review"
    assert final["changes_requested"] == {PAIR_PM_PA.key: 1}
    assert script.slugs[:5] == [
        "pjm",
        "product_analyst_bug",
        "pm_bug",
        "product_analyst_bug",
        "pm_bug",
    ]
    second = script.calls[3]["prompt"]
    assert "## Product Analyst\n\n### Reproduction" in second  # its own previous section
    assert "## PM\n\n### Verdict\n\nreturned: bug" in second and "not reproduced" in second
    assert "You have 1 left" in script.calls[4]["system_prompt"]
    assert f"{PRODUCT_ANALYST.name} (v1)" in final["sections"]
    assert f"{PM.name} (v1)" in final["sections"]
    assert [(r["section"], r["version"]) for r in final["runs"][:5]] == [
        ("PjM", 1),
        ("Product Analyst", 1),
        ("PM", 1),
        ("Product Analyst", 2),
        ("PM", 2),
    ]


async def test_a_platform_enhancement_goes_from_pjm_straight_to_the_plan(config, tmp_path):
    """The platform path (README.md, 2; issue #46): no Product Analyst, no PM, no flags.
    The same technical stage as a feature, run by the platform variants of the Tech
    Lead, and the delivery with no definition to show."""
    fakes = Fakes()
    script = ScriptedRunner(
        pjm=[classified(type_="platform_enhancement")],
        tech_lead_ephemeral_platform=[questions(done=True)],
        tech_lead_platform=[planned()],
        developer=[delivered()],
        tech_lead_review=[reviewed("approved")],
    )
    final = await run_graph(script, config, fakes=fakes)

    assert final["status"] == "ready_for_review"
    assert final["type"] == "platform_enhancement"
    assert script.slugs == [
        "pjm",
        "tech_lead_ephemeral_platform",
        "tech_lead_platform",
        "developer",
        "tech_lead_review",
    ]
    assert list(final["sections"]) == [
        PJM.name,
        SOLUTION,
        "Tech Lead",
        FINDINGS,
        "Developer: api",
        "Tech Lead: review api",
        "Owner rules",  # the step notes that no owner login is configured
    ]
    assert "flags" not in final  # no Product Analyst ran, so no flags were ever proposed
    assert final["pull_request"].endswith("/pull/7")
    assert [m for _, m in fakes.workspace.commits] == ["GH-1: solution interview"]
    # The Tech Leads read PjM's reason, and nothing claims a definition that is not there.
    for call in script.calls[1:3]:
        assert "## PjM\n\nClear." in call["prompt"]
        assert "## PM" not in call["prompt"]
    assert "platform enhancement" in script.calls[1]["system_prompt"]
    doc = FilesystemTaskDocuments(tmp_path).load("GH-1")
    assert doc["type"] == "platform_enhancement" and PM.name not in doc["sections"]


async def test_return_loops_back_then_approves(config):
    script = script_for(
        product_analyst=[defined(1), defined(2)],
        pm=[verdict("returned", "missing empty state"), verdict("approved")],
        **technical(),
    )
    final = await run_graph(script, config)

    assert final["status"] == "ready_for_review"
    assert final["changes_requested"] == {PAIR_PM_PA.key: 1}
    assert script.slugs[4:8] == ["product_analyst", "pm", "product_analyst", "pm"]
    second_define = script.calls[6]
    assert second_define["resume"] is None  # the interview is not repeated
    assert (
        "## Product Analyst\n\n### Behaviour\n\nv1" in second_define["prompt"]
    )  # its own previous
    assert "## PM\n\n### Verdict\n\nreturned" in second_define["prompt"]  # PM's full section
    assert "missing empty state" in second_define["prompt"]
    second_validate = script.calls[7]["prompt"]
    assert "v2" in second_validate and "### Verdict\n\nreturned" in second_validate
    assert "You have 1 left" in script.calls[7]["system_prompt"]
    # The current section holds the latest delivery; the returned one stays as history.
    assert "v2" in final["sections"][PRODUCT_ANALYST.name]
    assert "v1" in final["sections"][f"{PRODUCT_ANALYST.name} (v1)"]
    assert "returned" in final["sections"][f"{PM.name} (v1)"]
    assert [(r["section"], r["version"]) for r in final["runs"][:8]] == [
        ("PjM", 1),
        (DEFINITION, 1),
        (DEFINITION, 2),
        (DEFINITION, 3),
        ("Product Analyst", 1),
        ("PM", 1),
        ("Product Analyst", 2),
        ("PM", 2),
    ]
    # History is not context: the second PM pass reads only current sections.
    assert "(v1)" not in second_validate


async def test_return_limit_escalates(config):
    script = script_for(
        product_analyst=[defined(1), defined(2), defined(3)],
        pm=[verdict("returned"), verdict("returned"), verdict("returned", "still no metrics")],
    )
    final = await run_graph(script, config)

    assert final["status"] == WAITING_ON_HUMAN
    assert final["changes_requested"] == {PAIR_PM_PA.key: 2}
    assert "hit 2 returns: still no metrics" in final["escalated"]
    assert "You have 0 left" in script.calls[-1]["system_prompt"]
    assert len(script.calls) == 10


async def test_role_failure_escalates_and_keeps_failures(config, tmp_path):
    script = script_for(
        product_analyst=[
            AttemptFailed("no structured output", 0.05),
            AttemptFailed("empty markdown", 0.03),
        ],
    )
    final = await run_graph(script, config)

    assert final["status"] == WAITING_ON_HUMAN
    assert final["escalated"].startswith("Product Analyst failed 2 times")
    assert [f["error"] for f in final["failures"]] == ["no structured output", "empty markdown"]
    assert final["cost_usd"] == pytest.approx(0.01 + 0.05 * 2 + 0.1 + 0.05 + 0.03)
    assert PRODUCT_ANALYST.name not in final["sections"]
    doc = FilesystemTaskDocuments(tmp_path).load("GH-1")
    assert [f["error"] for f in doc["failures"]] == ["no structured output", "empty markdown"]
    run = dict(doc["runs"][0])
    for field in ("started_at", "ended_at", "queue_wait_s"):
        assert field in run
        del run[field]
    assert run == {
        "role": "PjM",
        "slug": "pjm",
        "section": "PjM",
        "version": 1,
        "session_id": "",
        "model": Configuration.model_fields["actor_model"].default,
        "cost_usd": 0.01,
        "cost_by_model": {},
        "turns": 0,
        "max_turns": 2,
        "tokens": {},
        "calls": 0,
        "tool_calls": {},
        "subagent_cost_usd": 0,
        "resumed_from": "",
        "cold_fallback": False,
        "failed_cost_usd": 0,
        "denials": 0,
        "turn_notice": False,
        "turn_notice_firings": 0,
        "deliveries": 0,
        "presubmit_denials": 0,
        "main_thread_turns": 0,
    }
    assert doc["status"] == WAITING_ON_HUMAN


GH_373_429 = (
    "You've hit your session limit · resets 5:40am (America/Argentina/Buenos_Aires) "
    "(terminal reason: api_error, HTTP 429, exit code 1)"
)


async def test_the_gh_373_session_limit_pauses_once_with_its_reset_and_no_label(
    config, tmp_path, monkeypatch
):
    monkeypatch.setattr(
        "agentic.core.process.application.run_role._now",
        lambda: datetime(2026, 10, 27, 4, 0, tzinfo=UTC),  # 01:00 -03:00
    )
    script = script_for(
        product_analyst=[AttemptFailed(GH_373_429, 0.0, reason="account_limit")] * 2
    )
    fakes = Fakes()
    final = await run_graph(script, config, fakes=fakes)

    assert final["status"] == WAITING_ON_HUMAN
    assert script.slugs.count("product_analyst") == 1
    assert [c for c in fakes.tracker.labels if c[1] == "needs-human"] == []
    escalated = [text for _, text in fakes.tracker.comments if text.startswith("Escalated:")]
    assert len(escalated) == 1
    doc = FilesystemTaskDocuments(tmp_path).load("GH-1")
    assert unstamped(doc["pause_log"][-2:]) == [
        {
            "kind": "failure",
            "value": "account_limit",
            "section": "Product Analyst",
            "resets_at": "2026-10-27T05:40:00-03:00",
        },
        {"kind": "escalation", "value": "failure"},
    ]
    assert [e["kind"] for e in doc["pause_log"]].count("failure") == 1


async def test_the_task_cap_escalates_once_during_a_fan_out(config):
    # The definition and the plan spend 0.86; both Developer branches start from that
    # total, both find the cap reached, and the escalation reaches the issue once
    # (ADR-0004, third addendum).
    config["configurable"]["task_max_budget_usd"] = 0.7
    fakes = Fakes()
    plan = planned({"id": "domain", "title": "Domain", "brief": "b", "seams": ["x"]})
    script = script_for(**technical(tech_lead=[plan]))
    final = await run_graph(script, config, fakes=fakes)

    assert final["status"] == WAITING_ON_HUMAN
    assert final["escalated"] == "Developer stopped by the task cap: 0.86 of 0.70 USD spent"
    assert "developer" not in script.slugs
    assert final["cost_usd"] == pytest.approx(0.86)
    assert fakes.tracker.labels == [("GH-1", "needs-human")]
    assert len(fakes.tracker.comments) == 1
    assert {s["status"] for s in final["subtasks"].values()} == {"pending"}


async def test_escalating_during_a_fan_out_saves_the_document_with_every_branch(config, tmp_path):
    # Both Developers leave their tree dirty three times and escalate in the same superstep.
    # Each branch saves its own view of the document, so whichever writes last loses
    # the other's failures; `escalate` saves the merged state, and the document ends
    # with both whatever the order.
    fakes = Fakes()
    fakes.workspace.dirty.update(
        {MemoryWorkspace.ROOT / "GH-1.api", MemoryWorkspace.ROOT / "GH-1.domain"}
    )
    plan = planned({"id": "domain", "title": "Domain", "brief": "b", "seams": ["x"]})
    script = script_for(**technical(tech_lead=[plan], developer=[delivered()] * 6))
    final = await run_graph(script, config, fakes=fakes)

    assert final["status"] == WAITING_ON_HUMAN
    assert final["escalated"].startswith("Developer failed 3 times: structured output invalid")
    assert len(final["failures"]) == 6
    doc = FilesystemTaskDocuments(tmp_path).load("GH-1")
    assert len(doc["failures"]) == 6
    assert doc["status"] == WAITING_ON_HUMAN and doc["escalated"] == final["escalated"]
    assert len(fakes.tracker.comments) == 1


async def test_a_branch_that_escalates_does_not_lose_the_sister_that_delivered(config, tmp_path):
    # `domain` leaves its tree dirty three times and escalates; `api` is approved in the same
    # wave. Before the fan-in this was not testable: both branches saved the document
    # and both wrote `status`, so whether the run ended `developing` or
    # `waiting_on_human`, and whether `api`'s approval survived, was the event loop's
    # call. `integrate` settles both, once, with every branch's work merged in.
    fakes = Fakes()
    fakes.workspace.dirty.add(MemoryWorkspace.ROOT / "GH-1.domain")
    plan = planned({"id": "domain", "title": "Domain", "brief": "b", "seams": ["x"]})
    script = script_for(
        **technical(
            tech_lead=[plan],
            developer__api=[delivered("api")],
            developer__domain=[delivered()] * 3,
            tech_lead_review__api=[reviewed("approved")],
        )
    )
    final = await run_graph(script, config, fakes=fakes)

    assert final["status"] == WAITING_ON_HUMAN
    assert final["escalated"].startswith("Developer failed 3 times")
    assert final["subtasks"]["api"]["status"] == "approved"
    assert final["subtasks"]["domain"]["status"] == "pending"
    assert "Tech Lead: review api" in final["sections"]
    doc = FilesystemTaskDocuments(tmp_path).load("GH-1")
    assert doc["status"] == WAITING_ON_HUMAN and doc["escalated"] == final["escalated"]
    assert doc["subtasks"]["api"]["status"] == "approved"
    # Told once, however many branches came back. The failure is a format one with its retakes
    # left (GH-1019), which the poller retakes: no `needs-human` until they are spent.
    assert fakes.tracker.labels == []
    assert len(fakes.tracker.comments) == 1


async def test_the_task_cap_counts_what_the_sister_branches_spent(config):
    # A branch of the fan-out carries a copy of the state, so `cost_usd` only tells it
    # what the task had spent at the fan-out: on its own, each branch would spend a
    # whole cap's worth. What every branch does share is `RunLimits` (ADR-0004, fifth
    # addendum), and the cap is read against it. One role at a time, so the order the
    # branches spend in is the test's, not the event loop's.
    config["configurable"]["task_max_budget_usd"] = 2.0
    config["configurable"]["max_concurrent_roles"] = 1
    plan = planned({"id": "domain", "title": "Domain", "brief": "b", "seams": ["x"]})
    script = script_for(
        **technical(
            tech_lead=[plan],
            developer=[delivered("api"), delivered("domain")],
            tech_lead_review=[reviewed("approved"), reviewed("approved")],
        )
    )
    final = await run_graph(script, config)

    assert final["status"] == WAITING_ON_HUMAN
    assert "stopped by the task cap" in final["escalated"]
    # The definition stage and the plan cost 0.86, each Developer 0.5, each review 0.2.
    # Whichever role would take the run past 2.00 never starts, so at most one role ran
    # beyond the cap and the overrun is one role, not one per branch.
    assert final["cost_usd"] < 2.0 + 0.5
    assert script.slugs.count("developer") + script.slugs.count("tech_lead_review") < 4
    assert INTEGRATION not in final["subtasks"]


async def test_retried_failure_is_recorded_but_not_escalated(config):
    script = script_for(product_analyst=[AttemptFailed("invalid", 0.02), defined()], **technical())
    final = await run_graph(script, config)
    assert final["status"] == "ready_for_review"
    assert unstamped(final["failures"]) == [
        {
            "role": "Product Analyst",
            "attempt": 1,
            "error": "invalid",
            "cost_usd": 0.02,
            "session_id": "",
            "reason": "other",
            "max_turns": PRODUCT_ANALYST.max_turns,
            "slug": "product_analyst",
            "section": "Product Analyst",
            "cold_fallback": False,
            "denials": 0,
            "turn_notice": False,
            "turn_notice_firings": 0,
            "deliveries": 0,
            "presubmit_denials": 0,
            "main_thread_turns": 0,
        }
    ]


async def test_each_node_opens_and_finishes_the_roles_span(config):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    telemetry.configure(tracer_provider=provider)
    try:
        script = script_for(
            product_analyst=[defined(1), defined(2)],
            pm=[verdict("returned", "gap"), verdict("approved")],
            **technical(),
        )
        with telemetry.task_span("GH-1", "t", "gym-saas", arm="default") as run:
            run.finish(await run_graph(script, config, telemetry))
    finally:
        telemetry.configure()
    finished = exporter.get_finished_spans()
    task = finished[-1]
    # Every run record now leaves its own child span too, under the role span it
    # belongs to rather than the task: filtering for the task's direct children
    # recovers exactly one span per node, whatever a node's own patch held.
    task_id = task.get_span_context().span_id
    role_spans = [s for s in finished[:-1] if s.parent and s.parent.span_id == task_id]
    assert [s.name for s in role_spans] == [
        "invoke_agent PjM",
        "invoke_agent Product Analyst",
        "invoke_agent PM",
        "invoke_agent Product Analyst",
        "invoke_agent PM",
        "invoke_agent Tech Lead",
        "invoke_agent Developer",
        "invoke_agent Tech Lead",
    ]
    # Every span but the task's own hangs off some role span, directly or (a run's
    # child) one level further down.
    role_ids = {s.get_span_context().span_id for s in role_spans}
    assert all(s.parent.span_id == task_id or s.parent.span_id in role_ids for s in finished[:-1])
    # The role spans carry what each use case decided; the task span, the totals.
    outcomes = [s.attributes["role.outcome"] for s in role_spans]
    assert outcomes == ["delivered"] * 2 + ["returned"] + ["delivered"] * 5
    assert (
        role_spans[3].attributes["agentic.role.version"] == 2
        and role_spans[3].attributes["agentic.role.rework"]
    )
    assert (
        role_spans[6].attributes["agentic.role.model"]
        == Configuration.model_fields["actor_model"].default
    )
    assert task.attributes["task.status"] == "ready_for_review"
    assert task.attributes["task.returns"] == 1
    # Every role span says which product the run was over, read from what the product
    # declares and not from the task span it hangs under (issue #47).
    assert {s.attributes["product"] for s in role_spans} == {"product"}
    # The plan and the review are both "Tech Lead", but not the same role: before the
    # fix the review node passed the plan's own role, and every review's cost, tokens
    # and duration landed under `role.slug=tech_lead` next to the plan's (the 58% of
    # spend the request opens with). `gen_ai.agent.id` tells them apart now.
    tech_lead_spans = [s for s in role_spans if s.name == "invoke_agent Tech Lead"]
    plan_span, *review_spans = tech_lead_spans
    assert plan_span.attributes[semconv.AGENT_ID] == "tech_lead"
    assert review_spans and all(
        s.attributes[semconv.AGENT_ID] == "tech_lead_review" for s in review_spans
    )


def test_configuration_comes_from_configurable_and_env(monkeypatch, tmp_path):
    cfg = configuration_from({"configurable": {"product_dir": str(tmp_path), "verbose": True}})
    assert cfg.product_dir == tmp_path and cfg.verbose is True
    monkeypatch.setenv("AGENTIC_PRODUCT_DIR", "/elsewhere")
    assert str(
        configuration_from({"configurable": {"product_dir": str(tmp_path)}}).product_dir
    ) == ("/elsewhere")


def test_exported_graph_uses_the_default_ports():
    assert set(composition.graph.nodes) == {
        "classify",
        "define",
        "diagnose",
        "validate",
        "early_size",
        "design_gate",
        "design_question",
        "ux_flow",
        "ux_walk",
        "ui_screens",
        "design_review",
        "consolidate",
        "write_copy",
        "plan",
        "pipeline",
        "integrate",
        "verify",
        "fix_important",
        "owner_rules",
        "deliver",
        "discard",
        "split",
        "tracker_only",
        "evaluated",
        "escalate",
        "pause",
    }


async def test_composition_wires_the_real_telemetry(config, tmp_path):
    """The exported graph and the SDK runner get `core.measurement`'s telemetry, not
    the `NoTelemetry` default: a run through `composition.graph` produces role spans."""
    assert default_ports(Configuration(product_dir=tmp_path)).runner.telemetry is telemetry
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    telemetry.configure(tracer_provider=provider)
    try:
        # The nodes call `default_ports` for real; only the runner and the tracker are
        # swapped, via the module, because `composition.graph` is wired at import time.
        script = ScriptedRunner(pjm=[AttemptFailed("429", reason="account_limit")] * 2)
        real = composition.ClaudeSdkRunner, composition.GhTracker
        composition.ClaudeSdkRunner = lambda **_: script
        composition.GhTracker = lambda *_, **__: MemoryTracker()
        try:
            await composition.graph.compile().ainvoke(TASK, config=config)
        finally:
            composition.ClaudeSdkRunner, composition.GhTracker = real
    finally:
        telemetry.configure()
    # PjM stops the run by failing twice (a low confidence now continues, GH-239), so
    # the role span closes with no delivered run record under it.
    assert [s.name for s in exporter.get_finished_spans()] == ["invoke_agent PjM"]


async def test_a_crash_in_a_node_still_finishes_the_roles_span(config):
    """An exception outside the use case's own failure handling (here: the knowledge
    cannot be written) propagates, but the span closes with an outcome and cost."""

    class BrokenKnowledge(MemoryKnowledge):
        def consolidate(self, verdict, root=None):
            raise OSError("read-only checkout")

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    telemetry.configure(tracer_provider=provider)
    try:
        script = script_for()

        def ports_for(cfg):
            return replace(
                default_ports(cfg),
                runner=script,
                spec_validator=None,  # pins the flow, not the draft Spec
                knowledge=BrokenKnowledge(),
                workspace=MemoryWorkspace(),
                stack=MemoryStack(),
                tracker=MemoryTracker(),
            )

        with pytest.raises(OSError, match="read-only"):
            await (
                build_graph(ports_for, telemetry, arm_for=composition._arm_for)
                .compile()
                .ainvoke(TASK, config=config)
            )
    finally:
        telemetry.configure()
    pm = exporter.get_finished_spans()[-1]
    assert pm.name == "invoke_agent PM"
    assert (
        pm.attributes["role.outcome"] == "failed" and pm.attributes["agentic.role.cost_usd"] == 0.0
    )
    assert pm.status.status_code.name == "ERROR"  # the exception is on the span too


# Pause and resume (ADR-0003, addendum): an escalation pauses in `pause`, after
# `escalate` told the human once; the answer resumes the task where it stopped.


def two_subtasks(**queues) -> ScriptedRunner:
    plan = planned({"id": "domain", "title": "Domain", "brief": "b", "seams": ["x"]})
    return script_for(
        **technical(
            tech_lead=[plan],
            developer=[delivered("api"), delivered("domain")],
            developer_integrator=[delivered("merged")],
            tech_lead_review=[reviewed("approved")] * 3,
            **queues,
        )
    )


def raised(config, **more) -> dict:
    """The same thread with the cap the human raises on `agentic resume`."""
    configurable = {**config["configurable"], "task_budget_usd": 100.0, **more}
    configurable.pop("task_max_budget_usd", None)
    return {"configurable": configurable}


async def test_the_task_cap_pauses_the_task_and_a_raised_cap_resumes_it_to_delivery(config):
    config["configurable"]["task_max_budget_usd"] = 0.7
    fakes = Fakes()
    script = two_subtasks()
    app = compiled(script, fakes=fakes)

    paused = await app.ainvoke(TASK, config=config)
    assert paused["status"] == WAITING_ON_HUMAN
    (waiting,) = paused["__interrupt__"]
    assert waiting.value == {
        "reason": "Developer stopped by the task cap: 0.86 of 0.70 USD spent",
        "spent_usd": pytest.approx(0.86),
        "questions": [],
    }
    assert (await app.aget_state(config)).next == ("pause",)
    assert fakes.tracker.labels == [("GH-1", "needs-human")]
    assert "`agentic resume --issue 1 --task-budget 11`" in fakes.tracker.comments[0][1]

    final = await app.ainvoke(Command(resume={"decision": None}), config=raised(config))
    assert final["status"] == "ready_for_review" and final["escalated"] is None
    assert script.slugs[8:] == [
        "developer",
        "developer",
        "tech_lead_review",
        "tech_lead_review",
        # No integrator: the fan-in merged both branches, so only the review runs.
        "tech_lead_review",
    ]
    assert final["cost_usd"] == pytest.approx(0.86 + 0.5 * 2 + 0.2 * 3)
    assert "Human" not in final["sections"]  # nothing was decided
    assert len(fakes.tracker.labels) == 1  # told once: the resume did not escalate again
    assert fakes.tracker.comments[-1][1].startswith("Ready for review")


def small_estimate():
    """A plan whose estimate (0.60, above what planning spent) caps the run at 1.20 USD."""
    plan = planned(
        {"id": "domain", "title": "Domain", "brief": "b", "seams": ["x"]}, estimated_cost_usd=0.6
    )
    return script_for(
        **technical(
            tech_lead=[plan],
            developer=[delivered("api"), delivered("domain")],
            developer_integrator=[delivered("merged")],
            tech_lead_review=[reviewed("approved")] * 3,
        )
    )


async def test_the_pause_node_stamps_the_resumed_entry_from_the_injected_now(config):
    instant = "2031-02-03T04:05:06.000+00:00"
    app = compiled(small_estimate(), fakes=Fakes(), now=lambda: instant)
    paused = await app.ainvoke(TASK, config=config)
    assert paused["escalation_class"] == "estimate"
    assert {e["at"] for e in paused["pause_log"]} == {instant}

    final = await app.ainvoke(Command(resume={"decision": "Go on."}), config=config)
    assert final["pause_log"][-1] == {"kind": "resumed", "at": instant}


async def test_the_estimate_cap_pauses_and_a_decided_resume_puts_the_proposal_in_force(config):
    script = small_estimate()
    app = compiled(script, fakes=Fakes())
    paused = await app.ainvoke(TASK, config=config)
    assert paused["escalation_class"] == "estimate"
    assert paused["estimate"]["cost_usd"] == 0.6
    proposed = paused["proposed_estimate"]

    # What `agentic resume` sends with a comment and no `--estimate`.
    final = await app.ainvoke(Command(resume={"decision": "Go on."}), config=config)
    assert final["status"] == "ready_for_review"
    assert final["estimate_revisions"] == [{"cost_usd": proposed, "source": "proposed"}]
    assert final["proposed_estimate"] is None
    assert final["estimate"]["cost_usd"] == 0.6


async def test_the_estimate_flag_reaches_the_state_the_graph_resumes_with(config):
    script = small_estimate()
    app = compiled(script, fakes=Fakes())
    paused = await app.ainvoke(TASK, config=config)
    assert paused["escalation_class"] == "estimate"

    # What `agentic resume --estimate 5` sends, with no comment at all.
    final = await app.ainvoke(Command(resume={"decision": None, "estimate": 5.0}), config=config)
    assert final["status"] == "ready_for_review"
    assert final["estimate_revisions"] == [{"cost_usd": 5.0, "source": "human"}]
    assert final["proposed_estimate"] is None
    assert final["estimate"]["cost_usd"] == 0.6


async def test_a_subtask_at_its_limit_resumes_with_the_decision_and_the_pair_reset(config):
    config["configurable"]["max_changes_requested_per_pair"] = 0
    fakes = Fakes()
    script = script_for(
        **technical(
            developer=[delivered("v1"), delivered("v2"), delivered("v3")],
            # The first limit restarts the subtask clean (GH-593); the restarted attempt's
            # own limit is the one that escalates.
            tech_lead_review=[
                reviewed("returned", "wrong first try"),
                reviewed("returned", "no header row"),
                reviewed("approved"),
            ],
        )
    )
    app = compiled(script, fakes=fakes)
    paused = await app.ainvoke(TASK, config=config)
    assert paused["escalated"] == "Tech Lead→Developer:api hit 0 returns: no header row"
    assert paused["subtasks"]["api"]["status"] == "returned"

    decision = "Ship it without the header; the auditors import by position."
    final = await app.ainvoke(Command(resume={"decision": decision}), config=config)
    assert final["status"] == "ready_for_review"
    assert final["changes_requested"] == {"Tech Lead→Developer:api": 0}
    human = final["sections"]["Human"]
    assert human.startswith("### Decision 1\n\nEscalated: Tech Lead→Developer:api hit 0 returns")
    assert human.endswith(decision)
    developer, review = script.calls[-2], script.calls[-1]
    assert developer["slug"] == "developer" and "no header row" in developer["prompt"]
    assert review["slug"] == "tech_lead_review" and f"## Human\n\n{human}" in review["prompt"]


async def test_questions_for_the_human_resume_the_interview_with_the_answer(config, tmp_path):
    # A retake (ADR-0014 addendum), not a second run from scratch: the definition
    # interview closed at round 2 with a question still open, and the resume gets it
    # exactly `INTERVIEW_RETAKE_ROUNDS` (2) more, both seats resumed on the sessions the
    # first run left, never the ordinary cap's worth again.
    fakes = Fakes()
    script = script_for(
        product_analyst_interviewer=[
            questions(1, session="q-old"),
            questions(done=True, session="q-old"),
            questions(2, session="q-new"),
            questions(done=True, session="q-new"),
        ],
        pm_interviewee=[
            answers(1, for_human=["Which currency?"], session="a-old"),
            answers(2, session="a-new"),
        ],
        **technical(),
    )
    app = compiled(script, fakes=fakes)
    paused = await app.ainvoke(TASK, config=config)
    assert paused["questions_for_human"] == ["Which currency?"]

    final = await app.ainvoke(Command(resume={"decision": "USD, always."}), config=config)
    assert final["status"] == "ready_for_review" and final["questions_for_human"] == []

    pa_calls = [c for c in script.calls if c["slug"] == "product_analyst_interviewer"]
    pm_calls = [c for c in script.calls if c["slug"] == "pm_interviewee"]
    # Both seats resume on the sessions the first (paused) run left: the interviewer's
    # own session across the whole thing, and the interviewee's from before the pause.
    assert [c["resume"] for c in pa_calls] == [None, "q-old", "q-old", "q-new"]
    assert [c["resume"] for c in pm_calls] == [None, "a-old"]

    retake_ask, retake_answer = pa_calls[2]["prompt"], pm_calls[1]["prompt"]
    # The interviewer reads the human's decision as its next message, not through
    # context a resumed session never re-reads.
    assert retake_ask.startswith("Branch `agentic/GH-1` is at `")
    assert "## Human\n\n### Decision 1" in retake_ask and "USD, always." in retake_ask
    # The interviewee gets it before the next round's questions, not instead of them.
    assert "## Human\n\n### Decision 1" in retake_answer and "USD, always." in retake_answer
    assert "## Questions (round 3)" in retake_answer

    section = final["sections"]["Interview: Product Analyst→PM"]
    assert "### Round 1: questions" in section and "### Round 3: questions" in section
    assert "USD, always." in FilesystemTaskDocuments(tmp_path).load("GH-1")["sections"]["Human"]


async def test_a_task_seeded_from_its_document_resumes_like_a_checkpoint(config, tmp_path):
    # The rescue path: the checkpoint is gone, the document and git are what is left.
    config["configurable"]["task_max_budget_usd"] = 0.7
    fakes = Fakes()
    script = two_subtasks()
    await compiled(script, fakes=fakes).ainvoke(TASK, config=config)

    # The Developers the cap stopped had their branches created already.
    fakes.workspace.existing_branches.update(
        {"agentic/GH-1": ("t1", "base0"), "agentic/GH-1.api": ("base1", "base1")}
    )
    fakes.workspace.existing_branches["agentic/GH-1.domain"] = ("base1", "base1")
    ports = replace(memory_ports(), documents=FilesystemTaskDocuments(tmp_path))
    ports = replace(ports, workspace=fakes.workspace)
    state = resume.from_document("GH-1", ports)
    app = compiled(script, fakes=fakes)  # a new, empty checkpointer
    await app.aupdate_state(config, state, as_node="escalate")
    final = await app.ainvoke(Command(resume={"decision": None}), config=raised(config))

    assert final["status"] == "ready_for_review"
    assert final["cost_usd"] == pytest.approx(0.86 + 0.5 * 2 + 0.2 * 3)
    assert len(final["runs"]) == 8 + 5  # the document's runs, then the resumed ones
    assert len(fakes.tracker.labels) == 1


async def test_two_tasks_through_one_graph_do_not_share_what_they_spent(tmp_path):
    """`agentic.composition` builds the graph once, at import, and a `langgraph dev`
    server runs every task through it. One `RunLimits` per graph would hand the second
    task the first one's spend and stop it on its first role."""
    fakes = Fakes()
    fakes.workspace.moved.add(MemoryWorkspace.ROOT / "GH-2")
    one = script_for(**technical())
    both = ScriptedRunner(**{slug: queue * 2 for slug, queue in one.queues.items()})
    # One compiled graph for the two tasks, as a `langgraph dev` server has it.
    app = compiled(both, fakes=fakes)

    # A cap one run fits under and two do not: sharing the counter would stop the
    # second task on its first role, which is what this is about.
    where = {"product_dir": str(tmp_path), "task_max_budget_usd": 2.0}
    first = {"configurable": {**where, "thread_id": "GH-1"}}
    final = await app.ainvoke(TASK, config=first)
    assert final["status"] == "ready_for_review"
    assert 1.0 < final["cost_usd"] < 2.0

    second = {"configurable": {**where, "thread_id": "GH-2"}}
    again = await app.ainvoke({**TASK, "id": "GH-2"}, config=second)
    assert again["status"] == "ready_for_review"
    assert again["cost_usd"] == pytest.approx(final["cost_usd"])


async def test_what_one_review_found_reaches_the_next_wave_and_the_integration(config):
    """Issue #17: run 4's two integration returns were already in subtask reviews as
    "worth a remark, not a charge", and nobody downstream ever saw them. They travel now,
    through the system's turn, which writes the findings table after every termination.

    With no wave barrier (GH-364) a returned `domain` restarts as soon as its own turn is
    done, so what it sees depends on whether `api`'s review has been through a turn yet.
    The test fixes that order: `domain`'s review is held until `api`'s remark is in the
    saved table. This is the one existing test edited for the loop: it asserted the order
    the barrier used to impose."""
    remark = {
        **finding(severity="important", claim="counts subscriptions twice", scope="outside"),
        "location": "revenue.py:12",
    }
    plan = planned(
        {"id": "domain", "title": "Domain", "brief": "b", "seams": ["x"]},
        invariants=["Every subscription query folds duplicates."],
    )
    script = script_for(
        **technical(
            tech_lead_ephemeral=[questions(done=True, invariants=["fold duplicates"])],
            tech_lead=[plan],
            developer__api=[delivered("api")],
            developer__domain=[delivered("domain"), delivered("domain again")],
            tech_lead_review__api=[reviewed("approved", findings=[remark])],
            tech_lead_review__domain=[
                reviewed("returned", "no test at the seam"),
                # The pass that approves settles its own row, by location. Nothing else
                # closes a row: an incremental pass is told not to re-read what it
                # already approved, so its silence is not a verdict.
                reviewed("approved", settled=["x.py:1"]),
            ],
            tech_lead_review=[reviewed("approved")],  # the integration
        )
    )
    script = BlockingRunner(**script.queues)
    script.hold("tech_lead_review__domain")
    graph = compiled(script)
    run = asyncio.create_task(graph.ainvoke(TASK, config=config))
    documents = FilesystemTaskDocuments(Path(config["configurable"]["product_dir"]))
    while "counts subscriptions twice" not in saved(documents).get("sections", {}).get(
        FINDINGS, ""
    ):
        await asyncio.sleep(0.01)
    script.release("tech_lead_review__domain")
    final = await asyncio.wait_for(run, 30)
    assert final["status"] == "ready_for_review"

    # The ephemeral proposed; the Tech Lead adopted, and every role that builds or
    # reviews gets the invariant, from the first wave on, when the table is still empty.
    assert final["invariants"] == ["Every subscription query folds duplicates."]
    first_wave = [c for c in script.calls if c["slug"] == "developer"][0]
    assert "1. Every subscription query folds duplicates." in first_wave["system_prompt"]
    assert f"## {FINDINGS}\n\nNone open." in first_wave["prompt"]

    # The second wave's Developer rebuilds `domain` seeing what `api`'s review found,
    # which its own review never told it and its sister could not.
    rebuilt = [c for c in script.calls if c["slug"] == "developer"][-1]
    assert "counts subscriptions twice" in rebuilt["prompt"]
    # And so does the integration review, the one that reads the whole branch.
    assert "counts subscriptions twice" in script.calls[-1]["prompt"]
    assert script.calls[-1]["slug"] == "tech_lead_review"

    # The raw record keeps every pass; the section keeps what is still open. Which of
    # the two branches of a wave appended first is the event loop's business.
    assert {f["subtask"] for f in final["findings"]} == {"api", "domain"}
    assert final["settled_findings"] == ["x.py:1"]
    table = final["sections"][FINDINGS]
    assert table.count("\n") == 2  # a header, its rule, one row: `domain`'s was settled
    assert "counts subscriptions twice" in table and "no test at the seam" not in table


async def test_a_node_whose_product_declares_no_name_still_runs(config):
    """A label is not worth the task: past `preflight` the run is under way, and this is
    the door `preflight` does not guard, `langgraph dev` (issue #47)."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    telemetry.configure(tracer_provider=provider)
    try:
        script = script_for(pjm=[AttemptFailed("429", reason="account_limit")] * 2)
        graph = compiled(script, telemetry, stack=MemoryStack(product=None))
        await graph.ainvoke(TASK, config=config)
    finally:
        telemetry.configure()
    assert exporter.get_finished_spans()[0].attributes["product"] == UNKNOWN_PRODUCT


def _validated_script(**queues) -> ScriptedRunner:
    """A `touches_ui` feature, PM's final validation approving after the last review."""
    return script_for(
        pm=[verdict("approved", flags={"touches_ui": True, "touches_copy": False})],
        ux_designer=[design_draft()],
        ux_lead=[design_findings("approved")],
        ui_designer=[design_draft()],
        ui_lead=[design_findings("approved")],
        pm_consolidator=[consolidation("approved")],
        ux_lead_final=[design_findings("approved")],
        ui_lead_final=[design_findings("approved")],
        pm_final=[final_validation("approved")],
        **queues,
    )


def _several_subtasks() -> ScriptedRunner:
    plan = planned({"id": "domain", "title": "Domain", "brief": "b", "seams": ["x"]})
    return _validated_script(
        **technical(
            tech_lead=[plan],
            developer=[delivered("api"), delivered("domain")],
            developer_integrator=[delivered("merged")],
            tech_lead_review=[reviewed("approved")] * 3,
        )
    )


@pytest.mark.parametrize("several", [True, False], ids=["several subtasks", "one subtask"])
async def test_a_failed_delivery_resumes_through_integrate_to_deliver_at_no_cost(config, several):
    fakes = Fakes()
    fakes.tracker.open_failures = 1
    script = _several_subtasks() if several else _validated_script(**technical())
    app = compiled(script, fakes=fakes)

    paused = await app.ainvoke(TASK, config=config)
    assert "gh pr create failed" in paused["escalated"]
    assert paused["escalation_class"] == "failure" and paused["status"] == WAITING_ON_HUMAN
    assert "pull_request" not in paused
    assert rules.auto_resumable(paused) is None
    assert (await app.aget_state(config)).next == ("pause",)
    assert script.slugs.count("pm_final") == 1
    calls, cost = len(script.calls), paused["cost_usd"]
    final_sections = paused["sections"]["PM: final validation"]

    final = await app.ainvoke(Command(resume={"decision": None}), config=config)

    assert final["status"] == "ready_for_review"
    assert final["pull_request"] == fakes.tracker.url and final["escalated"] is None
    assert len(script.calls) == calls and final["cost_usd"] == cost  # nothing was run again
    assert script.slugs.count("pm_final") == 1
    assert final["sections"]["PM: final validation"] == final_sections
    first, second = fakes.tracker.attempted_bodies
    assert first == second
    assert fakes.workspace.cleaned == ["GH-1"]


async def test_a_failed_delivery_of_a_platform_task_resumes_to_deliver_at_no_cost(config):
    """The platform route has no PM and no final validation: pause -> integrate ->
    deliver all the same (GH-203)."""
    fakes = Fakes()
    fakes.tracker.open_failures = 1
    script = ScriptedRunner(
        pjm=[classified(type_="platform_enhancement")],
        tech_lead_ephemeral_platform=[questions(done=True)],
        tech_lead_platform=[planned()],
        developer=[delivered()],
        tech_lead_review=[reviewed("approved")],
    )
    app = compiled(script, fakes=fakes)

    paused = await app.ainvoke(TASK, config=config)
    assert paused["type"] == "platform_enhancement"
    assert "gh pr create failed" in paused["escalated"]
    assert paused["escalation_class"] == "failure" and paused["status"] == WAITING_ON_HUMAN
    assert "pull_request" not in paused
    assert rules.auto_resumable(paused) is None
    assert (await app.aget_state(config)).next == ("pause",)
    calls, cost = len(script.calls), paused["cost_usd"]

    final = await app.ainvoke(Command(resume={"decision": None}), config=config)

    assert final["status"] == "ready_for_review" and final["escalated"] is None
    assert final["pull_request"] == fakes.tracker.url
    assert len(script.calls) == calls and final["cost_usd"] == cost
    first, second = fakes.tracker.attempted_bodies
    assert first == second
    assert fakes.workspace.cleaned == ["GH-1"]


async def _final_validation_rounds(config, rounds, developer_runs):
    """The sample-app-less UI feature of the test above, with PM's final validation scripted as
    `rounds` (one `final_validation(...)` each); each return the Developer answers (`developer_runs`
    of them, the pair's limit being two) goes through an approving incremental review."""
    script = script_for(
        pm=[verdict("approved", flags={"touches_ui": True, "touches_copy": False})],
        ux_designer=[design_draft()],
        ux_lead=[design_findings("approved")],
        ui_designer=[design_draft()],
        ui_lead=[design_findings("approved")],
        pm_consolidator=[consolidation("approved")],
        ux_lead_final=[design_findings("approved") for _ in rounds],
        ui_lead_final=[design_findings("approved") for _ in rounds],
        pm_final=rounds,
        **technical(
            developer=[delivered()] + [delivered("fixed") for _ in range(developer_runs)],
            tech_lead_review=[reviewed("approved") for _ in range(developer_runs + 1)],
        ),
    )
    return await run_graph(script, config, fakes=Fakes())


def _settled(final):
    return [(r["claim"], r["version"], r["by"]) for r in final.get("plan_settled", [])]


async def test_an_approving_final_validation_settles_the_earlier_rounds_rows(config):
    """GH-374: PM approves at version 3 after two returns; the criteria still standing from both
    earlier rounds are settled `approved` at 3 (round 2 raises round 1's criterion again,
    word for word, so nothing is superseded: the approval settles it), and no row of the
    ledger is left open."""
    final = await _final_validation_rounds(
        config,
        [
            final_validation("returned", "wide", blocking=["Nueva venta is 1037px wide"]),
            final_validation(
                "returned",
                "still wide",
                blocking=["Nueva venta is 1037px wide", "Nueva venta must fit 390px"],
            ),
            final_validation("approved"),
        ],
        developer_runs=2,
    )
    assert final["status"] == "ready_for_review"
    assert _settled(final) == [
        ("Nueva venta is 1037px wide", 3, "approved"),
        ("Nueva venta must fit 390px", 3, "approved"),
    ]
    assert rules.open_findings(final) == []


async def test_a_returning_final_validation_supersedes_only_keys_it_does_not_raise(config):
    """The first return writes no settlement (nothing earlier to settle, see the patch test
    below). The second raises `a` again and adds `b`: nothing is superseded. The third (which
    escalates, the pair's limit reached) raises only `c`: `a` and `b` are superseded at 3, `c`
    -- its own -- stays open."""
    final = await _final_validation_rounds(
        config,
        [
            final_validation("returned", "wide", blocking=["a"]),
            final_validation("returned", "still", blocking=["a", "b"]),
            final_validation("returned", "again", blocking=["c"]),
        ],
        developer_runs=2,
    )
    assert final["status"] == WAITING_ON_HUMAN
    assert _settled(final) == [("a", 3, "superseded"), ("b", 3, "superseded")]
    assert [r["claim"] for r in rules.open_findings(final)] == ["c"]


def test_the_first_returning_final_validation_writes_no_settlement(config):
    """The patch of a run with no earlier PM record carries no `plan_settled` key at all."""
    state = {"subtasks": {"api": {"status": "approved"}}}
    patch = _verdict_patch(
        state,
        configuration_from(config),
        {"verdict": "returned", "reason": "wide", "blocking": ["a"]},
        at="2026-11-06T12:00:00+00:00",
    )
    assert "plan_settled" not in patch
    assert [f["claim"] for f in patch["findings"]] == ["a"]


# --- GH-373: a run stopped after its approved integration and full checks ----------------------

OWED_HEAD = "f08dfc738de2" + "0" * 28
OWED_REMOTE = "6269eea" + "0" * 33
PRE_MERGE_PULL_REQUEST = "https://github.com/o/r/pull/370"


def _stopped_before_publishing() -> dict:
    """GH-361 as its document says: integration approved at H, full checks passed on H, a
    pull request from an earlier delivery, and status `developing`."""
    return {
        **TASK,
        "type": "feature",
        "status": "developing",
        "current_role": "Tech Lead",
        "branch": "agentic/GH-1",
        "pull_request": PRE_MERGE_PULL_REQUEST,
        "task_head": OWED_HEAD,
        "full_checks": {
            "version": 1,
            "head": OWED_HEAD,
            "passed": True,
            "duration_s": 1.0,
            "declared": {"tests": "pytest"},
            "results": [{"name": "tests", "passed": True}],
            "witness": {"passed": True},
        },
        "cost_usd": 20.0,
        "runs": [],
        "subtasks": {
            "api": {
                "id": "api",
                "status": "approved",
                "branch": "agentic/GH-1.api",
                "base": "b1",
                "reviewed_head": "a2",
            },
            "integration": {
                "id": "integration",
                "status": "approved",
                "branch": "agentic/GH-1",
                "base": "b0",
                "reviewed_head": OWED_HEAD,
            },
        },
    }


async def test_a_run_stopped_after_its_approved_checked_head_publishes_it_without_any_role(
    config, tmp_path
):
    fakes = Fakes()
    fakes.workspace.existing_branches["agentic/GH-1"] = (OWED_HEAD[:7], "b0")
    fakes.workspace.existing_branches["agentic/GH-1.api"] = ("a2", "b1")
    # The remote still holds the pre-merge tip, which the branch contains: the push cell.
    fakes.workspace.remote_tips["agentic/GH-1"] = OWED_REMOTE
    fakes.workspace.ancestors = {OWED_REMOTE}
    documents = FilesystemTaskDocuments(tmp_path)
    documents.save(_stopped_before_publishing())
    ports = replace(memory_ports(), documents=documents, workspace=fakes.workspace)
    state = resume.from_document("GH-1", ports)
    r = resume.prepare("GH-1", state, "document", Configuration(product_dir=tmp_path), ports)
    assert r.target == "deliver"

    script = ScriptedRunner()  # every role fails if it is called
    stack = MemoryStack(checks={"tests": "pytest"}, delivery_checks=("tests",))
    app = compiled(script, fakes=fakes, stack=stack)
    await app.aupdate_state(config, r.paused, as_node="escalate")
    final = await app.ainvoke(Command(resume={"decision": None}), config=config)

    assert script.calls == []
    assert fakes.workspace.pushed == ["agentic/GH-1"]
    assert fakes.tracker.pull_requests == []  # the pull request from before is kept
    assert final["status"] == "ready_for_review"
    assert final["pull_request"] == PRE_MERGE_PULL_REQUEST
    assert final["pushed_head"]
    assert not final.get("publish_owed")
    assert "publish_owed" not in (documents.load("GH-1") or {})


def test_the_ports_of_a_node_are_filed_under_the_task_its_thread_is(tmp_path):
    """GH-391: the thread id is the task, so a node's checks are bound to it; with no thread
    there is no task to bind. `_PortsPerRun` is the one place that sees the thread."""
    bound: list[str] = []

    def for_task(ports, task_key):
        bound.append(task_key)
        return ports

    cfg = Configuration(product_dir=tmp_path)
    shared = _PortsPerRun(lambda cfg: memory_ports(), for_task)
    shared(cfg, {"configurable": {"thread_id": "GH-7"}})
    shared(cfg, None)
    assert bound == ["GH-7"]


class _StageZeroUpdate(ScriptedRunner):
    """A runner that, while the Product Analyst works, replaces the PM prompt on disk with a
    text that wants a placeholder nothing fills: a stage0 update under a live run (GH-409)."""

    def __init__(self, system_dir, **queues):
        super().__init__(**queues)
        self.system_dir = system_dir

    async def run_once(self, role, prompt, **kwargs):
        if role.slug == "product_analyst":
            pm = self.system_dir / "pm.md"
            pm.write_text(pm.read_text(encoding="utf-8") + "\n{{docs_review}}\n", encoding="utf-8")
        return await super().run_once(role, prompt, **kwargs)


async def test_a_stage0_update_between_two_nodes_changes_nothing_the_later_one_renders(
    config, tmp_path
):
    system = tmp_path / "system"
    system.mkdir()
    for source in PROMPTS_DIR.glob("*.md"):
        (system / source.name).write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    # A full feature asks PM for the draft Spec: the block is served from the same directory.
    (system / "spec").mkdir()
    for source in (PROMPTS_DIR / "spec").glob("*.md"):
        (system / "spec" / source.name).write_text(source.read_text(encoding="utf-8"), "utf-8")
    original = (system / "pm.md").read_text(encoding="utf-8")
    script = _StageZeroUpdate(system, **script_for(**technical()).queues)
    fakes = Fakes()
    fakes.workspace.moved.update({MemoryWorkspace.ROOT / "GH-1", MemoryWorkspace.ROOT / "GH-1.api"})
    fakes = Fakes()

    def prompts_for(cfg):
        # As production does: the prompts are read again, from disk, on every node.
        return FilesystemPrompts(cfg.product_dir, system_dir=system)

    app = compiled(script, fakes=fakes, prompts_for=prompts_for)
    final = await app.ainvoke(TASK, config=config)

    assert "{{docs_review}}" in (system / "pm.md").read_text(encoding="utf-8")
    assert final["status"] == "ready_for_review"
    # The draft block of a full feature is part of what PM ran with, and so of the hash.
    draft = (system / "spec" / "pm_draft.md").read_text(encoding="utf-8")
    assert final["prompts"]["pm"] == prompt_hash(original + "\n" + draft)
    assert "{{docs_review}}" not in script.calls[5]["system_prompt"]


def test_the_texts_are_pinned_per_run_and_product_not_per_graph(tmp_path):
    built: list[object] = []

    def ports_for(cfg):
        ports = memory_ports()
        built.append(ports.prompts)
        return ports

    shared = _PortsPerRun(ports_for, lambda ports, task: ports)
    cfg = Configuration(product_dir=tmp_path)
    first = shared(cfg, {"configurable": {"thread_id": "GH-1"}})
    again = shared(cfg, {"configurable": {"thread_id": "GH-1"}})
    other_task = shared(cfg, {"configurable": {"thread_id": "GH-2"}})
    other_product = shared(
        Configuration(product_dir=tmp_path / "other"), {"configurable": {"thread_id": "GH-1"}}
    )
    unthreaded = shared(cfg, None)
    assert again.prompts is first.prompts is built[0]
    assert other_task.prompts is built[2] and other_product.prompts is built[3]
    assert unthreaded.prompts is built[4]
