"""The dependency rules, checked on the imports (ADR-0007, ADR-0010).

Between modules: `shared` imports nothing of the project; `core.process` imports only
`shared`; `core.knowledge` and `core.measurement` import `shared` and `core.process`,
never each other, and never another module's adapters. Within a module: the domain
sees nothing of the project outside other domains; the application sees domains and
applications; only adapters see adapters and the frameworks. Only the root
(`composition`, `cli`) sees everything.
"""

import ast
import re
import sys
from enum import Enum
from pathlib import Path

import pytest

import agentic
from tests.docs_scripts import imports
from tests.remediation import remediation

PACKAGE = Path(agentic.__file__).parent
OUTSIDE = ("langgraph", "langchain_core", "claude_agent_sdk", "opentelemetry", "subprocess")
LAYERS = ("domain", "application", "adapters")
ALLOWED = {
    "shared": set(),
    "process": {"shared"},
    "knowledge": {"shared", "process"},
    "measurement": {"shared", "process"},
}
# What each layer may import, by layer. `None` is a file outside the three (a module's
# `__init__.py`): it may see the domain and the application, never the adapters.
ALLOWED_LAYERS = {
    "domain": {"domain"},
    "application": {"domain", "application"},
    None: {"domain", "application"},
    "adapters": set(LAYERS),
}


def place(module: str) -> tuple[str, str | None] | None:
    """(module, layer) of a project import. `None` for anything outside `agentic` and
    for the bare `agentic.core` package, whose members the aliases already name."""
    parts = module.split(".")
    if parts[0] != "agentic":
        return None
    if parts[1:2] == ["shared"]:
        return "shared", None
    if parts[1:2] == ["core"]:
        if len(parts) == 2:
            return None
        layer = parts[3] if len(parts) > 3 and parts[3] in LAYERS else None
        return parts[2], layer
    return "root", None


def module_name(path: Path) -> str:
    parts = path.relative_to(PACKAGE.parent).with_suffix("").parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


class Case(Enum):
    """The ways an import breaks the dependency rule, in the order `classify` checks them."""

    framework_outside_adapters = "framework_outside_adapters"
    root_import = "root_import"
    foreign_context = "foreign_context"
    other_context_adapter = "other_context_adapter"
    layer_not_allowed = "layer_not_allowed"


def classify(name: str, layer: str | None, module: str) -> Case | None:
    """The rule an import `name` breaks in a file of `module` and `layer`, or `None` when it
    breaks none. The first match wins; this is the one place that decides the case of an import."""
    if layer != "adapters" and name.startswith(OUTSIDE):
        return Case.framework_outside_adapters
    there = place(name)
    if there is None:
        return None
    other, other_layer = there
    if other == "root":
        return Case.root_import
    if other != module and other not in ALLOWED[module]:
        return Case.foreign_context
    if other != module and other_layer == "adapters":
        return Case.other_context_adapter
    if other_layer is not None and other_layer not in ALLOWED_LAYERS[layer]:
        return Case.layer_not_allowed
    return None


def cases_of(path: Path) -> dict[str, Case]:
    """The imports of `path` that break the rule, each with the case `classify` gives it."""
    here = place(module_name(path))
    if here is None or here[0] == "root":
        return {}
    module, layer = here
    found: dict[str, Case] = {}
    for name in imports.imports_of(path, PACKAGE.parent):
        case = classify(name, layer, module)
        if case is not None:
            found[name] = case
    return found


def violations(path: Path) -> set[str]:
    return set(cases_of(path))


# One fix per case: a new case is a new row here, and the test below refuses a missing one.
DEPENDENCY_FIXES: dict[Case, str] = {
    Case.framework_outside_adapters: (
        "move the framework import into an adapter and hand it in through a port"
    ),
    Case.root_import: (
        "take the dependency as a parameter and wire it in composition, never import the root"
    ),
    Case.foreign_context: "depend only on the contexts that ALLOWED names for this module",
    Case.other_context_adapter: (
        "import the other context's port from its application/ports.py instead of its adapter"
    ),
    Case.layer_not_allowed: (
        "invert the dependency: put a port in the lower layer and have the adapter implement it"
    ),
}


def dependency_message(offenders: dict[str, set[str]]) -> str:
    """One remediation line per offending import, the fix chosen by the case `classify` gave."""
    lines: list[str] = []
    for relative, names in sorted(offenders.items()):
        cases = cases_of(PACKAGE / relative)
        for name in sorted(names):
            rule = f"{relative} imports {name}, which breaks the dependency rule (ADR-0007)"
            lines.append(remediation(rule, DEPENDENCY_FIXES[cases[name]]))
    return "\n".join(lines)


def test_every_module_respects_the_dependency_rule():
    hits = {str(p.relative_to(PACKAGE)): violations(p) for p in PACKAGE.rglob("*.py")}
    offenders = {k: v for k, v in hits.items() if v}
    assert offenders == {}, dependency_message(offenders)


def test_every_case_of_the_rule_has_a_fix():
    assert set(DEPENDENCY_FIXES) == set(Case)


def test_the_rule_knows_where_things_are():
    assert place("agentic.shared.configuration") == ("shared", None)
    assert place("agentic.core.process.domain.task") == ("process", "domain")
    assert place("agentic.core.knowledge.adapters.filesystem.flags") == ("knowledge", "adapters")
    assert place("agentic.core.measurement") == ("measurement", None)
    assert place("agentic.core") is None
    assert place("agentic.composition") == ("root", None)
    assert place("pydantic") is None
    assert module_name(PACKAGE / "core" / "process" / "__init__.py") == "agentic.core.process"


@pytest.mark.parametrize(
    ("where", "source", "caught"),
    [
        # A package import names the submodule through the alias: the layer is seen.
        ("core/knowledge/domain/x.py", "from agentic.core.process import adapters", True),
        ("core/knowledge/domain/x.py", "from .. import adapters", True),
        ("core/process/domain/x.py", "from .. import application", True),
        # The frameworks are for adapters only, also outside the three layers.
        ("core/process/x.py", "from opentelemetry import trace", True),
        ("core/process/__init__.py", "import langgraph", True),
        ("core/process/adapters/x.py", "import langgraph", False),
        # Supporting modules may reach the core's domain and application, not its adapters.
        ("core/measurement/domain/x.py", "from agentic.core.process.domain import task", False),
        ("core/measurement/adapters/x.py", "from agentic.core.process import adapters", True),
        # The GitHub listing adapter takes its `gh` call as a parameter (GH-802): the process
        # adapters stay out, the process application's exception classes are allowed.
        (
            "core/measurement/adapters/github/x.py",
            "from agentic.core.process.adapters.github import run",
            True,
        ),
        (
            "core/measurement/adapters/github/x.py",
            "from ....process.adapters.github import run",
            True,
        ),
        (
            "core/measurement/adapters/github/x.py",
            "from agentic.core.process.application.ports import TrackerTransient",
            False,
        ),
        ("core/process/domain/x.py", "from agentic.core.knowledge.domain import flags", True),
        ("core/process/adapters/x.py", "from agentic.core import knowledge", True),
        ("shared/x.py", "from agentic.core.process.domain import task", True),
    ],
)
def test_the_rule_catches_what_it_promises(tmp_path, monkeypatch, where, source, caught):
    fake = tmp_path / "agentic"
    fake.mkdir()
    monkeypatch.setattr("tests.test_architecture.PACKAGE", fake)
    path = fake / where
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source + "\n")
    assert bool(violations(path)) is caught, violations(path)


GITHUB_RUN = "from agentic.core.process.adapters.github import run"
# The caught=True pairs of `test_the_rule_catches_what_it_promises`, each with the case its fix is
# chosen by, and one synthetic pair for the root, which none of them reaches.
CAUGHT_CASES = [
    (
        "core/knowledge/domain/x.py",
        "from agentic.core.process import adapters",
        Case.other_context_adapter,
    ),
    ("core/knowledge/domain/x.py", "from .. import adapters", Case.layer_not_allowed),
    ("core/process/domain/x.py", "from .. import application", Case.layer_not_allowed),
    ("core/process/x.py", "from opentelemetry import trace", Case.framework_outside_adapters),
    ("core/process/__init__.py", "import langgraph", Case.framework_outside_adapters),
    (
        "core/measurement/adapters/x.py",
        "from agentic.core.process import adapters",
        Case.other_context_adapter,
    ),
    ("core/measurement/adapters/github/x.py", GITHUB_RUN, Case.other_context_adapter),
    (
        "core/measurement/adapters/github/x.py",
        "from ....process.adapters.github import run",
        Case.other_context_adapter,
    ),
    (
        "core/process/domain/x.py",
        "from agentic.core.knowledge.domain import flags",
        Case.foreign_context,
    ),
    ("core/process/adapters/x.py", "from agentic.core import knowledge", Case.foreign_context),
    ("shared/x.py", "from agentic.core.process.domain import task", Case.foreign_context),
    ("core/process/domain/x.py", "from agentic import cli", Case.root_import),
]


@pytest.mark.parametrize(("where", "source", "expected"), CAUGHT_CASES)
def test_a_broken_rule_shows_the_fix_of_its_case(tmp_path, monkeypatch, where, source, expected):
    fake = tmp_path / "agentic"
    fake.mkdir()
    monkeypatch.setattr("tests.test_architecture.PACKAGE", fake)
    path = fake / where
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source + "\n")
    message = dependency_message({where: violations(path)})
    assert DEPENDENCY_FIXES[expected] in message
    assert len(message.splitlines()) == len(violations(path))


def test_every_case_of_the_rule_is_reached_by_a_synthetic_import():
    reached = {
        classify("opentelemetry", "domain", "process"),
        classify("agentic.cli", "domain", "process"),
        classify("agentic.core.knowledge.domain", "domain", "process"),
        classify("agentic.core.process.adapters", "domain", "knowledge"),
        classify("agentic.core.knowledge.application", "domain", "knowledge"),
    }
    assert reached == set(Case)
    assert classify("agentic.core.process.domain", "domain", "process") is None
    assert classify("pydantic", "domain", "process") is None


_STARTS_A_PROCESS = re.compile(r"subprocess\.(run|Popen)\b|\bPopen\(")


def _starts_own_process(adapter: Path) -> list[str]:
    return [
        path.name
        for path in sorted(adapter.glob("*.py"))
        if path.name != "run.py" and _STARTS_A_PROCESS.search(path.read_text())
    ]


GH_RUN_FIX = "launch gh only through run_gh in the github adapter's run.py"


def process_message(offenders: list[str]) -> str:
    return "\n".join(
        remediation(f"{name} starts its own process, so its gh call has no time limit", GH_RUN_FIX)
        for name in offenders
    )


def test_nothing_in_the_github_adapter_starts_a_process_outside_run_py():
    """GH-266: every `gh` call goes through `run.run_gh`, so none can lack a time limit."""
    adapter = Path(agentic.__file__).parent / "core/process/adapters/github"
    offenders = _starts_own_process(adapter)
    assert offenders == [], process_message(offenders)


def test_the_process_guard_rejects_a_module_that_starts_its_own(tmp_path):
    (tmp_path / "run.py").write_text("subprocess.run(['gh'])\n")  # the one allowed place
    (tmp_path / "late.py").write_text("import subprocess\nsubprocess.run(['gh'])\n")
    (tmp_path / "popen.py").write_text("from subprocess import Popen\nPopen(['gh'])\n")
    (tmp_path / "fine.py").write_text("Run = Callable[..., subprocess.CompletedProcess[str]]\n")
    assert _starts_own_process(tmp_path) == ["late.py", "popen.py"]


def test_the_process_guard_message_names_its_fix(tmp_path):
    (tmp_path / "run.py").write_text("subprocess.run(['gh'])\n")  # the one allowed place
    (tmp_path / "late.py").write_text("import subprocess\nsubprocess.run(['gh'])\n")
    (tmp_path / "popen.py").write_text("from subprocess import Popen\nPopen(['gh'])\n")
    (tmp_path / "fine.py").write_text("Run = Callable[..., subprocess.CompletedProcess[str]]\n")
    assert GH_RUN_FIX in process_message(_starts_own_process(tmp_path))


def _run_gh_calls_without_latch(root: Path) -> list[str]:
    """GH-996: every call to `run_gh` names its `latch` (a `RateLimitLatch` or `None`), so a
    rate limit that ends a call cannot go unmarked by forgetting the argument."""
    found: list[str] = []
    for path in sorted(root.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name == "run_gh" and all(keyword.arg != "latch" for keyword in node.keywords):
                found.append(f"{path.name}:{node.lineno}")
    return found


LATCH_FIX = "pass `latch=` to this run_gh call: the RateLimitLatch of the adapter, or None"


def latch_message(offenders: list[str]) -> str:
    return "\n".join(
        remediation(f"{where} calls run_gh without a latch", LATCH_FIX) for where in offenders
    )


def test_every_run_gh_call_passes_a_latch():
    offenders = _run_gh_calls_without_latch(PACKAGE)
    assert offenders == [], latch_message(offenders)


def test_the_latch_guard_rejects_a_call_that_omits_it(tmp_path):
    (tmp_path / "bad.py").write_text("run_gh(run, args, cwd=cwd)\nmod.run_gh(run, args)\n")
    (tmp_path / "good.py").write_text("run_gh(run, args, latch=None)\n")
    assert _run_gh_calls_without_latch(tmp_path) == ["bad.py:1", "bad.py:2"]


def test_the_latch_guard_message_names_its_fix(tmp_path):
    (tmp_path / "bad.py").write_text("run_gh(run, args, cwd=cwd)\nmod.run_gh(run, args)\n")
    (tmp_path / "good.py").write_text("run_gh(run, args, latch=None)\n")
    assert LATCH_FIX in latch_message(_run_gh_calls_without_latch(tmp_path))


# Invariant 7 (GH-274, ADR-0051): `psycopg` is imported by the Langfuse adapter alone, and the
# root never imports that adapter at module level, so no other command loads the driver.
CONFINED = ("psycopg",)
ADAPTER_MODULES = ("langfuse.dashboards", "langfuse.widget_data")
DRIVER_HOME = Path("core") / "measurement" / "adapters" / "langfuse"


def _imports_driver(path: Path) -> bool:
    return any(name.split(".")[0] in CONFINED for name in imports.imports_of(path, PACKAGE.parent))


def _top_level_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            found.update(f"{'.' * node.level}{node.module or ''}.{a.name}" for a in node.names)
    return found


def _outside_the_home(package: Path) -> list[str]:
    home = package / DRIVER_HOME
    return sorted(
        str(p.relative_to(package))
        for p in package.rglob("*.py")
        if home not in p.parents and _imports_driver(p)
    )


def test_only_the_langfuse_adapter_imports_the_database_driver():
    assert _outside_the_home(PACKAGE) == []
    assert _imports_driver(PACKAGE / DRIVER_HOME / "dashboards.py")


def test_the_driver_guard_rejects_a_domain_or_application_module_that_imports_it(tmp_path):
    for layer in ("domain", "application"):
        bad = tmp_path / "core" / "measurement" / layer / "x.py"
        bad.parent.mkdir(parents=True)
        bad.write_text("import psycopg\n")
    ok = tmp_path / DRIVER_HOME / "dashboards.py"
    ok.parent.mkdir(parents=True)
    ok.write_text("from psycopg.types.json import Jsonb\n")
    assert _outside_the_home(tmp_path) == [
        "core/measurement/application/x.py",
        "core/measurement/domain/x.py",
    ]


def test_the_application_layer_is_under_the_layer_rule(tmp_path, monkeypatch):
    fake = tmp_path / "agentic"
    monkeypatch.setattr("tests.test_architecture.PACKAGE", fake)
    path = fake / "core/measurement/application/x.py"
    path.parent.mkdir(parents=True)
    path.write_text("from agentic.core.measurement.adapters.langfuse import dashboards\n")
    assert violations(path)


def _eager_dashboard_adapter(path: Path) -> bool:
    return any(adapter in name for name in _top_level_imports(path) for adapter in ADAPTER_MODULES)


def test_the_root_does_not_import_the_dashboard_adapters_at_module_level():
    assert not _eager_dashboard_adapter(PACKAGE / "cli.py")
    assert not _eager_dashboard_adapter(PACKAGE / "composition.py")


def test_the_lazy_import_guard_rejects_a_module_level_import(tmp_path):
    eager = tmp_path / "cli.py"
    eager.write_text("from .core.measurement.adapters.langfuse.dashboards import X\n")
    assert _eager_dashboard_adapter(eager)
    lazy = tmp_path / "composition.py"
    lazy.write_text("def f():\n    from .core.measurement.adapters.langfuse.dashboards import X\n")
    assert not _eager_dashboard_adapter(lazy)


# Invariant 2 (GH-722): the application of a carve-out is reached through `plan_carve_out` alone.
CARVE_APPLICATION = "agentic.core.process.application.carve_out"
CARVE_HOME = Path("core") / "process" / "application" / "plan_carve_out.py"


def _imports_carve_application(path: Path, root: Path) -> bool:
    return CARVE_APPLICATION in imports.imports_of(path, root)


def _outside_the_carve_home(package: Path) -> list[str]:
    return sorted(
        str(p.relative_to(package))
        for p in package.rglob("*.py")
        if p != package / CARVE_HOME and _imports_carve_application(p, package.parent)
    )


def test_only_plan_carve_out_imports_the_carve_out_application():
    assert _outside_the_carve_home(PACKAGE) == []
    assert _imports_carve_application(PACKAGE / CARVE_HOME, PACKAGE.parent)


def test_the_carve_out_guard_rejects_any_other_module_that_imports_it(tmp_path):
    package = tmp_path / "agentic"
    home = package / CARVE_HOME
    home.parent.mkdir(parents=True)
    home.write_text("from . import carve_out\n")
    for name, source in (
        ("plan.py", "from .carve_out import apply_carve\n"),
        ("late.py", "from agentic.core.process.application import carve_out\n"),
        ("fine.py", "from agentic.core.process.domain import carve_out\n"),
    ):
        (home.parent / name).write_text(source)
    assert _outside_the_carve_home(package) == [
        "core/process/application/late.py",
        "core/process/application/plan.py",
    ]


# Invariant 1 (GH-839): the hold label's name is written once, as `HOLD_LABEL` in `hold.py`.
HOLD_HOME = Path("core") / "process" / "domain" / "hold.py"
HOLD_LITERAL = "agentic-hold"


def _writes_the_hold_literal(source: str) -> bool:
    """Whether `source` holds the label as a string constant of its own; a docstring or a
    comment that only mentions it in prose is not an exact constant."""
    return any(
        isinstance(node, ast.Constant) and node.value == HOLD_LITERAL
        for node in ast.walk(ast.parse(source))
    )


def _outside_the_hold_home(package: Path) -> list[str]:
    return sorted(
        str(p.relative_to(package))
        for p in package.rglob("*.py")
        if p != package / HOLD_HOME and _writes_the_hold_literal(p.read_text(encoding="utf-8"))
    )


def test_the_hold_label_literal_lives_only_in_the_hold_module():
    assert _outside_the_hold_home(PACKAGE) == []
    assert _writes_the_hold_literal((PACKAGE / HOLD_HOME).read_text(encoding="utf-8"))


def test_the_hold_literal_guard_rejects_a_module_that_writes_the_label(tmp_path):
    package = tmp_path / "agentic"
    home = package / HOLD_HOME
    home.parent.mkdir(parents=True)
    home.write_text(f'HOLD_LABEL = "{HOLD_LITERAL}"\n')
    (home.parent / "copy.py").write_text(f'LABELS = frozenset({{"{HOLD_LITERAL}"}})\n')
    (home.parent / "prose.py").write_text(f'"""The {HOLD_LITERAL} label, in prose."""\nX = 1\n')
    (home.parent / "fine.py").write_text("from .hold import HOLD_LABEL\n")
    assert _outside_the_hold_home(package) == ["core/process/domain/copy.py"]


# GH-858: only `stacked_start` writes `stack_parent`; the other two homes read it.
STACK_PARENT_HOMES = frozenset(
    {
        Path("core/process/domain/document.py"),
        Path("core/process/domain/stacking.py"),
        Path("core/process/application/stacked_start.py"),
    }
)
STACK_WRITER = Path("core/process/application/stacked_start.py")
# `stacking` also builds the value, as a parser of what a document says and as a placeholder: it
# reads a record, it never writes one.
STACK_BUILDERS = frozenset({STACK_WRITER, Path("core/process/domain/stacking.py")})


def _callee_name(func: ast.expr) -> str | None:
    """The name a call goes by, bare (`StackParent(...)`) or qualified (`task.StackParent(...)`)."""
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else None


def _stack_parent_leaks(package: Path) -> list[str]:
    """The files outside their home that hold the quoted `stack_parent` key, or call
    `StackParent(` outside the writer."""
    found: list[str] = []
    for path in sorted(package.rglob("*.py")):
        relative = path.relative_to(package)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        quoted = relative not in STACK_PARENT_HOMES and any(
            (isinstance(n, ast.Constant) and n.value == "stack_parent")
            or (isinstance(n, ast.keyword) and n.arg == "stack_parent")
            for n in ast.walk(tree)
        )
        built = relative not in STACK_BUILDERS and any(
            isinstance(n, ast.Call) and _callee_name(n.func) == "StackParent"
            for n in ast.walk(tree)
        )
        if quoted or built:
            found.append(str(relative))
    return found


def test_only_stacked_start_writes_the_stack_parent_record():
    assert _stack_parent_leaks(PACKAGE) == []


def test_the_stack_parent_guard_rejects_a_module_that_writes_or_builds_it(tmp_path):
    package = tmp_path / "agentic"
    for relative, source in (
        (
            "core/process/application/stacked_start.py",
            'X = {"stack_parent": 1}\nStackParent(a=1)\n',
        ),
        ("core/process/application/other.py", 'patch = {"stack_parent": None}\n'),
        ("core/process/application/builds.py", "r = StackParent(issue=1)\n"),
        ("core/process/application/qualified.py", "r = task.StackParent(issue=1)\n"),
        ("core/process/application/keyword.py", "patch = dict(stack_parent=None)\n"),
        ("core/process/application/prose.py", '"""The stack_parent key, in prose."""\n'),
    ):
        target = package / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source)
    assert _stack_parent_leaks(package) == [
        "core/process/application/builds.py",
        "core/process/application/keyword.py",
        "core/process/application/other.py",
        "core/process/application/qualified.py",
    ]


# GH-990: every `gh` launch of this process counts into the one `GhCallLog`, so a call site that
# leaves the log out is a launch nobody sees. Four scans over `agentic/**`, each with a self-test.
GH_HOME = "core/process/adapters/github/run.py"
# (repo-relative path, enclosing `Class.method` or function): a `run_gh(`/`stream_gh(` call that
# passes no `calls=` on purpose, with the reason.
UNCOUNTED_CALLS: dict[tuple[str, str], str] = {
    (
        "agentic/core/process/adapters/github/label_timeline.py",
        "GhLabelTimeline.label_added_at",
    ): "only `agentic close` and the system merge build it, never a node's ports",
    (
        "agentic/composition.py",
        "backfill_gh_read",
    ): "it has its own GithubAccess and runs as a separate process role",
}
GH_LAUNCHERS = ("run_gh", "stream_gh")
GH_ADAPTERS = (
    "GhTracker",
    "GhInbox",
    "GhBoard",
    "GhBoardSchema",
    "GhCiLogs",
    "GhFormatFixReads",
    "GhRepoSlug",
)


def _python_files(root: Path) -> list[Path]:
    return sorted(root.rglob("*.py"))


def _called_name(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else None


def _enclosed_nodes(tree: ast.AST) -> list[tuple[str, ast.AST]]:
    """Every node with the dotted name of the class and function around it ("" at module level)."""
    found: list[tuple[str, ast.AST]] = []

    def walk(node: ast.AST, scope: tuple[str, ...]) -> None:
        found.append((".".join(scope), node))
        inner = (
            (*scope, node.name)
            if isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
            else scope
        )
        for child in ast.iter_child_nodes(node):
            walk(child, inner)

    walk(tree, ())
    return found


def _enclosing_calls(tree: ast.AST) -> list[tuple[str, ast.Call]]:
    """Every call with the dotted name of the class and function around it ("" at module level)."""
    return [(scope, node) for scope, node in _enclosed_nodes(tree) if isinstance(node, ast.Call)]


def _calls_value(node: ast.Call) -> ast.expr | None:
    return next((kw.value for kw in node.keywords if kw.arg == "calls"), None)


def _without_calls(
    root: Path, names: tuple[str, ...], allowed: dict[tuple[str, str], str]
) -> list[str]:
    """The calls of `names` under `root` that pass no `calls=` or pass the constant `None`, and
    the `allowed` entries that no longer enclose such a call (a stale entry is a violation)."""
    problems: list[str] = []
    used: set[tuple[str, str]] = set()
    for path in _python_files(root):
        relative = f"{root.name}/{path.relative_to(root).as_posix()}"
        for scope, node in _enclosing_calls(ast.parse(path.read_text(encoding="utf-8"))):
            if _called_name(node) not in names:
                continue
            # A call in a function nested inside an allowed one (`backfill_gh_read.read`) is
            # inside it.
            enclosure = next(
                (
                    entry
                    for entry in allowed
                    if entry[0] == relative
                    and (scope == entry[1] or scope.startswith(f"{entry[1]}."))
                ),
                None,
            )
            if enclosure is not None:
                used.add(enclosure)
                continue
            value = _calls_value(node)
            if value is None or (isinstance(value, ast.Constant) and value.value is None):
                problems.append(f"{relative}:{node.lineno} {_called_name(node)}")
    problems += [f"stale allow-list entry {entry}" for entry in sorted(set(allowed) - used)]
    return problems


def _gh_literals(root: Path, home: str) -> list[str]:
    """The list or tuple literals under `root` whose first element is the string "gh", but for
    the file `home`, the one place the executable is named."""
    found: list[str] = []
    for path in _python_files(root):
        relative = path.relative_to(root).as_posix()
        if relative == home:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.List | ast.Tuple)
                and node.elts
                and isinstance(node.elts[0], ast.Constant)
                and node.elts[0].value == "gh"
            ):
                found.append(f"{relative}:{node.lineno}")
    return found


def _log_constructions(root: Path, home: tuple[str, str]) -> list[str]:
    found: list[str] = []
    for path in _python_files(root):
        relative = path.relative_to(root).as_posix()
        for scope, node in _enclosing_calls(ast.parse(path.read_text(encoding="utf-8"))):
            if _called_name(node) == "InProcessGhCallLog" and (relative, scope) != home:
                found.append(f"{relative}:{node.lineno}")
    return found


GH_LITERAL_FIX = (
    "hand the arguments after gh to run_gh in the github adapter's run.py, the one file that"
    " names the executable"
)


def literal_message(offenders: list[str]) -> str:
    return "\n".join(
        remediation(f"{where} writes a gh argument list outside run.py", GH_LITERAL_FIX)
        for where in offenders
    )


def test_no_gh_argument_list_is_written_outside_run_py():
    offenders = _gh_literals(PACKAGE, GH_HOME)
    assert offenders == [], literal_message(offenders)


def test_the_gh_literal_scan_rejects_a_list_or_tuple_that_starts_with_gh(tmp_path):
    (tmp_path / "run.py").write_text("ARGV = ['gh', 'api']\n")
    (tmp_path / "list.py").write_text("ARGV = ['gh', 'api']\n")
    (tmp_path / "tuple.py").write_text("ARGV = ('gh', *rest)\n")
    (tmp_path / "fine.py").write_text("ARGV = ['git', 'gh']\nNAME = 'gh'\n")
    assert _gh_literals(tmp_path, "run.py") == ["list.py:1", "tuple.py:1"]


def test_the_gh_literal_message_names_its_fix(tmp_path):
    (tmp_path / "run.py").write_text("ARGV = ['gh', 'api']\n")
    (tmp_path / "list.py").write_text("ARGV = ['gh', 'api']\n")
    (tmp_path / "tuple.py").write_text("ARGV = ('gh', *rest)\n")
    (tmp_path / "fine.py").write_text("ARGV = ['git', 'gh']\nNAME = 'gh'\n")
    assert GH_LITERAL_FIX in literal_message(_gh_literals(tmp_path, "run.py"))


LAUNCH_FIX = (
    "pass `calls=` the process's GhCallLog to this launch, or name its enclosure in"
    " UNCOUNTED_CALLS with the reason"
)
STALE_ENTRY_FIX = "delete that entry from UNCOUNTED_CALLS: nothing in it launches gh uncounted now"
ADAPTER_FIX = (
    "build the adapter with `calls=` the GhCallLog that composition's process_call_log makes"
)


def calls_message(offenders: list[str], fix: str) -> str:
    """One remediation line per problem of `_without_calls`; a stale entry has its own fix."""
    return "\n".join(
        remediation(f"{problem} (an allow-list entry that is no longer needed)", STALE_ENTRY_FIX)
        if problem.startswith("stale allow-list entry")
        else remediation(f"{problem} is launched or built without the call log", fix)
        for problem in offenders
    )


def launch_message(offenders: list[str]) -> str:
    return calls_message(offenders, LAUNCH_FIX)


def adapter_message(offenders: list[str]) -> str:
    return calls_message(offenders, ADAPTER_FIX)


def test_every_gh_launch_passes_the_call_log_but_the_ones_named_here():
    offenders = _without_calls(PACKAGE, GH_LAUNCHERS, UNCOUNTED_CALLS)
    assert offenders == [], launch_message(offenders)


def test_the_launch_scan_rejects_a_missing_argument_a_literal_none_and_a_stale_entry(tmp_path):
    root = tmp_path / "agentic"
    root.mkdir()
    (root / "bad.py").write_text(
        "def read(run):\n    run_gh(run, ())\n    stream_gh((), calls=None)\n"
        "    stream_gh((), calls=log)\n"
    )
    stale = {("agentic/gone.py", "nobody"): "no longer calls"}
    assert _without_calls(root, GH_LAUNCHERS, stale) == [
        "agentic/bad.py:2 run_gh",
        "agentic/bad.py:3 stream_gh",
        "stale allow-list entry ('agentic/gone.py', 'nobody')",
    ]


def test_the_launch_message_names_its_fixes(tmp_path):
    root = tmp_path / "agentic"
    root.mkdir()
    (root / "bad.py").write_text(
        "def read(run):\n    run_gh(run, ())\n    stream_gh((), calls=None)\n"
        "    stream_gh((), calls=log)\n"
    )
    stale = {("agentic/gone.py", "nobody"): "no longer calls"}
    message = launch_message(_without_calls(root, GH_LAUNCHERS, stale))
    assert LAUNCH_FIX in message
    assert STALE_ENTRY_FIX in message


def test_the_launch_scan_lets_an_allowed_enclosure_through(tmp_path):
    root = tmp_path / "agentic"
    root.mkdir()
    (root / "own.py").write_text("class A:\n    def m(self):\n        run_gh(1)\n")
    assert _without_calls(root, GH_LAUNCHERS, {("agentic/own.py", "A.m"): "reason"}) == []


def test_every_gh_adapter_is_built_with_the_call_log():
    offenders = _without_calls(PACKAGE, GH_ADAPTERS, {})
    assert offenders == [], adapter_message(offenders)


def test_the_adapter_scan_rejects_a_construction_without_the_log(tmp_path):
    root = tmp_path / "agentic"
    root.mkdir()
    (root / "wire.py").write_text(
        "a = GhTracker(p)\nb = GhInbox(p, calls=None)\nc = GhBoard(p, calls=log)\n"
    )
    assert _without_calls(root, GH_ADAPTERS, {}) == [
        "agentic/wire.py:1 GhTracker",
        "agentic/wire.py:2 GhInbox",
    ]


def test_the_adapter_message_names_its_fix(tmp_path):
    root = tmp_path / "agentic"
    root.mkdir()
    (root / "wire.py").write_text(
        "a = GhTracker(p)\nb = GhInbox(p, calls=None)\nc = GhBoard(p, calls=log)\n"
    )
    assert ADAPTER_FIX in adapter_message(_without_calls(root, GH_ADAPTERS, {}))


def test_the_process_log_is_built_only_by_process_call_log():
    assert _log_constructions(PACKAGE, ("composition.py", "process_call_log")) == []


def test_the_log_construction_scan_rejects_a_second_place_that_builds_it(tmp_path):
    (tmp_path / "composition.py").write_text(
        "def process_call_log():\n    return InProcessGhCallLog()\n"
        "def other():\n    return InProcessGhCallLog()\n"
    )
    (tmp_path / "elsewhere.py").write_text("log = InProcessGhCallLog()\n")
    assert _log_constructions(tmp_path, ("composition.py", "process_call_log")) == [
        "composition.py:4",
        "elsewhere.py:1",
    ]


# GH-1057, ADR-0106: `smtplib` and the `AGENTIC_NOTIFY_` variables live in the SMTP adapter, and
# only the composition root reaches the adapter.
SMTP_HOME = Path("core") / "process" / "adapters" / "smtp"
SMTP_CONFIG = SMTP_HOME / "config.py"
SMTP_STDLIB = frozenset(sys.stdlib_module_names)
SMTP_ALLOWED_PROJECT = "agentic.core.process.application.ports"
SMTP_OWN = "agentic.core.process.adapters.smtp"
NOTIFY_LITERAL = "AGENTIC_NOTIFY_"


def _within(name: str, module: str) -> bool:
    """`name` is `module` or something inside it, on a dot boundary."""
    return name == module or name.startswith(module + ".")


def _smtp_foreign_imports(package: Path) -> list[str]:
    """What the SMTP adapter imports that is neither standard library nor `application.ports`,
    nor one of its own modules."""
    found: set[str] = set()
    for path in sorted((package / SMTP_HOME).glob("*.py")):
        for name in imports.imports_of(path, package.parent):
            top = name.split(".")[0]
            own = _within(name, SMTP_OWN)
            # The ports module or what it exports; no package above it, no sibling by prefix.
            ports = _within(name, SMTP_ALLOWED_PROJECT)
            if top in SMTP_STDLIB or own or ports:
                continue
            found.add(f"{path.name}: {name}")
    return sorted(found)


def _imports_smtp_adapter(package: Path) -> list[str]:
    adapter = "agentic.core.process.adapters.smtp"
    return sorted(
        str(p.relative_to(package))
        for p in package.rglob("*.py")
        if (package / SMTP_HOME) not in p.parents
        and p != package / "composition.py"
        and any(
            n == adapter or n.startswith(adapter + ".")
            for n in imports.imports_of(p, package.parent)
        )
    )


def _imports_smtplib_outside_the_adapter(package: Path) -> list[str]:
    return sorted(
        str(p.relative_to(package))
        for p in package.rglob("*.py")
        if (package / SMTP_HOME) not in p.parents
        and any(n.split(".")[0] == "smtplib" for n in imports.imports_of(p, package.parent))
    )


def _names_the_notify_literal_outside_config(package: Path) -> list[str]:
    return sorted(
        str(p.relative_to(package))
        for p in package.rglob("*.py")
        if p != package / SMTP_CONFIG and NOTIFY_LITERAL in p.read_text(encoding="utf-8")
    )


def _smtp_package(root: Path) -> Path:
    package = root / "agentic"
    (package / SMTP_HOME).mkdir(parents=True)
    return package


def test_the_smtp_adapter_imports_only_the_standard_library_and_the_ports():
    assert _smtp_foreign_imports(PACKAGE) == []
    assert imports.imports_of(PACKAGE / SMTP_HOME / "notifier.py", PACKAGE.parent) >= {
        "smtplib",
        SMTP_ALLOWED_PROJECT,
    }


def test_the_smtp_import_guard_rejects_a_foreign_import(tmp_path):
    package = _smtp_package(tmp_path)
    (package / SMTP_HOME / "notifier.py").write_text(
        "import smtplib\nimport requests\nfrom agentic.core.process.domain import notify\n"
        "from agentic.core.process.application.ports import Mail\n"
        "from agentic.core.process.application.ports_x import Other\n"
        "import agentic.core.process.application\n"
        "import agentic.core.process.adapters.smtp_x\n"
    )
    assert _smtp_foreign_imports(package) == [
        "notifier.py: agentic.core.process.adapters.smtp_x",
        "notifier.py: agentic.core.process.application",
        "notifier.py: agentic.core.process.application.ports_x",
        "notifier.py: agentic.core.process.application.ports_x.Other",
        "notifier.py: agentic.core.process.domain",
        "notifier.py: agentic.core.process.domain.notify",
        "notifier.py: requests",
    ]


def test_only_the_composition_root_imports_the_smtp_adapter():
    assert _imports_smtp_adapter(PACKAGE) == []
    assert any(
        n.startswith("agentic.core.process.adapters.smtp")
        for n in imports.imports_of(PACKAGE / "composition.py", PACKAGE.parent)
    )


def test_the_smtp_adapter_guard_rejects_any_other_importer(tmp_path):
    package = _smtp_package(tmp_path)
    (package / "composition.py").write_text("from agentic.core.process.adapters import smtp\n")
    (package / "cli.py").write_text(
        "from .core.process.adapters.smtp.notifier import SmtpNotifier\n"
    )
    (package / "core" / "process" / "application").mkdir(parents=True)
    (package / "core" / "process" / "application" / "x.py").write_text(
        "import agentic.core.process.adapters.smtp.config\n"
    )
    assert _imports_smtp_adapter(package) == ["cli.py", "core/process/application/x.py"]


def test_only_the_smtp_adapter_imports_smtplib():
    assert _imports_smtplib_outside_the_adapter(PACKAGE) == []


def test_the_smtplib_guard_rejects_a_module_outside_the_adapter(tmp_path):
    package = _smtp_package(tmp_path)
    (package / SMTP_HOME / "notifier.py").write_text("import smtplib\n")
    (package / "composition.py").write_text("from smtplib import SMTP\n")
    (package / "other.py").write_text("import smtplib.x\n")
    assert _imports_smtplib_outside_the_adapter(package) == ["composition.py", "other.py"]


def test_the_notify_variables_are_named_only_in_the_smtp_config():
    assert _names_the_notify_literal_outside_config(PACKAGE) == []
    assert NOTIFY_LITERAL in (PACKAGE / SMTP_CONFIG).read_text(encoding="utf-8")


def test_the_notify_literal_guard_rejects_any_other_file(tmp_path):
    package = _smtp_package(tmp_path)
    (package / SMTP_CONFIG).write_text('X = "AGENTIC_NOTIFY_EMAIL_TO"\n')
    (package / SMTP_HOME / "notifier.py").write_text('Y = "AGENTIC_NOTIFY_SMTP_HOST"\n')
    (package / "composition.py").write_text('os.environ["AGENTIC_NOTIFY_EVENTS"]\n')
    assert _names_the_notify_literal_outside_config(package) == [
        "composition.py",
        "core/process/adapters/smtp/notifier.py",
    ]


# GH-1347, ADR-0118: the conflict-lane mark is written and read only through `conflict_lane.py`.
LANE_MARK_HOME = Path("core") / "process" / "domain" / "conflict_lane.py"
LANE_MARK_KEY = "conflict_lane"
LANE_MARK_ACCESSORS = frozenset({"get", "pop", "setdefault"})


def _is_lane_mark(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and node.value == LANE_MARK_KEY


def conflict_lane_key_uses(source: str) -> list[int]:
    """The lines of `source` that use the str constant "conflict_lane" as an entry key: a key of
    a dict literal, the slice of a subscript, or the first positional argument of `.get`, `.pop`
    or `.setdefault`. It does not catch `in` membership, a keyword argument or a computed key, and
    `tests/` is outside the scan on purpose, because fixtures build raw documents. A comparison
    operand, `Literal[...]`, `choices=` and a `return` value are the `Turn` value, never flagged."""
    found: set[int] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Dict):
            found.update(key.lineno for key in node.keys if key is not None and _is_lane_mark(key))
        elif isinstance(node, ast.Subscript) and _is_lane_mark(node.slice):
            found.add(node.slice.lineno)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in LANE_MARK_ACCESSORS
            and node.args
            and _is_lane_mark(node.args[0])
        ):
            found.add(node.args[0].lineno)
    return sorted(found)


def _lane_mark_leaks(package: Path) -> list[str]:
    return [
        f"{path.relative_to(package).as_posix()}:{line}"
        for path in sorted(package.rglob("*.py"))
        if path != package / LANE_MARK_HOME
        for line in conflict_lane_key_uses(path.read_text(encoding="utf-8"))
    ]


def test_the_conflict_lane_mark_is_never_an_entry_key_outside_its_module():
    assert _lane_mark_leaks(PACKAGE) == []


@pytest.mark.parametrize(
    "source",
    [
        'd["conflict_lane"]',
        '{"conflict_lane": True}',
        'x.get("conflict_lane")',
        'x.pop("conflict_lane", None)',
        'x.setdefault("conflict_lane", False)',
    ],
)
def test_the_lane_mark_detector_flags_each_key_form(source):
    assert conflict_lane_key_uses(source) == [1]


@pytest.mark.parametrize(
    "source",
    [
        'x == "conflict_lane"',
        'Literal["head", "conflict_lane"]',
        'p.add_argument("--turn", choices=("head", "conflict_lane"))',
        'def f():\n    return "conflict_lane"',
        'x.get("other")',
    ],
)
def test_the_lane_mark_detector_lets_the_turn_value_through(source):
    assert conflict_lane_key_uses(source) == []


def test_the_lane_mark_scan_rejects_a_module_that_writes_it_and_spares_the_home(tmp_path):
    package = tmp_path / "agentic"
    home = package / LANE_MARK_HOME
    home.parent.mkdir(parents=True)
    home.write_text('KEY = {"conflict_lane": True}\n')
    (home.parent / "bad.py").write_text('x = 1\nentry["conflict_lane"] = True\n')
    (home.parent / "fine.py").write_text('turn = "conflict_lane"\n')
    assert _lane_mark_leaks(package) == ["core/process/domain/bad.py:2"]


FINDING_TEXT = ("claim", "location", "evidence")
_MEASURE = "agentic/core/measurement/domain"
_APP = "agentic/core/process/application"
_DOM = "agentic/core/process/domain"
_DOC = "private: the local task document"
_PUBLIC = "public: through the renderer"
# (repo-relative path, dotted function) of every function that reads a finding's `claim`,
# `location` or `evidence`, with where that text ends. A security detail stays in the local task
# document, so a new reader says whether its text can leave. The walk cannot see a whole-row
# dump, a key held in a variable, unpacking, text a caller relays, or a function that calls a
# renderer and publishes a claim on another line.
FINDING_READERS: dict[tuple[str, str], str] = {
    (f"{_MEASURE}/findings_report.py", "_key"): "private: the scorecard's lookup key",
    (f"{_MEASURE}/shadow_report.py", "_bucket"): "private: a lookup key; only counts leave",
    (f"{_MEASURE}/shadow_report.py", "_single_review"): "private: a lookup key; only counts leave",
    (f"{_APP}/copy.py", "_turn"): "private: the input of the copy review's turn",
    (f"{_APP}/develop.py", "develop"): "private: the names of the checks to open a full run of",
    (f"{_APP}/landing_fix.py", "_blocking_reason"): _PUBLIC,
    (f"{_APP}/landing_fix.py", "_followup_body"): _PUBLIC,
    (f"{_APP}/landing_fix.py", "_reason_line"): _PUBLIC,
    (f"{_APP}/landing_fix.py", "escalate_ledger"): _PUBLIC,
    (f"{_APP}/merge.py", "_accepted_without_a_fix"): _PUBLIC,
    # QA Performance's own `Row` and output, not finding rows yet.
    (f"{_APP}/qa_performance.py", "_return"): _PUBLIC,
    (
        f"{_APP}/qa_performance.py",
        "_role_blocking",
    ): "private: claims `_return` joins; limit_reached and combined_return render them publicly",
    (
        f"{_APP}/qa_performance.py",
        "_with_facts",
    ): "private: not a finding row, the system's measured facts, which an escalation also shows",
    (
        f"{_APP}/reflect.py",
        "_finding_facts",
    ): "private: the reflector's input, which facts() leaves empty with a security row",
    (f"{_APP}/review.py", "_return_decision.open_rows"): "private: keys to compare two passes",
    (f"{_DOM}/ci.py", "_quoted"): "private: whether a run link is already quoted",
    (f"{_DOM}/copy.py", "_open_copy_rows"): "private: keys of the open copy rows",
    (f"{_DOM}/copy.py", "_real_key"): "private: a key that drops a repeated copy finding",
    (f"{_DOM}/copy.py", "copy_records"): f"{_DOC}, its findings table",
    (f"{_DOM}/copy.py", "current_texts"): "private: the input of the copy review's turn",
    (f"{_DOM}/owner_decision.py", "_without_full_checks_rows"): "private: a filter by location",
    (f"{_DOM}/plan_settlement.py", "_earlier_open"): f"{_DOC}, `plan_settled`",
    (f"{_DOM}/plan_settlement.py", "ledger_only"): "private: a boolean",
    (f"{_DOM}/plan_settlement.py", "pending"): f"{_DOC}, `plan_settled`",
    (f"{_DOM}/plan_view.py", "critique_input"): "private: the input of the plan's one revision",
    (f"{_DOM}/restart.py", "_repeated"): f"{_DOC}, the Restart section of a new attempt",
    (f"{_DOM}/restart.py", "_rows"): f"{_DOC}, the Restart section of a new attempt",
    (
        f"{_DOM}/restart.py",
        "finding_key",
    ): "private: a comparison key; return_repeated renders it before it is public",
    (f"{_DOM}/rules.py", "_approved_versions"): "private: keys of the fold",
    (f"{_DOM}/rules.py", "_plan_settled_versions"): "private: keys of the fold",
    (f"{_DOM}/rules.py", "_record"): f"{_DOC}, its findings records",
    (f"{_DOM}/rules.py", "findings_markdown"): f"{_DOC} and the roles' prompts",
    (f"{_DOM}/rules.py", "findings_rows"): "private: keys of the fold",
    (f"{_DOM}/rules.py", "findings_rows.closed"): "private: keys of the fold",
    (f"{_DOM}/rules.py", "findings_rows.discarded"): "private: keys of the fold",
    (f"{_DOM}/rules.py", "full_checks_settles"): "private: a boolean",
    (f"{_DOM}/rules.py", "lower_landing_blocks"): f"{_DOC}, the review's section",
    (f"{_DOM}/rules.py", "lower_unbacked_blocks"): f"{_DOC}, the review's section",
    (f"{_DOM}/rules.py", "qa_settles"): "private: a boolean",
    (f"{_DOM}/rules.py", "settled_on_approval"): f"{_DOC}, `approval_settled`",
    (f"{_DOM}/rules.py", "system_blocking"): f"{_DOC}, the review's section",
    (
        f"{_DOM}/rules.py",
        "verdict_reason",
    ): "private: the unit's reason in the local document; public only through limit_reached",
    (f"{_DOM}/task.py", "timeout_rows"): "private: a key that dedups the timeout rows",
}


def _scoped_nodes(tree: ast.AST) -> list[tuple[str, ast.AST]]:
    """Every node with the dotted name of the class and function around it ("" at module level)."""
    found: list[tuple[str, ast.AST]] = []

    def walk(node: ast.AST, scope: tuple[str, ...]) -> None:
        found.append((".".join(scope), node))
        inner = (
            (*scope, node.name)
            if isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
            else scope
        )
        for child in ast.iter_child_nodes(node):
            walk(child, inner)

    walk(tree, ())
    return found


def _is_text_name(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value in FINDING_TEXT


def _reads_finding_text(node: ast.AST, methods: set[int]) -> bool:
    """`x["claim"]`, `x.get("claim")` or `x.claim`; `methods` holds the ids of the nodes that
    are called, so `store.claim()` is not a read."""
    if isinstance(node, ast.Subscript):
        return isinstance(node.ctx, ast.Load) and _is_text_name(node.slice)
    if isinstance(node, ast.Call):
        return _called_name(node) == "get" and bool(node.args) and _is_text_name(node.args[0])
    return (
        isinstance(node, ast.Attribute)
        and isinstance(node.ctx, ast.Load)
        and node.attr in FINDING_TEXT
        and id(node) not in methods
    )


def _finding_readers(root: Path) -> set[tuple[str, str]]:
    """The (module, dotted function) pairs under `root` that read a finding's text."""
    found: set[tuple[str, str]] = set()
    for path in _python_files(root):
        relative = f"{root.name}/{path.relative_to(root).as_posix()}"
        nodes = _scoped_nodes(ast.parse(path.read_text(encoding="utf-8")))
        methods = {id(node.func) for _, node in nodes if isinstance(node, ast.Call)}
        found |= {(relative, scope) for scope, node in nodes if _reads_finding_text(node, methods)}
    return found


UNLISTED_FIX = (
    "add it to FINDING_READERS as `private: <where the text ends>`, or render the text with"
    " security_surface.public_text before it leaves and list it as `public: through the renderer`"
)


VALUE_FIX = "start the value with `private: ` or `public: `"
STALE_READER_FIX = "delete that entry from FINDING_READERS"
RENDERER_FIX = (
    "call security_surface.public_text, security_reason or limit_reached in that same function,"
    " or list it as `private: <where the text ends>` if nothing public reads it"
)
RENDERERS = ("public_text", "security_reason", "limit_reached")
EMPTY_ROWS_HOME = ("agentic/core/process/domain/rules.py", "full_checks_return")
EMPTY_ROWS_FIX = (
    "pass `rows=` the task's raw finding records; only full_checks_return, whose reason code"
    " builds, passes an empty one"
)
STALE_EMPTY_ROWS_FIX = "move EMPTY_ROWS_HOME to where that call is now, or delete this check"


def _calls(root: Path) -> list[tuple[str, str, ast.Call]]:
    return [
        (f"{root.name}/{path.relative_to(root).as_posix()}", scope, node)
        for path in _python_files(root)
        for scope, node in _enclosing_calls(ast.parse(path.read_text(encoding="utf-8")))
    ]


def _reader_problems(root: Path, allowed: dict[tuple[str, str], str]) -> list[str]:
    """One remediation line per unlisted reader of `root` and per bad entry of `allowed`."""
    readers = _finding_readers(root)
    renders = {(m, s) for m, s, node in _calls(root) if _called_name(node) in RENDERERS}
    problems = [
        remediation(f"{module} {scope} reads a finding's text and is not listed", UNLISTED_FIX)
        for module, scope in sorted(readers - set(allowed))
    ]
    for (module, scope), value in sorted(allowed.items()):
        entry, where = (module, scope), f"{module} {scope}"
        if entry not in readers:
            gone = f"{where} is listed but reads no finding's text"
            problems.append(remediation(gone, STALE_READER_FIX))
        elif not value.startswith(("private: ", "public: ")):
            problems.append(remediation(f"{where} has the value {value!r}", VALUE_FIX))
        elif value.startswith("public: ") and entry not in renders:
            bare = f"{where} is public and calls no renderer"
            problems.append(remediation(bare, RENDERER_FIX))
    return problems


def _empty_rows_problems(root: Path) -> list[str]:
    """`full_checks_return` is the one caller of `limit_reached` that passes a literal empty
    `rows`: an empty one anywhere else lets a reviewer's text out."""
    empty = {
        (module, scope)
        for module, scope, node in _calls(root)
        if _called_name(node) == "limit_reached"
        for kw in node.keywords
        if kw.arg == "rows" and isinstance(kw.value, ast.List | ast.Tuple) and not kw.value.elts
    }
    problems = [
        remediation(f"{module} {scope} passes an empty rows to limit_reached", EMPTY_ROWS_FIX)
        for module, scope in sorted(empty - {EMPTY_ROWS_HOME})
    ]
    if EMPTY_ROWS_HOME not in empty:
        gone = f"{' '.join(EMPTY_ROWS_HOME)} no longer passes an empty rows"
        problems.append(remediation(gone, STALE_EMPTY_ROWS_FIX))
    return problems


def _reader_tree(tmp_path: Path, source: str) -> Path:
    root = tmp_path / "agentic"
    root.mkdir(exist_ok=True)
    (root / "mod.py").write_text(source)
    return root


def test_an_unlisted_reader_fails_for_each_read_form_and_inside_a_nested_function(tmp_path):
    root = _reader_tree(
        tmp_path,
        "def a(row):\n    return row['claim']\n"
        "def b(row):\n    return f\"{row.get('location')}\"\n"
        "class C:\n    def c(self, rows):\n        return [r.evidence.strip() for r in rows]\n"
        "def d():\n    def e(row):\n        return lambda: row['claim']\n",
    )
    problems = _reader_problems(root, {})
    assert [p.split(". Fix: ")[0] for p in problems] == [
        f"agentic/mod.py {scope} reads a finding's text and is not listed"
        for scope in ("C.c", "a", "b", "d.e")
    ]
    assert all(UNLISTED_FIX in p for p in problems)


def test_a_method_call_a_store_and_a_dictionary_key_are_not_reads(tmp_path):
    root = _reader_tree(
        tmp_path,
        "def a(store, tool, row):\n    store.claim(1)\n    tool.evidence()\n"
        "    row['claim'] = 1\n    row.location = 2\n    return {'claim': 1}\n",
    )
    assert _reader_problems(root, {}) == []


def test_a_stale_entry_fails(tmp_path):
    root = _reader_tree(tmp_path, "def a(row):\n    return row\n")
    assert _reader_problems(root, {("agentic/mod.py", "a"): "private: nowhere"}) == [
        remediation("agentic/mod.py a is listed but reads no finding's text", STALE_READER_FIX)
    ]


def test_a_value_that_is_neither_private_nor_public_fails(tmp_path):
    root = _reader_tree(tmp_path, "def a(row):\n    return row['claim']\n")
    for value in ("goes to the log", "private:the log", "public"):
        assert _reader_problems(root, {("agentic/mod.py", "a"): value}) == [
            remediation(f"agentic/mod.py a has the value {value!r}", VALUE_FIX)
        ]


def test_a_public_entry_fails_unless_that_same_function_calls_a_renderer(tmp_path):
    entry = {("agentic/mod.py", "a"): "public: through the renderer"}
    root = _reader_tree(
        tmp_path,
        "def a(row):\n    def inner():\n        return public_text(row, 'x')\n"
        "    return row['claim']\n",
    )
    assert _reader_problems(root, entry) == [
        remediation("agentic/mod.py a is public and calls no renderer", RENDERER_FIX)
    ]
    for call in (
        "security_surface.public_text(row, 'x')",
        "security_reason([row])",
        "limit_reached(pair, 1, 'x', rows=[row])",
    ):
        _reader_tree(tmp_path, f"def a(row):\n    return {call} or row['claim']\n")
        assert _reader_problems(root, entry) == []


def test_only_full_checks_return_may_pass_an_empty_rows_to_limit_reached(tmp_path):
    root = tmp_path / "agentic"
    home = root / "core/process/domain/rules.py"
    home.parent.mkdir(parents=True)
    home.write_text("def full_checks_return():\n    limit_reached(p, 1, r, rows=())\n")
    assert _empty_rows_problems(root) == []
    (root / "other.py").write_text(
        "def a():\n    rules.limit_reached(p, 1, r, rows=[])\n"
        "def b(found):\n    limit_reached(p, 1, r, rows=found)\n"
    )
    assert _empty_rows_problems(root) == [
        remediation("agentic/other.py a passes an empty rows to limit_reached", EMPTY_ROWS_FIX)
    ]
    home.write_text("")
    (root / "other.py").write_text("")
    gone = "agentic/core/process/domain/rules.py full_checks_return no longer passes an empty rows"
    assert _empty_rows_problems(root) == [remediation(gone, STALE_EMPTY_ROWS_FIX)]


def test_every_reader_of_a_finding_s_text_is_listed_with_where_it_ends():
    offenders = _reader_problems(PACKAGE, FINDING_READERS)
    assert offenders == [], "\n".join(offenders)


def test_no_function_but_full_checks_return_hands_limit_reached_an_empty_rows():
    offenders = _empty_rows_problems(PACKAGE)
    assert offenders == [], "\n".join(offenders)


# GH-1623: a run's priority has one owner, so nothing else renices or creates a unit.
PRIORITY_HOME = Path("core") / "process" / "adapters" / "shell" / "cpu_placement.py"
PRIORITY_CALLS = {"nice", "setpriority"}
PRIORITY_FIX = "change priority only through the CpuPlacement port, in its adapter"


def _changes_priority_or_creates_units(source: str) -> bool:
    """Whether `source` reaches `os.nice` or `os.setpriority`, however `os` was imported, or
    names the call that starts a unit."""
    if "StartTransientUnit" in source:
        return True
    nodes = list(ast.walk(ast.parse(source)))
    os_names = {
        alias.asname or "os"
        for node in nodes
        if isinstance(node, ast.Import)
        for alias in node.names
        # `import os.path` binds `os` too, unless it is renamed.
        if alias.name == "os" or (alias.asname is None and alias.name.startswith("os."))
    }
    return any(
        (
            isinstance(node, ast.Attribute)
            and node.attr in PRIORITY_CALLS
            and isinstance(node.value, ast.Name)
            and node.value.id in os_names
        )
        or (
            isinstance(node, ast.ImportFrom)
            and node.module == "os"
            and any(alias.name in PRIORITY_CALLS for alias in node.names)
        )
        for node in nodes
    )


def _priority_offenders(package: Path) -> list[str]:
    return sorted(
        str(p.relative_to(package))
        for p in package.rglob("*.py")
        if p != package / PRIORITY_HOME
        and _changes_priority_or_creates_units(p.read_text(encoding="utf-8"))
    )


def priority_message(offenders: list[str]) -> str:
    return "\n".join(
        remediation(f"{name} changes CPU priority or creates a systemd unit", PRIORITY_FIX)
        for name in offenders
    )


def test_only_the_placement_adapter_changes_priority_or_creates_units():
    offenders = _priority_offenders(PACKAGE)
    assert offenders == [], priority_message(offenders)


def test_the_priority_guard_rejects_any_other_module_that_changes_it(tmp_path):
    home = tmp_path / PRIORITY_HOME
    home.parent.mkdir(parents=True)
    for path, source in (
        (home, "import os\nos.setpriority(os.PRIO_PROCESS, 1, 10)\nUNIT = 'StartTransientUnit'\n"),
        (tmp_path / "nicer.py", "import os\nos.nice(10)\n"),
        (tmp_path / "setter.py", "import os as system\nlower = system.setpriority\n"),
        (tmp_path / "imported.py", "from os import nice\n"),
        (tmp_path / "submodule.py", "import os.path\nos.nice(10)\n"),
        (tmp_path / "unit.py", "ARGV = ['busctl', 'call', 'StartTransientUnit']\n"),
        (tmp_path / "fine.py", "import os\nos.getpriority(os.PRIO_PROCESS, 0)\nnice = 10\n"),
    ):
        path.write_text(source)
    offenders = _priority_offenders(tmp_path)
    assert offenders == ["imported.py", "nicer.py", "setter.py", "submodule.py", "unit.py"]
    assert PRIORITY_FIX in priority_message(offenders)


SETTING = "max_concurrent_runs"
SETTING_READERS = {
    ("agentic/core/process/application/effective_limit.py", "effective_limit"): (
        "permanent: the setting is the last fallback of the effective run limit"
    ),
    ("agentic/core/measurement/application/eval_commands.py", "_held_by_slot"): (
        "temporary, #1641: the evaluation launcher does not obey the effective run limit yet"
    ),
}
SETTING_FIX = (
    "ask effective_limit (process application) for the run limit, which reads the setting as its"
    " last fallback"
)
SETTING_STALE_FIX = "delete that entry from SETTING_READERS: nothing in it reads the setting now"


def _reads_setting(node: ast.AST) -> bool:
    """An attribute load of `.max_concurrent_runs`, or a `getattr` with that literal."""
    if isinstance(node, ast.Attribute):
        return node.attr == SETTING and isinstance(node.ctx, ast.Load)
    return (
        isinstance(node, ast.Call)
        and _called_name(node) == "getattr"
        and any(isinstance(a, ast.Constant) and a.value == SETTING for a in node.args[1:2])
    )


def _setting_reads(root: Path, allowed: dict[tuple[str, str], str]) -> list[str]:
    """The reads of the concurrency setting under `root` outside the `allowed` (file, function)
    pairs, and the entries that no longer enclose a read (a stale entry is a violation)."""
    problems: list[str] = []
    used: set[tuple[str, str]] = set()
    for path in _python_files(root):
        relative = f"{root.name}/{path.relative_to(root).as_posix()}"
        for scope, node in _enclosed_nodes(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.expr) and _reads_setting(node)):
                continue
            entry = (relative, scope.split(".")[0])
            if entry in allowed:
                used.add(entry)
            else:
                problems.append(f"{relative}:{node.lineno}")
    problems += [f"stale allow-list entry {entry}" for entry in sorted(set(allowed) - used)]
    return problems


def setting_message(offenders: list[str]) -> str:
    return "\n".join(
        remediation(f"{problem} (an entry that is no longer needed)", SETTING_STALE_FIX)
        if problem.startswith("stale allow-list entry")
        else remediation(f"{problem} reads the concurrency setting", SETTING_FIX)
        for problem in offenders
    )


def test_only_the_effective_limit_reads_the_concurrency_setting():
    offenders = _setting_reads(PACKAGE, SETTING_READERS)
    assert offenders == [], setting_message(offenders)


def test_the_setting_guard_rejects_an_attribute_read_a_getattr_and_a_stale_entry(tmp_path):
    root = tmp_path / "agentic"
    evals = root / "core/measurement/application"
    evals.mkdir(parents=True)
    (root / "attribute.py").write_text(
        "def cap(cfg):\n    return cfg.max_concurrent_runs\n"
        "def write(cfg):\n    cfg.max_concurrent_runs = 2\n"
    )
    (root / "named.py").write_text("CAP = getattr(cfg, 'max_concurrent_runs', 1)\n")
    (evals / "eval_commands.py").write_text(
        "def _held_by_slot(cfg):\n    return cfg.max_concurrent_runs\n"
        "def _launch(cfg):\n    return cfg.max_concurrent_runs\n"
    )
    stale = ("agentic/gone.py", "nobody")
    offenders = _setting_reads(root, SETTING_READERS | {stale: "no longer reads"})
    assert offenders == [
        "agentic/attribute.py:2",
        "agentic/core/measurement/application/eval_commands.py:4",
        "agentic/named.py:1",
        "stale allow-list entry ('agentic/core/process/application/effective_limit.py',"
        " 'effective_limit')",
        f"stale allow-list entry {stale}",
    ]
    message = setting_message(offenders)
    assert SETTING_FIX in message
    assert SETTING_STALE_FIX in message
