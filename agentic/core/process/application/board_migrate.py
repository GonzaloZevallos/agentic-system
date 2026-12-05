"""`board migrate` (GH-1166): move the GitHub Project to the five Etapa options and the renamed
blocking-reason text field. A person runs it; the poller and the roles never call it.

`migrate(schema, apply)` reads the Project's fields once, computes the steps once and answers a
closed verdict. Without `apply` nothing is written. `_send` is the one function that checks the
flag and the only caller of `schema.apply`. A step GitHub rejects stops the run. A step that
fails any other way has an unknown outcome: it is never resent; the Project is read once more
and the verdict says whether it changed since the read taken just before that step. No clock.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import get_args

from ..domain.board import Etapa
from ..domain.board_schema import (
    ETAPA_FIELD,
    MOTIVO_FIELD,
    TEXT,
    FieldNode,
    SchemaRefusal,
    Step,
    etapa_field,
    schema_steps,
)
from .ports import BoardSchema, BoardSchemaRejected


@dataclass(frozen=True)
class _Read:
    etapa: FieldNode | None
    """The Etapa (or Status) field as first read, with its options."""


@dataclass(frozen=True)
class NothingToDo(_Read):
    pass


@dataclass(frozen=True)
class DryRun(_Read):
    steps: tuple[Step, ...]


@dataclass(frozen=True)
class Applied(_Read):
    steps: tuple[Step, ...]


@dataclass(frozen=True)
class Refused(_Read):
    found: str


@dataclass(frozen=True)
class Rejected(_Read):
    sent: tuple[Step, ...]
    failed: Step
    reason: str


@dataclass(frozen=True)
class SelfCheckFailed(_Read):
    sent: tuple[Step, ...]
    found: str


@dataclass(frozen=True)
class UnknownOutcome(_Read):
    sent: tuple[Step, ...]
    in_flight: Step | None
    error: str
    changed: bool | None
    """Whether the Project differs from the read taken just before `in_flight`; `None` when
    the read after the failure failed too."""


Verdict = NothingToDo | DryRun | Applied | Refused | Rejected | SelfCheckFailed | UnknownOutcome


def _send(schema: BoardSchema, step: Step, apply: bool) -> None:
    """The one write path: without `apply` nothing reaches the Project."""
    if apply:
        schema.apply(step)


def _changed(schema: BoardSchema, before: tuple[FieldNode, ...]) -> bool | None:
    try:
        return schema.fields() != before
    except Exception:
        return None


def _found(nodes: tuple[FieldNode, ...]) -> str:
    etapa = etapa_field(nodes)
    label = ETAPA_FIELD if etapa is None else etapa.name
    options = None if etapa is None else [o.name for o in etapa.options]
    motivo = [f"{n.name} ({n.data_type})" for n in nodes if n.name == MOTIVO_FIELD]
    return f"{label} options: {options}; {MOTIVO_FIELD} fields: {motivo}"


def _sound(nodes: tuple[FieldNode, ...]) -> bool:
    etapa = etapa_field(nodes)
    if etapa is None:
        return False
    names = [o.name for o in etapa.options]
    five = get_args(Etapa)
    if len(names) != len(five) or set(names) != set(five):
        return False
    return any(n.name == MOTIVO_FIELD and n.data_type == TEXT for n in nodes)


def migrate(schema: BoardSchema, apply: bool) -> Verdict:
    first = schema.fields()
    etapa = etapa_field(first)
    steps = schema_steps(first)
    if isinstance(steps, SchemaRefusal):
        return Refused(etapa, steps.found)
    if not steps:
        return NothingToDo(etapa)
    if not apply:
        return DryRun(etapa, steps)
    sent: list[Step] = []
    before = first
    for index, step in enumerate(steps):
        if index:
            try:
                before = schema.fields()
            except Exception as exc:
                return UnknownOutcome(etapa, tuple(sent), None, type(exc).__name__, False)
        try:
            _send(schema, step, apply)
        except BoardSchemaRejected as exc:
            return Rejected(etapa, tuple(sent), step, str(exc))
        except Exception as exc:
            changed = _changed(schema, before)
            return UnknownOutcome(etapa, tuple(sent), step, type(exc).__name__, changed)
        sent.append(step)
    try:
        after = schema.fields()
    except Exception as exc:
        return UnknownOutcome(etapa, tuple(sent), None, type(exc).__name__, None)
    if not _sound(after):
        return SelfCheckFailed(etapa, tuple(sent), _found(after))
    return Applied(etapa, steps)


def restart_due(verdict: Verdict) -> bool:
    """Whether a poller may hold the Project's old identity: something was sent, or the Project
    may have changed. The one rule; the CLI only prints its answer."""
    if isinstance(verdict, UnknownOutcome):
        return bool(verdict.sent) or verdict.changed is not False
    if isinstance(verdict, Applied):
        return True
    if isinstance(verdict, Rejected | SelfCheckFailed):
        return bool(verdict.sent)
    return False


def exit_code(verdict: Verdict) -> int:
    return 0 if isinstance(verdict, NothingToDo | DryRun | Applied) else 1
