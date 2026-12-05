"""GH-1166: `GhBoardSchema` over an injected `gh` run. The responses are shaped like what
`gh api graphql` prints; the accepted input names are the ones GitHub's introspection of
the two input types answered on 2026-12-05. Option names come from `get_args(Etapa)`."""

from __future__ import annotations

import ast
import inspect
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, get_args, get_type_hints

import pytest

from agentic.core.process.adapters.github import board_schema as module
from agentic.core.process.adapters.github.board import ERRORS_SHOWN
from agentic.core.process.adapters.github.board_schema import GhBoardSchema
from agentic.core.process.application.ports import (
    Board,
    BoardSchema,
    BoardSchemaRejected,
    TrackerRateLimited,
    TrackerTimedOut,
    TrackerUnreachable,
)
from agentic.core.process.domain.board import Etapa
from agentic.core.process.domain.board_schema import (
    FieldNode,
    OptionNode,
    RenameField,
    ReplaceOptions,
)
from agentic.core.process.domain.github_access import GithubAccess, Turn

ETAPAS = get_args(Etapa)
OPTION_INPUT = ("id", "name", "color", "description")
UPDATE_INPUT = (
    "clientMutationId",
    "fieldId",
    "name",
    "singleSelectOptions",
    "multiSelectOptions",
    "iterationConfiguration",
)


def introspection(opt=OPTION_INPUT, upd=UPDATE_INPUT) -> dict:
    def fields(names):
        return {"inputFields": [{"name": n} for n in names]}

    return {"data": {"opt": fields(opt), "upd": fields(upd)}}


@dataclass
class Reply:
    body: Any
    code: int = 0
    stderr: str = ""


def project(nodes: list, more: bool = False) -> dict:
    fields = {"pageInfo": {"hasNextPage": more}, "nodes": nodes}
    return {"data": {"repositoryOwner": {"projectV2": {"fields": fields}}}}


class FakeGh:
    """Answers each `gh` call from `script`, in order: a `Reply`, a dict (an exit 0 body) or an
    exception to raise. Records the argv and the `--input` body (read while the file lives)."""

    def __init__(self, *script, events: list[str] | None = None):
        self.script = list(script)
        self.events = events if events is not None else []
        self.calls: list[list[str]] = []
        self.bodies: list[dict] = []

    def __call__(self, args, **kwargs):
        self.events.append("run")
        self.calls.append(list(args))
        self.bodies.append(json.loads(Path(args[args.index("--input") + 1]).read_text()))
        step = self.script.pop(0)
        if isinstance(step, BaseException):
            raise step
        reply = step if isinstance(step, Reply) else Reply(step)
        out = reply.body if isinstance(reply.body, str) else json.dumps(reply.body)
        return subprocess.CompletedProcess(args, reply.code, out, reply.stderr)


class RecordingGate:
    cap_s = 30.0

    def __init__(self, events: list[str]):
        self.events = events

    def take(self, remaining_s: float) -> Turn:
        self.events.append("turn")
        return Turn("granted", 0.0)


def schema(gh: FakeGh, **extra) -> GhBoardSchema:
    return GhBoardSchema(Path("/p"), "owner", 3, gh, log=lambda _line: None, **extra)


def options(*ids: str | None) -> tuple[OptionNode, ...]:
    return tuple(
        OptionNode(id=oid, name=ETAPAS[i], color="BLUE", description=f"about {i}")
        for i, oid in enumerate(ids)
    )


MIXED = options("O_0", None, "O_2", None)
REPLACE = ReplaceOptions("F_1", MIXED)
RENAME = RenameField("F_2", "renamed")
OK = {"data": {"updateProjectV2Field": {"clientMutationId": None}}}


def sent(gh: FakeGh) -> dict:
    """The `input` variable of the mutation, the second call."""
    assert "updateProjectV2Field" in gh.bodies[1]["query"]
    return gh.bodies[1]["variables"]["input"]


# -- the mutation's variables -------------------------------------------------------------


def test_replace_sends_every_option_in_order_with_its_id_name_color_and_description():
    gh = FakeGh(introspection(), OK)
    schema(gh).apply(REPLACE)
    assert sent(gh)["fieldId"] == "F_1"
    got = sent(gh)["singleSelectOptions"]
    assert len(got) == len(MIXED)
    for given, want in zip(got, MIXED, strict=True):
        assert given["name"] == want.name
        assert given["color"] == want.color
        assert given["description"] == want.description
        assert given.get("id") == want.id
        assert ("id" in given) == (want.id is not None)
    assert [o["name"] for o in got] == [o.name for o in MIXED]


def test_the_variables_are_typed_and_the_body_goes_through_input():
    gh = FakeGh(introspection(), OK)
    schema(gh).apply(REPLACE)
    assert gh.calls[1][1:4] == ["api", "graphql", "--input"]
    assert "$input: UpdateProjectV2FieldInput!" in gh.bodies[1]["query"]
    assert set(gh.bodies[1]["variables"]) == {"input"}
    assert "O_0" not in gh.bodies[1]["query"]


def test_the_option_keys_are_exactly_the_introspected_names():
    gh = FakeGh(introspection(), OK)
    schema(gh).apply(ReplaceOptions("F_1", options("O_0")))
    assert set(sent(gh)["singleSelectOptions"][0]) == set(OPTION_INPUT)


def test_options_without_ids_go_without_them_even_when_id_is_not_accepted():
    gh = FakeGh(introspection(opt=("name", "color", "description")), OK)
    schema(gh).apply(ReplaceOptions("F_1", options(None, None)))
    assert all("id" not in o for o in sent(gh)["singleSelectOptions"])


def test_rename_sends_only_the_field_id_and_the_name():
    gh = FakeGh(introspection(), OK)
    schema(gh).apply(RENAME)
    assert sent(gh) == {"fieldId": "F_2", "name": "renamed"}


# -- the guard ----------------------------------------------------------------------------


def test_a_mixed_replacement_is_refused_when_ids_are_not_accepted_and_nothing_is_sent():
    gh = FakeGh(introspection(opt=("name", "color", "description")))
    with pytest.raises(BoardSchemaRejected):
        schema(gh).apply(REPLACE)
    assert len(gh.calls) == 1
    assert "__type" in gh.bodies[0]["query"]


def test_a_replacement_is_refused_without_singleselectoptions_and_nothing_is_sent():
    gh = FakeGh(introspection(upd=("fieldId", "name")))
    with pytest.raises(BoardSchemaRejected):
        schema(gh).apply(REPLACE)
    assert len(gh.calls) == 1


def test_a_rename_is_refused_when_name_is_not_accepted_and_nothing_is_sent():
    gh = FakeGh(introspection(upd=("fieldId", "singleSelectOptions")))
    with pytest.raises(BoardSchemaRejected):
        schema(gh).apply(RENAME)
    assert len(gh.calls) == 1


@pytest.mark.parametrize(
    "body", [{"errors": [{"message": "no"}]}, {"data": {"opt": None, "upd": None}}, "not json"]
)
def test_an_unreadable_introspection_is_a_value_error_and_nothing_is_sent(body):
    gh = FakeGh(body)
    with pytest.raises(ValueError) as caught:
        schema(gh).apply(REPLACE)
    assert not isinstance(caught.value, BoardSchemaRejected)
    assert len(gh.calls) == 1


# -- fields -------------------------------------------------------------------------------

NODES = [
    {"id": "F_text", "name": "a text", "dataType": "TEXT"},
    {
        "id": "F_sel",
        "name": "a select",
        "dataType": "SINGLE_SELECT",
        "options": [
            {"id": "O_0", "name": ETAPAS[0], "color": "RED", "description": "first"},
            {"id": "O_1", "name": ETAPAS[1], "color": None, "description": None},
        ],
    },
    {},
]


def test_fields_reads_the_nodes_as_the_domain_does():
    gh = FakeGh(project(NODES))
    got = schema(gh).fields()
    assert got == (
        FieldNode("F_text", "a text", "TEXT", ()),
        FieldNode(
            "F_sel",
            "a select",
            "SINGLE_SELECT",
            (
                OptionNode("O_0", ETAPAS[0], "RED", "first"),
                OptionNode("O_1", ETAPAS[1], "GRAY", ""),
            ),
        ),
    )
    assert gh.bodies[0]["variables"] == {"owner": "owner", "number": 3}
    assert "options { id name color description }" in " ".join(gh.bodies[0]["query"].split())


def test_two_fields_calls_make_two_queries():
    gh = FakeGh(project(NODES), project([]))
    reader = schema(gh)
    assert len(reader.fields()) == 2
    assert reader.fields() == ()
    assert len(gh.calls) == 2


@pytest.mark.parametrize(
    "body",
    [
        project(NODES, more=True),
        {"errors": [{"message": "boom"}]},
        {"data": {"repositoryOwner": {"projectV2": None}}},
        "not json",
        "[]",
    ],
)
def test_fields_that_cannot_be_trusted_are_a_value_error(body):
    with pytest.raises(ValueError):
        schema(FakeGh(body)).fields()


# -- errors in the response ---------------------------------------------------------------


@pytest.mark.parametrize("code", [0, 1])
def test_a_body_with_errors_is_rejected_whatever_the_exit_code(code):
    errors = {"errors": [{"message": "field is locked", "path": ["updateProjectV2Field"]}]}
    gh = FakeGh(introspection(), Reply(errors, code=code, stderr="gh: boom"))
    with pytest.raises(BoardSchemaRejected, match="field is locked"):
        schema(gh).apply(REPLACE)
    assert len(gh.calls) == 2


@pytest.mark.parametrize("code", [0, 1])
def test_a_rate_limited_body_says_so_first(code):
    errors = {"errors": [{"type": "RATE_LIMITED", "message": "slow down"}]}
    gh = FakeGh(introspection(), Reply(errors, code=code))
    with pytest.raises(BoardSchemaRejected, match=r"^rate limited: slow down"):
        schema(gh).apply(RENAME)


def test_only_a_few_errors_are_shown_and_a_plain_one_has_no_prefix():
    many = {"errors": [{"message": f"e{i}"} for i in range(ERRORS_SHOWN + 1)]}
    gh = FakeGh(introspection(), many)
    with pytest.raises(BoardSchemaRejected) as caught:
        schema(gh).apply(RENAME)
    text = str(caught.value)
    assert not text.startswith("rate limited")
    assert f"e{ERRORS_SHOWN - 1}" in text and f"e{ERRORS_SHOWN}" not in text
    assert text.endswith("+1 more")


def test_an_unreadable_mutation_answer_is_a_value_error_not_a_rejection():
    gh = FakeGh(introspection(), "not json")
    with pytest.raises(ValueError) as caught:
        schema(gh).apply(RENAME)
    assert not isinstance(caught.value, BoardSchemaRejected)


# -- transport failures -------------------------------------------------------------------

FAILURES = {
    "exit 4": (Reply("", 4, "gh auth login"), ValueError),
    "plain 403": (Reply("", 1, "gh: forbidden (HTTP 403)"), ValueError),
    "no status": (Reply("<html>", 1, "something odd"), ValueError),
    "gateway 502": (Reply("", 1, "gh: bad gateway (HTTP 502)"), ValueError),
    "rate limit": (Reply("", 1, "API rate limit exceeded"), TrackerRateLimited),
    "gh missing": (FileNotFoundError("gh"), ValueError),
    "timeout": (subprocess.TimeoutExpired(["gh"], 30), TrackerTimedOut),
    "unreachable": (Reply("", 1, "error connecting to api.github.com"), TrackerUnreachable),
}
PHASES = {"fields": 0, "introspection": 0, "mutation": 1}


@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("name", FAILURES)
def test_a_transport_failure_is_what_run_gh_raises_and_is_never_retried(name, phase):
    failure, expected = FAILURES[name]
    ahead = [introspection()] * PHASES[phase]
    gh = FakeGh(*ahead, failure)
    reader = schema(gh)
    with pytest.raises(expected) as caught:
        reader.fields() if phase == "fields" else reader.apply(RENAME)
    assert not isinstance(caught.value, BoardSchemaRejected)
    assert type(caught.value) is expected
    assert len(gh.calls) == len(ahead) + 1


# -- the write turn -----------------------------------------------------------------------


def test_only_the_mutation_takes_a_turn_and_after_the_introspection():
    events: list[str] = []
    gh = FakeGh(project([]), introspection(), OK, events=events)
    access = GithubAccess(gate=RecordingGate(events))
    both = schema(gh, access=access)
    both.fields()
    assert events == ["run"]
    both.apply(RENAME)
    assert events == ["run", "run", "turn", "run"]
    assert "__type" in gh.bodies[1]["query"]
    assert "updateProjectV2Field" in gh.bodies[2]["query"]


def test_a_timeout_in_the_mutation_is_one_introspection_and_one_mutation_call():
    events: list[str] = []
    gh = FakeGh(introspection(), subprocess.TimeoutExpired(["gh"], 30), events=events)
    with pytest.raises(TrackerTimedOut):
        schema(gh, access=GithubAccess(gate=RecordingGate(events))).apply(REPLACE)
    assert events == ["run", "turn", "run"]
    assert "updateProjectV2Field" in gh.bodies[1]["query"]


# -- structure ----------------------------------------------------------------------------


def members(protocol: type) -> set[str]:
    return {name for name in vars(protocol) if not name.startswith("_")}


def test_the_board_the_poller_holds_changes_no_schema():
    assert members(Board).isdisjoint(members(BoardSchema))
    assert not {"apply", "fields"} & members(Board)
    assert members(BoardSchema) == {"apply", "fields"}


def test_the_adapter_takes_no_clock():
    assert "clock" not in inspect.signature(GhBoardSchema.__init__).parameters
    assert set(get_type_hints(GhBoardSchema.__init__)) >= {"calls", "access", "latch"}


def imported(source: str) -> tuple[set[str], set[str]]:
    """The modules the source imports and the names it takes from `.board`."""
    modules: set[str] = set()
    from_board: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            modules.add((node.module or "").split(".")[0])
            if node.module == "board" and node.level == 1:
                from_board |= {alias.name for alias in node.names}
    return modules, from_board


def test_the_module_reads_no_clock_and_takes_no_private_name_from_board():
    modules, from_board = imported(Path(module.__file__).read_text(encoding="utf-8"))
    assert not {"time", "datetime"} & modules
    assert from_board and not [name for name in from_board if name.startswith("_")]


def test_the_import_scan_rejects_a_clock_and_a_private_name():
    modules, from_board = imported("import time\nfrom .board import _Unauthenticated, describe\n")
    assert "time" in modules
    assert from_board == {"_Unauthenticated", "describe"}
