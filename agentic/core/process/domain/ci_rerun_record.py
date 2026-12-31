"""The closed words and the persisted shape of what became of the tests CI failed when a
Developer is reopened. A leaf: it imports neither `task` nor `rules`, so `task` can type a field
with it without closing an import cycle."""

from typing import Literal, TypedDict

CiRerunSource = Literal["ci", "ci_dispatch"]
CiRerunOutcome = Literal["passed", "failed", "not_run"]
CiRerunReason = Literal[
    "no_log",
    "no_ids",
    "no_form",
    "ambiguous",
    "unusable_id",
    "no_result",
    "timed_out",
    "not_ready",
    "time_limit",
    "gate_not_run",
]


class CiRerunRecord(TypedDict):
    """What a Developer run records about the tests CI failed. `head` is the delivered head the
    verdict is about and `source` the red record's `ran_on`. Only non-zero counts are stored.
    `outcomes` counts ids only; `reasons` counts ids, except `no_log` and `no_ids`, which count
    logs (1 for an empty read), and `no_form`, which counts 1. So a record with no ids has empty
    `outcomes` and its reason explains it. `incomplete` says the logs may have named more tests
    than were read. No key holds a test id or any text of a log."""

    head: str
    source: CiRerunSource
    outcomes: dict[CiRerunOutcome, int]
    reasons: dict[CiRerunReason, int]
    incomplete: bool
