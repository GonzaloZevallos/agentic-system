"""The design direction gate through the compiled graph (GH-1356, #1376): a UI feature whose
direction is not `ready` stops with the owner before any design role runs; a bare resume reads
the upstream again; any other task goes through the nodes it always did."""

from __future__ import annotations

import itertools
from typing import Any

import pytest
from langgraph.types import Command

from agentic import composition
from agentic.core.process.application import design_gate
from agentic.core.process.application.ports import Upstream
from agentic.core.process.domain import design_answer as da
from agentic.core.process.domain import rules
from agentic.core.process.domain.task import DirectionVerdict
from agentic.shared.configuration import Configuration
from tests.core.process.adapters.langgraph.test_graph import (
    TASK,
    Fakes,
    compiled,
    script_for,
    technical,
)
from tests.core.process.application.test_design_gate import build as gate_ports
from tests.fakes import (
    FakeDesignDirectionJudge,
    FakeDesignDirectionReader,
    consolidation,
    delivered,
    design_draft,
    design_findings,
    final_validation,
    measured,
    reviewed,
    verdict,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
def config(tmp_path):
    return {"configurable": {"product_dir": str(tmp_path), "thread_id": "GH-1"}}


X, Y = "a" * 40, "b" * 40
UI = {"touches_ui": True, "touches_copy": False}
DESIGN_ROLES = {"ux_designer", "ux_lead", "ui_designer", "ui_lead", "pm_consolidator"}
GAPS = DirectionVerdict("incomplete", ("Concepto", "Tokens"))
BARE = Command(resume={"decision": None})


def read(final):
    """What the gate recorded of its reading: the commit and the state, the `runs` mark aside."""
    record = dict(final["design_direction"])
    assert isinstance(record.pop("runs"), int)
    return record


def ui_script(**more):
    queues = {
        "pm": [verdict("approved", flags=UI)],
        "ux_designer": [design_draft()],
        "ux_lead": [design_findings("approved")],
        "ui_designer": [design_draft()],
        "ui_lead": [design_findings("approved")],
        "pm_consolidator": [consolidation("approved")],
        "ux_lead_final": [design_findings("approved")],
        "ui_lead_final": [design_findings("approved")],
        "pm_final": [final_validation("approved")],
        **technical(),
        **more,
    }
    return script_for(**queues)


def gate_app(script, *, tip=X, found=None, judge=None, note=None, **ports):
    """The graph with the gate's own ports: `found` maps a commit to what the reader returns."""
    fakes = Fakes()
    fakes.workspace.upstream_answer = Upstream("origin/main", tip, note)
    reader = FakeDesignDirectionReader(found if found is not None else {X: ("ready", ())})
    ports = {
        "design_direction_reader": reader,
        "design_direction_judge": judge or FakeDesignDirectionJudge(),
        **ports,
    }
    return compiled(script, fakes=fakes, design_ports=ports), fakes, reader


def design_ran(script):
    return DESIGN_ROLES & set(script.slugs)


async def test_an_absent_direction_ends_escalated_with_no_design_role_run(config):
    script = ui_script()
    judge = FakeDesignDirectionJudge(default=DirectionVerdict("absent", ()))
    app, _, _ = gate_app(script, found={X: (None, ())}, judge=judge)

    paused = await app.ainvoke(TASK, config=config)

    assert read(paused) == {"commit": X, "state": "absent"}
    assert paused["escalation_class"] == "questions"
    assert paused["design_cause"] == "design_direction"
    assert "no design direction yet" in paused["escalated"]
    assert not paused.get("questions_for_human")
    assert not design_ran(script) and "ui_designer" not in script.slugs


async def test_an_incomplete_direction_lists_its_headings(config):
    script = ui_script()
    judge = FakeDesignDirectionJudge(default=GAPS)
    app, _, _ = gate_app(script, judge=judge)

    paused = await app.ainvoke(TASK, config=config)

    assert read(paused) == {"commit": X, "state": "incomplete"}
    assert "`Concepto`, `Tokens`" in paused["escalated"]
    assert not design_ran(script)


async def test_a_failed_ux_designer_attempt_still_stops_at_the_gate(config):
    script = ui_script()
    app, _, _ = gate_app(script, judge=FakeDesignDirectionJudge(default=GAPS))
    failure = {"role": "UX Designer", "reason": "other", "error": "boom"}

    paused = await app.ainvoke({**TASK, "failures": [failure]}, config=config)

    assert paused["design_direction"]["state"] == "incomplete"
    assert paused["escalation_class"] == "questions"
    assert "ux_designer" not in script.slugs


async def test_four_unread_passes_end_in_the_cap(config):
    script = ui_script()
    app, _, _ = gate_app(script, design_direction_reader=None)

    paused = await app.ainvoke(TASK, config=config)
    causes = [paused["design_cause"]]
    for _ in range(3):
        paused = await app.ainvoke(BARE, config=config)
        causes.append(paused["design_cause"])

    assert causes == ["design_direction"] * 3 + ["design_direction_cap"]
    assert paused["design_direction"]["state"] == "unread"
    assert not design_ran(script)


async def test_a_bare_resume_after_the_owner_commits_records_the_new_commit_and_goes_on(config):
    script = ui_script()
    judge = FakeDesignDirectionJudge({"gaps": GAPS})
    app, fakes, reader = gate_app(script, found={X: ("gaps", ())}, judge=judge)
    paused = await app.ainvoke(TASK, config=config)
    assert read(paused) == {"commit": X, "state": "incomplete"}

    # The owner commits a complete file: the upstream tip moves.
    fakes.workspace.upstream_answer = Upstream("origin/main", Y, None)
    reader.found[Y] = ("filled", ())
    final = await app.ainvoke(BARE, config=config)

    assert read(final) == {"commit": Y, "state": "ready"}
    assert reader.calls == [X, Y, *[Y] * 5]  # the gate twice, then the five design roles
    assert not final.get("design_cause")
    assert final["status"] == "ready_for_review"
    first_design = script.slugs.index("ux_designer")
    assert script.slugs[first_design : first_design + 5] == [
        "ux_designer",
        "ux_lead",
        "ui_designer",
        "ui_lead",
        "pm_consolidator",
    ]


async def test_a_ready_direction_goes_straight_to_ux_flow(config):
    script = ui_script()
    app, _, reader = gate_app(script)

    final = await app.ainvoke(TASK, config=config)

    assert read(final) == {"commit": X, "state": "ready"}
    assert script.slugs.index("pm") < script.slugs.index("ux_designer")
    assert final["status"] == "ready_for_review"
    assert reader.calls == [X] * 6  # the gate, then the five design roles


async def test_a_task_that_does_not_touch_ui_never_meets_the_gate(config):
    script = script_for(
        pm=[verdict("approved", flags={"touches_ui": False, "touches_copy": False})],
        **technical(developer=[delivered()], tech_lead_review=[reviewed("approved")]),
    )
    app, fakes, reader = gate_app(script)

    final = await app.ainvoke(TASK, config=config)

    assert final["status"] == "ready_for_review"
    assert not final.get("design_direction")
    assert not design_ran(script)
    assert reader.calls == []


@pytest.mark.parametrize(
    ("upstream", "reader", "why"),
    [
        (Upstream("HEAD", X, "detached HEAD"), "ok", "not a fetched remote branch"),
        (Upstream("HEAD", None, "unborn"), "ok", "no upstream commit"),
        (Upstream("origin/main", X, None), "raises", "could not be read (commit)"),
        (Upstream("origin/main", X, None), "none", "reader is not wired"),
    ],
    ids=["upstream note", "no sha", "raising reader", "none reader"],
)
async def test_an_unread_direction_names_its_cause_and_keeps_the_sha(config, upstream, reader, why):
    script = ui_script()
    ports = {"design_direction_reader": None} if reader == "none" else {}
    found = {X: ("ready", ())} if reader == "ok" else {}
    app, fakes, _ = gate_app(script, found=found, **ports)
    fakes.workspace.upstream_answer = upstream

    paused = await app.ainvoke(TASK, config=config)

    assert read(paused) == {"commit": upstream.sha, "state": "unread"}
    assert why in paused["escalated"]
    assert "missing" not in paused["escalated"]
    assert not design_ran(script)


# -- the declared edges ---------------------------------------------------------------------

ROUTES = {
    "validate": rules.after_validate,
    "early_size": rules.after_early_size,
    rules.DESIGN_GATE: rules.after_design_gate,
    "ux_flow": rules.after_ux_flow,
    "ux_walk": rules.after_ux_walk,
    "ui_screens": rules.after_ui_screens,
    "design_review": rules.after_design_review,
    "consolidate": rules.after_consolidate,
    "write_copy": rules.after_write_copy,
    "pause": rules.resume_target,
}
RUNS = [
    [],
    [{"role": "UX Designer"}],
    [{"role": "UX Designer"}, {"role": "UX Lead"}],
    [{"role": "UX Designer"}, {"role": "UX Lead"}, {"role": "UI Designer"}, {"role": "UI Lead"}],
]
RECORDS = [None, {}, {"commit": X, "state": "absent"}, {"commit": X, "state": "ready"}]
FLAGS = [
    {},
    {"touches_ui": True},
    {"touches_copy": True},
    {"touches_ui": True, "touches_copy": True},
]


def declared_edges() -> dict[str, set[str]]:
    edges: dict[str, set[str]] = {}
    for edge in composition.graph.compile().get_graph().edges:
        edges.setdefault(edge.source, set()).add(edge.target)
    return edges


ENTRIES = {"validate", "early_size", "pause"}


def states(node: str):
    """The states a node's route reads. Past the entries, a design role has run before the route is
    asked: `ux_flow` with no run escalates (`escalated`), it never routes on."""
    for runs, record, flags, status in itertools.product(
        RUNS, RECORDS, FLAGS, ["definition_ready", "defined", "approved"]
    ):
        if node not in ENTRIES and not runs:
            continue
        if node == rules.DESIGN_GATE and not (record and record["state"] == "ready"):
            continue  # a gate that did not read `ready` escalates: its route never runs
        extra = {} if record is None else {"design_direction": record}
        yield measured({"type": "feature", "runs": runs, "flags": flags, "status": status, **extra})


@pytest.mark.parametrize("node", ROUTES)
def test_a_rule_that_returns_the_gate_has_it_as_a_declared_edge_of_its_node(node):
    """Only the gate target is checked: the grid holds states no live run reaches, where the older
    routes would name nodes their lists never had."""
    reached = {t for s in states(node) if (t := ROUTES[node](s)) is not None}
    assert rules.DESIGN_GATE not in reached or rules.DESIGN_GATE in declared_edges()[node]


def test_the_gate_is_an_edge_only_of_the_nodes_that_can_reach_design_step_with_no_ux_run():
    declared = declared_edges()
    listing = {node for node, targets in declared.items() if rules.DESIGN_GATE in targets}
    # `design_question` is the one other node that names the gate: an answered question asks for a
    # reread of the direction, whatever UX Designer ran.
    assert listing - {rules.DESIGN_QUESTION} == {"validate", "early_size", "pause"}
    assert rules.DESIGN_GATE in declared[rules.DESIGN_QUESTION]
    reaching = {
        node
        for node, rule in ROUTES.items()
        if any(rule(s) == rules.DESIGN_GATE for s in states(node))
    }
    assert reaching == listing - {rules.DESIGN_QUESTION}


# -- the design question's edges (GH-1357) --------------------------------------------------

ASKED: Any = {
    "number": 1,
    "choice": "layout",
    "options": [{"letter": "A", "text": "Dense", "references": []}],
    "recommended": "A",
    "asked_commit": None,
}
ANSWER: Any = {"letter": "A", "text": "Dense", "closed_by": "letter", "runs": 9}


def question_states():
    """States holding a question, open or answered, over the runs and records of the grid."""
    for runs, record, answered in itertools.product(RUNS, RECORDS, [False, True]):
        question = {**ASKED, "answer": ANSWER} if answered else ASKED
        extra = {} if record is None else {"design_direction": record}
        yield measured(
            {
                "type": "feature",
                "runs": runs,
                "flags": {"touches_ui": True},
                "status": "definition_ready",
                "design_questions": [question],
                **extra,
            }
        )


ROLE_OF = {
    "ux_flow": "UX Designer",
    "ux_walk": "UX Lead",
    "ui_screens": "UI Designer",
    "design_review": "UI Lead",
    "consolidate": "PM: consolidation",
    "write_copy": "Tech Writer",
}
OFFERED: Any = [{"letter": "A", "text": "Dense", "references": []}]
STEPS = {
    rules.DESIGN_GATE,
    rules.DESIGN_QUESTION,
    "ux_flow",
    "ux_walk",
    "ui_screens",
    "design_review",
    "consolidate",
    "write_copy",
    "plan",
}


async def applied(step: str, state: dict[str, Any], cfg) -> list[dict[str, Any]]:
    """The states `step`'s node can leave `state` in, through the real patches: the gate's own
    patch, the run a role adds, a question UI Designer asks or not, the owner's answer by letter
    or by rule through `answer_patch` with `runs_mark`."""
    if step == rules.DESIGN_GATE:
        patch = await design_gate.design_gate(state, cfg, gate_ports())
        return [{**state, "design_direction": patch["design_direction"]}]
    if step == rules.DESIGN_QUESTION:
        return [
            {**state, **da.answer_patch(state, {1: reading}, da.runs_mark(state))}
            for reading in ("A", "owner_rule")
        ]
    ran = {**state, "runs": [*state["runs"], {"role": ROLE_OF[step]}]}
    asking = da.ask_patch(ran, "layout", OFFERED, "A", None)
    if step == "ui_screens" and not state.get("design_questions") and asking:
        return [ran, {**ran, **asking}]
    return [ran]


async def walk(state: dict[str, Any], cfg, seen: list, depth: int = 0) -> None:
    """Every (node, state after it) the ladder leads through, from `state`, until it falls through
    to the plan. Each state is one a router is really asked on."""
    step = rules.design_step(state)
    if step is None or depth > 14:
        return
    for after in await applied(step, state, cfg):
        seen.append((step, after))
        await walk(after, cfg, seen, depth + 1)


async def reached(tmp_path):
    cfg = Configuration(product_dir=tmp_path)
    start = measured(
        {
            "type": "feature",
            "flags": {"touches_ui": True, "touches_copy": True},
            "status": "definition_ready",
            "runs": [],
        }
    )
    seen: list = []
    await walk(start, cfg, seen)
    routers = {**ROUTES, rules.DESIGN_QUESTION: rules.after_design_question}
    found: dict[str, set[str]] = {}
    for step, state in seen:
        found.setdefault(step, set()).add(routers[step](state) or "none")
    return found


@pytest.mark.parametrize("node", ROUTES)
def test_every_router_that_can_return_a_design_step_names_the_question_node(node):
    """Invariant 6: a router built on `design_step` has `design_question` in its path map, so the
    ladder naming it never meets a map that lacks it. The question node's own router is no
    exception to the next test: it never returns itself, as the node escalates on an open one."""
    assert rules.DESIGN_QUESTION in declared_edges()[node]


async def test_the_walk_goes_through_every_design_node(tmp_path):
    """The walk is not vacuous: it meets the gate, the question node and each design role."""
    assert set(await reached(tmp_path)) == {rules.DESIGN_GATE, rules.DESIGN_QUESTION, *ROLE_OF}


async def test_every_design_step_value_a_design_router_returns_is_a_key_of_its_path_map(tmp_path):
    """Over the states the real patches lead each design node to, whatever `design_step` returns
    (the plan when it returns nothing) is a declared edge of that node: no route meets a map
    without it. `design_question` among the routers, which falls through to the gate or beyond."""
    declared = declared_edges()
    for node, values in (await reached(tmp_path)).items():
        assert values - {"none"} <= STEPS, node
        assert values - {"none"} <= declared[node], (node, values - declared[node])


@pytest.mark.parametrize("node", ["validate", "early_size", "pause"])
def test_an_entry_router_names_every_design_step_it_can_return(node):
    """The entries ask the ladder with the design branch untouched or paused anywhere in it: they
    must name the question node and the gate, the nodes a question reaches."""
    assert {rules.DESIGN_GATE, rules.DESIGN_QUESTION, "ux_flow", "plan"} <= declared_edges()[node]


def test_the_asking_run_never_routes_to_design_review_through_the_graph_routes():
    asking = measured(
        {
            "type": "feature",
            "flags": {"touches_ui": True},
            "design_direction": {"commit": X, "state": "ready", "runs": 0},
            "runs": [{"role": "UX Designer"}, {"role": "UX Lead"}, {"role": "UI Designer"}],
            "design_questions": [ASKED],
        }
    )
    assert rules.after_ui_screens(asking) == rules.DESIGN_QUESTION


# -- the question asked and answered through the compiled graph (GH-1357) -------------------

CHOICE = "Layout of the list"
REFS = {"https://ref/a": "a", "https://ref/b": "b"}


def ask_draft(choice: str = CHOICE):
    option = {"bans_checked": True}
    draft = design_draft("### Screens\n\nDrawn.")
    draft.structured_output["design_question"] = {
        "choice": choice,
        "options": [
            {"letter": "A", "text": "Dense table", "references": ["https://ref/a"], **option},
            {"letter": "B", "text": "Cards", "references": ["https://ref/b"], **option},
        ],
        "recommended": "A",
    }
    return draft


def asking_app(*, ui_designer):
    script = ui_script(ui_designer=ui_designer)
    judge = FakeDesignDirectionJudge(keys={"ready": frozenset(REFS.values())}, key_map=REFS)
    app, fakes, reader = gate_app(script, found={X: ("ready", ())}, judge=judge)
    return app, script, fakes, reader


def owner_resume(paused: dict[str, Any], *comments: str) -> Command:
    """The graph's resume for the owner's `comments`: the parser and the answer patch the resume
    use case runs, over the offered letters of each open question."""
    offered = {q["number"]: {o["letter"] for o in q["options"]} for q in paused["design_questions"]}
    readings = da.answers(list(comments), offered, [])
    patch = da.answer_patch(paused, readings, da.runs_mark(paused))
    return Command(resume={"decision": None, "design_questions": patch["design_questions"]})


async def test_a_question_escalates_and_the_owners_letter_reruns_ui_designer_then_ui_lead(config):
    app, script, _, reader = asking_app(ui_designer=[ask_draft(), design_draft()])

    paused = await app.ainvoke(TASK, config=config)

    assert paused["design_cause"] == "design_option"
    assert paused["escalation_class"] == "questions"
    assert [q["number"] for q in paused["design_questions"]] == [1]
    assert paused["design_questions"][0]["asked_commit"] == X
    assert "ui_lead" not in script.slugs

    final = await app.ainvoke(owner_resume(paused, "Design 1: B"), config=config)

    assert final["design_questions"][0]["answer"]["letter"] == "B"
    assert script.slugs.count("ui_designer") == 2 and "ui_lead" in script.slugs
    pick = f"Design 1 - {CHOICE}: B, Cards"
    assert pick not in script.prompts("ui_designer")[0]
    assert pick in script.prompts("ui_designer")[1]
    assert pick in script.prompts("ui_lead")[0]
    assert "Closed design questions" not in script.prompts("ux_designer")[0]
    assert "Closed design questions" not in script.prompts("ux_lead")[0]
    assert final["status"] == "ready_for_review"
    assert set(reader.calls) == {X}


async def test_when_upstream_moved_between_ask_and_answer_both_roles_read_the_recorded_commit(
    config,
):
    app, script, fakes, reader = asking_app(ui_designer=[ask_draft(), design_draft()])
    paused = await app.ainvoke(TASK, config=config)
    asked_at = len(reader.calls)

    fakes.workspace.upstream_answer = Upstream("origin/main", Y, None)
    reader.found[Y] = ("moved direction", ())
    final = await app.ainvoke(owner_resume(paused, "Design 1: A"), config=config)

    recorded = final["design_direction"]["commit"]
    assert recorded == Y
    after = reader.calls[asked_at:]
    assert after[0] == Y and set(after) == {Y}  # the gate's reread, then every role at it
    assert "moved direction" in script.prompts("ui_designer")[1]
    assert "moved direction" in script.prompts("ui_lead")[0]
    assert final["design_questions"][0]["asked_commit"] == X


async def test_a_malformed_reply_re_escalates_with_the_number_open_and_a_valid_one_then_closes_it(
    config,
):
    app, script, _, _ = asking_app(ui_designer=[ask_draft(), design_draft()])
    paused = await app.ainvoke(TASK, config=config)

    again = await app.ainvoke(owner_resume(paused, "Design 1: Z"), config=config)

    assert again["design_cause"] == "design_option"
    [question] = again["design_questions"]
    assert question["number"] == 1 and question["malformed"] is True
    assert "answer" not in question
    assert script.slugs.count("ui_designer") == 1 and "ui_lead" not in script.slugs

    final = await app.ainvoke(owner_resume(again, "Design 1: A"), config=config)

    assert final["design_questions"][0]["answer"]["letter"] == "A"
    assert script.slugs.count("ui_designer") == 2 and "ui_lead" in script.slugs
