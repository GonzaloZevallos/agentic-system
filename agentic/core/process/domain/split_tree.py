"""The pure logic over the split tree a task records (`task.SplitTree`, GH-1449), and the
marker line that says which tree an issue came from. No domain module imports this one."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from typing import Literal

from . import plan_view, pull_request, rules
from .task import PartRecord, SplitTree, TreeCause, TreeNode

__all__ = [
    "Shape",
    "SplitTree",
    "TreeCause",
    "TreeNode",
    "flatten",
    "is_late",
    "shape",
    "tree_line",
    "tree_root",
]

Shape = tuple[Literal["flat", "complete"], Literal["flatten_refused", "sizer_failed"] | None]

_TREE_MARKER = re.compile(r"<!-- agentic-split-tree: (\S+) -->")

# Each node's children by the parent's id (`""` at level 1), in the order of `tree["nodes"]`.
_Children = Mapping[str, list[TreeNode]]


def flatten(tree: SplitTree) -> list[PartRecord]:
    """The leaves of `tree` as the flat parts of a split, numbered 1..N depth-first. A leaf
    takes the edges, with their reasons, of the nearest node on its path that has any.
    Raises `ValueError` on a defective tree; `complete` is never read."""
    children = _checked(tree)
    nodes = {node["id"]: node for node in tree["nodes"]}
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


def shape(tree: SplitTree) -> Shape:
    """What the stored causes say of `tree`; no size is compared and `complete` is never read.
    A recorded `flatten_refused` is answered before the tree is checked, so a tree already
    known not to flatten reads as flat instead of raising."""
    _checked_level_one(tree)
    if any(node.get("cause") == "flatten_refused" for node in tree["nodes"]):
        return "flat", "flatten_refused"
    children = _checked(tree)
    if all(node.get("cause") == "sizer_failed" for node in children[""]):
        return "flat", "sizer_failed"
    return "complete", None


def tree_line(root_id: str) -> str:
    """The marker that says an issue came from the split tree of task `root_id`."""
    return f"<!-- agentic-split-tree: {root_id} -->"


def tree_root(body: str) -> str | None:
    """The root the `tree_line` markers of `body` name, or `None` for none or for two distinct
    ones. A marker counts only as the whole of a line outside a fenced code block. The only
    place a body is read for it."""
    matches = map(_TREE_MARKER.fullmatch, pull_request.unfenced_lines(body))
    roots = {match.group(1) for match in matches if match}
    return roots.pop() if len(roots) == 1 else None


def is_late(body: str, split_by_plan_gate: bool) -> bool:
    """Whether an issue of a split tree was split again at the plan gate."""
    return split_by_plan_gate and tree_root(body) is not None


def _checked_level_one(tree: SplitTree) -> None:
    count = sum(not node["parent"] for node in tree["nodes"])
    if count < 2:
        raise ValueError(
            f"a split tree needs two level-1 nodes, this one has {count} level-1 nodes"
        )


def _checked(tree: SplitTree) -> _Children:
    """The children map of `tree`, or `ValueError` naming the node that makes it unusable: the
    stored record is loaded unchecked. `complete` is never read."""
    _checked_level_one(tree)
    ids: set[str] = set()
    for position, node in enumerate(tree["nodes"], 1):
        if not node.get("id"):
            raise ValueError(f"the node at position {position} has no id")
        if node["id"] in ids:
            raise ValueError(f"node {node['id']} is duplicated")
        ids.add(node["id"])
    children: dict[str, list[TreeNode]] = {}
    for node in tree["nodes"]:
        if node["parent"] and node["parent"] not in ids:
            raise ValueError(f"node {node['id']} has unknown parent {node['parent']}")
        children.setdefault(node["parent"], []).append(node)
    # Every node has one parent, so what level 1 reaches is a forest: no walk can loop.
    reached = list(children[""])
    for node in reached:
        reached.extend(children.get(node["id"], []))
    unreached = ids - {node["id"] for node in reached}
    if unreached:
        first = next(node["id"] for node in tree["nodes"] if node["id"] in unreached)
        raise ValueError(f"node {first} is not reachable from level 1")
    for siblings in children.values():
        earlier: set[str] = set()
        for node in siblings:
            _checked_node(node, has_children=node["id"] in children, earlier=earlier)
            earlier.add(node["id"])
    return children


def _checked_node(node: TreeNode, *, has_children: bool, earlier: set[str]) -> None:
    """`earlier` is the ids of the siblings before `node`, the only ones it may depend on."""
    name = f"node {node['id']}"
    if not node["leaf"] and not has_children:
        raise ValueError(f"{name} is not a leaf and has no children")
    if node["leaf"]:
        if has_children:
            raise ValueError(f"{name} is a leaf and has children")
        if not node["title"].strip():
            raise ValueError(f"{name} has no title")
        if not node["body"].strip():
            raise ValueError(f"{name} has no body")
        if "depth" not in node:
            raise ValueError(f"{name} has no depth")
    targets, reasons = node["depends_on"], node["depends_on_reasons"]
    for target in targets:
        if target not in earlier:
            raise ValueError(f"{name} depends on {target}, which is not an earlier sibling")
    if len(targets) != len(reasons):
        raise ValueError(f"{name} has {len(targets)} edges and {len(reasons)} reasons")
    for target, reason in zip(targets, reasons, strict=True):
        # Only the cause: the words `part_line_cause` writes number a part, not a node.
        refused = plan_view.part_line_cause(0, "reason", reason, may_be_empty=False)
        if refused:
            raise ValueError(f"{name}: the reason of its edge on {target} is refused: {refused[0]}")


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
    # Only the edges are read, and a split node's text is never checked.
    records = [
        PartRecord(title="", body="", depends_on=[local[target] for target in kid["depends_on"]])
        for kid in kids
    ]
    return [
        terminal
        for n in rules.last_part_numbers(records)
        for terminal in _terminals(kids[n - 1], children)
    ]
