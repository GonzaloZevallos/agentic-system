"""The stack a product's base commit declares, in a real repository."""

import subprocess
from pathlib import Path

import pytest

from agentic.core.knowledge.adapters.git import GitStack
from agentic.core.knowledge.domain import stack
from agentic.core.process.application.ports import RiskArea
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


def test_a_stack_declaration_that_is_not_yaml_raises_value_error_never_a_yaml_error(product):
    broken = commit_stack(product, "stacking: [unclosed\n")
    with pytest.raises(ValueError, match="not valid YAML"):
        GitStack(product).stacking(broken)
