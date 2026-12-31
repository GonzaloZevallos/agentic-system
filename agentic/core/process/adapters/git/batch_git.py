"""`BatchGit` over the git CLI, in the product's object database: no worktree, index or local
branch is touched. Every call carries a timeout. Only `fetch_commit` and `publish_batch` reach the
network; reads use the local object database alone."""

from __future__ import annotations

import subprocess
from collections.abc import Mapping
from pathlib import Path

from ...application.ports import (
    GitError,
    MergeStep,
    MergeStepClean,
    MergeStepConflict,
    MergeStepUnread,
)
from ...domain import rules
from ...domain.merge_probe import merged_tree, parse_merge_tree
from . import bounded


class GitBatch:
    def __init__(self, repo: Path, identity: Mapping[str, str]) -> None:
        # `identity` is `Configuration.git_identity`: it signs the prefix commits.
        self.repo = repo
        self.identity = dict(identity)

    def merge_step(self, base_commit: str, head: str) -> MergeStep:
        """See `BatchGit.merge_step`. A clean step writes the prefix commit, unreachable from
        any ref until a batch head is published: `git gc` prunes the others."""
        try:
            if not (self._has(base_commit) and self._has(head)):
                return MergeStepUnread()
            result = bounded.run_bytes(
                self.repo,
                self._local_env(),
                "merge-tree",
                "--write-tree",
                "--name-only",
                "-z",
                base_commit,
                head,
                timeout=bounded.MERGE_TREE_TIMEOUT_S,
            )
            probe = parse_merge_tree(result.stdout, result.returncode)
            if probe is not None and probe.conflicts:
                return MergeStepConflict()
            tree = merged_tree(result.stdout, result.returncode)
            commit = None if tree is None else self._prefix_commit(tree, base_commit, head)
        except (OSError, subprocess.SubprocessError):
            return MergeStepUnread()
        if tree is None or commit is None:
            return MergeStepUnread()
        return MergeStepClean(tree, commit)

    def tree_of(self, commit: str) -> str | None:
        try:
            if not self._has(commit):
                return None
            return self._read("rev-parse", "--verify", "--quiet", f"{commit}^{{tree}}")
        except (OSError, subprocess.SubprocessError):
            return None

    def fetch_commit(self, sha: str) -> bool:
        """See `BatchGit.fetch_commit`."""
        try:
            return bounded.has_commit(sha, self._timed, self._fetch)
        except (OSError, subprocess.SubprocessError):
            return False

    def publish_batch(self, owner_task_id: str, sha: str) -> None:
        # No lease: the ref is the owner's own. It lies outside `refs/heads/`, so the push
        # fires no `push` event.
        ref = rules.ci_dispatch_ref(rules.batch_dispatch_id(owner_task_id))
        args = ("push", "--force", "origin", f"{sha}:{ref}")
        command = f"git {' '.join(args)}"
        # As bytes: a remote hook may print any, and they must not escape as a decode error.
        try:
            result = bounded.run_bytes(
                self.repo, self._env(), *args, timeout=bounded.FETCH_TIMEOUT_S
            )
        except subprocess.TimeoutExpired as exc:
            stderr = (exc.stderr or b"").decode("utf-8", errors="replace")
            raise GitError(
                f"{command} timed out after {bounded.FETCH_TIMEOUT_S:g} s", stderr=stderr
            ) from exc
        except OSError as exc:
            raise GitError(f"{command} failed: {exc}") from exc
        if result.returncode != 0:
            stderr = result.stderr.decode("utf-8", errors="replace")
            raise GitError(f"{command} failed: {stderr.strip()}", stderr=stderr)

    def _prefix_commit(self, tree: str, base_commit: str, head: str) -> str | None:
        """The commit of `tree` with parents `base_commit` and `head`. Its dates are the
        committer date of `base_commit` and its message names only the two shas, so the same
        inputs give the same sha."""
        stamp = self._read("show", "-s", "--no-show-signature", "--format=%ct", base_commit)
        if stamp is None:
            return None
        date = f"@{stamp} +0000"
        return self._read(
            "-c",
            "i18n.commitEncoding=UTF-8",
            "commit-tree",
            tree,
            "-p",
            base_commit,
            "-p",
            head,
            "-m",
            f"agentic batch prefix: {head} onto {base_commit}",
            env={"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date},
        )

    def _env(self) -> dict[str, str]:
        return bounded.git_env(self.identity)

    def _local_env(self) -> dict[str, str]:
        # A partial clone would otherwise fetch a missing object while reading it.
        return {**self._env(), "GIT_NO_LAZY_FETCH": "1"}

    def _has(self, sha: str) -> bool:
        return self._timed("cat-file", "-e", f"{sha}^{{commit}}").returncode == 0

    def _fetch(self, *args: str) -> None:
        bounded.run_bounded(self.repo, self._env(), *args, timeout=bounded.FETCH_TIMEOUT_S)

    def _timed(
        self, *args: str, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        return bounded.run_timed(
            self.repo,
            {**self._local_env(), **(env or {})},
            *args,
            timeout=bounded.MERGE_TREE_TIMEOUT_S,
        )

    def _read(self, *args: str, env: Mapping[str, str] | None = None) -> str | None:
        """The stripped stdout of a git call, `None` when it failed."""
        result = self._timed(*args, env=env)
        return result.stdout.strip() if result.returncode == 0 else None
