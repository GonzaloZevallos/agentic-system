"""The stack a product's base commit declares, in a real repository."""

import inspect
import subprocess
import threading
from collections.abc import Collection, Iterable, Mapping
from pathlib import Path

import pytest
import yaml

from agentic.core.knowledge.adapters.git import GitStack
from agentic.core.knowledge.domain import stack
from agentic.core.knowledge.domain.internal_declaration import InvalidInternalPaths
from agentic.core.process.application.ports import InternalPaths, RiskArea
from agentic.core.process.domain.design import Design, PrototypeListing
from agentic.core.process.domain.docs import Docs


def git(*args, cwd: Path) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


@pytest.fixture
def product(tmp_path):
    git("init", "-q", "-b", "master", cwd=tmp_path)
    (tmp_path / "README.md").write_text("v0\n")
    git("add", "-A", cwd=tmp_path)
    git("commit", "-q", "-m", "v0", cwd=tmp_path)
    return tmp_path


def commit_stack(product: Path, text: str) -> str:
    target = product / ".agentic/stack.yaml"
    target.parent.mkdir(exist_ok=True)
    target.write_text(text)
    git("add", "-A", cwd=product)
    git("commit", "-q", "-m", "stack", cwd=product)
    return git("rev-parse", "--short", "HEAD", cwd=product)


def test_without_the_file_at_the_base_there_is_no_stack_and_no_default(product):
    base = git("rev-parse", "--short", "HEAD", cwd=product)
    commit_stack(product, "checks:\n  tests: uv run pytest\n")  # after the base: not this task's
    with pytest.raises(stack.NotDeclared, match="declares no stack"):
        GitStack(product).checks(base)


def test_the_setup_is_read_from_the_same_commit(product):
    base = commit_stack(product, "setup:\n  deps: uv sync\nchecks:\n  tests: pytest\n")
    assert GitStack(product).setup(base) == {"deps": "uv sync"}


def test_a_product_that_declares_no_setup_prepares_nothing(product):
    base = commit_stack(product, "checks:\n  tests: pytest\n")
    assert GitStack(product).setup(base) == {}


def test_a_revision_that_is_no_commit_is_told_apart_from_a_missing_file(product):
    with pytest.raises(ValueError, match="no commit"):
        GitStack(product).checks("nope")


def test_the_base_commit_decides_not_the_working_tree(product):
    base = commit_stack(product, "checks:\n  tests: uv run pytest\n  lint: ruff check .\n")
    (product / ".agentic/stack.yaml").write_text("tests: echo green\n")
    assert GitStack(product).checks(base) == {"tests": "uv run pytest", "lint": "ruff check ."}


def test_a_broken_file_at_the_base_is_an_error(product):
    base = commit_stack(product, "- pytest\n")
    with pytest.raises(ValueError, match="stack.yaml: expected"):
        GitStack(product).checks(base)


def test_forbidden_is_read_from_the_base_commit(product):
    declared = (
        "checks:\n  tests: pytest\nforbidden:\n"
        "  - pattern: 'SUPPRESS'\n    extensions: ['.src']\n    reason: 'do not'\n"
    )
    base = commit_stack(product, declared)
    (rule,) = GitStack(product).forbidden(base)
    assert rule.reason == "do not"
    assert rule.extensions == frozenset({".src"})


def test_a_product_that_declares_no_forbidden_rule_forbids_nothing(product):
    base = commit_stack(product, "checks:\n  tests: pytest\n")
    assert GitStack(product).forbidden(base) == ()


def test_the_name_is_read_at_head_and_not_at_the_tasks_base(product):
    """The name says who the repository is, not what held at a commit: a task older than
    the key would otherwise resume with no name at all (issue #47)."""
    base = commit_stack(product, "checks:\n  tests: pytest\n")
    commit_stack(product, "product: gym-saas\nchecks:\n  tests: pytest\n")
    assert GitStack(product).product() == "gym-saas"
    with pytest.raises(ValueError, match="expected `product`"):
        GitStack(product).product(base)


def test_parallel_checks_is_read_from_the_base_commit(product):
    base = commit_stack(product, "checks:\n  tests: pytest\nparallel_checks: true\n")
    commit_stack(product, "checks:\n  tests: pytest\n")  # a later commit drops it: not the base's
    assert GitStack(product).parallel_checks(base) is True
    assert GitStack(product).parallel_checks("HEAD") is False


def test_a_product_that_declares_no_parallel_checks_runs_them_serially(product):
    base = commit_stack(product, "checks:\n  tests: pytest\n")
    assert GitStack(product).parallel_checks(base) is False


def test_a_parallel_checks_that_is_not_a_bool_at_the_base_is_an_error(product):
    base = commit_stack(product, 'checks:\n  tests: pytest\nparallel_checks: "true"\n')
    with pytest.raises(ValueError, match="expected `parallel_checks`"):
        GitStack(product).parallel_checks(base)


def test_the_affected_keys_are_read_from_the_base_commit(product):
    base = commit_stack(
        product,
        "checks:\n  tests: pytest\n"
        "affected_checks:\n  tests: pytest --since {base}\n"
        "affected_fallback:\n  - uv.lock\n",
    )
    commit_stack(product, "checks:\n  tests: pytest\n")
    assert GitStack(product).affected_checks(base) == {"tests": "pytest --since {base}"}
    assert GitStack(product).affected_fallback(base) == ("uv.lock",)
    assert GitStack(product).affected_checks("HEAD") == {}
    assert GitStack(product).affected_fallback("HEAD") == ()


def test_a_product_that_declares_no_affected_keys_reads_them_empty(product):
    base = commit_stack(product, "checks:\n  tests: pytest\n")
    assert GitStack(product).affected_checks(base) == {}
    assert GitStack(product).affected_fallback(base) == ()


def test_a_broken_affected_checks_at_the_base_is_an_error_naming_key_and_source(product):
    base = commit_stack(
        product, "checks:\n  tests: pytest\naffected_checks:\n  tests: pytest --lf\n"
    )
    with pytest.raises(
        ValueError, match=rf"{base}:.agentic/stack.yaml.*'tests'.*affected_checks.*base"
    ):
        GitStack(product).affected_checks(base)


def test_a_broken_affected_fallback_at_the_base_is_an_error_naming_key_and_source(product):
    base = commit_stack(product, "checks:\n  tests: pytest\naffected_fallback: uv.lock\n")
    with pytest.raises(ValueError, match=r"expected `affected_fallback`"):
        GitStack(product).affected_fallback(base)


def test_delivery_checks_are_read_from_the_base_commit(product):
    base = commit_stack(
        product, "checks:\n  tests: pytest\n  lint: ruff\ndelivery_checks: [lint]\n"
    )
    commit_stack(product, "checks:\n  tests: pytest\n  lint: ruff\n")
    assert GitStack(product).delivery_checks(base) == ("lint",)
    assert GitStack(product).delivery_checks("HEAD") == ()


def test_a_broken_delivery_checks_at_the_base_is_an_error_naming_key_and_source(product):
    base = commit_stack(product, "checks:\n  tests: pytest\ndelivery_checks: [e2e]\n")
    with pytest.raises(
        ValueError, match=rf"{base}:.agentic/stack.yaml.*'e2e'.*delivery_checks.*`checks`"
    ):
        GitStack(product).delivery_checks(base)


def test_full_on_ci_is_read_from_the_commit_asked(product):
    declared = (
        'checks:\n  tests: pytest\naffected_checks:\n  tests: "pytest --base {base}"\nci: [ci-ok]\n'
    )
    base = commit_stack(product, declared + "full_on_ci: [tests]\n")
    commit_stack(product, declared)
    assert GitStack(product).full_on_ci(base) == ("tests",)
    assert GitStack(product).full_on_ci("HEAD") == ()


def test_merge_inert_is_read_from_the_revision_asked(product):
    with_key = commit_stack(
        product,
        'checks:\n  tests: pytest\nmerge_inert:\n  - " .agentic/tasks/*.md "\n  - notes/**/*.txt\n',
    )
    without = commit_stack(product, "checks:\n  tests: pytest\n")
    assert GitStack(product).merge_inert(with_key) == (".agentic/tasks/*.md", "notes/**/*.txt")
    assert GitStack(product).merge_inert(without) == ()


@pytest.mark.parametrize(
    "value",
    ["'*'", "'**'", "'*.md'", "/etc/passwd", "../outside/x", "'a/../b'"],
)
def test_a_merge_inert_glob_the_domain_refuses_is_an_error_with_the_reason(product, value):
    base = commit_stack(product, f"checks:\n  tests: pytest\nmerge_inert:\n  - {value}\n")
    with pytest.raises(ValueError, match=r"stack.yaml: .*`merge_inert`"):
        GitStack(product).merge_inert(base)


@pytest.mark.parametrize(
    "value",
    ["[]", "docs/x.md", "[3]", "['']", "{a: b}"],
    ids=["empty", "string", "int-entry", "blank-entry", "map"],
)
def test_a_merge_inert_that_is_not_a_non_empty_list_of_globs_is_an_error(product, value):
    base = commit_stack(product, f"checks:\n  tests: pytest\nmerge_inert: {value}\n")
    with pytest.raises(ValueError, match=r"`merge_inert`"):
        GitStack(product).merge_inert(base)


def test_merge_inert_at_a_revision_that_cannot_be_read_is_empty_and_never_raises(product):
    good = commit_stack(product, "checks:\n  tests: pytest\nmerge_inert: [notes/*.txt]\n")
    unparsable = commit_stack(product, "checks: [unclosed\nmerge_inert: [a/*.txt\n")
    not_a_mapping = commit_stack(product, "- merge_inert\n")
    typo = commit_stack(product, "checks:\n  tests: pytest\nmerge_inret: [notes/*.txt]\n")
    stack = GitStack(product)
    assert stack.merge_inert(good) == ("notes/*.txt",)
    assert stack.merge_inert(unparsable) == ()
    assert stack.merge_inert(not_a_mapping) == ()
    assert stack.merge_inert(typo) == ()
    assert stack.merge_inert("0" * 40) == ()  # a sha this repository never fetched
    assert stack.merge_inert("no-such-ref") == ()


def test_merge_inert_does_not_fall_back_to_another_revisions_list(product):
    commit_stack(product, "checks:\n  tests: pytest\nmerge_inert: [notes/*.txt]\n")
    git("rm", "-q", ".agentic/stack.yaml", cwd=product)
    git("commit", "-q", "-m", "drop the stack", cwd=product)
    assert GitStack(product).merge_inert("HEAD") == ()


PERF = (
    "checks:\n  tests: pytest\n"
    "performance:\n  list:\n    seed: ./seed.sh\n    measure: ./measure.sh\n"
    "    volume: 500\n    volume_unit: rows\n"
    "    limits:\n      list_ms: {limit: 200, unit: ms}\n"
)


def test_performance_is_read_from_the_revision_asked_and_is_empty_where_absent(product):
    with_key = commit_stack(product, PERF)
    commit_stack(product, "checks:\n  tests: pytest\n")
    found = GitStack(product).performance(with_key)
    assert list(found) == ["list"]
    assert found["list"].volume == 500
    assert found["list"].limits["list_ms"].limit == 200
    assert GitStack(product).performance("HEAD") == {}


def test_a_malformed_performance_key_at_the_revision_raises(product):
    base = commit_stack(product, PERF.replace("measure: ./measure.sh", "measure: curl x"))
    with pytest.raises(ValueError, match="curl"):
        GitStack(product).performance(base)
    assert GitStack(product).checks(base) == {"tests": "pytest"}


def test_a_product_without_docs_declares_none_and_its_checks_are_unchanged(product):
    base = commit_stack(product, "checks:\n  tests: pytest\n")
    assert GitStack(product).docs(base) is None
    assert GitStack(product).checks(base) == {"tests": "pytest"}


def test_a_declared_docs_block_is_read_at_the_base_and_adds_the_check(product):
    block = "docs:\n  generate: sh gen.sh\n  paths: [docs/architecture/generated/**]\n"
    base = commit_stack(product, f"checks:\n  tests: pytest\n{block}")
    commit_stack(product, "checks:\n  tests: pytest\n")  # after the base: not this task's
    found = GitStack(product).docs(base)
    assert found == Docs("sh gen.sh", ("docs/architecture/generated/**",))
    assert list(GitStack(product).checks(base)) == ["tests", "docs"]
    assert GitStack(product).docs("HEAD") is None


def test_an_unsafe_docs_path_fails_when_the_stack_is_read(product):
    base = commit_stack(
        product, "checks:\n  tests: pytest\ndocs:\n  generate: x\n  paths: [docs/]\n"
    )
    with pytest.raises(ValueError, match="overlaps `docs/adr`"):
        GitStack(product).docs(base)


def test_generated_is_read_from_the_revision_asked(product):
    with_key = commit_stack(product, "checks:\n  tests: pytest\ngenerated:\n  - web/gen/**\n")
    without = commit_stack(product, "checks:\n  tests: pytest\n")
    assert GitStack(product).generated(with_key) == ("web/gen/**",)
    assert GitStack(product).generated(without) == ()


def test_a_match_all_generated_glob_at_the_base_is_an_error_naming_the_key(product):
    base = commit_stack(product, "checks:\n  tests: pytest\ngenerated:\n  - '**'\n")
    with pytest.raises(ValueError, match=r"stack.yaml: .*`generated`"):
        GitStack(product).generated(base)


def test_risk_areas_come_back_as_the_process_type_from_the_revision_asked(product):
    with_key = commit_stack(
        product,
        "checks:\n  tests: pytest\nrisk_areas:\n"
        "  - id: billing\n    description: Invoices\n    paths: [app/billing/**]\n"
        "  - id: search\n    description: The index\n",
    )
    without = commit_stack(product, "checks:\n  tests: pytest\n")

    found = GitStack(product).risk_areas(with_key)

    assert found == (
        RiskArea("billing", "Invoices", ("app/billing/**",)),
        RiskArea("search", "The index", ()),
    )
    assert all(type(area) is RiskArea for area in found)
    assert GitStack(product).risk_areas(without) == ()


def test_an_invalid_risk_area_is_an_error_naming_the_key(product):
    base = commit_stack(
        product,
        "checks:\n  tests: pytest\nrisk_areas:\n  - id: data-migration\n    description: x\n",
    )
    with pytest.raises(ValueError, match=r"stack.yaml: .*`risk_areas`"):
        GitStack(product).risk_areas(base)


def test_security_paths_are_read_from_the_revision_asked(product):
    with_key = commit_stack(
        product, "checks:\n  tests: pytest\nsecurity_paths:\n  secrets: [ops/vault/*]\n"
    )
    without = commit_stack(product, "checks:\n  tests: pytest\n")

    assert GitStack(product).security_paths(with_key) == {"secrets": ("ops/vault/*",)}
    assert GitStack(product).security_paths(without) == {}


def test_adr_naming_is_read_from_the_revision_asked(product):
    dated = commit_stack(product, "checks:\n  tests: pytest\nadr_naming: dated\n")
    absent = commit_stack(product, "checks:\n  tests: pytest\n")
    assert GitStack(product).adr_naming(dated) == "dated"
    assert GitStack(product).adr_naming(absent) == "numbered"


def test_a_revision_whose_stack_cannot_be_read_names_its_adrs_by_number(product):
    nothing = git("rev-parse", "--short", "HEAD", cwd=product)  # before any stack file
    commit_stack(product, "checks: [unclosed\n")
    broken_yaml = git("rev-parse", "--short", "HEAD", cwd=product)
    typo = commit_stack(product, "checks:\n  tests: pytest\nadr_namin: dated\n")
    reader = GitStack(product)
    assert reader.adr_naming(nothing) == "numbered"
    assert reader.adr_naming(broken_yaml) == "numbered"
    assert reader.adr_naming(typo) == "numbered"
    assert reader.adr_naming("0" * 40) == "numbered"


def test_an_adr_naming_value_the_domain_refuses_is_an_error_with_the_source(product):
    base = commit_stack(product, "checks:\n  tests: pytest\nadr_naming: dates\n")
    with pytest.raises(ValueError, match=r"stack.yaml: expected `adr_naming`"):
        GitStack(product).adr_naming(base)


def _prototype(product: Path) -> str:
    (product / "docs/pantallas/sub").mkdir(parents=True)
    (product / "docs/pantallas/B.html").write_text("b")
    (product / "docs/pantallas/sub/A.html").write_text("a")
    git("add", "-A", cwd=product)
    git("commit", "-q", "-m", "prototype", cwd=product)
    return git("rev-parse", "--short", "HEAD", cwd=product)


def _design(prototype: str = "docs/pantallas") -> Design:
    return Design(prototype=prototype, entry="B.html", sample_app=None, compare=None)


def test_the_prototype_is_listed_at_the_revision_not_at_the_working_tree(product):
    base = _prototype(product)
    (product / "docs/pantallas/New.html").write_text("n")
    listing = GitStack(product).prototype_files(base, _design())
    assert listing == PrototypeListing(
        ("docs/pantallas/B.html", "docs/pantallas/sub/A.html"), "listed"
    )


def test_a_prototype_over_the_cap_is_over_cap_and_lists_nothing(product, monkeypatch):
    base = _prototype(product)
    monkeypatch.setattr("agentic.core.knowledge.adapters.git.stack.PROTOTYPE_FILES_MAX", 1)
    assert GitStack(product).prototype_files(base, _design()) == PrototypeListing((), "over_cap")


def test_a_revision_git_cannot_read_is_unreadable_and_never_raises(product):
    listing = GitStack(product).prototype_files("nope", _design())
    assert listing == PrototypeListing((), "unreadable")
    assert GitStack(product / "missing").prototype_files("HEAD", _design()) == listing


def test_the_whole_repo_as_prototype_is_not_listed_and_calls_no_git(product):
    stack = GitStack(product / "missing")  # a git call here would give `unreadable`
    for prototype in (".", "./", "docs/.."):
        assert stack.prototype_files("HEAD", _design(prototype)) == PrototypeListing(
            (), "whole_repo"
        )


def test_stacking_is_read_at_the_given_revision_and_defaults_to_off(product):
    off = commit_stack(product, "checks:\n  tests: pytest\n")
    on = commit_stack(product, "checks:\n  tests: pytest\nstacking: true\n")
    assert GitStack(product).stacking(off) is False
    assert GitStack(product).stacking(on) is True
    assert GitStack(product).stacking(off) is False  # the revision decides, not HEAD


def test_footprint_keys_default_to_none_and_on_when_the_revision_lacks_them(product):
    bare = commit_stack(product, "checks:\n  tests: pytest\n")
    git = GitStack(product)
    assert git.hotspots(bare) == ()
    assert git.footprint_ignore(bare) == ()
    assert git.footprint_admission(bare) is True


def test_footprint_keys_are_read_at_the_given_revision(product):
    declared = commit_stack(
        product,
        "checks:\n  tests: pytest\n"
        "hotspots:\n  - ' src/*.py '\n"
        "footprint_ignore:\n  - 'notes/**'\n  - CONTEXT-MAP.md\n"
        "footprint_admission: false\n",
    )
    bare = commit_stack(product, "checks:\n  tests: pytest\n")
    git = GitStack(product)
    assert git.hotspots(declared) == ("src/*.py",)
    assert git.footprint_ignore(declared) == ("notes/**", "CONTEXT-MAP.md")
    assert git.footprint_admission(declared) is False
    assert git.footprint_ignore(bare) == ()  # the revision decides, not HEAD


def test_a_broken_footprint_key_at_a_revision_raises_value_error(product):
    broken = commit_stack(
        product,
        "checks:\n  tests: pytest\nhotspots: ['**']\nfootprint_ignore: []\n"
        "footprint_admission: 'no'\n",
    )
    git = GitStack(product)
    with pytest.raises(ValueError, match="matches_all"):
        git.hotspots(broken)
    with pytest.raises(ValueError, match="declared empty"):
        git.footprint_ignore(broken)
    with pytest.raises(ValueError, match="true or false"):
        git.footprint_admission(broken)


def test_merge_disjoint_is_read_at_the_given_revision_and_defaults_to_off(product):
    off = commit_stack(product, "checks:\n  tests: pytest\n")
    on = commit_stack(product, "checks:\n  tests: pytest\nmerge_disjoint: true\n")
    bad = commit_stack(product, "checks:\n  tests: pytest\nmerge_disjoint: 'true'\n")
    assert GitStack(product).merge_disjoint(off) is False
    assert GitStack(product).merge_disjoint(on) is True
    assert GitStack(product).merge_disjoint(off) is False  # the revision decides, not HEAD
    with pytest.raises(ValueError, match="expected `merge_disjoint`"):
        GitStack(product).merge_disjoint(bad)


def test_internal_paths_come_back_as_the_process_type_from_the_revision_asked(product):
    without = commit_stack(product, "checks:\n  tests: pytest\n")
    with_key = commit_stack(
        product,
        "checks:\n  tests: pytest\ninternal_paths:\n"
        "  tests: [tests/**]\n  other: [notes/**, tools/*.py]\n",
    )
    assert GitStack(product).internal_paths(with_key) == InternalPaths(
        ("tests/**",), ("notes/**", "tools/*.py")
    )
    assert GitStack(product).internal_paths(without) == InternalPaths((), ())


@pytest.mark.parametrize("beside", ["", "zz_future_key: 1\n"])
def test_a_bad_internal_paths_glob_is_an_error_even_beside_an_unknown_key(product, beside):
    base = commit_stack(
        product, f"checks:\n  tests: pytest\ninternal_paths:\n  other: ['**/x']\n{beside}"
    )
    with pytest.raises(InvalidInternalPaths) as raised:
        GitStack(product).internal_paths(base)
    assert (raised.value.key, raised.value.reason) == ("internal_paths.other", "wildcard_root")


def test_internal_paths_of_a_stack_that_is_not_a_mapping_are_empty(product):
    base = commit_stack(product, "- internal_paths\n")
    assert GitStack(product).internal_paths(base) == InternalPaths((), ())


def test_merge_batch_is_read_at_the_given_revision_and_defaults_to_off(product):
    off = commit_stack(product, "checks:\n  tests: pytest\n")
    on = commit_stack(product, "checks:\n  tests: pytest\nmerge_batch: true\n")
    bad = commit_stack(product, "checks:\n  tests: pytest\nmerge_batch: 'true'\n")
    assert GitStack(product).merge_batch(off) is False
    assert GitStack(product).merge_batch(on) is True
    assert GitStack(product).merge_batch(off) is False  # the revision decides, not HEAD
    with pytest.raises(ValueError, match="expected `merge_batch`"):
        GitStack(product).merge_batch(bad)


def test_a_stack_declaration_that_is_not_yaml_raises_value_error_never_a_yaml_error(product):
    broken = commit_stack(product, "stacking: [unclosed\n")
    with pytest.raises(ValueError, match="not valid YAML"):
        GitStack(product).stacking(broken)


# --- A stack from a newer system: unknown top-level keys are dropped here, not in the domain ---

BASE = "checks:\n  tests: pytest\n"
FUTURE = "zz_future_key: 1\n"


class Warned:
    """A `warn` that records what it was told."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def __call__(self, line: str) -> None:
        self.lines.append(line)


def test_a_stack_with_a_key_from_a_newer_system_loads_and_the_known_part_is_read(product):
    base = commit_stack(product, BASE + FUTURE + "setup:\n  deps: uv sync\n")
    reader = GitStack(product)
    assert reader.checks(base) == {"tests": "pytest"}
    assert reader.setup(base) == {"deps": "uv sync"}


def test_the_warning_is_the_one_line_naming_the_keys_sorted(product):
    base = commit_stack(product, BASE + "zz_b: 1\nzz_a: 2\n")
    warned = Warned()
    GitStack(product, warn=warned).checks(base)
    assert warned.lines == [
        f"agentic: stack: {base}:.agentic/stack.yaml: ignoring unknown key(s) zz_a, zz_b"
    ]


def test_without_a_warn_the_reader_prints_nothing(product, capsys):
    base = commit_stack(product, BASE + FUTURE)
    GitStack(product).checks(base)
    assert capsys.readouterr() == ("", "")


def test_a_stack_without_unknown_keys_never_warns(product):
    base = commit_stack(product, BASE)
    warned = Warned()
    GitStack(product, warn=warned).checks(base)
    assert warned.lines == []


def test_warn_fires_once_across_three_calls_on_a_revision_and_once_more_for_another(product):
    first = commit_stack(product, BASE + FUTURE)
    second = commit_stack(product, BASE + FUTURE + "zz_other: 2\n")
    warned = Warned()
    reader = GitStack(product, warn=warned)
    reader.checks(first)
    reader.setup(first)
    reader.stacking(first)
    assert len(warned.lines) == 1
    reader.checks(second)
    reader.checks(second)
    assert len(warned.lines) == 2


def test_the_same_names_at_another_revision_warn_again(product):
    first = commit_stack(product, BASE + FUTURE)
    second = commit_stack(product, BASE + FUTURE + "setup:\n  deps: uv sync\n")
    warned = Warned()
    reader = GitStack(product, warn=warned)
    reader.checks(first)
    reader.checks(second)
    assert len(warned.lines) == 2


def test_the_memory_of_warnings_is_bounded_and_forgets_the_oldest_first(product):
    base = commit_stack(product, BASE + FUTURE)
    warned = Warned()
    reader = GitStack(product, warn=warned)
    spellings = [f"tag{number}" for number in range(260)]  # 260 revisions, one commit
    updates = "".join(f"create refs/tags/{name} {base}\n" for name in spellings)
    subprocess.run(
        ["git", "update-ref", "--stdin"], cwd=product, input=updates, text=True, check=True
    )
    for spelling in spellings:
        reader.hotspots(spelling)
    assert len(warned.lines) == 260
    assert len(reader._warned) <= 256
    reader.hotspots(spellings[-1])  # remembered
    assert len(warned.lines) == 260
    reader.hotspots(spellings[0])  # forgotten: the oldest went first
    assert len(warned.lines) == 261


def test_two_threads_reading_the_same_revision_at_once_warn_once(product):
    base = commit_stack(product, BASE + FUTURE)
    warned = Warned()
    reader = GitStack(product, warn=warned)
    barrier = threading.Barrier(2)
    results: list[object] = []

    def read() -> None:
        barrier.wait()
        results.append(reader.checks(base))

    threads = [threading.Thread(target=read) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results == [{"tests": "pytest"}] * 2
    assert len(warned.lines) == 1


def test_a_warn_that_raises_changes_no_result(product):
    base = commit_stack(product, BASE + FUTURE + "stacking: true\nmerge_inert: [notes/*.txt]\n")

    def broken(line: str) -> None:
        raise BrokenPipeError("stderr is closed")

    reader = GitStack(product, warn=broken)
    expected = GitStack(product)
    assert reader.checks(base) == expected.checks(base) == {"tests": "pytest"}
    assert reader.stacking(base) is expected.stacking(base) is False
    assert reader.merge_inert(base) == expected.merge_inert(base) == ()


def test_names_that_are_not_plain_are_counted_and_never_printed(product):
    too_long = "a" * 42
    declared = (
        BASE
        + "zz_ok: 1\n"
        + '"Upper": 1\n'
        + '"with space": 1\n'
        + '"esc\\u001b[31m": 1\n'
        + '"line\\nbreak": 1\n'
        + f"{too_long}: 1\n"
        + "7: 1\n"
    )
    base = commit_stack(product, declared)
    warned = Warned()
    GitStack(product, warn=warned).checks(base)
    (line,) = warned.lines
    assert line.endswith("ignoring unknown key(s) zz_ok, +6 unprintable")
    assert "\x1b" not in line and "\n" not in line and too_long not in line


def test_every_name_unprintable_is_only_counted(product):
    base = commit_stack(product, BASE + '"Upper": 1\n')
    warned = Warned()
    GitStack(product, warn=warned).checks(base)
    assert warned.lines[0].endswith("ignoring unknown key(s) +1 unprintable")


# The gates, with the declaration that turns each on and what it reads without it.
GATES = [
    ("merge_inert", "merge_inert: [notes/*.txt]\n", ("notes/*.txt",), ()),
    ("adr_naming", "adr_naming: dated\n", "dated", "numbered"),
    ("merge_disjoint", "merge_disjoint: true\n", True, False),
    ("merge_batch", "merge_batch: true\n", True, False),
    ("stacking", "stacking: true\n", True, False),
    ("footprint_admission", "footprint_admission: false\n", False, True),
    (
        "internal_paths",
        "internal_paths:\n  tests: [tests/**]\n",
        InternalPaths(("tests/**",), ()),
        InternalPaths((), ()),
    ),
]


@pytest.mark.parametrize(("gate", "declaration", "declared", "closed"), GATES)
def test_a_gate_reads_its_value_without_an_unknown_key_and_its_closed_default_with_one(
    product, gate, declaration, declared, closed
):
    plain = commit_stack(product, BASE + declaration)
    future = commit_stack(product, BASE + declaration + FUTURE)
    reader = GitStack(product)
    assert getattr(reader, gate)(plain) == declared
    assert getattr(reader, gate)(future) == closed


@pytest.mark.parametrize(
    ("gate", "broken"),
    [
        ("merge_inert", "merge_inert: []\n"),
        ("adr_naming", "adr_naming: dates\n"),
        ("merge_disjoint", "merge_disjoint: 'true'\n"),
        ("merge_batch", "merge_batch: 'true'\n"),
        ("stacking", "stacking: 'true'\n"),
        ("footprint_admission", "footprint_admission: 'no'\n"),
        ("internal_paths", "internal_paths:\n  tests: ['*']\n"),
    ],
)
def test_a_broken_known_value_still_raises_beside_an_unknown_key(product, gate, broken):
    base = commit_stack(product, BASE + broken + FUTURE)
    with pytest.raises(ValueError, match=gate):
        getattr(GitStack(product), gate)(base)


@pytest.mark.parametrize(("gate", "closed"), [("merge_inert", ()), ("adr_naming", "numbered")])
def test_a_stack_of_only_unknown_keys_reads_the_closed_default(product, gate, closed):
    base = commit_stack(product, FUTURE)
    assert getattr(GitStack(product), gate)(base) == closed


def test_keys_inside_a_section_stay_strict_beside_an_unknown_top_level_key(product):
    base = commit_stack(
        product,
        BASE + FUTURE + "ci: [check]\nci_dispatch:\n  workflow: a.yml\n  sha_input: sha\n  zz: 1\n",
    )
    with pytest.raises(ValueError, match="unknown key"):
        GitStack(product).ci_dispatch(base)


def _unreadable_revisions(product: Path) -> dict[str, str]:
    nothing = git("rev-parse", "--short", "HEAD", cwd=product)  # before any stack file
    commit_stack(product, "checks: [unclosed\n")
    broken_yaml = git("rev-parse", "--short", "HEAD", cwd=product)
    return {"missing_commit": "0" * 40, "missing_file": nothing, "broken_yaml": broken_yaml}


@pytest.mark.parametrize("failure", ["missing_commit", "missing_file", "broken_yaml"])
def test_each_way_a_stack_cannot_be_read_is_a_stack_unreadable(product, failure):
    revision = _unreadable_revisions(product)[failure]
    with pytest.raises(stack.StackUnreadable) as raised:
        GitStack(product).checks(revision)
    assert isinstance(raised.value, stack.NotDeclared) is (failure == "missing_file")
    assert "fatal" not in str(raised.value)


def test_broken_yaml_is_chained_and_its_text_is_not_in_the_message(product):
    revision = _unreadable_revisions(product)["broken_yaml"]
    with pytest.raises(stack.StackUnreadable) as raised:
        GitStack(product).checks(revision)
    assert isinstance(raised.value.__cause__, yaml.YAMLError)
    assert str(raised.value) == f"{revision}:.agentic/stack.yaml: not valid YAML"


@pytest.mark.parametrize("failure", ["missing_commit", "missing_file", "broken_yaml"])
@pytest.mark.parametrize(
    ("gate", "when_unreadable"),
    [
        ("merge_inert", ()),
        ("adr_naming", "numbered"),
        ("merge_disjoint", stack.StackUnreadable),
        ("merge_batch", stack.StackUnreadable),
        ("stacking", stack.StackUnreadable),
        ("footprint_admission", stack.StackUnreadable),
        ("internal_paths", InternalPaths((), ())),
    ],
)
def test_the_gates_over_the_three_failures(product, failure, gate, when_unreadable):
    revision = _unreadable_revisions(product)[failure]
    reader = GitStack(product)
    if when_unreadable is stack.StackUnreadable:
        with pytest.raises(stack.StackUnreadable):
            getattr(reader, gate)(revision)
    else:
        assert getattr(reader, gate)(revision) == when_unreadable


# --- Which accessors fail closed ---

FAILS_CLOSED = frozenset(
    {
        "merge_inert",
        "adr_naming",
        "merge_disjoint",
        "merge_batch",
        "stacking",
        "footprint_admission",
        "internal_paths",
    }
)
READS_KNOWN = {
    "checks": "an obligation: its only stricter reading is refusing the whole stack",
    "setup": "an obligation: it prepares a checkout, and a missing step fails the checks",
    "witness": "an obligation: it names where the measured code lives",
    "parallel_checks": "a speed-up the gate verifies itself: a wrong guess fails a check",
    "affected_checks": "an obligation: it narrows a check the full tier still runs",
    "affected_fallback": "an obligation: it widens a check back to the full form",
    "delivery_checks": "an obligation: it picks the fast tier, the full tier runs the rest",
    "forbidden": "an obligation: a suppression a Developer may not add",
    "design": "an obligation: what a design task is compared with",
    "ci": "an obligation: the check-runs a merge waits for",
    "performance": "read only by `agentic perf`, never by a gate",
    "rerun_checks": "a form of a check that the full run on the integrated head covers",
    "ci_covers": "re-checked at merge: the covering CI job must be green",
    "ci_dispatch": "only picks which workflow judges a head",
    "full_on_ci": "only names checks whose full form CI, which it requires, runs on the head",
    "api_break_line": "an obligation: the line a pull request body must carry",
    "check_budgets": "an obligation: a time bound compared on the full run",
    "risk_areas": "an obligation: more areas of risk for the PjM to classify",
    "security_paths": "an obligation: it only adds areas to a security review",
    "generated": "excludes paths from a size budget, never from a check",
    "verifications": "an obligation: a long run a Developer must complete",
    "check_timeouts": "qualifies an obligation: the wall a check may take",
    "not_ready_exit": "qualifies an obligation: which exit code says the environment was not ready",
    "hotspots": "only groups paths for the footprint comparison",
    "footprint_ignore": "only orders launches: paths that never enter a footprint",
    "product": "the name that labels a run; HEAD decides and a wrong one fails loudly",
    "docs": "an obligation: the check that regenerates what the product owns",
    "prototype_files": "no key of its own: lists files at a revision",
    "docs_pathspecs": "no key of its own: spells the owned paths as pathspecs",
}
KEYLESS = frozenset({"prototype_files", "docs_pathspecs"})
# The accessor that reads each key the stack may declare: one each, so a key nobody reads is seen.
READER_OF = {name: name for name in stack.KEYS}


def classification_violations(
    keys: Iterable[str],
    methods: Iterable[str],
    fails_closed: Collection[str],
    reads_known: Mapping[str, str],
    reader_of: Mapping[str, str],
) -> list[str]:
    """Everything wrong with how the accessors are classified, as sentences; empty when sound."""
    problems: list[str] = []
    public = set(methods)
    for name in sorted(public):
        in_both = name in fails_closed and name in reads_known
        if in_both or (name not in fails_closed and name not in reads_known):
            problems.append(f"{name} must be in exactly one of FAILS_CLOSED or READS_KNOWN")
    for name in sorted((set(fails_closed) | set(reads_known)) - public):
        problems.append(f"{name} is classified but is not a public GitStack method")
    for name, reason in reads_known.items():
        if not reason.strip() or "\n" in reason.strip():
            problems.append(f"{name} needs a non-empty one-line reason")
    for name in sorted(set(keys) - set(reader_of)):
        problems.append(f"the key {name} has no accessor in READER_OF")
    for name in sorted(set(reader_of) - set(keys)):
        problems.append(f"READER_OF names {name}, which is not a key the stack may declare")
    for name, accessor in sorted(reader_of.items()):
        if accessor not in public:
            problems.append(f"the key {name} is read by {accessor}, which is not a public method")
    return problems


def public_methods() -> list[str]:
    return [name for name, _ in inspect.getmembers(GitStack, inspect.isfunction) if name[0] != "_"]


def test_every_accessor_and_every_key_is_classified():
    """FAILS_CLOSED is an accessor whose value is a permission (skip, rename, stack, trust or
    admit) that nothing re-checks before it lands, so a misread value would silently widen
    what the system allows: while the stack declares a key this system does not know, it reads
    its closed default. Obligations (checks, ci, delivery_checks and their qualifiers) are
    READS_KNOWN, because their only stricter reading is refusing the whole stack, which is the
    failure this classification exists to avoid. A key added to the stack's keys must, in the
    same diff, put the accessor that reads it in one of the two sets, with its reason."""
    problems = classification_violations(
        stack.KEYS, public_methods(), FAILS_CLOSED, READS_KNOWN, READER_OF
    )
    assert problems == []
    assert KEYLESS <= READS_KNOWN.keys()
    for name in ("ci_covers", "ci_dispatch", "check_timeouts"):
        assert name in READS_KNOWN and name not in FAILS_CLOSED


def test_the_classification_check_rejects_what_is_unclassified():
    problems = classification_violations(
        (*stack.KEYS, "zz_new_key"),
        [*public_methods(), "zz_new"],
        FAILS_CLOSED,
        {**READS_KNOWN, "stacking": "also here", "checks": "two\nlines", "ghost": "no method"},
        {**READER_OF, "zz_gone": "checks"},
    )
    assert problems == [
        "stacking must be in exactly one of FAILS_CLOSED or READS_KNOWN",
        "zz_new must be in exactly one of FAILS_CLOSED or READS_KNOWN",
        "ghost is classified but is not a public GitStack method",
        "checks needs a non-empty one-line reason",
        "the key zz_new_key has no accessor in READER_OF",
        "READER_OF names zz_gone, which is not a key the stack may declare",
    ]


def test_the_classification_check_rejects_a_new_key_whose_accessor_does_not_exist():
    """The case the identity map exists for: a key added to the stack with no accessor of that
    name on `GitStack` is read by nobody."""
    problems = classification_violations(
        (*stack.KEYS, "zz_new_key"),
        public_methods(),
        FAILS_CLOSED,
        READS_KNOWN,
        {**READER_OF, "zz_new_key": "zz_new_key"},
    )
    assert problems == ["the key zz_new_key is read by zz_new_key, which is not a public method"]


# --- This repository's own stack ---


def test_this_repositorys_stack_at_head_declares_no_key_the_system_does_not_know():
    """Read with `git show HEAD:`, never the working tree. In this product the tolerance is
    off the table: a typo here must fail CI, not become a warning."""
    root = Path(git("rev-parse", "--show-toplevel", cwd=Path(__file__).parent))
    text = git("show", f"HEAD:{stack.OVERLAY}", cwd=root)
    known, unknown = stack.split_declared(yaml.safe_load(text), "HEAD")
    assert unknown == ()
    assert stack._declared(known, "HEAD") == known
