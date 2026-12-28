"""What `reflect` reads before it touches the playbook branch (ADR-0043): the upstream, the
branch's pull request and the worktree. `domain/playbook_branch.py` decides over those facts;
`reflect_run.reflect` carries the answer out. Every case that must leave the branch alone
raises `BranchStop`."""

from __future__ import annotations

import sys
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

from ..domain import playbook_branch as rules
from ..domain import playbook_candidates as pc
from ..domain.ci import CiUnreadable
from .ports import GitError, ListedPullRequest, Ports


class BranchStop(ValueError):
    """The run cannot go on without risking work on the playbook branch."""


@dataclass(frozen=True)
class Verdict:
    start: str | None  # `upstream().sha`: where a new branch starts
    default: str | None  # the same sha, only when it is known to be the default branch
    pull: rules.PullState
    pull_request: ListedPullRequest | None  # the branch's newest one
    lease: bool  # the push replaces what the remote holds
    tip: str | None = None  # the branch before anything moves; `None`: there is no branch
    action: rules.LocalAction | None = None
    head: str | None = None  # the finished pull request's head, when a row needed it
    archive: str | None = None  # the name the branch is kept under: it is replaced

    @property
    def open_pr(self) -> ListedPullRequest | None:
        return self.pull_request if self.pull == "open" else None


def worktree_to_release(ports: Ports, task_id: str) -> bool:
    """Whether the playbook worktree is a valid, clean checkout, safe to release. A folder
    that is not a valid one is left for `task_checkout`, which moves it aside."""
    path = ports.workspace.checkout_path(task_id)
    if not ports.workspace.is_checkout(path):
        return False
    try:
        pending = _pending(ports, path)
    except GitError:
        return False
    if pending:
        _dirty(path, pending)
    try:
        on_a_ref = ports.workspace.head_on_a_ref(path)
    except GitError as error:
        raise BranchStop(f"the worktree {path} cannot be read: {error}") from error
    if not on_a_ref:
        raise BranchStop(f"the worktree {path} holds commits that are on no branch")
    return True


def require_clean(ports: Ports, path: Path) -> None:
    try:
        pending = _pending(ports, path)
    except GitError as error:
        raise BranchStop(f"the worktree {path} cannot be read: {error}") from error
    if pending:
        _dirty(path, pending)


def _pending(ports: Ports, path: Path) -> tuple[str, ...]:
    """Without the `PendingPaths` port wired, a dirty tree is known but not its paths."""
    if ports.pending_paths is not None:
        return ports.pending_paths.pending_paths(path)
    return () if ports.workspace.is_clean(path) else ("paths not listed",)


def _dirty(path: Path, pending: Sequence[str]) -> None:
    raise BranchStop(f"the worktree {path} has uncommitted changes: {', '.join(pending)}")


def decide(ports: Ports, root: Path, branch: str, listed: Sequence[ListedPullRequest]) -> Verdict:
    upstream = ports.workspace.upstream()
    if upstream.note:
        print(f"agentic: reflect: {upstream.note}", file=sys.stderr)
    default = None if upstream.ref == "HEAD" or upstream.fetch_failed else upstream.sha
    if default is None:
        why = upstream.note or "its commit is unknown"
        print(f"agentic: reflect: {branch} was not synced with default: {why}", file=sys.stderr)
    pull, request = _pull_request(ports, branch, listed)
    if pull == "unknown":
        raise BranchStop(f"the pull request of {branch} cannot be determined")
    start, lease = upstream.sha, pull == "finished"
    short = ports.workspace.branch_head(branch)
    if short is None:
        return Verdict(start, default, pull, request, lease)
    tip = ports.workspace.full_sha(root, f"refs/heads/{branch}")
    tip_in_start = ports.workspace.contains(start, tip) if start else "unknown"

    def judge(
        head: rules.HeadFacts | rules.HeadUnreadable | None,
    ) -> rules.LocalAction | rules.Stop:
        return rules.local_verdict(
            tip=tip,
            ref=upstream.ref,
            sha=start,
            fetch_failed=upstream.fetch_failed,
            tip_in_start=tip_in_start,
            pull=pull,
            head=head,
        )

    head: str | None = None
    action = judge(None)
    if action == "needs_head" and request and start:
        head = _head(ports, request.url)
        action = judge(_head_facts(ports, tip, head, start) if head else rules.HeadUnreadable())
    if isinstance(action, rules.Stop):
        raise BranchStop(f"{branch} was left as it is: {action.reason}")
    archive = f"archive/playbook-{short}" if action == "replace" else None
    return Verdict(start, default, pull, request, lease, tip, action, head, archive)


def _pull_request(
    ports: Ports, branch: str, listed: Sequence[ListedPullRequest]
) -> tuple[rules.PullState, ListedPullRequest | None]:
    """The branch's newest pull request, a fork's never counted."""
    mine = [pr for pr in listed if pr.branch == branch and not pr.cross_repository]
    found = max(mine, key=lambda pr: pr.number, default=None)
    if found is None:
        try:
            found = _unlisted(ports, branch, {pr.number for pr in listed if pr.cross_repository})
        except ValueError:
            return "unknown", None
    if found is None:
        return "never", None
    return ("open" if found.state == "OPEN" else "finished"), found


def _unlisted(ports: Ports, branch: str, forks: Collection[int]) -> ListedPullRequest | None:
    """The newest one the listing lacks whose body carries our block: the lookup says
    nothing about forks, so the block is what makes it ours."""
    for pr in sorted(ports.tracker.pull_requests_on(branch), key=lambda p: p.number, reverse=True):
        if pr.number in forks:
            continue
        body = ports.tracker.pull_request_body(pr.url)
        if pc.parse_block(body) is not None:
            return ListedPullRequest(pr.number, pr.url, pr.state, body, "", branch)
    return None


def _head(ports: Ports, url: str) -> str | None:
    report = ports.tracker.ci_report(url)
    if isinstance(report, CiUnreadable):
        return None
    try:
        return report.head_sha if ports.workspace.fetch_commit(report.head_sha) else None
    except GitError:
        return None


def _head_facts(ports: Ports, tip: str, head: str, start: str) -> rules.HeadFacts:
    try:
        base_in_start = ports.workspace.contains(start, ports.workspace.merge_base(tip, head))
    except GitError:
        base_in_start = "unknown"
    return rules.HeadFacts(ports.workspace.contains(head, tip), base_in_start)


def shared_base(ports: Ports, root: Path, branch: str, default: str) -> str:
    """The merge base of the branch, as it now is, and default."""
    try:
        return ports.workspace.merge_base(ports.workspace.full_sha(root, branch), default)
    except GitError as error:
        raise BranchStop(f"{branch} and default cannot be compared: {error}") from error


def delivery_of(ports: Ports, verdict: Verdict, path: Path) -> rules.Delivery:
    """What to do with a branch that has no open pull request, at its tip after the commit."""
    tip = ports.workspace.full_head(path)
    start = verdict.start
    answer = rules.delivery(
        tip=tip,
        remote=None,  # the remote is not read yet: asked as if it had no such branch
        pull=verdict.pull,
        sha=start,
        tip_in_start=ports.workspace.contains(start, tip) if start else "no",
    )
    if isinstance(answer, rules.Stop):
        raise BranchStop(answer.reason)
    return answer
