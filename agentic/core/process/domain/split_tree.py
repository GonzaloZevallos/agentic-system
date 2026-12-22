"""The pure logic over the split tree a task records (`task.SplitTree`, GH-1449)."""

from __future__ import annotations

from collections.abc import Iterator, Mapping

from . import rules
from .task import PartRecord, SplitTree, TreeCause, TreeNode

__all__ = ["SplitTree", "TreeCause", "TreeNode", "flatten"]

# Each node's children by the parent's id (`""` at level 1), in the order of `tree["nodes"]`.
_Children = Mapping[str, list[TreeNode]]


def flatten(tree: SplitTree) -> list[PartRecord]:
    """The leaves of `tree` as the flat parts of a split, numbered 1..N depth-first. A leaf
    takes the edges, with their reasons, of the nearest node on its path that has any."""
    nodes = {node["id"]: node for node in tree["nodes"]}
    children: dict[str, list[TreeNode]] = {}
    for node in tree["nodes"]:
        children.setdefault(node["parent"], []).append(node)
    leaves = list(_leaves(children, ""))
    number = {leaf["id"]: n for n, leaf in enumerate(leaves, 1)}
    parts: list[PartRecord] = []
    for leaf in leaves:
        holder = leaf
        while not holder["depends_on"] and holder["parent"]:
            holder = nodes[holder["parent"]]
        edges: dict[int, str] = {}
        for target, reason in zip(holder["depends_on"], holder["depends_on_reasons"], strict=True):
            for terminal in _terminals(nodes[target], children):
                edges.setdefault(number[terminal], reason)
        parts.append(
            PartRecord(
                title=leaf["title"],
                body=leaf["body"],
                depends_on=list(edges),
                depends_on_reasons=list(edges.values()),
                depth=leaf["depth"],
            )
        )
    return parts


def _leaves(children: _Children, parent: str) -> Iterator[TreeNode]:
    for node in children[parent]:
        if node["leaf"]:
            yield node
        else:
            yield from _leaves(children, node["id"])


def _terminals(node: TreeNode, children: _Children) -> list[str]:
    """The ids of the leaves an edge into `node` blocks on: itself when it is a leaf, else the
    terminals of the children no sibling depends on (`rules.last_part_numbers`)."""
    if node["leaf"]:
        return [node["id"]]
    kids = children[node["id"]]
    local = {kid["id"]: n for n, kid in enumerate(kids, 1)}
    records = [
        PartRecord(
            title=kid["title"],
            body=kid["body"],
            depends_on=[local[target] for target in kid["depends_on"]],
        )
        for kid in kids
    ]
    return [
        terminal
        for n in rules.last_part_numbers(records)
        for terminal in _terminals(kids[n - 1], children)
    ]
