"""What kind of `gh` call an argument list is (GH-990).

A kind is the command, not a rate bucket: `api_graphql` is `gh api graphql`, `api_rest` is a
`gh api repos/...` path, and `api` is every other api call (`gh api rate_limit`, an api call with
no path), which GitHub meters differently from one another. The count by kind says what the
system asked `gh` to do, not how many requests GitHub saw.

The caller is which part of the system asked: a closed list the call site names with
`GhCallLog.caller(...)`, never read from issue text or from what `gh` printed.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, get_args

from .github_access import read_api

GhCallKind = Literal[
    "issue_list", "issue_view", "pr_list", "pr_view", "api", "api_graphql", "api_rest", "other"
]

GH_CALL_KINDS: tuple[GhCallKind, ...] = get_args(GhCallKind)

GhConsumer = Literal["poller", "run"]

GH_CONSUMERS: tuple[GhConsumer, ...] = get_args(GhConsumer)

GhCaller = Literal[
    "launch_blockers",
    "blocker_verdict",
    "needs_human",
    "stack_facts",
    "split_sweep",
    "worktree_sweep",
    "format_release",
    "landing",
    "pr_read",
    "pr_ci",
    "thread",
    "closes",
    "pr_list",
    "master_health",
    "other",
]

GH_CALLERS: tuple[GhCaller, ...] = get_args(GhCaller)


@dataclass(frozen=True)
class DrainedCalls:
    """What one drain took: `totals` has every kind (zeros included); `by_caller` only the
    non-zero `(kind, caller)` counts, and `totals[k]` is the sum of the entries for `k`."""

    totals: Mapping[GhCallKind, int]
    by_caller: Mapping[tuple[GhCallKind, GhCaller], int]


_BY_COMMAND: dict[tuple[str, str], GhCallKind] = {
    ("issue", "list"): "issue_list",
    ("issue", "view"): "issue_view",
    ("pr", "list"): "pr_list",
    ("pr", "view"): "pr_view",
}


def _api_kind(args: Sequence[str]) -> GhCallKind:
    first = read_api(args).paths[:1]
    path = first[0].removeprefix("/") if first else ""
    if path == "graphql":
        return "api_graphql"
    return "api_rest" if path.startswith("repos/") else "api"


def kind_of(args: Sequence[str]) -> GhCallKind:
    """The kind of `gh <args>`, `args` given without the leading `gh`. Reads only the first
    two arguments (an `api` call also its flags and path, through `read_api`): never the name
    a caller gives the call, never what `gh` printed. Anything that is not one of the listed
    commands, empty args included, is `other`."""
    head = tuple(args[:2])
    if head[:1] == ("api",):
        return _api_kind(args[1:])
    return _BY_COMMAND.get(head, "other") if len(head) == 2 else "other"


__all__ = [
    "GH_CALLERS",
    "GH_CALL_KINDS",
    "GH_CONSUMERS",
    "DrainedCalls",
    "GhCallKind",
    "GhCaller",
    "GhConsumer",
    "kind_of",
]
