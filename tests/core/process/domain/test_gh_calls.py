"""`kind_of` (GH-990): the one mapping from `gh` arguments to a `GhCallKind`."""

from dataclasses import FrozenInstanceError
from typing import get_args

import pytest

from agentic.core.process.domain.gh_calls import (
    GH_CALL_KINDS,
    GH_CALLERS,
    DrainedCalls,
    GhCaller,
    GhCallKind,
    kind_of,
)
from agentic.core.process.domain.github_access import is_write


@pytest.mark.parametrize(
    ("args", "kind"),
    [
        (("issue", "list", "--state", "open"), "issue_list"),
        (("issue", "view", "7"), "issue_view"),
        (("pr", "list"), "pr_list"),
        (("pr", "view", "3", "--json", "state"), "pr_view"),
        (("api", "graphql"), "api_graphql"),
        (("api", "graphql", "-f", "query=query { viewer { login } }"), "api_graphql"),
        (
            ("api", "--hostname", "h", "graphql", "-f", "query=query { viewer { login } }"),
            "api_graphql",
        ),
        (("api", "-i", "repos/o/r/issues/7/dependencies/blocked_by"), "api_rest"),
        (("api", "repos/o/r/issues/7"), "api_rest"),
        (("api", "/repos/o/r/issues/7"), "api_rest"),
        (("api", "--paginate", "repos/{owner}/{repo}/issues/12/comments?per_page=100"), "api_rest"),
        (("api", "-H", "x:y", "repos/o/r/issues/7"), "api_rest"),
        (("api", "-X", "POST", "repos/o/r/issues/7/comments"), "api_rest"),
        (("api", "-i", "-X", "POST"), "api"),
        (("api", "rate_limit"), "api"),
        (("api", "user"), "api"),
        (("api",), "api"),
        (("run", "view"), "other"),
        (("issue", "close", "7"), "other"),
        (("issue",), "other"),
        (("pr", "merge", "3"), "other"),
        (("view", "issue"), "other"),
        ((), "other"),
    ],
)
def test_kind_table(args, kind):
    assert kind_of(args) == kind


def test_kind_reads_only_the_first_two_arguments():
    assert kind_of(("run", "view", "api")) == "other"
    assert kind_of(("issue", "view", "pr", "list")) == "issue_view"


def test_the_tuple_holds_every_kind():
    assert get_args(GhCallKind) == GH_CALL_KINDS
    assert len(set(GH_CALL_KINDS)) == len(GH_CALL_KINDS)
    assert GH_CALL_KINDS[-1] == "other"
    assert {"api", "api_graphql", "api_rest"} <= set(GH_CALL_KINDS)


def test_the_callers_are_a_closed_ordered_list():
    assert get_args(GhCaller) == GH_CALLERS
    assert GH_CALLERS == (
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
    )


@pytest.mark.parametrize(
    ("args", "write"),
    [
        (("api", "graphql", "-f", "query=query { viewer { login } }"), False),
        (("api", "--hostname", "h", "graphql", "-f", "query=query { viewer { login } }"), False),
        (("api", "-i", "repos/o/r/issues/7/dependencies/blocked_by"), False),
        (("api", "repos/o/r/issues/7"), False),
        (("api", "/repos/o/r/issues/7"), False),
        (("api", "--paginate", "repos/o/r/issues/7/comments"), False),
        (("api", "-H", "x:y", "repos/o/r/issues/7"), False),
        (("api", "-X", "POST", "repos/o/r/issues/7/comments"), True),
        (("api", "repos/o/r/issues/7/comments", "-f", "body=hi"), True),
    ],
)
def test_rest_reads_are_reads_for_the_real_is_write(args, write):
    assert is_write(args) is write
    assert kind_of(args) in {"api_graphql", "api_rest"}


def test_drained_calls_is_frozen():
    drained = DrainedCalls(totals=dict.fromkeys(GH_CALL_KINDS, 0), by_caller={})
    with pytest.raises(FrozenInstanceError):
        drained.__setattr__("totals", {})
