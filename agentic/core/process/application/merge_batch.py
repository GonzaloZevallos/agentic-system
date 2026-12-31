"""The order of a green landing batch's merges (GH-1482; ADR-0121, cited): the members one at a
time, ending at the first that does not merge.

How one member is merged is the caller's function, which `agentic merge --batch` composes."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from .merge import MergeResult


@dataclass(frozen=True)
class BatchOutcome:
    """`landed`: the members merged, in order. `stopped`: the result of the first member that was
    not merged, `None` when all of them were."""

    landed: tuple[int, ...]
    stopped: MergeResult | None = None


def merge_batch(members: Sequence[int], merge_member: Callable[[int], MergeResult]) -> BatchOutcome:
    landed: list[int] = []
    for number in members:
        result = merge_member(number)
        if result.kind != "merged":
            return BatchOutcome(tuple(landed), result)
        landed.append(number)
    return BatchOutcome(tuple(landed))
