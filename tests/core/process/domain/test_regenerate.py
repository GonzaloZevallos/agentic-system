"""GH-1248, the pure predicate: whether a conflict probe names only paths the product's
`docs.generate` rewrites (`regenerable`). Anything unread or unclear is `unknown`, never a
guess towards a mechanical resolution."""

from __future__ import annotations

import pytest

from agentic.core.process.domain.docs import Docs
from agentic.core.process.domain.merge_probe import MergeProbe
from agentic.core.process.domain.regenerate import Regenerable, regenerable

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
