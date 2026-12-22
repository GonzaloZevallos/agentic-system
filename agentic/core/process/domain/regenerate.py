"""Whether the product's `docs.generate` has work to do for a pair of commits (GH-1229, part 2a).

Pure: the answers are read from a `MergeProbe` of the exact pair, the product's `Docs` block and,
for `regenerate_due`, the path lists of the two sides. Only `docs.paths` count (through
`docs.owned`, the one matcher the system uses); lockfiles and snapshots are out of scope, since no
declared command regenerates them. `regenerable` judges a conflict: a probe that was not read, a
clean one, paths that are not known, no `docs` block and the `validate` mode (settled by
`docs_settlement`, GH-603) are `unknown`. `regenerate_due` adds the clean merge where both sides
touched the docs (GH-1463)."""

from __future__ import annotations

from collections.abc import Sequence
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


def regenerate_due(
    probe: MergeProbe | None,
    docs: Docs | None,
    branch_paths: Sequence[str] | None,
    gain_paths: Sequence[str] | None,
) -> bool:
    """Whether merging the pair `probe` read calls for a regeneration, only with `docs` in mode
    `commit`: its conflict is `all_regenerable`, or the merge is clean, read in full, and both
    `branch_paths` (the branch since its merge base with master) and `gain_paths` (master's gain)
    hold a path of `docs`. The lists are not read for a conflicted probe; anything unknown is
    `False`."""
    if probe is None or docs is None or docs.mode != "commit":
        return False
    if probe.conflicts:
        return regenerable(probe, docs) == "all_regenerable"
    if probe.paths is None or branch_paths is None or gain_paths is None:
        return False
    return all(any(owned(docs, path) for path in side) for side in (branch_paths, gain_paths))
