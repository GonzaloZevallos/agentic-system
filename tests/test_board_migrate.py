"""`board migrate` (GH-1166): the use case over a fake `BoardSchema`, its two pure rules and the
texts the domain gives the CLI. Option names come from the constants, never from literals."""

from __future__ import annotations

import inspect
import re
import sys
from collections.abc import Callable
from typing import get_args

import pytest

from agentic import cli
from agentic.core.process.application import board_migrate
from agentic.core.process.application.board_migrate import (
    Applied,
    DryRun,
    NothingToDo,
    Refused,
    Rejected,
    SelfCheckFailed,
    UnknownOutcome,
    exit_code,
    migrate,
    restart_due,
)
from agentic.core.process.application.ports import BoardSchemaRejected
from agentic.core.process.domain import board_schema as bs
from agentic.core.process.domain.board import Etapa
from agentic.core.process.domain.board_schema import (
    DROPPED_ETAPAS,
    ETAPA_FIELD,
    MOTIVO_FIELD,
    PREVIOUS_ETAPAS,
    PREVIOUS_MOTIVO_FIELD,
    SINGLE_SELECT,
    TEXT,
    FieldNode,
    OptionNode,
    RenameField,
    ReplaceOptions,
    Step,
)

OLD = (*PREVIOUS_ETAPAS, *DROPPED_ETAPAS)


def project(
    options: tuple[str, ...] = OLD, motivo: str = PREVIOUS_MOTIVO_FIELD
) -> tuple[FieldNode, ...]:
    nodes = tuple(OptionNode(f"id-{n}", n, "GRAY", "") for n in options)
    return (FieldNode("F1", ETAPA_FIELD, SINGLE_SELECT, nodes), FieldNode("F2", motivo, TEXT, ()))


class FakeSchema:
    """Records every `apply`; `script` says what the n-th `apply` does (default: write it)."""

    def __init__(self, nodes: tuple[FieldNode, ...] | None = None) -> None:
        self.nodes = project() if nodes is None else nodes
        self.applied: list[Step] = []
        self.script: list[Callable[[Step], None]] = []
        self.fail_reads_from: int | None = None
        self.reads = 0

    def fields(self) -> tuple[FieldNode, ...]:
        self.reads += 1
        if self.fail_reads_from is not None and self.reads >= self.fail_reads_from:
            raise OSError("no read")
        return self.nodes

    def apply(self, step: Step) -> None:
        self.applied.append(step)
        index = len(self.applied) - 1
        (self.script[index] if index < len(self.script) else self.write)(step)

    def write(self, step: Step) -> None:
        if isinstance(step, ReplaceOptions):
            options = tuple(
                OptionNode(o.id or f"new-{o.name}", o.name, o.color, o.description)
                for o in step.options
            )
            self.nodes = tuple(
                FieldNode(n.id, n.name, n.data_type, options) if n.id == step.field_id else n
                for n in self.nodes
            )
        else:
            self.nodes = tuple(
                FieldNode(n.id, step.name, n.data_type, n.options) if n.id == step.field_id else n
                for n in self.nodes
            )

    def reject(self, step: Step) -> None:
        raise BoardSchemaRejected("GitHub said no")

    def fail(self, step: Step) -> None:
        raise TimeoutError("gh timed out")

    def write_then_fail(self, step: Step) -> None:
        self.write(step)
        raise TimeoutError("gh timed out")

    def nothing(self, step: Step) -> None:
        return None


def dry_steps() -> tuple[Step, ...]:
    verdict = migrate(FakeSchema(), apply=False)
    assert isinstance(verdict, DryRun)
    return verdict.steps


def test_the_default_run_makes_no_apply_call() -> None:
    schema = FakeSchema()
    verdict = migrate(schema, apply=False)
    assert isinstance(verdict, DryRun)
    assert len(verdict.steps) == 2
    assert schema.applied == []
    assert verdict.etapa is not None
    assert [o.name for o in verdict.etapa.options] == list(OLD)


def test_apply_sends_the_steps_in_order_and_a_second_run_has_nothing_to_do() -> None:
    schema = FakeSchema()

    verdict = migrate(schema, apply=True)

    assert isinstance(verdict, Applied)
    assert schema.applied == list(dry_steps())
    assert isinstance(schema.applied[0], ReplaceOptions)
    assert isinstance(schema.applied[1], RenameField)
    assert isinstance(migrate(schema, apply=True), NothingToDo)
    assert len(schema.applied) == 2


def test_a_refusal_writes_nothing() -> None:
    schema = FakeSchema(project(options=(*OLD, "Something else")))
    verdict = migrate(schema, apply=True)
    assert isinstance(verdict, Refused)
    assert "Something else" in verdict.found
    assert schema.applied == []
    assert exit_code(verdict) == 1
    assert restart_due(verdict) is False


def test_a_rejection_on_the_first_step_never_sends_the_rename() -> None:
    schema = FakeSchema()
    schema.script = [schema.reject]
    verdict = migrate(schema, apply=True)
    assert isinstance(verdict, Rejected)
    assert verdict.sent == ()
    assert verdict.reason == "GitHub said no"
    assert schema.applied == [verdict.failed]
    assert restart_due(verdict) is False


def test_a_rejection_on_the_second_step_names_the_rename_as_pending() -> None:
    schema = FakeSchema()
    schema.script = [schema.write, schema.reject]
    verdict = migrate(schema, apply=True)
    assert isinstance(verdict, Rejected)
    assert len(verdict.sent) == 1
    assert isinstance(verdict.failed, RenameField)
    text = bs.pending_step_text(verdict.failed)
    assert PREVIOUS_MOTIVO_FIELD in text
    assert MOTIVO_FIELD in text
    assert restart_due(verdict) is True
    assert exit_code(verdict) == 1


def test_a_failed_self_check_says_what_it_found() -> None:
    schema = FakeSchema()
    schema.script = [schema.nothing, schema.nothing]
    verdict = migrate(schema, apply=True)
    assert isinstance(verdict, SelfCheckFailed)
    assert OLD[0] in verdict.found
    assert PREVIOUS_MOTIVO_FIELD not in verdict.found
    assert exit_code(verdict) == 1
    assert restart_due(verdict) is True


def test_a_first_step_that_fails_without_writing_is_never_resent() -> None:
    schema = FakeSchema()
    schema.script = [schema.fail]
    verdict = migrate(schema, apply=True)
    assert isinstance(verdict, UnknownOutcome)
    assert (verdict.sent, verdict.changed, verdict.error) == ((), False, "TimeoutError")
    assert len(schema.applied) == 1
    assert restart_due(verdict) is False


def test_a_second_step_that_fails_without_writing_changed_nothing_but_the_first_was_sent() -> None:
    schema = FakeSchema()
    schema.script = [schema.write, schema.fail]
    verdict = migrate(schema, apply=True)
    assert isinstance(verdict, UnknownOutcome)
    assert len(verdict.sent) == 1
    assert verdict.changed is False
    assert len(schema.applied) == 2
    assert restart_due(verdict) is True


def test_a_second_step_that_writes_then_fails_changed_against_the_read_before_it() -> None:
    schema = FakeSchema()
    schema.script = [schema.write, schema.write_then_fail]
    verdict = migrate(schema, apply=True)
    assert isinstance(verdict, UnknownOutcome)
    assert verdict.changed is True
    assert len(schema.applied) == 2


def test_a_re_read_that_fails_leaves_changed_unknown() -> None:
    schema = FakeSchema()
    schema.script = [schema.fail]
    schema.fail_reads_from = 2
    verdict = migrate(schema, apply=True)
    assert isinstance(verdict, UnknownOutcome)
    assert verdict.changed is None
    assert restart_due(verdict) is True
    assert exit_code(verdict) == 1


def test_a_failed_read_before_a_later_step_sends_nothing_more() -> None:
    schema = FakeSchema()
    schema.fail_reads_from = 2
    verdict = migrate(schema, apply=True)
    assert isinstance(verdict, UnknownOutcome)
    assert (verdict.in_flight, verdict.changed, len(verdict.sent)) == (None, False, 1)
    assert len(schema.applied) == 1


def test_the_rules_over_the_verdicts_that_write_nothing_or_everything() -> None:
    steps = dry_steps()
    for verdict in (NothingToDo(None), DryRun(None, steps), Applied(None, steps)):
        assert exit_code(verdict) == 0
    assert restart_due(NothingToDo(None)) is False
    assert restart_due(DryRun(None, steps)) is False
    assert restart_due(Applied(None, steps)) is True


def test_the_domain_texts_come_from_the_constants() -> None:
    line = bs.uncounted_line()
    assert all(name in line for name in DROPPED_ETAPAS)
    replace = bs.pending_step_text(ReplaceOptions("F1", ()))
    assert all(name in replace for name in get_args(Etapa))
    assert replace.endswith("then rerun")
    assert bs.pending_step_text(RenameField("F2", MOTIVO_FIELD)).endswith("then rerun")


def test_schema_apply_has_one_caller() -> None:
    assert len(re.findall(r"\.apply\(", inspect.getsource(board_migrate))) == 1


def test_no_old_option_name_is_repeated_as_a_literal() -> None:
    names = "|".join(re.escape(n) for n in (*PREVIOUS_ETAPAS, *DROPPED_ETAPAS))
    pattern = re.compile(rf"""["'](?:{names})["']""")
    for source in (
        inspect.getsource(board_migrate),
        inspect.getsource(cli._board_migrate),
        inspect.getsource(cli._board_verdict_line),
        inspect.getsource(sys.modules[__name__]),
    ):
        assert pattern.search(source) is None


@pytest.mark.parametrize("apply", [False, True])
def test_a_clean_project_has_nothing_to_do_and_no_write(apply: bool) -> None:
    nodes = project(options=get_args(Etapa), motivo=MOTIVO_FIELD)
    schema = FakeSchema(nodes)
    assert isinstance(migrate(schema, apply=apply), NothingToDo)
    assert schema.applied == []


def test_the_field_names_live_only_in_the_domain() -> None:
    for source in (
        inspect.getsource(board_migrate),
        inspect.getsource(cli),
        inspect.getsource(sys.modules[__name__]).split("def test_the_field_names")[0],
    ):
        assert MOTIVO_FIELD not in source
        assert PREVIOUS_MOTIVO_FIELD not in source
