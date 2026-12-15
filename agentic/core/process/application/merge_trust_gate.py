"""The landing-trust gate (landing trust 6a, GH-1245; ADR-0045 addendum GH-1241, cited).

It imports only from the domain and the ports, never from `poll.py`."""

from __future__ import annotations

from collections.abc import Mapping

from .ports import Inbox, TaskDocuments


def ledger_documents(
    documents: TaskDocuments, inbox: Inbox
) -> list[tuple[int, Mapping[str, object]]]:
    """The `(issue, frontmatter)` pairs `merge_trust.ledger_entries` reads."""
    pairs: list[tuple[int, Mapping[str, object]]] = []
    for task_id in documents.ids():
        number = inbox.issue_of(task_id)
        if number is not None:
            pairs.append((number, documents.load(task_id) or {}))
    return pairs
