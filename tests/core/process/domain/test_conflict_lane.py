"""The conflict-lane entry marker (GH-1304): a leaf module that marks a `landing` entry as a lane
entry and reads the mark, and the places that must carry the mark without spelling it."""

import ast
import re
from pathlib import Path

import pytest

from agentic.core.process.domain import conflict_lane, document, landing
from agentic.core.process.domain.conflict_lane import conflict_lane_entry, is_conflict_lane

ROOT = Path(__file__).resolve().parents[4]
PACKAGE = ROOT / "agentic"
DOMAIN = PACKAGE / "core" / "process" / "domain"
HEAD = "a" * 40


def test_a_marked_entry_reads_as_a_lane_entry():
    entry = {"head": HEAD, "step": "sync_master"}
    assert is_conflict_lane(conflict_lane_entry(entry)) is True


def test_a_plain_entry_and_a_missing_key_are_not_lane_entries():
    assert is_conflict_lane({"head": HEAD, "step": "sync_master"}) is False
    assert is_conflict_lane({}) is False


@pytest.mark.parametrize("value", [1, "true", "True", None, False, 0, [True]])
def test_only_the_value_true_itself_reads_as_a_lane_entry(value):
    """The key is read with `is True`: a truthy value that is not the boolean is no mark. The
    entry is marked by the writer, then its mark is overwritten with the value under test."""
    marked = conflict_lane_entry({"head": HEAD})
    key = _mark_key()
    assert is_conflict_lane({**marked, key: value}) is False


def test_marking_returns_a_copy_and_never_mutates_the_input():
    entry = {"head": HEAD, "step": "sync_master"}
    marked = conflict_lane_entry(entry)
    assert entry == {"head": HEAD, "step": "sync_master"}
    assert marked is not entry
    assert {k: v for k, v in marked.items() if k in entry} == entry
    assert is_conflict_lane(entry) is False


def test_marking_an_already_marked_entry_keeps_it_marked():
    once = conflict_lane_entry({"head": HEAD})
    assert conflict_lane_entry(once) == once


def test_the_session_caps_are_declared_here():
    assert conflict_lane.CONFLICT_LANE_SESSIONS_PER_SHA == 1
    assert conflict_lane.CONFLICT_LANE_SESSIONS_MAX == 2


def test_the_module_imports_nothing_from_the_agentic_package():
    """A leaf: `landing` imports `rules` and `landing_order`, and `task` imports
    `landing_order`, so any import back into the package would close a cycle."""
    tree = ast.parse(Path(conflict_lane.__file__).read_text())
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported.append(("." * node.level) + (node.module or ""))
    assert imported, "the module imports something (typing at least)"
    assert not [
        name for name in imported if name.startswith(".") or name.split(".")[0] == "agentic"
    ]


def _mark_key() -> str:
    """The mark's key as the writer leaves it, read off a marked entry so no test spells it."""
    (key,) = conflict_lane_entry({})
    return key


def _spellers(paths: list[Path]) -> list[Path]:
    spelled = re.compile(f"""["']{_mark_key()}["']""")
    return [path for path in paths if spelled.search(path.read_text())]


def _turn_value_spellings(tree: ast.AST) -> list[ast.Constant]:
    """The spellings of the key that are a `Turn` value, not the mark: an element of a
    `Literal[...]` subscript, the value a `return` picks with a conditional expression, or
    the right side of `turn == ...` (the one comparison on the turn)."""
    key = _mark_key()
    found: list[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and getattr(node.value, "id", None) == "Literal":
            found += [n for n in ast.walk(node.slice) if isinstance(n, ast.Constant)]
        elif isinstance(node, ast.Return) and isinstance(node.value, ast.IfExp):
            found.append(node.value.body)
        elif (
            isinstance(node, ast.Compare)
            and getattr(node.left, "id", None) == "turn"
            and all(isinstance(op, ast.Eq) for op in node.ops)
        ):
            found += node.comparators
    return [n for n in found if isinstance(n, ast.Constant) and n.value == key]


def _mark_spellings_beside_turn(path: Path) -> list[int]:
    """The lines of `path` that spell the key as anything but a `Turn` value."""
    tree = ast.parse(path.read_text())
    turn = {id(n) for n in _turn_value_spellings(tree)}
    key = _mark_key()
    return [
        n.lineno
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and n.value == key and id(n) not in turn
    ]


def test_the_key_is_spelled_only_where_the_plan_names_it():
    """The quoted key lives in `conflict_lane.py`, in the `LandingEntry` field of `task.py` and
    in `entry_of`'s carry in `landing.py`; no other module of the package spells it. The one
    exception is `landing_order.py`, which may spell it only as a `Turn` value, never as an entry
    key (`_mark_spellings_beside_turn`)."""
    order_py = DOMAIN / "landing_order.py"
    land_py = PACKAGE / "core" / "process" / "application" / "landing.py"
    allowed = {
        DOMAIN / "conflict_lane.py",
        DOMAIN / "task.py",
        DOMAIN / "landing.py",
        order_py,
        land_py,
    }
    offenders = _spellers([p for p in sorted(PACKAGE.rglob("*.py")) if p not in allowed])
    assert [p.relative_to(ROOT).as_posix() for p in offenders] == []
    assert _mark_spellings_beside_turn(order_py) == []
    assert _mark_spellings_beside_turn(land_py) == []
    assert _turn_value_spellings(ast.parse(land_py.read_text())), "the lane turn is still compared"
    assert _turn_value_spellings(ast.parse(order_py.read_text())), "the Turn value is still read"


def test_the_scan_rejects_a_module_that_spells_the_key(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text(f'entry["{_mark_key()}"] = True\n')
    good = tmp_path / "good.py"
    good.write_text("from . import conflict_lane\n")
    assert _spellers([bad, good]) == [bad]


@pytest.mark.parametrize("read", ['entry.get("{key}")', 'entry["{key}"]', 'x = "{key}"'])
def test_the_landing_order_scan_rejects_the_key_read_as_an_entry_key(tmp_path, read):
    key = _mark_key()
    module = tmp_path / "landing_order.py"
    module.write_text(
        f'Turn = Literal["head", "{key}"]\n'
        f"def turn_of(entry):\n"
        f'    return "{key}" if entry else "waiting"\n'
        f"def reads(entry):\n"
        f"    {read.format(key=key)}\n"
    )
    assert _mark_spellings_beside_turn(module) == [5]


def test_the_scan_accepts_the_comparison_on_the_turn_and_rejects_any_other_use(tmp_path):
    key = _mark_key()
    module = tmp_path / "landing.py"
    module.write_text(
        f'def land(turn, entry):\n    lane = turn == "{key}"\n    return entry.get("{key}")\n'
    )
    assert _mark_spellings_beside_turn(module) == [3]


def test_the_landing_order_scan_accepts_the_turn_value_alone(tmp_path):
    key = _mark_key()
    module = tmp_path / "landing_order.py"
    module.write_text(
        f'Turn = Literal["head", "{key}"]\n'
        f'def turn_of(entry):\n    return "{key}" if entry else "waiting"\n'
    )
    assert _mark_spellings_beside_turn(module) == []


def test_entry_of_keeps_the_mark_on_a_lane_entry_and_does_not_add_it_to_a_head_entry():
    lane = conflict_lane_entry({"head": HEAD, "step": "sync_master"})
    head = {"head": HEAD, "step": "sync_master"}
    assert is_conflict_lane(landing.entry_of(lane)) is True
    assert is_conflict_lane(landing.entry_of(head)) is False
    assert landing.entry_of(head) == head


def test_entry_of_does_not_carry_a_mark_that_is_not_true():
    marked = conflict_lane_entry({"head": HEAD})
    key = _mark_key()
    assert is_conflict_lane(landing.entry_of({**marked, key: "true"})) is False


def test_a_rendered_and_parsed_document_keeps_each_entrys_kind():
    lane = conflict_lane_entry({"head": HEAD, "step": "sync_master"})
    head = {"head": "b" * 40, "step": "fix"}
    state = {"id": "GH-1", "title": "t", "description": "d", "landing": [lane, head]}
    parsed = document.parse(document.render(state))["landing"]
    assert [is_conflict_lane(entry) for entry in parsed] == [True, False]
