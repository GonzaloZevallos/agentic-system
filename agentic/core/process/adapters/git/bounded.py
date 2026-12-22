"""The git calls that carry a timeout, shared by the git adapters: a stuck git or remote costs
a run an unread answer, never a hang."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path

# How long `git fetch` may take before its whole process group is killed (GH-180): the
# network blinking must cost a run a fallback and a note, never a hang.
FETCH_TIMEOUT_S: float = 30
# How long one `git merge-tree` may take (GH-255). Declared, not measured: it bounds one
# serial poll round, so a hung probe costs a conflict left unread, never a hung poller.
MERGE_TREE_TIMEOUT_S: float = 30
# The CI path's pushes and `ls-remote`s run in the C locale (GH-487): the retry reads git's
# English words (`domain/ci_push.classify`), whatever language the machine runs in.
C_LOCALE = {"LC_ALL": "C"}


def git_env(identity: Mapping[str, str]) -> dict[str, str]:
    """The environment of every bounded git call: the identity, and no prompt for a
    credential a stuck remote could wait on."""
    return {**os.environ, **identity, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": ""}


def run_bounded(cwd: Path, env: Mapping[str, str], *args: str, timeout: float) -> None:
    # The output is dropped, so it is never decoded: a remote may print any bytes.
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
    )


def run_timed(
    cwd: Path, env: Mapping[str, str], *args: str, timeout: float
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def run_bytes(
    cwd: Path, env: Mapping[str, str], *args: str, timeout: float
) -> subprocess.CompletedProcess[bytes]:
    """`run_timed` under `LC_ALL=C` with stdout and stderr left as bytes, for output a
    parser decodes itself (`domain/merge_probe`)."""
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env={**env, **C_LOCALE},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=False,
        timeout=timeout,
    )


def has_commit(
    sha: str,
    read: Callable[..., subprocess.CompletedProcess[str]],
    fetch: Callable[..., None],
) -> bool:
    """Whether the commit `sha` is here, fetching it by sha from `origin` when it is not.
    `read` and `fetch` run git under a timeout, and a timeout raises."""
    exists = ("cat-file", "-e", f"{sha}^{{commit}}")
    if read(*exists).returncode == 0:
        return True
    fetch("fetch", "--quiet", "origin", sha)
    return read(*exists).returncode == 0
