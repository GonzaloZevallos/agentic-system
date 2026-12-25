"""What the commit of a landing's ADR rename holds (ADR-0049, GH-611): its message, the files
the dated rename reads and the lines a rename changes. Reads through the `Workspace` port and
writes nothing; the steps that write, commit and push are `landing_sync.renumber_adr` and
`landing_adr`'s."""

from __future__ import annotations

from collections.abc import Sequence

from ..domain import adr_dated, adr_numbers, landing
from .ports import Workspace


def renumber_message(moves: Sequence[tuple[str, str]]) -> str:
    renamed = f"{', '.join(adr_numbers.old_numbers(dict(moves)))} -> "
    renamed += ", ".join(adr_numbers.new_numbers(dict(moves)))
    return (
        f"Renumber ADR {renamed}: master already took the number\n\n"
        "Renamed and rewritten by the landing (ADR-0049); only the ADR files and the lines "
        "the branch added that cite them."
    )


def dated_message(moves: Sequence[tuple[str, str]]) -> str:
    renamed = ", ".join(
        f"{old.rsplit('/', 1)[-1]} -> {new.rsplit('/', 1)[-1]}" for old, new in moves
    )
    return (
        f"Rename ADR to the dated form: {renamed}\n\n"
        "The product names its ADRs by date (GH-611, the owner's rule); renamed and rewritten by "
        "the landing, the generated docs regenerated."
    )


def dated_texts(
    workspace: Workspace, sha: str, head: str, own: Sequence[adr_numbers.OwnAdr]
) -> dict[str, tuple[str | None, str]]:
    """`(text at master, text at head)` of every file the rename may change: the own ADRs and
    each file at `head` that names one of their old numbers (the product's own `git grep`)."""
    paths = {adr.path for adr in own}
    for adr in own:
        number = adr_numbers.number_of(adr.path.rsplit("/", 1)[-1])
        if number is not None:
            paths.update(workspace.paths_naming(head, number))
    texts: dict[str, tuple[str | None, str]] = {}
    for path in sorted(paths):
        text = workspace.show(head, path)
        if text is not None:
            texts[path] = (workspace.show(sha, path), text)
    return texts


def renamed_changes(
    workspace: Workspace, head: str, found: adr_numbers.Renaming | adr_dated.DatedRenaming
) -> list[landing.LineChange]:
    """The lines `found` changes against what `head` holds: a moved file against its old
    path, under its new one."""
    source = {new: old for old, new in found.moves}
    changes: list[landing.LineChange] = []
    for path, text in found.texts.items():
        before = workspace.show(head, source.get(path, path)) or ""
        changes.extend(landing.line_changes(path, before, text))
    return changes
