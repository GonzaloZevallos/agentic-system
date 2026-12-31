"""The pure logic over the recorded split tree (GH-1449): flatten, shape and the marker."""

from __future__ import annotations

import random

import pytest

from agentic.core.process.domain import schemas
from agentic.core.process.domain.split_tree import (
    SplitTree,
    TreeCause,
    TreeNode,
    flatten,
    is_late,
    shape,
    tree_line,
    tree_root,
)
from agentic.core.process.domain.task_path import TEXT_MAX


def node(
    node_id: str,
    *on: str,
    reasons: list[str] | None = None,
    leaf: bool = True,
    parent: str | None = None,
    depth: int = 1,
    cause: TreeCause = "fits",
    title: str | None = None,
    body: str = "do it",
) -> TreeNode:
    """A node whose parent is read off its dotted id, and whose edges `on` each carry the
    reason `<id> needs <target>`."""
    return TreeNode(
        id=node_id,
        parent=node_id.rpartition(".")[0] if parent is None else parent,
        depth=depth,
        title=f"T{node_id}" if title is None else title,
        body=body,
        depends_on=list(on),
        depends_on_reasons=[f"{node_id} needs {t}" for t in on] if reasons is None else reasons,
        leaf=leaf,
        cause=cause,
    )


def tree(*nodes: TreeNode) -> SplitTree:
    return SplitTree(nodes=list(nodes), complete=True)


def edges(split: SplitTree) -> dict[str, list[tuple[int, str]]]:
    """Each part's title with its `(number, reason)` edges."""
    return {
        part["title"]: list(zip(part["depends_on"], part["depends_on_reasons"], strict=True))
        for part in flatten(split)
    }


def test_an_edge_into_a_split_node_blocks_on_all_its_terminal_leaves() -> None:
    split = tree(
        node("1"),
        node("2", leaf=False),
        node("3", "2"),
        node("2.1", depth=2),
        node("2.2", depth=7),
    )

    parts = flatten(split)

    assert [part["title"] for part in parts] == ["T1", "T2.1", "T2.2", "T3"]
    assert parts[3] == {
        "title": "T3",
        "body": "do it",
        "depends_on": [2, 3],
        "depends_on_reasons": ["3 needs 2", "3 needs 2"],
        "depth": 1,
    }
    assert [part["depth"] for part in parts] == [1, 2, 7, 1]


def test_only_the_last_of_a_chain_inside_a_split_node_blocks() -> None:
    split = tree(
        node("1"),
        node("2", leaf=False),
        node("3", "2"),
        node("2.1"),
        node("2.2", "2.1"),
    )

    assert edges(split)["T3"] == [(3, "3 needs 2")]


def test_sibling_order_is_the_order_of_the_nodes_not_of_their_ids() -> None:
    split = tree(node("10"), node("2", "10"))

    assert edges(split) == {"T10": [], "T2": [(1, "2 needs 10")]}


def test_a_leaf_with_no_edge_of_its_own_takes_its_parents_edges_with_their_reasons() -> None:
    split = tree(
        node("1"),
        node("2", "1", leaf=False),
        node("2.1"),
        node("2.2"),
        node("2.3", "2.1"),
    )

    assert edges(split) == {
        "T1": [],
        "T2.1": [(1, "2 needs 1")],
        "T2.2": [(1, "2 needs 1")],
        "T2.3": [(2, "2.3 needs 2.1")],
    }


def test_the_nearest_node_with_edges_wins() -> None:
    split = tree(
        node("1"),
        node("2", "1", leaf=False),
        node("2.1"),
        node("2.2", "2.1", leaf=False),
        node("2.2.1"),
        node("2.2.2"),
    )

    assert edges(split) == {
        "T1": [],
        "T2.1": [(1, "2 needs 1")],
        "T2.2.1": [(2, "2.2 needs 2.1")],
        "T2.2.2": [(2, "2.2 needs 2.1")],
    }


def test_an_edge_into_a_nested_split_node_expands_to_its_leaves() -> None:
    split = tree(
        node("1", leaf=False),
        node("2", "1"),
        node("1.1"),
        node("1.2", leaf=False),
        node("1.2.1"),
        node("1.2.2"),
    )

    assert [number for number, _ in edges(split)["T2"]] == [1, 2, 3]


def test_an_edge_reached_twice_is_written_once() -> None:
    split = tree(
        node("1"),
        node("2", "1", leaf=False),
        node("3", "2", "1"),
        node("2.1"),
        node("2.2", "2.1"),
    )

    assert edges(split)["T3"] == [(3, "3 needs 2"), (1, "3 needs 1")]


def test_a_repeated_target_keeps_its_first_reason() -> None:
    split = tree(node("1"), node("2", "1", "1", reasons=["first", "second"]))

    assert edges(split)["T2"] == [(1, "first")]


# Each tree is defective in one way, with the words its refusal must carry.
DEFECTS: dict[str, tuple[list[TreeNode], str]] = {
    "empty": ([], "0 level-1 nodes"),
    "one node": ([node("1")], "1 level-1 nodes"),
    "no id": ([node("1"), node("2"), node("", parent="")], "position 3 has no id"),
    "duplicated id": ([node("1"), node("2"), node("2")], "node 2 is duplicated"),
    "unknown parent": ([node("1"), node("2"), node("3.1")], "node 3.1 has unknown parent 3"),
    "own parent": ([node("1"), node("2"), node("9", parent="9")], "node 9 is not reachable"),
    "parent cycle": (
        [node("1"), node("2"), node("8", parent="9"), node("9", parent="8")],
        "node 8 is not reachable",
    ),
    "split without children": ([node("1"), node("2", leaf=False)], "node 2 .*no children"),
    "leaf with children": ([node("1"), node("2"), node("2.1")], "node 2 is a leaf"),
    "blank title": ([node("1"), node("2", title=" ")], "node 2 has no title"),
    "blank body": ([node("1"), node("2", body="\n ")], "node 2 has no body"),
    "unknown target": ([node("1"), node("2", "7")], "node 2 depends on 7"),
    "target not a sibling": (
        [node("1"), node("2", leaf=False), node("2.1", "1")],
        "node 2.1 depends on 1",
    ),
    "itself": ([node("1"), node("2", "2")], "node 2 depends on 2"),
    "later sibling": ([node("1", "2"), node("2")], "node 1 depends on 2"),
    "fewer reasons": ([node("1"), node("2", "1", reasons=[])], "node 2 has 1 edges and 0"),
    "more reasons": ([node("1"), node("2", reasons=["why"])], "node 2 has 0 edges and 1"),
    "empty reason": ([node("1"), node("2", "1", reasons=[""])], "node 2.*on 1.*empty"),
    "long reason": (
        [node("1"), node("2", "1", reasons=["x" * (TEXT_MAX + 1)])],
        "node 2.*on 1.*too_long",
    ),
    "blocked-by reason": (
        [node("1"), node("2", "1", reasons=["Blocked by: #3"])],
        "node 2.*on 1.*blocked_by",
    ),
}


@pytest.mark.parametrize(("nodes", "words"), DEFECTS.values(), ids=DEFECTS)
def test_flatten_refuses_a_defective_tree_naming_the_node(
    nodes: list[TreeNode], words: str
) -> None:
    with pytest.raises(ValueError, match=words) as refusal:
        flatten(tree(*nodes))

    assert "part " not in str(refusal.value)


def test_a_node_without_a_depth_is_refused_before_it_is_read() -> None:
    stored = node("2")
    loaded = {key: value for key, value in stored.items() if key != "depth"}

    for read in (flatten, shape):
        with pytest.raises(ValueError, match="node 2 has no depth"):
            read(tree(node("1"), TreeNode(**loaded)))


def test_the_text_of_a_split_node_is_never_needed() -> None:
    stored = node("1.1", leaf=False)
    loaded = {key: value for key, value in stored.items() if key not in ("title", "body")}
    split = tree(
        node("1", leaf=False),
        node("2", "1"),
        TreeNode(**loaded),
        node("1.1.1"),
    )

    assert shape(split) == ("complete", None)
    assert edges(split)["T2"] == [(1, "2 needs 1")]


def test_a_reason_of_text_max_and_a_blank_body_on_a_split_node_pass() -> None:
    reason = "x" * TEXT_MAX
    split = tree(node("1"), node("2", "1", reasons=[reason], leaf=False, body=" "), node("2.1"))

    assert edges(split)["T2.1"] == [(1, reason)]
    assert shape(split) == ("complete", None)


@pytest.mark.parametrize(("nodes", "words"), DEFECTS.values(), ids=DEFECTS)
def test_shape_refuses_the_same_defective_trees(nodes: list[TreeNode], words: str) -> None:
    with pytest.raises(ValueError, match=words):
        shape(tree(*nodes))


@pytest.mark.parametrize("nodes", [[], [node("1", cause="flatten_refused")]])
def test_under_two_level_one_nodes_raises_even_when_recorded_as_refused(
    nodes: list[TreeNode],
) -> None:
    with pytest.raises(ValueError, match="level-1 nodes"):
        shape(tree(*nodes))
    with pytest.raises(ValueError, match="level-1 nodes"):
        flatten(tree(*nodes))


@pytest.mark.parametrize(
    "defect",
    [
        [node("2", "1", reasons=[""])],
        [node("2"), node("8", parent="9"), node("9", parent="8")],
    ],
    ids=["refused reason", "parent cycle"],
)
def test_a_recorded_refusal_answers_flat_where_the_tree_would_raise(
    defect: list[TreeNode],
) -> None:
    split = tree(node("1", cause="flatten_refused"), *defect)

    assert shape(split) == ("flat", "flatten_refused")
    with pytest.raises(ValueError, match="node "):
        flatten(split)


@pytest.mark.parametrize(
    ("first", "second", "deep", "answer"),
    [
        ("fits", "fits", "fits", ("complete", None)),
        ("sizer_failed", "fits", "sizer_failed", ("complete", None)),
        ("sizer_failed", "sizer_failed", "fits", ("flat", "sizer_failed")),
        ("sizer_failed", "sizer_failed", "flatten_refused", ("flat", "flatten_refused")),
        ("fits", "fits", "flatten_refused", ("flat", "flatten_refused")),
    ],
)
def test_shape_reads_the_stored_causes(
    first: TreeCause, second: TreeCause, deep: TreeCause, answer: tuple[str, str | None]
) -> None:
    split = tree(
        node("1", cause=first),
        node("2", cause=second, leaf=False),
        node("2.1", leaf=False),
        node("2.1.1", cause=deep),
    )

    assert shape(split) == answer


MARKER = "<!-- agentic-split-tree: GH-7 -->"


def test_the_written_line_is_the_one_read() -> None:
    assert tree_line("GH-7") == MARKER
    assert tree_root(tree_line("GH-7")) == "GH-7"


@pytest.mark.parametrize(
    "body",
    [
        "",
        f"```\n{MARKER}\n```",
        f"~~~\n{MARKER}\n~~~",
        f"> {MARKER}",
        f"see {MARKER}",
        f"{MARKER} here",
        f"`{MARKER}`",
        f"{MARKER}\n{tree_line('GH-8')}",
        "<!--agentic-split-tree: GH-7-->",
        tree_line("GH 7"),
        tree_line(""),
    ],
    ids=[
        "none",
        "backticks",
        "tildes",
        "quoted",
        "before",
        "after",
        "inline code",
        "two roots",
        "unspaced",
        "id with a blank",
        "empty id",
    ],
)
def test_no_root_is_read(body: str) -> None:
    assert tree_root(body) is None


def test_the_same_root_twice_between_blanks_is_that_root() -> None:
    assert tree_root(f"text\n  {MARKER}  \n\n{MARKER}\n") == "GH-7"


@pytest.mark.parametrize(
    ("body", "split_by_plan_gate", "late"),
    [(MARKER, True, True), (MARKER, False, False), ("", True, False), ("", False, False)],
)
def test_late_is_a_marked_issue_split_at_the_plan_gate(
    body: str, split_by_plan_gate: bool, late: bool
) -> None:
    assert is_late(body, split_by_plan_gate) is late


def random_nodes(rng: random.Random, parent: str = "", depth: int = 1) -> list[TreeNode]:
    """Siblings under `parent` and everything below them, each depending on a random few of its
    earlier siblings."""
    found: list[TreeNode] = []
    earlier: list[str] = []
    for index in range(1, rng.randint(2 if depth == 1 else 1, 4) + 1):
        node_id = f"{parent}.{index}" if parent else str(index)
        split = depth < 3 and rng.random() < 0.4
        on = rng.sample(earlier, rng.randint(0, len(earlier)))
        found.append(node(node_id, *on, leaf=not split, depth=depth))
        earlier.append(node_id)
        if split:
            found.extend(random_nodes(rng, node_id, depth + 1))
    return found


@pytest.mark.parametrize("seed", range(100))
def test_a_random_tree_flattens_to_parts_the_split_accepts(seed: int) -> None:
    parts = flatten(tree(*random_nodes(random.Random(seed))))

    for number, part in enumerate(parts, 1):
        targets = part["depends_on"]
        assert len(set(targets)) == len(targets) == len(part["depends_on_reasons"])
        assert all(target < number for target in targets)
    schemas.parts_check([dict(part) for part in parts])


def test_declared_sizes_are_not_carried_to_the_parts() -> None:
    sized = [node("1"), node("2", "1")]
    for one in sized:
        one["hand_files"] = one["hand_lines"] = one["test_lines"] = 10_000
        one["cost_usd"] = 10_000.0

    parts = flatten(tree(*sized))

    assert {key for part in parts for key in part} == {
        "title",
        "body",
        "depends_on",
        "depends_on_reasons",
        "depth",
    }
    schemas.parts_check([dict(part) for part in parts])
