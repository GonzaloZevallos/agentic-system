"""GH-1248 and GH-1463, the pure predicates: whether a conflict probe names only paths the
product's `docs.generate` rewrites (`regenerable`), and whether a regeneration is due for a pair
(`regenerate_due`). Anything unread or unclear is `unknown` (or not due), never a guess towards
a mechanical resolution."""

from __future__ import annotations

import pytest

from agentic.core.process.domain.docs import Docs
from agentic.core.process.domain.merge_probe import MergeProbe
from agentic.core.process.domain.regenerate import Regenerable, regenerable, regenerate_due

DOCS = Docs("make docs", ("gen/ref/**", "gen/arch/**"))
VALIDATE = Docs("make docs", ("gen/ref/**",), mode="validate")


@pytest.mark.parametrize(
    ("probe", "docs", "expected"),
    [
        (MergeProbe(True, ("gen/ref/a.md",)), DOCS, "all_regenerable"),
        (
            MergeProbe(True, ("gen/ref/a.md", "gen/arch/b.md")),
            DOCS,
            "all_regenerable",
        ),
        (MergeProbe(True, ("gen/ref/a.md", "app/code.py")), DOCS, "mixed"),
        (MergeProbe(True, ("app/code.py",)), DOCS, "mixed"),
        (MergeProbe(True, ("uv.lock",)), DOCS, "mixed"),
        # a path that only looks like an owned one is not owned
        (MergeProbe(True, ("gen/refs/a.md",)), DOCS, "mixed"),
        (None, DOCS, "unknown"),
        (MergeProbe(False, ()), DOCS, "unknown"),
        (MergeProbe(False, None), DOCS, "unknown"),
        (MergeProbe(True, None), DOCS, "unknown"),
        (MergeProbe(True, ()), DOCS, "unknown"),
        (MergeProbe(True, ("gen/ref/a.md",)), None, "unknown"),
        # GH-603 settles the `validate` mode in `sync_master`: nothing is regenerated here
        (MergeProbe(True, ("gen/ref/a.md",)), VALIDATE, "unknown"),
    ],
)
def test_the_probe_and_the_docs_block_decide(
    probe: MergeProbe | None, docs: Docs | None, expected: Regenerable
) -> None:
    assert regenerable(probe, docs) == expected


# ---- regenerate_due ---------------------------------------------------------------------

CLEAN = MergeProbe(False, ())
OWNED = ("app/a.py", "gen/ref/a.md")
NOT_OWNED = ("app/b.py",)


@pytest.mark.parametrize(
    ("probe", "docs", "branch_paths", "gain_paths", "expected"),
    [
        (MergeProbe(True, ("gen/ref/a.md",)), DOCS, None, None, True),
        (MergeProbe(True, ("gen/ref/a.md", "app/code.py")), DOCS, OWNED, OWNED, False),
        (CLEAN, DOCS, OWNED, OWNED, True),
        (CLEAN, DOCS, OWNED, NOT_OWNED, False),
        (CLEAN, DOCS, NOT_OWNED, OWNED, False),
        (CLEAN, DOCS, (), OWNED, False),
        (CLEAN, DOCS, None, OWNED, False),
        (CLEAN, DOCS, OWNED, None, False),
        (None, DOCS, OWNED, OWNED, False),
        (MergeProbe(False, None), DOCS, OWNED, OWNED, False),
        (CLEAN, None, OWNED, OWNED, False),
        (MergeProbe(True, ("gen/ref/a.md",)), None, OWNED, OWNED, False),
        (CLEAN, VALIDATE, OWNED, OWNED, False),
        (MergeProbe(True, ("gen/ref/a.md",)), VALIDATE, OWNED, OWNED, False),
    ],
)
def test_a_regeneration_is_due_for_owned_conflicts_or_docs_changed_on_both_sides(
    probe: MergeProbe | None,
    docs: Docs | None,
    branch_paths: tuple[str, ...] | None,
    gain_paths: tuple[str, ...] | None,
    expected: bool,
) -> None:
    assert regenerate_due(probe, docs, branch_paths, gain_paths) is expected


@pytest.mark.parametrize("paths", [("gen/ref/a.md",), ("gen/ref/a.md", "app/code.py"), (), None])
@pytest.mark.parametrize("docs", [DOCS, VALIDATE, None])
@pytest.mark.parametrize("branch_paths", [None, (), NOT_OWNED, OWNED])
@pytest.mark.parametrize("gain_paths", [None, (), NOT_OWNED, OWNED])
def test_on_a_conflicted_probe_the_side_lists_change_nothing(
    paths: tuple[str, ...] | None,
    docs: Docs | None,
    branch_paths: tuple[str, ...] | None,
    gain_paths: tuple[str, ...] | None,
) -> None:
    probe = MergeProbe(True, paths)

    due = regenerate_due(probe, docs, branch_paths, gain_paths)

    assert due == (regenerable(probe, docs) == "all_regenerable")
