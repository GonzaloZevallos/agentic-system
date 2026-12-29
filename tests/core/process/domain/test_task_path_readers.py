"""Only `task_path.py` reads a task's stored path (GH-1466).

The path has three values, so a raw read that compares it to `light` or `full` gives a silently
wrong answer for `internal`. The checker reads source text and rejects a subscript with the
constant `"path"` (reads and writes), a `.get("path")`, and a `.get(name)` where `name` was
assigned `"path"` in the same function. Known limit: a name bound by a loop, as in
`adapters/claude_sdk/hooks.py` over a tool input, is not followed."""

import ast
from collections.abc import Iterable, Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
# The one file exempt as a whole: the path's owner.
OWNER = "agentic/core/process/domain/task_path.py"
# (file, receiver as `ast.unparse` writes it, why that receiver is not a task's state).
_APPLICATION = "agentic/core/process/application"
_DOMAIN = "agentic/core/process/domain"
_GITHUB = "agentic/core/process/adapters/github"
EXEMPT: tuple[tuple[str, str, str], ...] = (
    (f"{_GITHUB}/board.py", "error", "a GraphQL error"),
    (f"{_GITHUB}/tracker.py", "error", "a GraphQL error"),
    (f"{_APPLICATION}/classify.py", "intake['spec']", "a spec entry"),
    (f"{_APPLICATION}/landing_fix.py", "row", "a file-and-line row, not state"),
    (f"{_APPLICATION}/plan.py", "state['spec']", "a spec entry"),
    (f"{_APPLICATION}/review.py", "state['spec']", "a spec entry"),
    (f"{_APPLICATION}/spec_draft.py", "state.get('spec_draft', {})", "a spec draft entry"),
    (f"{_APPLICATION}/spec_guard.py", "spec", "a spec entry"),
    (f"{_DOMAIN}/adr_numbers.py", "found", "a regex match"),
    (f"{_DOMAIN}/coverage.py", "location", "a regex match"),
    (f"{_DOMAIN}/landing.py", "item", "a file-and-line row, not state"),
    (f"{_DOMAIN}/presubmit.py", "form", "the form of a check run"),
    (f"{_DOMAIN}/restart.py", "spec", "a spec entry"),
    (f"{_DOMAIN}/run_check.py", "form", "the form of a check run"),
    (f"{_DOMAIN}/spec_brief.py", "spec", "a spec entry"),
    (f"{_DOMAIN}/spec_delivery.py", "spec", "a spec entry"),
)
FILE = "agentic/core/process/domain/rules.py"
SCOPES = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)


def _is_path(node: ast.expr | None) -> bool:
    return isinstance(node, ast.Constant) and node.value == "path"


def _own_nodes(scope: ast.AST) -> Iterator[ast.AST]:
    """The nodes of a scope, without those of the scopes nested in it."""
    for child in ast.iter_child_nodes(scope):
        if not isinstance(child, SCOPES):
            yield child
            yield from _own_nodes(child)


def _path_names(nodes: list[ast.AST]) -> set[str]:
    targets: list[ast.expr] = []
    for node in nodes:
        if isinstance(node, ast.Assign) and _is_path(node.value):
            targets.extend(node.targets)
        elif isinstance(node, ast.AnnAssign | ast.NamedExpr) and _is_path(node.value):
            targets.append(node.target)
    return {target.id for target in targets if isinstance(target, ast.Name)}


def _raw_reads(source: str) -> Iterator[tuple[int, str]]:
    """The line and the receiver of each raw read of the key `path`."""
    for scope in ast.walk(ast.parse(source)):
        if not isinstance(scope, SCOPES):
            continue
        nodes = list(_own_nodes(scope))
        names = _path_names(nodes)
        for node in nodes:
            if isinstance(node, ast.Subscript) and _is_path(node.slice):
                yield node.lineno, ast.unparse(node.value)
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"
                and node.args
                and (
                    _is_path(node.args[0])
                    or (isinstance(node.args[0], ast.Name) and node.args[0].id in names)
                )
            ):
                yield node.lineno, ast.unparse(node.func.value)


def path_reads(source: str, name: str) -> list[str]:
    """The violations in the source of the file `name`, a path relative to the repository."""
    if name == OWNER:
        return []
    exempt = {receiver for file, receiver, _ in EXEMPT if file == name}
    return [
        f"{name}:{line}: reads the key 'path' of `{receiver}`"
        for line, receiver in _raw_reads(source)
        if receiver not in exempt
    ]


def stale_exemptions(
    sources: Iterable[tuple[str, str]], exemptions: tuple[tuple[str, str, str], ...]
) -> list[tuple[str, str, str]]:
    """The exemptions whose file holds no raw read on their receiver."""
    used = {(name, receiver) for name, source in sources for _, receiver in _raw_reads(source)}
    return [entry for entry in exemptions if entry[:2] not in used]


def _sources() -> Iterator[tuple[str, str]]:
    for file in sorted((ROOT / "agentic").rglob("*.py")):
        yield file.relative_to(ROOT).as_posix(), file.read_text(encoding="utf-8")


def test_only_task_path_reads_the_stored_path() -> None:
    found = [violation for name, source in _sources() for violation in path_reads(source, name)]
    assert found == []


@pytest.mark.parametrize(
    "source",
    [
        'state["path"]',
        "state['path']",
        'state["path"] = "full"',
        'del state["path"]',
        'state.get("path")',
        "state.get('path', 'full')",
        'def f(state):\n    key = "path"\n    return state.get(key)',
        'def f(state):\n    key: str = "path"\n    return state.get(key, "full")',
    ],
)
def test_the_checker_rejects_each_raw_read(source: str) -> None:
    assert len(path_reads(source, FILE)) == 1


@pytest.mark.parametrize(
    "source",
    [
        'state["paths"]',
        'state.get("path_label")',
        'patch = {"path": "full"}',
        "state.get(key)",
        'def f():\n    key = "path"\n\ndef g(state):\n    return state.get(key)',
        "task_path.path_of(state)",
    ],
)
def test_the_checker_accepts_what_is_not_a_read_of_the_path(source: str) -> None:
    assert path_reads(source, FILE) == []


def test_an_exempt_receiver_is_accepted_in_its_file_only() -> None:
    file, receiver, _ = EXEMPT[0]
    source = f'{receiver}["path"]\n{receiver}.get("path")'
    assert path_reads(source, file) == []
    assert len(path_reads(source, FILE)) == 2
    assert len(path_reads('state["path"]', file)) == 1


def test_the_owner_is_exempt_as_a_whole() -> None:
    assert path_reads('state.get("path")', OWNER) == []


def test_an_exemption_that_matches_nothing_is_stale() -> None:
    used = ("a.py", "row", "a row")
    gone = ("a.py", "item", "an item")
    elsewhere = ("b.py", "row", "a row")
    sources = [("a.py", 'row["path"]')]
    assert stale_exemptions(sources, (used, gone, elsewhere)) == [gone, elsewhere]


def test_no_exemption_is_stale() -> None:
    assert stale_exemptions(_sources(), EXEMPT) == []
