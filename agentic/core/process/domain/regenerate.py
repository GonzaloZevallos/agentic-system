"""Whether a conflict can be settled by running the product's `docs.generate` (GH-1229, part 2a).

Pure: the answer is read from a `MergeProbe` of the exact pair and the product's `Docs` block,
nothing else. Only `docs.paths` count (through `docs.owned`, the one matcher the system uses);
lockfiles and snapshots are out of scope, since no declared command regenerates them. A probe
that was not read, a clean one, paths that are not known, no `docs` block and the `validate`
mode (settled by `docs_settlement`, GH-603) are `unknown`: nothing is regenerated."""

from __future__ import annotations

from typing import Literal

from .docs import Docs, owned
from .merge_probe import MergeProbe

Regenerable = Literal["all_regenerable", "mixed", "unknown"]


def regenerable(probe: MergeProbe | None, docs: Docs | None) -> Regenerable:
    """`all_regenerable` when `probe` is a conflict whose every known path is owned by
    `docs`, `mixed` when one is not, `unknown` for everything that could not be read."""
    if probe is None or not probe.conflicts or not probe.paths:
        return "unknown"
    if docs is None or docs.mode == "validate":
        return "unknown"
    if all(owned(docs, path) for path in probe.paths):
        return "all_regenerable"
    return "mixed"
