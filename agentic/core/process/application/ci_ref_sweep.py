"""What a poller round does about the `agentic-ci/<id>` refs `full_checks` leaves on
`origin` (GH-376): delete those of tasks that ended and have no live run. The dispatch refs
are named by a task id or by a batch name, which stands for the task that owns it.

The decision is pure (`rules.stale_ci_refs`); this module gathers the facts from the ports
and carries it out through `Workspace.delete_remote_ref`. It is the only deleter of those
refs, and it never ends a round: a listing, a document or a delete that fails is a line."""

from __future__ import annotations

from collections.abc import Collection, Iterable

from ..domain import rules
from .ports import GitError, Ports
from .scratch_sweep import is_ended


def _ended(ports: Ports, task_id: str) -> bool:
    """Whether the document of `task_id` says it ended; a missing document is not ended."""
    return is_ended(ports.documents.load(task_id) or {})


def sweep(ports: Ports, live_ids: Collection[str]) -> list[str]:
    """Deletes the CI refs, and the dispatch refs of GH-463, whose task ended and has no run
    in `live_ids` (the listed dispatch ids are task ids or batch names). One line per namespace
    when some were deleted and one per failure; nothing when there is nothing to do. A ref whose
    document cannot be read is kept. A product that declares no `ci:` never published such a
    ref: it makes no call to the remote at all (one line when its `ci:` cannot be read)."""
    try:
        if not ports.stack.ci("HEAD"):
            return []
    except ValueError as exc:
        return [f"agentic: poll: CI ref sweep skipped, ci: unreadable: {exc}"]
    lines = _sweep_branches(ports, live_ids)
    lines.extend(_sweep_dispatch(ports, live_ids))
    return lines


def _ended_ids(
    ports: Ports, refs: Iterable[tuple[str, str]], live_ids: Collection[str]
) -> tuple[set[str], list[str]]:
    """`refs` pairs each ref with the id of the task whose document judges it. The ids, not
    live, whose document says they ended, and a line for each ref whose document could not be
    read (it is kept)."""
    ended: set[str] = set()
    lines: list[str] = []
    for ref, task_id in refs:
        if task_id in live_ids:
            continue
        try:
            if _ended(ports, task_id):
                ended.add(task_id)
        except (OSError, ValueError) as exc:
            lines.append(f"agentic: poll: CI ref sweep kept {ref}: document unreadable: {exc}")
    return ended, lines


def _sweep_branches(ports: Ports, live_ids: Collection[str]) -> list[str]:
    try:
        refs = ports.workspace.remote_refs(rules.CI_REF_PREFIX)
    except GitError as exc:
        return [f"agentic: poll: CI ref sweep failed to list refs: {exc}"]
    owned = [
        (ref, ref.removeprefix(rules.CI_REF_PREFIX))
        for ref in refs
        if ref.startswith(rules.CI_REF_PREFIX)
    ]
    ended, lines = _ended_ids(ports, owned, live_ids)
    deleted = 0
    for ref in rules.stale_ci_refs(refs, live_ids, ended):
        try:
            ports.workspace.delete_remote_ref(ref)
        except GitError as exc:
            lines.append(f"agentic: poll: CI ref sweep failed to delete {ref}: {exc}")
        else:
            deleted += 1
    if deleted:
        lines.insert(0, f"agentic: poll: swept {deleted} CI ref(s)")
    return lines


def _sweep_dispatch(ports: Ports, live_ids: Collection[str]) -> list[str]:
    """The same rule over the dispatch refs (GH-463). The ids it lists are task ids or batch
    names; a batch name is judged by the document of the task that owns it, and a live run of
    either keeps its ref."""
    try:
        listed = ports.workspace.remote_dispatch_refs()
    except GitError as exc:
        return [f"agentic: poll: CI dispatch ref sweep failed to list refs: {exc}"]
    owned = [
        (rules.ci_dispatch_ref(name), rules.batch_dispatch_owner(name) or name)
        for name in listed
        if name not in live_ids
    ]
    ended, lines = _ended_ids(ports, owned, live_ids)
    deleted = 0
    for name in rules.stale_ci_dispatch_refs(listed, live_ids, ended):
        try:
            ports.workspace.delete_dispatch_ref(name)
        except GitError as exc:
            ref = rules.ci_dispatch_ref(name)
            lines.append(f"agentic: poll: CI ref sweep failed to delete {ref}: {exc}")
        else:
            deleted += 1
    if deleted:
        lines.insert(0, f"agentic: poll: swept {deleted} CI dispatch ref(s)")
    return lines
