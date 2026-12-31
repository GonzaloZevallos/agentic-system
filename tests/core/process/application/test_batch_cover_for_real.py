"""`BatchCover` over a real repository and the real `GitBatch` (GH-1481): the prefix trees of the
batch are what a real `--no-ff` merge of each member leaves on master."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from agentic.core.process.adapters.git.batch_git import GitBatch
from agentic.core.process.application.ports import MergeStepClean
from agentic.core.process.domain import landing_batch
from tests.core.process.adapters.git.test_batch_git import IDENTITY, commit, git, origin, repo
from tests.core.process.application.test_batch_cover import RECORD, World

__all__ = ["origin", "repo"]


def test_each_member_is_covered_on_the_tree_right_before_it(repo: Path):
    batch = GitBatch(repo, IDENTITY)
    master = git("rev-parse", "master", cwd=repo)
    head_1 = commit(repo, "one", "one.txt", "1\n")
    head_2 = commit(repo, "two", "two.txt", "2\n")
    base_tree = batch.tree_of(master)
    first = batch.merge_step(master, head_1)
    assert base_tree is not None and isinstance(first, MergeStepClean)
    second = batch.merge_step(first.commit, head_2)
    assert isinstance(second, MergeStepClean)
    record = replace(
        RECORD,
        base=landing_batch.Base(master, base_tree),
        members=(landing_batch.BatchMember(1, head_1), landing_batch.BatchMember(2, head_2)),
        prefix_trees=(first.tree, second.tree),
    )

    def covered(number: int, head: str, on: str) -> bool:
        world = World(record)
        world.git = batch
        world.pr(1, head_1)
        world.pr(2, head_2)
        world.head, world.master = head, on
        return world.covering(number) == record

    assert covered(1, head_1, master)
    assert not covered(2, head_2, master)

    git("merge", "-q", "--no-ff", "-m", "land one", head_1, cwd=repo)
    landed = git("rev-parse", "HEAD", cwd=repo)
    assert landed != first.commit and batch.tree_of(landed) == first.tree
    assert covered(2, head_2, landed)

    moved = commit(repo, "unrelated", "other.txt", "x\n")
    assert not covered(2, head_2, moved)
