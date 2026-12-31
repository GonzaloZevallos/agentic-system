"""Whether the playbook reflection is working: what one run says, and the failure streak kept
per product across runs. Pure: no I/O, no clock; the time arrives as an argument.

A cause holds system-owned words, an exception class name or two counts, never a message."""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
from typing import Literal

from .ci_push import scrub

FAILURE_THRESHOLD = 3
NOTICE_TITLE = "The playbook reflection keeps failing"
NOTICE_MARKER = "<!-- agentic-reflect-failing -->"
RECORD_VERSION = 1

VerdictKind = Literal["failure", "success", "neither"]


@dataclass(frozen=True)
class Verdict:
    """What a run proves about the reflection. `cause` is `""` unless it is a failure."""

    kind: VerdictKind
    cause: str = ""


def _failure(cause: str) -> Verdict:
    return Verdict("failure", scrub(cause))


def classify_raised(exception_class: str) -> Verdict:
    """A run that raised is always a failure."""
    return _failure(f"the run raised {exception_class}")


def classify_finished(
    *, reflected: int, failed: int, stopped: str, read_playbooks: bool
) -> Verdict:
    """What a run that ended without raising says; the first rule that applies wins. `stopped`
    is the class name of the exception that stopped the batch, or `""`.

    Known limit: `reflected` counts every finished task, including one with no facts that never
    called the role, so such a task hides an otherwise total failure."""
    if stopped:
        return _failure(f"the environment stopped the batch: {stopped}")
    if reflected > 0 and failed == reflected:
        return _failure(f"every task of the batch failed: {failed} of {reflected}")
    if read_playbooks:
        return Verdict("success")
    return Verdict("neither")


@dataclass(frozen=True)
class ReflectionHealth:
    """The durable record of one product's reflection. `issue` is informative only; `pending`
    says the tracker may still disagree with the streak."""

    streak: int
    issue: int | None
    cause: str
    failed_at: str
    pending: bool

    def to_data(self) -> dict[str, object]:
        return {
            "version": RECORD_VERSION,
            "streak": self.streak,
            "issue": self.issue,
            "cause": self.cause,
            "failed_at": self.failed_at,
            "pending": self.pending,
        }

    @classmethod
    def from_data(cls, raw: object) -> ReflectionHealth | None:
        """The record `raw` holds, or `None` if it is not exactly one of this version."""
        names = {"version", *(field.name for field in fields(cls))}
        if not isinstance(raw, dict) or set(raw) != names:
            return None
        version, streak, issue = raw["version"], raw["streak"], raw["issue"]
        cause, failed_at, pending = raw["cause"], raw["failed_at"], raw["pending"]
        # `type(...) is int`, because a bool passes `isinstance(..., int)`.
        if type(version) is not int or version != RECORD_VERSION:
            return None
        if type(streak) is not int or streak < 0:
            return None
        if issue is not None and (type(issue) is not int or issue <= 0):
            return None
        if not isinstance(cause, str) or not isinstance(failed_at, str):
            return None
        if not isinstance(pending, bool):
            return None
        return cls(streak, issue, cause, failed_at, pending)


def transition(
    prior: ReflectionHealth | None, verdict: Verdict, at: str
) -> ReflectionHealth | None:
    """The record after a run; `None` only when there is none and the run proves nothing.

    A record created here is `pending`: an issue may already be open from before the file was
    lost, and only a lookup can tell."""
    if verdict.kind == "neither":
        return prior
    before = prior or ReflectionHealth(0, None, "", "", pending=True)
    if verdict.kind == "failure":
        streak = before.streak + 1
        pending = before.pending or streak >= FAILURE_THRESHOLD
        return ReflectionHealth(streak, before.issue, verdict.cause, at, pending)
    pending = before.pending or before.streak >= FAILURE_THRESHOLD
    return replace(before, streak=0, pending=pending)
