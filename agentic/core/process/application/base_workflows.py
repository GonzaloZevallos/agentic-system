"""The one read of a revision's workflows (GH-1418): the plan check and the hung-job limits both
start from the workflow texts at a revision, so they share this read instead of keeping a copy."""

from __future__ import annotations

from collections.abc import Mapping

from ..domain import ci_workflow
from .ports import GitError, Ports


def workflow_texts(ports: Ports, revision: str) -> dict[str, str]:
    """The workflows at `revision`, path to text: read-only, and empty when the revision has
    none or git cannot say -- the plan check then proves nothing and refuses nothing."""
    try:
        names = ports.workspace.tree_names(revision, ci_workflow.WORKFLOWS_DIR)
        texts = {
            path: ports.workspace.show(revision, path)
            for path in (f"{ci_workflow.WORKFLOWS_DIR}/{n}" for n in names)
            if path.endswith((".yml", ".yaml"))
        }
    except (GitError, OSError):
        return {}
    return {path: text for path, text in texts.items() if text is not None}


def job_limits_at(ports: Ports, revision: str, drop: frozenset[str]) -> Mapping[str, int | None]:
    """`ci_workflow.job_limits` over the workflows at `revision`, without the paths in `drop`;
    empty when the read fails.

    `drop` is the only filter and the caller owns it. `touched` is always empty: the dropped
    files are no longer in the texts, so passing the same paths as `touched` would give them a
    second meaning.

    The caller is `full_checks`: a pushed-ref read drops `trust.paths` at `trust.range_base`, and
    a dispatched read drops nothing at `trust.dispatch_revision`."""
    texts = workflow_texts(ports, revision)
    kept = {path: text for path, text in texts.items() if path not in drop}
    return ci_workflow.job_limits(kept, touched=frozenset())
