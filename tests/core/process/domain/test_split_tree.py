"""The pure logic over the recorded split tree (GH-1449): flatten, shape and the marker."""

from __future__ import annotations

from agentic.core.process.domain.split_tree import SplitTree, TreeCause, TreeNode, flatten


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
