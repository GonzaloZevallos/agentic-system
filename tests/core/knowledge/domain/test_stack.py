import operator
import re

import pytest
import yaml

from agentic.core.knowledge.domain import stack
from agentic.core.process.domain.design import (
    Capture,
    Design,
    Visual,
    VisualScreen,
    VisualSize,
)
from agentic.core.process.domain.docs import Docs
from agentic.core.process.domain.presubmit import FAILED_IDS_TOKEN
from agentic.core.process.domain.security_surface import SECURITY_AREAS
from agentic.core.process.domain.suppressions import Forbidden


def test_checks_keep_each_command_by_name_in_order():
    declared = {"tests": "uv run --no-project pytest", "lint": "ruff check ."}
    assert list(stack.checks({"checks": declared}, "x").items()) == list(declared.items())


def test_setup_keeps_each_command_by_name_in_order():
    declared = {"venv": "uv venv", "deps": "uv pip install -e '.[dev]'"}
    assert list(stack.setup({"setup": declared, "checks": {"t": "pytest"}}, "x").items()) == list(
        declared.items()
    )


def test_a_product_that_declares_no_setup_prepares_nothing():
    assert stack.setup({"checks": {"tests": "pytest"}}, "x") == {}


@pytest.mark.parametrize(
    "data",
    [
        None,
        {},
        ["pytest"],
        {"checks": None},
        {"checks": {}},
        {"checks": {"tests": ""}},
        {"checks": {"tests": 3}},
        {"checks": {"tests": ["pytest"]}},
    ],
)
def test_anything_but_names_and_commands_is_an_error(data):
    with pytest.raises(ValueError, match="stack.yaml: expected"):
        stack.checks(data, "stack.yaml")


@pytest.mark.parametrize(
    "data",
    [
        {"checks": {"tests": "pytest"}, "setup": None},
        {"checks": {"tests": "pytest"}, "setup": {}},
        {"checks": {"tests": "pytest"}, "setup": "uv venv"},
        {"checks": {"tests": "pytest"}, "setup": {"venv": ""}},
        {"checks": {"tests": "pytest"}, "setup": {"venv": ["uv venv"]}},
    ],
)
def test_a_setup_that_is_there_but_says_nothing_is_an_error(data):
    # Absent is a product that prepares nothing; present and empty is a half-written file.
    with pytest.raises(ValueError, match="stack.yaml: expected"):
        stack.setup(data, "stack.yaml")


def test_a_key_the_file_does_not_know_is_a_typo_not_an_extension():
    # Without this, `check:` or `setpu:` would run with the default and say nothing.
    with pytest.raises(ValueError, match="unknown key"):
        stack.checks({"checks": {"tests": "pytest"}, "setpu": {"venv": "uv venv"}}, "stack.yaml")


def test_the_unknown_key_is_caught_reading_the_setup_too():
    with pytest.raises(ValueError, match="unknown key"):
        stack.setup({"checks": {"tests": "pytest"}, "chekcs": {"t": "x"}}, "stack.yaml")


def test_the_product_says_the_name_every_run_of_it_is_labelled_with():
    assert stack.product({"product": "gym-saas", "checks": {"tests": "pytest"}}, "x") == "gym-saas"


@pytest.mark.parametrize(
    "name", [None, "", "  ", "Gym SaaS", "gym_saas", "-gym", "gym--saas", ["gym"]]
)
def test_a_name_that_is_not_a_slug_is_an_error(name):
    """The name is a Prometheus label value and a dashboard variable: one product with
    two spellings is two products in every panel (issue #47)."""
    declared = {"checks": {"tests": "pytest"}}
    if name is not None:
        declared["product"] = name
    with pytest.raises(ValueError, match="expected `product`"):
        stack.product(declared, "stack.yaml")


def test_the_name_is_trimmed_the_way_a_yaml_line_leaves_it():
    assert stack.product({"product": " gym-saas \n", "checks": {"t": "x"}}, "x") == "gym-saas"


def test_a_product_with_no_name_is_told_what_the_key_is_for():
    with pytest.raises(ValueError, match="never add up"):
        stack.product({"checks": {"tests": "pytest"}}, "stack.yaml")


def test_the_template_is_a_file_a_product_can_copy_as_it_is():
    data = yaml.safe_load(stack.TEMPLATE.read_text())
    assert stack.checks(data, stack.TEMPLATE) == {"tests": "pytest"}
    assert stack.setup(data, stack.TEMPLATE) == {}
    # A placeholder, and a valid one: the human renames it, and a copy that is not
    # renamed still runs rather than dying on a key it was never told about.
    assert stack.product(data, stack.TEMPLATE) == "my-product"


def test_a_product_that_declares_no_stack_is_told_what_to_write():
    error = stack.not_declared("abc123:.agentic/stack.yaml")
    assert isinstance(error, ValueError)
    # The template travels in the message: the human has nothing else to copy from.
    assert "checks:" in str(error) and str(stack.OVERLAY) in str(error)


def test_a_product_that_declares_no_forbidden_rules_forbids_nothing():
    # Absent, like `setup`: a product that genuinely forbids nothing is legitimate.
    declared = {"checks": {"tests": "pytest"}}
    assert stack.forbidden(declared, "x") == ()


def test_forbidden_builds_a_record_per_rule_in_file_order():
    declared = {
        "checks": {"tests": "pytest"},
        "forbidden": [
            {"pattern": r"SUPPRESS\b", "extensions": [".src"], "reason": "first"},
            {"pattern": r"SKIP\b", "extensions": [".src", ".alt"], "reason": "second"},
        ],
    }
    rules = stack.forbidden(declared, "x")
    assert [r.reason for r in rules] == ["first", "second"]
    assert isinstance(rules[0], Forbidden)
    assert rules[0].pattern.search("a SUPPRESS b")
    assert rules[1].extensions == frozenset({".src", ".alt"})


@pytest.mark.parametrize(
    "declared",
    [
        {"checks": {"tests": "pytest"}, "forbidden": None},
        {"checks": {"tests": "pytest"}, "forbidden": {}},
        {"checks": {"tests": "pytest"}, "forbidden": []},
        {
            "checks": {"tests": "pytest"},
            "forbidden": [{"pattern": "x", "extensions": [], "reason": "x"}],
        },
        {
            "checks": {"tests": "pytest"},
            "forbidden": [{"pattern": "x", "extensions": [""], "reason": "x"}],
        },
        {
            "checks": {"tests": "pytest"},
            "forbidden": [{"pattern": "x", "extensions": [".src"], "reason": ""}],
        },
        {
            "checks": {"tests": "pytest"},
            "forbidden": [{"pattern": "", "extensions": [".src"], "reason": "x"}],
        },
        {"checks": {"tests": "pytest"}, "forbidden": [{"extensions": [".src"], "reason": "x"}]},
        {"checks": {"tests": "pytest"}, "forbidden": ["not a mapping"]},
    ],
)
def test_a_broken_forbidden_declaration_raises_at_load(declared):
    with pytest.raises(ValueError, match="stack.yaml: expected"):
        stack.forbidden(declared, "stack.yaml")


def test_a_pattern_that_does_not_compile_raises_at_load():
    declared = {
        "checks": {"tests": "pytest"},
        "forbidden": [{"pattern": "(", "extensions": [".src"], "reason": "x"}],
    }
    with pytest.raises(ValueError, match="does not compile"):
        stack.forbidden(declared, "stack.yaml")


def test_the_template_declares_no_forbidden_rule_either():
    data = yaml.safe_load(stack.TEMPLATE.read_text())
    assert stack.forbidden(data, stack.TEMPLATE) == ()


# -- the optional `design` block (ADR-0040) -------------------------------------------


def test_a_product_that_declares_no_design_block_has_none():
    # Absent is legitimate, the same shape `witness`'s absence has: not every product
    # has handed the human a prototype yet.
    declared = {"checks": {"tests": "pytest"}}
    assert stack.design(declared, "x") is None


def test_the_minimal_valid_block_is_prototype_and_entry_alone():
    declared = {
        "checks": {"tests": "pytest"},
        "design": {"prototype": "docs/product/design-system/pantallas", "entry": "Home"},
    }
    found = stack.design(declared, "x")
    assert found == Design(
        prototype="docs/product/design-system/pantallas",
        entry="Home",
        sample_app=None,
        compare=None,
    )


def test_a_full_block_carries_both_commands():
    declared = {
        "checks": {"tests": "pytest"},
        "design": {
            "prototype": "pantallas",
            "entry": "Home",
            "sample_app": "npm run dev",
            "compare": "npm run compare",
        },
    }
    found = stack.design(declared, "x")
    assert found is not None
    assert found.sample_app == "npm run dev"
    assert found.compare == "npm run compare"


@pytest.mark.parametrize(
    "design",
    [
        ["pantallas", "Home"],  # a list, not a mapping
        {},  # present but empty is a half-written file, `setup`'s own shape
        {"prototype": "", "entry": "Home"},  # blank prototype
        {"prototype": "pantallas"},  # missing entry
        {"prototype": "pantallas", "entry": ""},  # blank entry
        {"prototype": "pantallas", "entry": "Home", "sample_app": 3},  # not a string
        {"prototype": "pantallas", "entry": "Home", "compare": "  "},  # blank command
        {"prototype": "pantallas", "entry": "Home", "screens": "x"},  # unknown sub-key
    ],
)
def test_a_broken_design_declaration_raises_at_load(design):
    declared = {"checks": {"tests": "pytest"}, "design": design}
    with pytest.raises(ValueError, match="stack.yaml: expected|unknown"):
        stack.design(declared, "stack.yaml")


def _with_captures(captures):
    return {
        "checks": {"tests": "pytest"},
        "design": {"prototype": "pantallas", "entry": "Home", "captures": captures},
    }


def test_the_blocks_without_captures_load_with_none():
    declared = {"design": {"prototype": "pantallas", "entry": "Home"}}
    found = stack.design(declared, "x")
    assert found is not None
    assert found.captures == ()


def test_captures_load_with_and_without_paths():
    declared = _with_captures(
        [
            {"image": "docs/shots/./home.png", "screen": "Home"},
            {"image": "docs/shots/list.png", "screen": "List", "paths": ["app/list/*", "ui/*.tsx"]},
        ]
    )
    found = stack.design(declared, "x")
    assert found is not None
    assert found.captures == (
        Capture(image="docs/shots/home.png", screen="Home"),
        Capture(image="docs/shots/list.png", screen="List", paths=("app/list/*", "ui/*.tsx")),
    )


def test_the_captures_check_is_textual_and_never_touches_the_filesystem(tmp_path, monkeypatch):
    # The image does not exist, and no filesystem call is made to find out.
    monkeypatch.chdir(tmp_path)
    (tmp_path / "link.png").symlink_to(tmp_path / "missing.png")
    found = stack.design(_with_captures([{"image": "link.png", "screen": "Home"}]), "x")
    assert found is not None
    assert found.captures[0].image == "link.png"


@pytest.mark.parametrize(
    "captures",
    [
        [],  # empty list
        {"image": "a.png", "screen": "A"},  # not a list
        "a.png",  # not a list
        ["a.png"],  # an entry that is not a mapping
        [{"image": "a.png", "screen": "A", "alt": "x"}],  # unknown key
        [{"image": "", "screen": "A"}],  # empty image
        [{"image": "  ", "screen": "A"}],  # blank image
        [{"screen": "A"}],  # missing image
        [{"image": "a.png", "screen": ""}],  # empty screen
        [{"image": "a.png"}],  # missing screen
        [{"image": "a.png", "screen": "A", "paths": []}],  # empty paths
        [{"image": "a.png", "screen": "A", "paths": "app/*"}],  # paths not a list
        [{"image": "a.png", "screen": "A", "paths": ["app/*", 3]}],  # non-string path
        [{"image": "a.png", "screen": "A", "paths": [""]}],  # blank path
        [{"image": "a.png", "screen": "A"}, {"image": "./a.png", "screen": "B"}],  # dup image
        [{"image": "a.png", "screen": "A"}, {"image": "b.png", "screen": "A"}],  # dup screen
        [{"image": "/abs/a.png", "screen": "A"}],  # absolute image
        [{"image": "../a.png", "screen": "A"}],  # escapes with ..
        [{"image": "x/../../a.png", "screen": "A"}],  # escapes after normpath
        [{"image": ".", "screen": "A"}],  # normalises to .
        [{"image": "x/..", "screen": "A"}],  # normalises to .
        [{"image": "shots/", "screen": "A"}],  # a directory
        [{"image": "shots\\a.png", "screen": "A"}],  # backslash
        [{"image": "a.png", "screen": "A", "paths": ["/app/*"]}],  # absolute glob
        [{"image": "a.png", "screen": "A", "paths": ["app/../../*"]}],  # glob escapes
    ],
)
def test_a_broken_captures_declaration_raises_at_load(captures):
    with pytest.raises(ValueError, match="stack.yaml: .*captures"):
        stack.design(_with_captures(captures), "stack.yaml")


# -- `design.visual`: how the product's screens are looked at (GH-1527) ----------------------


def _visual_block(**changes):
    block = {
        "paths": ["ui/src/**"],
        "sizes": [{"name": "narrow", "width": 320, "height": 640}],
        "themes": ["light", "night-mode"],
        "capture": "  make shots  ",
        "criteria": "docs/./look.md",
        "examples": "docs/examples.md",
        "screens": [{"screen": "lobby", "paths": ["ui/src/lobby/**"], "states": ["empty"]}],
        "harness": ["tools/shots/**"],
    }
    block.update(changes)
    return block


def _with_visual(visual):
    return {
        "checks": {"tests": "pytest"},
        "design": {"prototype": "pantallas", "entry": "Home", "visual": visual},
    }


def test_a_block_without_visual_loads_with_none():
    found = stack.design({"design": {"prototype": "pantallas", "entry": "Home"}}, "x")
    assert found is not None
    assert found.visual is None


def test_a_complete_visual_block_loads_into_its_types():
    found = stack.design(_with_visual(_visual_block()), "x")
    assert found is not None
    assert found.visual == Visual(
        paths=("ui/src/**",),
        sizes=(VisualSize("narrow", 320, 640),),
        themes=("light", "night-mode"),
        capture="make shots",
        criteria="docs/look.md",
        examples="docs/examples.md",
        screens=(VisualScreen("lobby", ("ui/src/lobby/**",), ("empty",)),),
        harness=("tools/shots/**",),
    )


def test_a_visual_block_may_declare_a_calibration():
    found = stack.design(_with_visual(_visual_block(calibration="docs//tuning.md")), "x")
    assert found is not None
    assert found.visual is not None
    assert found.visual.calibration == "docs/tuning.md"


def _at(path, value=None, *, drop=False):
    """`_visual_block` with the value at `path` (keys and indexes) set, or dropped."""
    block = _visual_block(calibration="docs/tuning.md")
    target = block
    for step in path[:-1]:
        target = target[step]
    if drop:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return block


def _refused(visual, *says):
    with pytest.raises(ValueError) as refusal:
        stack.design(_with_visual(visual), "stack.yaml")
    message = str(refusal.value)
    assert message.startswith("stack.yaml: ")
    for text in says:
        assert text in message


_SIZE = ("sizes", 0)
_SCREEN = ("screens", 0)
_REQUIRED = [
    *[((key,), f"`design.visual.{key}`") for key in ("paths", "sizes", "themes", "capture")],
    *[((key,), f"`design.visual.{key}`") for key in ("criteria", "examples", "screens")],
    (("harness",), "`design.visual.harness`"),
    *[((*_SIZE, key), f"`design.visual.sizes[0].{key}`") for key in ("name", "width", "height")],
    *[
        ((*_SCREEN, key), f"`design.visual.screens[0].{key}`")
        for key in ("screen", "paths", "states")
    ],
]


@pytest.mark.parametrize(("path", "location"), _REQUIRED)
def test_a_missing_visual_key_is_refused_by_its_full_location(path, location):
    _refused(_at(path, drop=True), "missing", location)


@pytest.mark.parametrize("key", ["extra", 7])
@pytest.mark.parametrize(
    ("path", "where"),
    [
        ((), "design.visual"),
        (_SIZE, "design.visual.sizes[0]"),
        (_SCREEN, "design.visual.screens[0]"),
    ],
)
def test_an_unknown_visual_key_is_refused_by_its_full_location(path, where, key):
    _refused(_at((*path, key), "x"), "unknown", f"`{where}.{key}`")


@pytest.mark.parametrize(
    "path",
    [
        ("paths",),
        ("sizes",),
        ("themes",),
        ("screens",),
        ("harness",),
        (*_SCREEN, "paths"),
        (*_SCREEN, "states"),
    ],
)
@pytest.mark.parametrize("value", [[], None, "x", {"a": "b"}])
def test_a_visual_list_that_is_empty_or_not_a_list_is_refused(path, value):
    where = "design.visual" if len(path) == 1 else "design.visual.screens[0]"
    _refused(_at(path, value), f"`{where}.{path[-1]}`, a non-empty list")


@pytest.mark.parametrize(
    ("path", "value", "location"),
    [
        ((), None, "`design.visual`"),
        ((), [], "`design.visual`"),
        ((), "ui", "`design.visual`"),
        (_SIZE, "narrow", "`design.visual.sizes[0]`"),
        (_SCREEN, ["lobby"], "`design.visual.screens[0]`"),
        (("paths", 0), 3, "`design.visual.paths`"),
        (("harness", 0), "  ", "`design.visual.harness`"),
        ((*_SCREEN, "paths", 0), None, "`design.visual.screens[0].paths`"),
        (("themes", 0), 3, "`design.visual.themes[0]`"),
        ((*_SCREEN, "states", 0), ["empty"], "`design.visual.screens[0].states[0]`"),
        ((*_SCREEN, "screen"), {"a": "b"}, "`design.visual.screens[0].screen`"),
        ((*_SIZE, "name"), 3, "`design.visual.sizes[0].name`"),
        (("capture",), 3, "`design.visual.capture`"),
        (("capture",), "  ", "`design.visual.capture`"),
        (("criteria",), 3, "`design.visual.criteria`"),
        (("examples",), None, "`design.visual.examples`"),
        (("calibration",), None, "`design.visual.calibration`"),
    ],
)
def test_a_visual_value_of_the_wrong_type_is_refused(path, value, location):
    visual = _at(path, value) if path else value
    _refused(visual, location)


@pytest.mark.parametrize(
    ("path", "location"),
    [
        (("themes", 0), "`design.visual.themes[0]`"),
        ((*_SIZE, "name"), "`design.visual.sizes[0].name`"),
        ((*_SCREEN, "screen"), "`design.visual.screens[0].screen`"),
        ((*_SCREEN, "states", 0), "`design.visual.screens[0].states[0]`"),
    ],
)
@pytest.mark.parametrize("slug", ["", "Lobby", "two words", "a--b", "-a", "lobby\n", " lobby "])
def test_a_malformed_visual_slug_is_refused_on_its_raw_value(path, location, slug):
    _refused(_at(path, slug), location, "slug")


@pytest.mark.parametrize(
    ("path", "value", "location"),
    [
        (("themes",), ["dim", "dim"], "`design.visual.themes[1]` repeats 'dim'"),
        ((*_SCREEN, "states"), ["a", "a"], "`design.visual.screens[0].states[1]` repeats 'a'"),
        (
            ("sizes",),
            [{"name": "s", "width": 1, "height": 1}, {"name": "s", "width": 2, "height": 2}],
            "`design.visual.sizes[1].name` repeats 's'",
        ),
        (
            ("screens",),
            [
                {"screen": "hall", "paths": ["a/**"], "states": ["x"]},
                {"screen": "hall", "paths": ["b/**"], "states": ["x"]},
            ],
            "`design.visual.screens[1].screen` repeats 'hall'",
        ),
    ],
)
def test_a_repeated_visual_slug_is_refused_by_key(path, value, location):
    _refused(_at(path, value), location)


@pytest.mark.parametrize("key", ["width", "height"])
@pytest.mark.parametrize("value", [True, 320.0, 0, -1, "320", None])
def test_a_visual_dimension_that_is_not_an_integer_above_zero_is_refused(key, value):
    _refused(_at((*_SIZE, key), value), f"`design.visual.sizes[0].{key}`, an integer above 0")


@pytest.mark.parametrize("key", ["criteria", "examples", "calibration"])
@pytest.mark.parametrize("value", ["/abs/a.md", "../a.md", "x/../../a.md", ".", "docs/", "a\\b.md"])
def test_a_visual_file_path_that_names_no_file_of_the_repo_is_refused(key, value):
    _refused(_at((key,), value), f"`design.visual.{key}`")


_GLOB_PLACES = [
    (("paths",), "`design.visual.paths`"),
    (("harness",), "`design.visual.harness`"),
    ((*_SCREEN, "paths"), "`design.visual.screens[0].paths`"),
]


@pytest.mark.parametrize(("path", "location"), _GLOB_PLACES)
@pytest.mark.parametrize(
    ("globs", "why"),
    [(["**"], "matches_all"), (["/ui/*"], "absolute"), (["ui/*", "ui/*"], "declared twice")],
)
def test_a_refused_visual_glob_is_named_by_its_full_location(path, location, globs, why):
    _refused(_at(path, globs), location, why)


@pytest.mark.parametrize(("path", "location"), _GLOB_PLACES)
@pytest.mark.parametrize("glob", ["ui/src/", "ui/src/  "])
def test_a_visual_glob_ending_in_a_slash_is_refused_with_the_form_to_write(path, location, glob):
    _refused(_at(path, [glob]), location, "'ui/src/'", "'ui/src/**'")


def test_a_bare_directory_visual_glob_loads_as_written():
    found = stack.design(_with_visual(_visual_block(paths=["ui/src"])), "x")
    assert found is not None
    assert found.visual is not None
    assert found.visual.paths == ("ui/src",)


def test_the_template_declares_no_design_block(tmp_path):
    data = yaml.safe_load(stack.TEMPLATE.read_text())
    assert stack.design(data, stack.TEMPLATE) is None


# -- `parallel_checks`: the opt-in to run the declared checks concurrently ------------


@pytest.mark.parametrize("value", [True, False])
def test_parallel_checks_reads_a_declared_bool_as_it_is(value):
    declared = {"checks": {"tests": "pytest"}, "parallel_checks": value}
    assert stack.parallel_checks(declared, "x") is value


def test_a_product_that_does_not_declare_parallel_checks_keeps_them_serial():
    assert stack.parallel_checks({"checks": {"tests": "pytest"}}, "x") is False


@pytest.mark.parametrize(
    "value",
    ["true", "false", "yes", 1, 0, None, [], [True], {"on": True}, 1.0],
    ids=[
        "str-true",
        "str-false",
        "str-yes",
        "one",
        "zero",
        "null",
        "empty-list",
        "list",
        "map",
        "float",
    ],
)
def test_a_parallel_checks_that_is_not_a_bool_is_an_error_never_ignored(value):
    declared = {"checks": {"tests": "pytest"}, "parallel_checks": value}
    with pytest.raises(ValueError, match=r"stack.yaml: expected `parallel_checks`.*true or false"):
        stack.parallel_checks(declared, "stack.yaml")


def test_the_template_keeps_parallel_checks_commented_out():
    data = yaml.safe_load(stack.TEMPLATE.read_text(encoding="utf-8"))
    assert "parallel_checks" not in data
    assert "parallel_checks" in stack.TEMPLATE.read_text(encoding="utf-8")


# -- `stacking`: the opt-in to start a part on its Ready parent's branch (GH-858) ---------


@pytest.mark.parametrize("value", [True, False])
def test_stacking_reads_a_declared_bool_as_it_is(value):
    assert stack.stacking({"checks": {"tests": "pytest"}, "stacking": value}, "x") is value


def test_a_product_that_does_not_declare_stacking_does_not_stack():
    assert stack.stacking({"checks": {"tests": "pytest"}}, "x") is False


@pytest.mark.parametrize("value", ["true", "yes", 1, 0, None, [], [True], {"on": True}, 1.0])
def test_a_stacking_that_is_not_a_bool_is_an_error_never_read_as_a_no(value):
    declared = {"checks": {"tests": "pytest"}, "stacking": value}
    with pytest.raises(ValueError, match=r"stack.yaml: expected `stacking`.*true or false"):
        stack.stacking(declared, "stack.yaml")


# -- `hotspots`, `footprint_ignore`, `footprint_admission`: the footprint keys (GH-1230) ----

BASE = {"checks": {"tests": "pytest"}}


# This repo's four append-only paths, as one string: a glob that names a real file is a row the
# affected-tests guard would read as a read of that file, and none of these is opened.
REPO_IGNORE = "CONTEXT-MAP.md agentic/core/*/CONTEXT.md docs/adr/** docs/decisiones-del-dueño.md"

# More shapes the brief names, one string for the same reason: a leading dot, a whole directory
# and a basename under any directory.
ACCEPTED_SHAPES = ".agentic/stack.yaml docs/** **/CONTEXT.md"


@pytest.mark.parametrize(
    "glob",
    [
        *REPO_IGNORE.split(),
        *ACCEPTED_SHAPES.split(),
        "*.md",
        "notes/**",
        "**/Makefile",
        "?/**",
        "a/[ab].py",
    ],
)
def test_footprint_glob_refusal_accepts_a_glob_that_names_some_paths(glob):
    assert stack.footprint_glob_refusal(glob) is None


@pytest.mark.parametrize(
    ("glob", "reason"),
    [
        ("*", "matches_all"),
        ("**", "matches_all"),
        ("**/*", "matches_all"),
        ("**/**", "matches_all"),
        ("*/**", "matches_all"),
        ("***", "matches_all"),
        ("**/*/**", "matches_all"),
        ("  ", "empty"),
        ("", "empty"),
        ("/x", "absolute"),
        ("a/../b", "parent"),
        ("..", "parent"),
        ("a\\b", "backslash"),
        ("a/[b.py", "unclosed_bracket"),
        ("[", "unclosed_bracket"),
    ],
)
def test_footprint_glob_refusal_names_why_a_glob_is_refused(glob, reason):
    assert stack.footprint_glob_refusal(glob) == reason


LIST_KEYS = [("hotspots", stack.hotspots), ("footprint_ignore", stack.footprint_ignore)]


@pytest.mark.parametrize(("key", "reader"), LIST_KEYS)
def test_a_product_that_declares_no_footprint_globs_has_none(key, reader):
    assert reader(BASE, "x") == ()


@pytest.mark.parametrize(("key", "reader"), LIST_KEYS)
def test_footprint_globs_are_stripped_and_kept_as_declared_in_order(key, reader):
    declared = {**BASE, key: ["  notes/**", "*.md ", "notes/./a.txt"]}
    assert reader(declared, "x") == ("notes/**", "*.md", "notes/./a.txt")


@pytest.mark.parametrize(("key", "reader"), LIST_KEYS)
@pytest.mark.parametrize("value", [[], None])
def test_a_footprint_key_that_is_declared_empty_is_an_error(key, reader, value):
    with pytest.raises(ValueError, match=re.escape(f"`{key}` {stack.EMPTY_DECLARATION}")):
        reader({**BASE, key: value}, "stack.yaml")


@pytest.mark.parametrize(("key", "reader"), LIST_KEYS)
@pytest.mark.parametrize(
    "value", ["notes/**", {"a": "b"}, 3, [1], ["a", None], [""], [" "], [["a"]]]
)
def test_a_footprint_key_that_is_not_a_list_of_globs_is_an_error(key, reader, value):
    with pytest.raises(ValueError, match=rf"expected `{key}` to be a list of non-blank glob"):
        reader({**BASE, key: value}, "stack.yaml")


@pytest.mark.parametrize(("key", "reader"), LIST_KEYS)
def test_a_footprint_glob_declared_twice_is_an_error(key, reader):
    with pytest.raises(ValueError, match=rf"'notes/\*\*' under `{key}` is declared twice"):
        reader({**BASE, key: ["notes/**", "a.md", " notes/** "]}, "stack.yaml")


@pytest.mark.parametrize(("key", "reader"), LIST_KEYS)
@pytest.mark.parametrize(
    ("glob", "reason"), [("**", "matches_all"), ("/x", "absolute"), ("a/[b", "unclosed_bracket")]
)
def test_a_refused_footprint_glob_names_source_key_glob_and_reason(key, reader, glob, reason):
    with pytest.raises(ValueError) as caught:
        reader({**BASE, key: ["ok.md", glob]}, "stack.yaml")
    message = str(caught.value)
    assert "stack.yaml" in message
    assert f"`{key}`" in message
    assert repr(glob) in message
    assert reason in message


def test_overlapping_hotspots_and_two_spellings_of_one_glob_both_load():
    declared = {**BASE, "hotspots": ["notes/**", "notes/old/**", "a/b.txt", "a//b.txt"]}
    assert stack.hotspots(declared, "x") == ("notes/**", "notes/old/**", "a/b.txt", "a//b.txt")


@pytest.mark.parametrize("value", [True, False])
def test_footprint_admission_reads_a_declared_bool_as_it_is(value):
    assert stack.footprint_admission({**BASE, "footprint_admission": value}, "x") is value


def test_footprint_admission_is_on_when_the_product_does_not_declare_it():
    assert stack.footprint_admission(BASE, "x") is True


@pytest.mark.parametrize("value", [None, 1, 0, "true", "false", [], [True], 1.0])
def test_a_footprint_admission_that_is_not_a_bool_is_an_error_never_read_as_a_no(value):
    declared = {**BASE, "footprint_admission": value}
    with pytest.raises(ValueError, match=r"stack.yaml: expected `footprint_admission`.*true or"):
        stack.footprint_admission(declared, "stack.yaml")


# -- `merge_disjoint`: the opt-in to rely on a pull request's green checks (GH-1228) ------


@pytest.mark.parametrize("value", [True, False])
def test_merge_disjoint_reads_a_declared_bool_as_it_is(value):
    assert stack.merge_disjoint({"checks": {"tests": "pytest"}, "merge_disjoint": value}, "x") is (
        value
    )


def test_a_product_that_does_not_declare_merge_disjoint_keeps_the_merge_of_today():
    assert stack.merge_disjoint({"checks": {"tests": "pytest"}}, "x") is False


@pytest.mark.parametrize("value", ["true", 1, None])
def test_a_merge_disjoint_that_is_not_a_bool_is_an_error_never_read_as_a_no(value):
    declared = {"checks": {"tests": "pytest"}, "merge_disjoint": value}
    with pytest.raises(ValueError, match=r"stack.yaml: expected `merge_disjoint`.*true or false"):
        stack.merge_disjoint(declared, "stack.yaml")


# -- `merge_batch`: the opt-in to land several pull requests on one CI run (GH-1476) ------


@pytest.mark.parametrize("value", [True, False])
def test_merge_batch_reads_a_declared_bool_as_it_is(value):
    assert stack.merge_batch({"checks": {"tests": "pytest"}, "merge_batch": value}, "x") is value


def test_a_product_that_does_not_declare_merge_batch_lands_one_pull_request_at_a_time():
    assert stack.merge_batch({"checks": {"tests": "pytest"}}, "x") is False


@pytest.mark.parametrize("value", ["true", 1, None, [True]])
def test_a_merge_batch_that_is_not_a_bool_is_an_error_never_read_as_a_no(value):
    declared = {"checks": {"tests": "pytest"}, "merge_batch": value}
    with pytest.raises(ValueError, match=r"stack.yaml: expected `merge_batch`.*true or false"):
        stack.merge_batch(declared, "stack.yaml")


# -- `adr_naming`: how the product names its ADRs (GH-611) --------------------------------


@pytest.mark.parametrize("value", ["numbered", "dated"])
def test_adr_naming_reads_a_declared_value_as_it_is(value):
    assert stack.adr_naming({"checks": {"tests": "pytest"}, "adr_naming": value}, "x") == value


def test_a_product_that_does_not_declare_adr_naming_numbers_its_adrs():
    assert stack.adr_naming({"checks": {"tests": "pytest"}}, "x") == "numbered"


@pytest.mark.parametrize("value", ["date", "Dated", "", None, True, 1, ["dated"], {"dated": 1}])
def test_an_adr_naming_that_is_not_a_known_value_is_an_error_never_numbered(value):
    declared = {"checks": {"tests": "pytest"}, "adr_naming": value}
    with pytest.raises(ValueError, match=r"stack.yaml: expected `adr_naming`.*numbered.*dated"):
        stack.adr_naming(declared, "stack.yaml")


# -- `ci`: the check-run names that gate a merge when GitHub's CI is trusted (ADR-0045) --


def test_a_product_that_does_not_declare_ci_gates_nothing_on_it():
    assert stack.ci({"checks": {"tests": "pytest"}}, "x") == ()


def test_ci_reads_the_declared_names_in_the_files_order():
    declared = {"checks": {"tests": "pytest"}, "ci": ["web", "e2e (chromium)"]}
    assert stack.ci(declared, "x") == ("web", "e2e (chromium)")


# -- `affected_checks` and `affected_fallback`: the opt-in affected-only form (ADR-0046) --

CHECKS = {"tests": "pytest", "lint": "ruff check ."}


def test_a_product_that_declares_no_affected_checks_reads_an_empty_mapping():
    assert stack.affected_checks({"checks": CHECKS}, "x") == {}


def test_affected_checks_reads_the_commands_stripped_in_file_order():
    declared = {
        "checks": CHECKS,
        "affected_checks": {
            "lint": "  ruff check --diff {base}  ",
            "tests": "pytest --since {base}",
        },
    }
    found = stack.affected_checks(declared, "x")
    assert found == {"lint": "ruff check --diff {base}", "tests": "pytest --since {base}"}
    assert list(found) == ["lint", "tests"]


def test_a_product_that_declares_no_fallback_reads_an_empty_tuple():
    assert stack.affected_fallback({"checks": CHECKS}, "x") == ()


def test_affected_fallback_reads_the_globs_stripped_in_file_order():
    declared = {"checks": CHECKS, "affected_fallback": ["  uv.lock", "tests/conftest.py "]}
    assert stack.affected_fallback(declared, "x") == ("uv.lock", "tests/conftest.py")


@pytest.mark.parametrize(
    ("value", "why"),
    [
        (["pytest {base}"], "list"),
        ("pytest {base}", "string"),
        (3, "int"),
    ],
)
def test_affected_checks_that_is_not_a_mapping_is_an_error(value, why):
    declared = {"checks": CHECKS, "affected_checks": value}
    with pytest.raises(ValueError, match=r"stack.yaml: expected `affected_checks`.*mapping"):
        stack.affected_checks(declared, "stack.yaml")


def test_an_affected_name_that_is_not_a_declared_check_is_an_error():
    declared = {"checks": CHECKS, "affected_checks": {"e2e": "playwright --only-changed={base}"}}
    with pytest.raises(ValueError, match=r"stack.yaml: .*'e2e'.*`affected_checks`.*`checks`"):
        stack.affected_checks(declared, "stack.yaml")


@pytest.mark.parametrize("command", ["", "   ", None, 3, ["pytest {base}"], {"a": "{base}"}])
def test_an_affected_command_that_is_not_a_non_blank_string_is_an_error(command):
    declared = {"checks": CHECKS, "affected_checks": {"tests": command}}
    with pytest.raises(ValueError, match=r"stack.yaml: expected a command for 'tests'.*affected"):
        stack.affected_checks(declared, "stack.yaml")


def test_an_affected_command_without_the_base_token_is_an_error():
    declared = {"checks": CHECKS, "affected_checks": {"tests": "pytest --lf"}}
    with pytest.raises(ValueError, match=r"stack.yaml: .*'tests'.*\{base\}"):
        stack.affected_checks(declared, "stack.yaml")


def test_the_base_token_is_literal_not_a_format_field():
    declared = {"checks": CHECKS, "affected_checks": {"tests": "pytest --since {sha}"}}
    with pytest.raises(ValueError, match=r"\{base\}"):
        stack.affected_checks(declared, "stack.yaml")


@pytest.mark.parametrize("command", ["{base}", "  {base} pytest", "{base}/run.sh"])
def test_an_affected_command_that_starts_with_the_base_is_an_error(command):
    """The reviewer's permission rule is the literal prefix before `{base}`; a command that
    starts with it has no prefix to allow."""
    declared = {"checks": CHECKS, "affected_checks": {"tests": command}}
    with pytest.raises(ValueError, match=r"stack.yaml: .*'tests'.*start"):
        stack.affected_checks(declared, "stack.yaml")


@pytest.mark.parametrize(
    "value",
    [[], None, "check", {"check": 1}, [1], ["check", ""], ["  "], ["check", None], ["a", "a"]],
    ids=["empty", "null", "str", "mapping", "int", "blank", "spaces", "null-item", "duplicate"],
)
def test_a_ci_that_is_not_a_list_of_distinct_names_is_an_error_naming_key_and_source(value):
    declared = {"checks": {"tests": "pytest"}, "ci": value}
    with pytest.raises(ValueError, match=r"stack.yaml: .*`ci`"):
        stack.ci(declared, "stack.yaml")


def test_the_template_keeps_ci_commented_out_and_says_what_a_name_is():
    text = stack.TEMPLATE.read_text(encoding="utf-8")
    assert "ci" not in yaml.safe_load(text)
    assert "# ci:" in text and "conditional" in text and "matrix" in text


@pytest.mark.parametrize(
    "value",
    ["uv.lock", {"a": "uv.lock"}, ["uv.lock", ""], ["  "], ["uv.lock", 3], [None], 3],
    ids=["string", "map", "blank-entry", "blank-only", "int-entry", "null-entry", "int"],
)
def test_an_affected_fallback_that_is_not_a_list_of_non_blank_strings_is_an_error(value):
    declared = {"checks": CHECKS, "affected_fallback": value}
    with pytest.raises(ValueError, match=r"stack.yaml: expected `affected_fallback`.*list"):
        stack.affected_fallback(declared, "stack.yaml")


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("affected_checks", {}),
        ("affected_checks", None),
        ("affected_fallback", None),
        ("affected_fallback", []),
        ("affected_checks", []),
    ],
    ids=[
        "checks-empty-map-same-outcome-new-message",
        "checks-null-same-outcome-new-message",
        "fallback-null-same-outcome-new-message",
        "fallback-empty-list-outcome-changes-now-refused",
        "checks-empty-list",
    ],
)
def test_an_explicitly_empty_affected_declaration_is_refused_naming_key_and_source(key, value):
    declared = {"checks": CHECKS, key: value}
    read = stack.affected_checks if key == "affected_checks" else stack.affected_fallback
    with pytest.raises(ValueError) as refused:
        read(declared, "stack.yaml")
    message = str(refused.value)
    assert "stack.yaml" in message and f"`{key}`" in message
    assert stack.EMPTY_DECLARATION in message


def _normalised(text: str) -> str:
    stripped = (line.lstrip().removeprefix("#") for line in text.splitlines())
    return " ".join(" ".join(stripped).split())


def _clause_in(template: str) -> bool:
    return _normalised(stack.EMPTY_DECLARATION) in _normalised(template)


def test_the_template_states_the_empty_declaration_rule_in_the_codes_words():
    assert _clause_in(stack.TEMPLATE.read_text(encoding="utf-8"))


def test_a_template_without_the_empty_declaration_clause_fails_the_comparison():
    stale = (
        "# `affected_checks` and `affected_fallback`: optional (ADR-0046).\n# affected_fallback:\n"
    )
    assert not _clause_in(stale)
    assert _clause_in(f"# a key that {stack.EMPTY_DECLARATION.replace('; ', ';\n#   ')} \n")


def test_the_two_keys_are_declarable_and_not_taken_for_a_typo():
    declared = {
        "checks": CHECKS,
        "affected_checks": {"tests": "pytest --since {base}"},
        "affected_fallback": ["uv.lock"],
    }
    assert stack.checks(declared, "x") == CHECKS


def test_the_template_keeps_both_affected_keys_commented_out_and_explained():
    text = stack.TEMPLATE.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    assert "affected_checks" not in data and "affected_fallback" not in data
    assert "# affected_checks:" in text and "# affected_fallback:" in text
    assert stack.affected_checks(data, stack.TEMPLATE) == {}
    assert stack.affected_fallback(data, stack.TEMPLATE) == ()


# -- `delivery_checks`: the fast tier of the two-tier gate -------------------------------


def test_a_product_that_declares_no_delivery_checks_has_no_tiers():
    assert stack.delivery_checks({"checks": CHECKS}, "x") == ()


def test_delivery_checks_reads_the_names_stripped_in_the_files_order():
    declared = {"checks": CHECKS, "delivery_checks": ["  lint", "tests "]}
    assert stack.delivery_checks(declared, "x") == ("lint", "tests")


def test_delivery_checks_equal_to_all_of_checks_is_valid():
    declared = {"checks": CHECKS, "delivery_checks": ["tests", "lint"]}
    assert stack.delivery_checks(declared, "x") == ("tests", "lint")


@pytest.mark.parametrize(
    "value",
    ["tests", {"tests": "pytest"}, 3, True],
    ids=["string", "mapping", "int", "bool"],
)
def test_delivery_checks_that_is_not_a_list_is_an_error(value):
    declared = {"checks": CHECKS, "delivery_checks": value}
    with pytest.raises(ValueError, match=r"stack.yaml: expected `delivery_checks`.*list"):
        stack.delivery_checks(declared, "stack.yaml")


@pytest.mark.parametrize("value", [[], None], ids=["empty-list", "null"])
def test_an_empty_delivery_checks_is_declared_empty_naming_key_and_source(value):
    declared = {"checks": CHECKS, "delivery_checks": value}
    with pytest.raises(ValueError) as refused:
        stack.delivery_checks(declared, "stack.yaml")
    message = str(refused.value)
    assert "stack.yaml" in message and "`delivery_checks`" in message
    assert stack.EMPTY_DECLARATION in message


@pytest.mark.parametrize(
    "value",
    [[""], ["  "], ["tests", None], [3], [["tests"]], [{"tests": 1}]],
    ids=["empty", "spaces", "null-item", "int-item", "list-item", "map-item"],
)
def test_a_delivery_check_that_is_not_a_non_blank_string_is_an_error(value):
    declared = {"checks": CHECKS, "delivery_checks": value}
    with pytest.raises(ValueError, match=r"stack.yaml: expected non-blank.*`delivery_checks`"):
        stack.delivery_checks(declared, "stack.yaml")


def test_a_delivery_check_declared_twice_is_an_error():
    declared = {"checks": CHECKS, "delivery_checks": ["tests", " tests"]}
    with pytest.raises(ValueError, match=r"stack.yaml: .*'tests'.*twice.*`delivery_checks`"):
        stack.delivery_checks(declared, "stack.yaml")


def test_a_delivery_check_that_is_not_a_declared_check_is_an_error_listing_the_known_ones():
    declared = {"checks": CHECKS, "delivery_checks": ["tests", "e2e"]}
    with pytest.raises(
        ValueError, match=r"stack.yaml: .*'e2e'.*`delivery_checks`.*`checks`.*tests, lint"
    ):
        stack.delivery_checks(declared, "stack.yaml")


def test_delivery_checks_is_declarable_and_not_taken_for_a_typo():
    declared = {"checks": CHECKS, "delivery_checks": ["lint"]}
    assert stack.checks(declared, "x") == CHECKS


def test_the_template_keeps_delivery_checks_commented_out_and_explained():
    text = stack.TEMPLATE.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    assert "delivery_checks" not in data
    assert "# delivery_checks:" in text
    assert stack.delivery_checks(data, stack.TEMPLATE) == ()


# --- rerun_checks (ADR-0066) ---------------------------------------------------------------

FORM_PATTERN = r"(?m)^FAILED (\S+)"


def rerun_data(**entry):
    form = {"command": "pytest --lf", "test_id": FORM_PATTERN, **entry}
    return {
        "checks": {"tests": "pytest", "lint": "ruff check ."},
        "delivery_checks": ["tests"],
        "rerun_checks": {"tests": form},
    }


def test_an_absent_rerun_checks_is_the_gate_of_today():
    assert stack.rerun_checks({"checks": {"tests": "pytest"}}, "x") == {}


def test_a_declared_form_is_kept_by_check_name():
    found = stack.rerun_checks(rerun_data(), "x")
    assert found == {"tests": stack.RerunForm(command="pytest --lf", test_id=FORM_PATTERN)}


def test_rerun_checks_is_a_key_the_file_may_declare():
    assert "rerun_checks" in stack.KEYS
    stack.checks(rerun_data(), "x")  # an unknown key would raise here


def reject(data, match):
    with pytest.raises(ValueError, match=match):
        stack.rerun_checks(data, "stack.yaml")


def test_a_check_that_is_not_declared_is_refused():
    data = rerun_data()
    data["rerun_checks"] = {"e2e": data["rerun_checks"]["tests"]}
    reject(data, r"'e2e' under `rerun_checks` is not a check declared under `checks`")


def test_a_command_without_test_id_is_refused():
    data = rerun_data()
    del data["rerun_checks"]["tests"]["test_id"]
    reject(data, r"'tests' under `rerun_checks`.*`test_id`")


def test_a_test_id_without_command_is_refused():
    data = rerun_data()
    del data["rerun_checks"]["tests"]["command"]
    reject(data, r"'tests' under `rerun_checks`.*`command`")


def test_an_empty_or_misshapen_rerun_checks_is_refused():
    for bad in (None, {}, [], "tests", {"tests": "pytest --lf"}, {"tests": {}}):
        data = rerun_data()
        data["rerun_checks"] = bad
        reject(data, r"`rerun_checks`")


def test_an_unknown_sub_key_is_refused():
    reject(rerun_data(extra="x"), r"unknown key\(s\) extra under `rerun_checks`")


@pytest.mark.parametrize("pattern", ["(", "(?P<a>x", "[a-"])
def test_a_test_id_that_does_not_compile_is_refused(pattern):
    reject(rerun_data(test_id=pattern), r"`test_id`.*does not compile")


@pytest.mark.parametrize("pattern", [r"FAILED \S+", r"(a)(b)", r"(?:a)b"])
def test_a_test_id_without_exactly_one_group_is_refused(pattern):
    reject(rerun_data(test_id=pattern), r"`test_id`.*exactly one capturing group")


def test_a_test_id_longer_than_200_characters_is_refused():
    reject(rerun_data(test_id="(" + "a" * 199 + ")"), r"`test_id`.*at most 200 characters")
    stack.rerun_checks(rerun_data(test_id="(" + "a" * 198 + ")"), "x")


@pytest.mark.parametrize("pattern", [r"(a+)+", r"(\w+\s)*", r"(?:\d+,)+(x)", r"(a*b)+"])
def test_a_quantified_group_that_contains_a_quantifier_is_refused(pattern):
    reject(rerun_data(test_id=pattern), r"`test_id`.*quantified group that contains a quantifier")


@pytest.mark.parametrize("pattern", [r"(a|bc)+", r"((?:foo|bar)x)*", r"(?:a|ab)+(z)"])
def test_an_alternation_inside_a_quantified_group_is_refused(pattern):
    reject(rerun_data(test_id=pattern), r"`test_id`.*alternation inside a quantified group")


@pytest.mark.parametrize(
    "pattern",
    [FORM_PATTERN, r"^\s+(\S+\.spec\.ts:\d+)", r"(a|b)c", r"(?m)^(?:FAILED|ERROR) (\S+)"],
)
def test_ordinary_patterns_are_accepted(pattern):
    stack.rerun_checks(rerun_data(test_id=pattern), "x")


def test_a_form_without_delivery_checks_is_refused():
    data = rerun_data()
    del data["delivery_checks"]
    reject(data, r"`rerun_checks`.*requires `delivery_checks`")


# --- the `{failed_ids}` token (GH-530) ------------------------------------------------------

TOKEN = FAILED_IDS_TOKEN


@pytest.mark.parametrize(
    "command", [f"npx playwright test {TOKEN}", f"{TOKEN}", f"run {TOKEN} --reporter=list"]
)
def test_a_bare_failed_ids_token_is_accepted(command):
    found = stack.rerun_checks(rerun_data(command=command), "x")
    assert found["tests"].command == command


@pytest.mark.parametrize(
    "command",
    [
        f"run '{TOKEN}'",
        f'run "{TOKEN}"',
        f"run x{TOKEN}",
        f"run {TOKEN}x",
        f"run --ids={TOKEN}",
        f"run {TOKEN}; echo",
        f"run {TOKEN} {TOKEN}",
        f"run {TOKEN}{TOKEN}",
    ],
)
def test_a_quoted_glued_or_repeated_token_is_refused_naming_the_key(command):
    reject(rerun_data(command=command), r"'tests' under `rerun_checks`.*\{failed_ids\}")


def test_the_token_in_checks_is_refused_naming_the_key():
    data = {"checks": {"tests": f"pytest {TOKEN}"}}
    with pytest.raises(ValueError, match=r"'tests' under `checks`.*\{failed_ids\}"):
        stack.checks(data, "stack.yaml")


@pytest.mark.parametrize(
    ("key", "call", "data"),
    [
        ("setup", stack.setup, {"setup": {"deps": f"npm ci {TOKEN}"}}),
        (
            "affected_checks",
            stack.affected_checks,
            {
                "checks": {"tests": "pytest"},
                "affected_checks": {"tests": f"pytest --since {{base}} {TOKEN}"},
            },
        ),
        ("witness", stack.witness, {"witness": f"pwd {TOKEN}"}),
        (
            "verifications",
            stack.verifications,
            {
                "checks": {"tests": "pytest"},
                "verifications": {"e2e": {"command": f"npm run e2e {TOKEN}", "wall_s": 900}},
            },
        ),
        (
            "docs",
            stack.docs,
            {"docs": {"generate": f"python gen.py {TOKEN}", "paths": ["docs/architecture/g/**"]}},
        ),
        (
            "performance",
            stack.performance,
            {
                "performance": {
                    "list": {
                        "seed": "make seed",
                        "measure": f"make measure {TOKEN}",
                        "volume": 10,
                        "volume_unit": "rows",
                        "limits": {"latency_ms": {"limit": 5, "unit": "ms"}},
                    }
                }
            },
        ),
    ],
)
def test_the_token_in_any_other_command_key_is_refused_naming_the_key(key, call, data):
    with pytest.raises(ValueError, match=rf"`{key}`.*\{{failed_ids\}}"):
        call(data, "stack.yaml")


def test_the_playwright_example_of_the_reference_is_a_form_the_loader_accepts():
    from tests.core.process.domain.test_presubmit import PLAYWRIGHT_ID

    form = rerun_data(command=f"npx playwright test {TOKEN}", test_id=PLAYWRIGHT_ID)
    assert stack.rerun_checks(form, "x")["tests"].test_id == PLAYWRIGHT_ID


def test_the_reference_of_rerun_checks_names_the_token_and_its_format():
    reference = next(k for k in stack.KEY_REFERENCE if k.name == "rerun_checks")
    assert TOKEN in (stack.__doc__ or "") and TOKEN in reference.description
    # The regex the documentation gives is the one the tests expand a Playwright report with.
    assert stack.PLAYWRIGHT_TEST_ID in (stack.__doc__ or "")
    assert stack.PLAYWRIGHT_TEST_ID in reference.description
    assert "shell-quoted" in (stack.__doc__ or "")


# --- check_budgets (GH-365) ----------------------------------------------------------------


def budget_data(budgets=None, **more):
    return {
        "checks": {"tests": "pytest", "lint": "ruff check ."},
        "delivery_checks": ["lint"],
        "check_budgets": {"tests": 600, "lint": 30.5} if budgets is None else budgets,
        **more,
    }


def test_an_absent_check_budgets_declares_none():
    assert stack.check_budgets({"checks": {"tests": "pytest"}}, "x") == {}


def test_check_budgets_keep_each_figure_by_check_name_in_order():
    found = stack.check_budgets(budget_data(), "x")
    assert list(found.items()) == [("tests", 600), ("lint", 30.5)]


def test_check_budgets_is_a_key_the_file_may_declare():
    assert "check_budgets" in stack.KEYS
    stack.checks(budget_data(), "x")  # an unknown key would raise here


@pytest.mark.parametrize(
    ("budgets", "match"),
    [
        ([("tests", 5)], "mapping of checks to seconds"),
        ({}, "declared empty"),
        ({"e2e": 5}, "'e2e' under `check_budgets` is not a check declared under `checks`"),
        ({"tests": 0}, "positive number of seconds"),
        ({"tests": -3}, "positive number of seconds"),
        ({"tests": True}, "positive number of seconds"),
        ({"tests": "600"}, "positive number of seconds"),
        ({"tests": None}, "positive number of seconds"),
    ],
)
def test_a_check_budgets_that_is_not_check_to_positive_seconds_fails_at_load(budgets, match):
    with pytest.raises(ValueError, match=match):
        stack.check_budgets(budget_data(budgets), "stack.yaml")


def test_check_budgets_without_delivery_checks_is_refused_naming_the_full_run():
    data = budget_data()
    del data["delivery_checks"]
    with pytest.raises(ValueError, match="stack.yaml: `check_budgets` requires `delivery_checks`"):
        stack.check_budgets(data, "stack.yaml")


# --- ci_covers (GH-453) --------------------------------------------------------------------

COVER_PATTERN = r"^\s+✘\s+\d+"
DOCS_BLOCK = {"generate": "python gen.py", "paths": ["docs/architecture/generated/**"]}


def cover_data(entry=None, **more):
    return {
        "checks": {"tests": "pytest", "web-e2e": "npx playwright test"},
        "ci_covers": {"web-e2e": {"job": "e2e", "failed": COVER_PATTERN}}
        if entry is None
        else entry,
        **more,
    }


def test_an_absent_ci_covers_declares_none():
    assert stack.ci_covers({"checks": {"tests": "pytest"}}, "x") == {}


def test_a_declared_cover_is_kept_by_check_name_and_cannot_be_changed():
    found = stack.ci_covers(cover_data(), "x")
    assert found == {"web-e2e": stack.CiCover(job="e2e", failed=COVER_PATTERN)}
    with pytest.raises(TypeError):
        operator.setitem(found, "tests", stack.CiCover("x", "y"))


def test_ci_covers_is_a_key_the_file_may_declare_and_needs_neither_ci_nor_rerun_checks():
    assert "ci_covers" in stack.KEYS
    stack.checks(cover_data(), "x")  # an unknown key would raise here
    assert stack.rerun_checks(cover_data(), "x") == {}


def test_the_job_need_not_be_one_of_the_declared_ci_names():
    data = cover_data(ci=["ci-ok"])
    assert stack.ci_covers(data, "x")["web-e2e"].job == "e2e"


def test_the_reserved_docs_check_may_be_covered():
    data = cover_data({"docs": {"job": "docs", "failed": "stale"}}, docs=DOCS_BLOCK)
    assert stack.ci_covers(data, "x")["docs"].job == "docs"


def refuse_cover(data, match):
    with pytest.raises(ValueError, match=match):
        stack.ci_covers(data, "stack.yaml")


def test_a_cover_for_a_check_that_is_not_declared_is_refused():
    refuse_cover(
        cover_data({"e2e": {"job": "e2e", "failed": "x"}}),
        r"'e2e' under `ci_covers` is not a check declared under `checks`",
    )


@pytest.mark.parametrize("job", ["", "  ", None, 3, ["e2e"]])
def test_a_job_that_is_not_a_non_empty_name_is_refused(job):
    refuse_cover(cover_data({"web-e2e": {"job": job, "failed": "x"}}), r"`job`")


@pytest.mark.parametrize("failed", ["", None, 3])
def test_a_failed_pattern_that_is_not_a_non_empty_string_is_refused(failed):
    refuse_cover(cover_data({"web-e2e": {"job": "e2e", "failed": failed}}), r"`failed`")


@pytest.mark.parametrize("bad", [None, {}, [], "e2e", {"web-e2e": "e2e"}, {"web-e2e": {}}])
def test_an_empty_or_misshapen_ci_covers_is_refused(bad):
    data = cover_data()
    data["ci_covers"] = bad
    refuse_cover(data, r"`ci_covers`")


def test_an_unknown_sub_key_under_ci_covers_is_refused():
    entry = {"web-e2e": {"job": "e2e", "failed": "x", "extra": 1}}
    refuse_cover(cover_data(entry), r"unknown key\(s\) extra under `ci_covers`")


@pytest.mark.parametrize("pattern", ["(", "(?P<a>x", "[a-"])
def test_a_failed_pattern_that_does_not_compile_is_refused(pattern):
    refuse_cover(
        cover_data({"web-e2e": {"job": "e2e", "failed": pattern}}), r"`failed`.*does not compile"
    )


def test_a_failed_pattern_longer_than_200_characters_is_refused():
    refuse_cover(
        cover_data({"web-e2e": {"job": "e2e", "failed": "a" * 201}}),
        r"`failed`.*at most 200 characters",
    )
    stack.ci_covers(cover_data({"web-e2e": {"job": "e2e", "failed": "a" * 200}}), "x")


@pytest.mark.parametrize("pattern", [r"(a+)+", r"(\w+\s)*", r"(?:\d+,)+x", r"(a{2,})+", r"(a|bc)+"])
def test_a_failed_pattern_with_a_nested_repetition_is_refused(pattern):
    refuse_cover(
        cover_data({"web-e2e": {"job": "e2e", "failed": pattern}}), r"`failed`.*quantified group"
    )


@pytest.mark.parametrize(
    "pattern", [COVER_PATTERN, r"(?m)^\s+(?:✘|FAILED)", r"\bfailed\b", r"a(b|c)"]
)
def test_an_ordinary_failed_pattern_is_accepted_without_a_capturing_group(pattern):
    stack.ci_covers(cover_data({"web-e2e": {"job": "e2e", "failed": pattern}}), "x")


# --- docs (the stack contract for generated docs) ------------------------------------------


def under(*parts):
    """`parts` joined, then `/**`: spelled this way because a plain `docs/**` literal in a
    test reads, to the affected-tests guard, as a read of every file under it."""
    return "/".join((*parts, "**"))


GENERATED = "docs/architecture/generated/**"


def docs_data(block=None, **more):
    return {
        "checks": {"tests": "pytest", "lint": "ruff check ."},
        "docs": {"generate": "python scripts/gen_docs.py", "paths": [GENERATED]}
        if block is None
        else block,
        **more,
    }


def test_an_absent_docs_block_is_none_and_changes_no_answer():
    plain = {"checks": {"tests": "pytest"}, "delivery_checks": ["tests"]}
    assert stack.docs(plain, "x") is None
    assert stack.checks(plain, "x") == {"tests": "pytest"}
    assert stack.delivery_checks(plain, "x") == ("tests",)


def test_a_declared_docs_block_is_read_and_its_check_joins_checks_last():
    data = docs_data()
    assert stack.docs(data, "x") == Docs(generate="python scripts/gen_docs.py", paths=(GENERATED,))
    found = stack.checks(data, "x")
    assert list(found) == ["tests", "lint", "docs"]
    assert found["docs"] == stack.docs_command(stack.docs(data, "x"))


def test_the_docs_check_joins_delivery_checks_only_when_tiers_are_declared():
    assert stack.delivery_checks(docs_data(), "x") == ()
    tiers = docs_data(delivery_checks=["lint"])
    assert stack.delivery_checks(tiers, "x") == ("lint", "docs")
    listed = docs_data(delivery_checks=["docs", "lint"])
    assert stack.delivery_checks(listed, "x") == ("docs", "lint")


def test_a_product_check_named_docs_is_refused_as_reserved():
    data = docs_data(checks={"docs": "make docs"})
    with pytest.raises(ValueError, match="`docs` is reserved"):
        stack.checks(data, "stack.yaml")


def test_a_declared_check_named_docs_is_untouched_without_a_docs_block():
    assert stack.checks({"checks": {"docs": "make docs"}}, "x") == {"docs": "make docs"}


def test_a_product_check_named_docs_without_a_docs_block_is_not_added_to_delivery_checks():
    data = {"checks": {"docs": "make docs", "lint": "ruff"}, "delivery_checks": ["lint"]}
    assert stack.delivery_checks(data, "x") == ("lint",)


def test_a_budget_an_affected_form_and_a_rerun_form_may_name_the_docs_check():
    data = docs_data(delivery_checks=["lint"], check_budgets={"docs": 90})
    assert stack.check_budgets(data, "x") == {"docs": 90}
    data = docs_data(affected_checks={"docs": "make docs --since {base}"})
    assert stack.affected_checks(data, "x") == {"docs": "make docs --since {base}"}


@pytest.mark.parametrize(
    "block",
    [
        "generate",
        ["generate"],
        {"generate": "x"},
        {"paths": [GENERATED]},
        {"generate": "x", "paths": [GENERATED], "extra": 1},
        {"generate": "", "paths": [GENERATED]},
        {"generate": "  ", "paths": [GENERATED]},
        {"generate": 5, "paths": [GENERATED]},
        {"generate": "a\nb", "paths": [GENERATED]},
        {"generate": "x", "paths": GENERATED},
        {"generate": "x", "paths": []},
        {"generate": "x", "paths": [" "]},
        {"generate": "x", "paths": [3]},
    ],
)
def test_a_docs_block_of_the_wrong_shape_fails_at_load(block):
    with pytest.raises(ValueError, match="stack.yaml: .*`docs`|`generate`|`paths`"):
        stack.docs(docs_data(block), "stack.yaml")


def test_the_docs_mode_defaults_to_commit_and_accepts_the_two_values():
    assert stack.docs(docs_data(), "x").mode == "commit"
    block = {"generate": "x", "paths": [GENERATED]}
    assert stack.docs(docs_data({**block, "mode": "commit"}), "x").mode == "commit"
    assert stack.docs(docs_data({**block, "mode": "validate"}), "x").mode == "validate"


@pytest.mark.parametrize("mode", ["bogus", "Validate", "", None, 3, ["validate"], True])
def test_a_docs_mode_that_is_not_one_of_the_two_values_fails_at_load(mode):
    block = {"generate": "x", "paths": [GENERATED], "mode": mode}
    with pytest.raises(ValueError, match="stack.yaml: expected `mode` under `docs`"):
        stack.docs(docs_data(block), "stack.yaml")


@pytest.mark.parametrize("empty", [None, {}])
def test_a_docs_block_declared_empty_says_to_leave_the_key_out(empty):
    data = {"checks": {"tests": "pytest"}, "docs": empty}
    with pytest.raises(ValueError, match="`docs` is declared empty; leave the key out"):
        stack.docs(data, "stack.yaml")


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        ("/etc/**", "absolute"),
        ("docs/../.git/**", "`..`"),
        ("../x/**", "`..`"),
        (":(exclude)x", "starts with `:`"),
        ("/".join(("**", "*.md")), "empty literal prefix"),
        ("*.md", "empty literal prefix"),
        (under("docs"), "overlaps `docs/adr`"),
        ("docs/", "overlaps `docs/adr`"),
        (under("docs", "adr"), "overlaps `docs/adr`"),
        ("docs/adr/0001.md", "overlaps `docs/adr`"),
        (under(".agentic"), "overlaps `.agentic`"),
        (".agentic/index/x.md", "overlaps `.agentic`"),
        (".git/hooks/*", "overlaps `.git`"),
        (".g*", "overlaps `.git`"),
        ("./docs/x/**", "`.` segment"),
    ],
)
def test_an_owned_path_that_is_unsafe_is_refused_naming_the_entry_and_why(path, reason):
    data = docs_data({"generate": "x", "paths": [GENERATED, path]})
    with pytest.raises(ValueError, match=re.escape(f"{path!r} under `docs`") + ".*" + reason):
        stack.docs(data, "stack.yaml")


@pytest.mark.parametrize(
    "path",
    [
        "docs/architecture/generated/**",
        "docs/architecture/generated/",
        "docs/reference/api.md",
        "diagrams/*.mmd",
    ],
)
def test_an_owned_path_with_a_safe_literal_prefix_is_accepted(path):
    assert stack.docs(docs_data({"generate": "x", "paths": [path]}), "x") == Docs("x", (path,))


@pytest.mark.parametrize(
    ("where", "key"),
    [
        ("checks", "tests"),
        ("affected_checks", "tests"),
        ("rerun_checks", "tests"),
    ],
)
def test_parallel_checks_refuses_a_check_that_reads_an_owned_path(where, key):
    command = "grep -r todo docs/architecture/generated/ {base}"
    data = docs_data(
        parallel_checks=True,
        delivery_checks=["tests"],
        affected_checks={"tests": command if where == "affected_checks" else "pytest {base}"},
        rerun_checks={
            "tests": {
                "command": command if where == "rerun_checks" else "pytest --lf",
                "test_id": r"(\S+)",
            }
        },
    )
    data["checks"]["tests"] = command if where == "checks" else "pytest"
    with pytest.raises(ValueError, match=rf"'{key}' under `{where}`.*docs/architecture/generated/"):
        stack.docs(data, "stack.yaml")
    del data["parallel_checks"]
    assert stack.docs(data, "stack.yaml") is not None


def test_parallel_checks_accepts_checks_that_do_not_read_the_owned_paths():
    assert stack.docs(docs_data(parallel_checks=True), "x") is not None


def test_docs_is_a_key_the_file_may_declare():
    assert "docs" in stack.KEYS


# --- verifications, check_timeouts and not_ready_exit (ADR-0065, addendum GH-451) ------------


def verification_data(**more):
    return {
        "checks": {"tests": "pytest", "lint": "ruff check ."},
        "verifications": {
            "compare": {"command": "scripts/design/compare.sh --strict", "wall_s": 900},
            "e2e": {"command": "npm run e2e", "wall_s": 1500.5},
        },
        "check_timeouts": {"tests": 900, "lint": 60},
        "not_ready_exit": {"compare": 75, "tests": 75},
        **more,
    }


def test_a_stack_with_the_new_keys_loads_and_exposes_each_of_them():
    data = verification_data()
    found = stack.verifications(data, "x")
    assert list(found) == ["compare", "e2e"]
    assert found["compare"].command == "scripts/design/compare.sh --strict"
    assert found["compare"].wall_s == 900
    assert found["e2e"].wall_s == 1500.5
    assert stack.check_timeouts(data, "x") == {"tests": 900, "lint": 60}
    assert stack.not_ready_exit(data, "x") == {"compare": 75, "tests": 75}
    assert stack.checks(data, "x") == {"tests": "pytest", "lint": "ruff check ."}


def test_a_stack_without_the_new_keys_declares_none_of_them():
    data = {"checks": {"tests": "pytest"}, "delivery_checks": ["tests"]}
    assert stack.verifications(data, "x") == {}
    assert stack.check_timeouts(data, "x") == {}
    assert stack.not_ready_exit(data, "x") == {}
    assert stack.check_budgets(data, "x") == {}


def test_the_new_keys_are_keys_the_file_may_declare_in_the_reference_too():
    for key in ("verifications", "check_timeouts", "not_ready_exit"):
        assert key in stack.KEYS


@pytest.mark.parametrize(
    ("key", "value", "match"),
    [
        ("check_timeouts", {"e2e": 60}, r"'e2e' under `check_timeouts` is not a check declared"),
        ("not_ready_exit", {"nope": 75}, r"'nope' under `not_ready_exit` is not a check declared"),
        ("check_timeouts", {"compare": 60}, r"'compare' under `check_timeouts` is not a check"),
        ("check_timeouts", {"tests": 0}, "positive number of seconds"),
        ("check_timeouts", {"tests": -1}, "positive number of seconds"),
        ("check_timeouts", {"tests": True}, "positive number of seconds"),
        ("check_timeouts", {"tests": "60"}, "positive number of seconds"),
        ("check_timeouts", {"tests": float("inf")}, "positive number of seconds"),
        ("check_timeouts", {}, "declared empty"),
        ("check_timeouts", [("tests", 5)], "mapping of checks to seconds"),
        ("not_ready_exit", {"tests": 0}, "an exit code from 1 to 255"),
        ("not_ready_exit", {"tests": 256}, "an exit code from 1 to 255"),
        ("not_ready_exit", {"tests": True}, "an exit code from 1 to 255"),
        ("not_ready_exit", {"tests": 75.5}, "an exit code from 1 to 255"),
        ("not_ready_exit", {"tests": "75"}, "an exit code from 1 to 255"),
        ("not_ready_exit", {}, "declared empty"),
        ("verifications", {}, "declared empty"),
        ("verifications", ["compare"], "mapping of verifications"),
        ("verifications", {"compare": "run.sh"}, "mapping of"),
        ("verifications", {"compare": {"command": "x"}}, "`wall_s`"),
        ("verifications", {"compare": {"wall_s": 5}}, "`command`"),
        ("verifications", {"compare": {"command": " ", "wall_s": 5}}, "`command`"),
        ("verifications", {"compare": {"command": "x", "wall_s": 0}}, "positive number of seconds"),
        ("verifications", {"compare": {"command": "x", "wall_s": True}}, "positive number"),
        ("verifications", {"compare": {"command": "x", "wall_s": "9"}}, "positive number"),
        ("verifications", {"compare": {"command": "x", "wall_s": 5, "z": 1}}, "unknown key"),
        ("verifications", {"tests": {"command": "x", "wall_s": 5}}, "collides with a check"),
    ],
)
def test_a_malformed_or_unknown_declaration_is_rejected_at_load(key, value, match):
    data = verification_data(**{key: value})
    reader = getattr(stack, key)
    with pytest.raises(ValueError, match=match):
        reader(data, "stack.yaml")


def test_a_verification_that_collides_with_the_reserved_docs_check_is_rejected():
    data = verification_data(docs={"generate": "echo hi", "paths": ["docs/generated/**"]})
    data["verifications"] = {"docs": {"command": "x", "wall_s": 5}}
    with pytest.raises(ValueError, match="collides with a check"):
        stack.verifications(data, "stack.yaml")


def test_not_ready_exit_may_name_a_verification_and_so_may_no_other_key_than_it_allows():
    data = verification_data(not_ready_exit={"e2e": 75})
    assert stack.not_ready_exit(data, "x") == {"e2e": 75}


def test_every_key_that_names_a_check_is_validated_by_the_one_function(monkeypatch):
    from agentic.core.knowledge.domain import stack_checks

    seen = []
    real = stack_checks.require_declared

    def spy(name, key, known, source, **kwargs):
        seen.append(key)
        return real(name, key, known, source, **kwargs)

    monkeypatch.setattr(stack_checks, "require_declared", spy)
    data = verification_data(
        delivery_checks=["tests"],
        check_budgets={"tests": 5},
        affected_checks={"tests": "pytest --base {base}"},
        rerun_checks={"tests": {"command": "pytest --lf", "test_id": r"(\S+)"}},
        ci=["ci-ok"],
        full_on_ci=["tests"],
    )
    stack.delivery_checks(data, "x")
    stack.full_on_ci(data, "x")
    stack.check_budgets(data, "x")
    stack.affected_checks(data, "x")
    stack.rerun_checks(data, "x")
    stack.check_timeouts(data, "x")
    stack.not_ready_exit(data, "x")
    assert set(seen) == {
        "delivery_checks",
        "full_on_ci",
        "check_budgets",
        "affected_checks",
        "rerun_checks",
        "check_timeouts",
        "not_ready_exit",
    }


# --- require_declared and full_on_ci -------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "section"),
    [({}, "checks"), ({"section": "affected_checks"}, "affected_checks")],
    ids=["default", "affected_checks"],
)
def test_require_declared_names_the_section_the_name_is_missing_from(kwargs, section):
    from agentic.core.knowledge.domain import stack_checks

    with pytest.raises(ValueError) as refusal:
        stack_checks.require_declared("e2e", "full_on_ci", ["tests", "lint"], "x", **kwargs)
    assert str(refusal.value) == (
        f"x: 'e2e' under `full_on_ci` is not a check declared under `{section}`; "
        "expected one of tests, lint"
    )


def full_data(**more):
    return {
        "checks": {"tests": "pytest", "web-tests": "vitest"},
        "affected_checks": {
            "tests": "pytest --base {base}",
            "web-tests": "vitest --since {base}",
        },
        "ci": ["ci-ok"],
        **more,
    }


def test_full_on_ci_comes_back_stripped_and_in_declared_order():
    data = full_data(full_on_ci=[" web-tests ", "tests"])
    assert stack.full_on_ci(data, "x") == ("web-tests", "tests")


def test_without_full_on_ci_no_check_is_named():
    assert stack.full_on_ci({"checks": {"tests": "pytest"}}, "x") == ()


@pytest.mark.parametrize(
    ("changes", "drop", "says"),
    [
        ({"full_on_ci": []}, (), "`full_on_ci` is declared empty"),
        ({"full_on_ci": None}, (), "`full_on_ci` is declared empty"),
        ({"full_on_ci": "web-tests"}, (), "expected `full_on_ci`, a list of check names"),
        ({"full_on_ci": {"web-tests": 1}}, (), "expected `full_on_ci`, a list of check names"),
        ({"full_on_ci": ["  "]}, (), "expected non-blank check names under `full_on_ci`"),
        ({"full_on_ci": [3]}, (), "expected non-blank check names under `full_on_ci`"),
        ({}, ("ci",), "`full_on_ci` requires `ci`"),
        ({}, ("affected_checks",), "`full_on_ci` requires `affected_checks`"),
        (
            {"full_on_ci": ["ghost"]},
            ("affected_checks",),
            "`full_on_ci` requires `affected_checks`",
        ),
        (
            {"full_on_ci": ["web-tests", " web-tests "]},
            (),
            "'web-tests' is declared twice under `full_on_ci`",
        ),
        (
            {"full_on_ci": ["ghost"]},
            (),
            "'ghost' under `full_on_ci` is not a check declared under `checks`",
        ),
        (
            {"affected_checks": {"tests": "pytest --base {base}"}},
            (),
            "'web-tests' under `full_on_ci` is not a check declared under `affected_checks`",
        ),
        (
            {"affected_checks": {"web-tests": "vitest"}},
            (),
            "under `affected_checks` has no {base} token",
        ),
    ],
    ids=[
        "empty-list",
        "no-value",
        "string",
        "mapping",
        "blank",
        "not-a-string",
        "no-ci",
        "no-affected_checks",
        "no-affected_checks-wins-over-an-unknown-name",
        "duplicate",
        "not-under-checks",
        "not-under-affected_checks",
        "malformed-affected_checks",
    ],
)
def test_a_broken_full_on_ci_fails_at_load(changes, drop, says):
    data = full_data(**{"full_on_ci": ["web-tests"], **changes})
    for key in drop:
        del data[key]
    with pytest.raises(ValueError) as refusal:
        stack.full_on_ci(data, "the-source")
    assert str(refusal.value).startswith("the-source: ")
    assert says in str(refusal.value)


def test_full_on_ci_never_adds_the_docs_check():
    data = full_data(
        full_on_ci=["web-tests"], docs={"generate": "make docs", "paths": ["docs/gen/**"]}
    )
    assert stack.full_on_ci(data, "x") == ("web-tests",)


# --- ci_dispatch (GH-462) ------------------------------------------------------------------


def dispatch_data(entry=None, **more):
    return {
        "checks": {"tests": "pytest"},
        "ci": ["ci-ok"],
        "ci_dispatch": {"workflow": "ci.yml", "sha_input": "sha"} if entry is None else entry,
        **more,
    }


def refuse_dispatch(data, match):
    with pytest.raises(ValueError, match=match):
        stack.ci_dispatch(data, "stack.yaml")


def test_a_stack_without_ci_dispatch_declares_none():
    assert stack.ci_dispatch({"checks": {"tests": "pytest"}, "ci": ["ci-ok"]}, "x") is None
    assert stack.ci_dispatch({"checks": {"tests": "pytest"}}, "x") is None


def test_a_declared_ci_dispatch_is_a_frozen_pair_and_a_key_the_file_may_declare():
    found = stack.ci_dispatch(dispatch_data(), "x")
    assert found == stack.CiDispatch(workflow="ci.yml", sha_input="sha")
    with pytest.raises(AttributeError):
        found.workflow = "other.yml"  # type: ignore[misc]
    assert "ci_dispatch" in stack.KEYS
    stack.checks(dispatch_data(), "x")  # an unknown key would raise here


def test_a_yaml_extension_and_surrounding_blanks_are_accepted_and_trimmed():
    entry = {"workflow": " build.yaml ", "sha_input": " head "}
    assert stack.ci_dispatch(dispatch_data(entry), "x") == stack.CiDispatch("build.yaml", "head")


@pytest.mark.parametrize("sub_key", ["workflow", "sha_input"])
def test_a_missing_sub_key_is_refused(sub_key):
    entry = {"workflow": "ci.yml", "sha_input": "sha"}
    del entry[sub_key]
    refuse_dispatch(dispatch_data(entry), rf"expected a non-empty `{sub_key}`")


@pytest.mark.parametrize("value", ["", "   ", None, 3, ["sha"]])
@pytest.mark.parametrize("sub_key", ["workflow", "sha_input"])
def test_an_empty_or_non_string_sub_key_is_refused(sub_key, value):
    entry = {"workflow": "ci.yml", "sha_input": "sha", sub_key: value}
    refuse_dispatch(dispatch_data(entry), rf"expected a non-empty `{sub_key}`")


def test_an_unknown_sub_key_under_ci_dispatch_is_refused():
    entry = {"workflow": "ci.yml", "sha_input": "sha", "extra": 1}
    refuse_dispatch(dispatch_data(entry), r"unknown key\(s\) extra under `ci_dispatch`")


@pytest.mark.parametrize(
    "workflow",
    [".github/workflows/ci.yml", "sub/ci.yml", "../ci.yml", "ci", "ci.json", "ci.yml.bak", ".yml"],
)
def test_a_workflow_that_is_not_a_bare_yaml_file_name_is_refused(workflow):
    entry = {"workflow": workflow, "sha_input": "sha"}
    refuse_dispatch(dispatch_data(entry), r"`workflow` under `ci_dispatch`")


@pytest.mark.parametrize("bad", [None, {}, [], "ci.yml", ["workflow", "sha_input"]])
def test_an_empty_or_misshapen_ci_dispatch_is_refused(bad):
    data = dispatch_data()
    data["ci_dispatch"] = bad
    refuse_dispatch(data, r"`ci_dispatch`")


def test_ci_dispatch_without_ci_is_refused():
    data = dispatch_data()
    del data["ci"]
    refuse_dispatch(data, r"`ci_dispatch` requires `ci`")


def test_generated_keeps_each_glob_stripped_in_file_order():
    declared = {"generated": [" web/src/api/*.ts ", "proto/gen/**"]}
    assert stack.generated(declared, "x") == ("web/src/api/*.ts", "proto/gen/**")


def test_a_product_that_declares_no_generated_reads_an_empty_tuple():
    assert stack.generated({"checks": {"tests": "pytest"}}, "x") == ()
    assert "generated" in stack.KEYS


@pytest.mark.parametrize(
    "glob",
    ["*", "**", "**/*", "*.ts", "/abs/gen", "../up/gen"]
    + [f"{root}/x" for root in stack.DOCS_PROTECTED_ROOTS],
)
def test_a_generated_glob_that_matches_everything_or_overlaps_a_protected_root_is_refused(glob):
    with pytest.raises(ValueError, match=r"`generated` is refused"):
        stack.generated({"generated": [glob]}, "stack.yaml")


@pytest.mark.parametrize("value", [[], "web/gen", [3], [""], {"a": "b"}])
def test_a_generated_that_is_not_a_non_empty_list_of_globs_is_an_error(value):
    with pytest.raises(ValueError, match=r"`generated`"):
        stack.generated({"generated": value}, "stack.yaml")


BUILTIN_RISK_IDS = (
    "data-migration",
    "money-rounding",
    "authn-authz-sessions",
    "tenant-isolation",
    "user-data-deletion",
    "public-api-break",
)


def test_a_product_that_declares_no_risk_areas_has_none():
    assert stack.risk_areas({"checks": {"tests": "pytest"}}, "x") == ()


def test_risk_areas_keep_the_file_order_with_and_without_paths():
    data = {
        "risk_areas": [
            {
                "id": "billing",
                "description": "Invoices and payouts",
                "paths": ["app/billing/**", "*.sql"],
            },
            {"id": "search-index", "description": "  The search index  "},
        ]
    }
    assert stack.risk_areas(data, "x") == (
        stack.DeclaredRiskArea("billing", "Invoices and payouts", ("app/billing/**", "*.sql")),
        stack.DeclaredRiskArea("search-index", "The search index", ()),
    )


@pytest.mark.parametrize(
    "value",
    [
        None,
        [],
        "billing",
        {"id": "billing", "description": "x"},
        ["billing"],
        [{"description": "no id"}],
        [{"id": "", "description": "empty id"}],
        [{"id": 3, "description": "not a string"}],
        [{"id": "Billing", "description": "uppercase"}],
        [{"id": "billing_area", "description": "underscore"}],
        [{"id": "-billing", "description": "leading dash"}],
        [{"id": "billing--area", "description": "double dash"}],
        [{"id": "billing area", "description": "space"}],
        [{"id": "billing"}],
        [{"id": "billing", "description": ""}],
        [{"id": "billing", "description": "   "}],
        [{"id": "billing", "description": 4}],
        [{"id": "billing", "description": "two\nlines"}],
        [{"id": "billing", "description": "x", "paths": "app/**"}],
        [{"id": "billing", "description": "x", "paths": []}],
        [{"id": "billing", "description": "x", "paths": [""]}],
        [{"id": "billing", "description": "x", "paths": ["  "]}],
        [{"id": "billing", "description": "x", "paths": [3]}],
        [{"id": "billing", "description": "x", "owner": "me"}],
        [{"id": "billing", "description": "a"}, {"id": "billing", "description": "b"}],
    ],
)
def test_a_risk_areas_declaration_of_the_wrong_shape_is_refused_naming_the_key(value):
    with pytest.raises(ValueError, match=r"`risk_areas`"):
        stack.risk_areas({"risk_areas": value}, "stack.yaml")


@pytest.mark.parametrize("builtin", BUILTIN_RISK_IDS)
def test_a_risk_area_may_not_reuse_a_built_in_risk_id(builtin):
    data = {"risk_areas": [{"id": builtin, "description": "again"}]}
    with pytest.raises(ValueError, match=rf"{builtin}.*under `risk_areas`.*built-in"):
        stack.risk_areas(data, "stack.yaml")


def test_a_risk_area_error_names_the_offending_entry():
    data = {
        "risk_areas": [{"id": "ok", "description": "fine"}, {"id": "bad id", "description": "x"}]
    }
    with pytest.raises(ValueError, match=r"'bad id'"):
        stack.risk_areas(data, "stack.yaml")


def test_risk_areas_is_a_key_the_stack_knows_and_documents():
    assert "risk_areas" in stack.KEYS
    assert [ref.name for ref in stack.KEY_REFERENCE] == list(stack.KEYS)


def test_a_product_that_declares_no_security_paths_adds_no_glob():
    assert stack.security_paths({"checks": {"tests": "pytest"}}, "x") == {}


def test_security_paths_keep_the_file_order_with_each_glob_stripped():
    data = {"security_paths": {"tenant-data": [" src/billing/* "], "sign-in": ["a/*", "b/*"]}}

    found = stack.security_paths(data, "x")

    assert list(found.items()) == [
        ("tenant-data", ("src/billing/*",)),
        ("sign-in", ("a/*", "b/*")),
    ]


def test_security_paths_is_a_key_the_stack_knows():
    assert "security_paths" in stack.KEYS


def test_security_paths_present_but_empty_is_refused():
    for value in (None, {}):
        with pytest.raises(ValueError, match=r"stack.yaml: `security_paths`"):
            stack.security_paths({"security_paths": value}, "stack.yaml")


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (["src/*"], r"expected `security_paths` to be a mapping"),
        ({"billing": ["src/*"]}, r"'billing' under `security_paths` is not a security area"),
        ({"secrets": []}, r"'secrets' under `security_paths` needs a non-empty list"),
        ({"secrets": "ops/*"}, r"'secrets' under `security_paths` needs a non-empty list"),
        ({"secrets": [3]}, r"'secrets' under `security_paths` has 3, not a non-blank string"),
        ({"secrets": [" "]}, r"'secrets' under `security_paths` has ' ', not a non-blank string"),
        ({"secrets": ["a[b"]}, r"'secrets' under `security_paths` has 'a\[b', not a usable glob"),
    ],
    ids=[
        "not-a-mapping",
        "unknown-area",
        "empty-list",
        "not-a-list",
        "not-a-string",
        "blank",
        "bad",
    ],
)
def test_a_wrong_security_paths_is_refused_naming_the_entry_and_the_areas(value, message):
    with pytest.raises(ValueError, match=rf"stack.yaml: .*{message}") as refused:
        stack.security_paths({"security_paths": value}, "stack.yaml")

    for area in SECURITY_AREAS:
        assert area in str(refused.value)


def api_break_data(entry=None):
    return {
        "checks": {"tests": "pytest"},
        "api_break_line": (
            {"prefix": "Breaking-API:", "check": "docs", "step": "api_breaks"}
            if entry is None
            else entry
        ),
    }


def test_a_stack_without_api_break_line_declares_none():
    assert stack.api_break_line({"checks": {"tests": "pytest"}}, "x") is None


def test_a_declared_api_break_line_is_a_frozen_triple_and_a_known_key():
    found = stack.api_break_line(api_break_data(), "x")
    assert found == stack.ApiBreakLine("Breaking-API:", "docs", "api_breaks")
    with pytest.raises(AttributeError):
        found.prefix = "Other:"  # type: ignore[misc]
    assert "api_break_line" in stack.KEYS
    stack.checks(api_break_data(), "x")  # an unknown key would raise here


@pytest.mark.parametrize(
    ("entry", "match"),
    [
        ("Breaking-API:", "mapping of"),
        ({"prefix": "Breaking-API:", "check": "docs"}, "non-empty `step`"),
        ({"prefix": "Breaking-API:", "check": " ", "step": "s"}, "non-empty `check`"),
        ({"prefix": "", "check": "docs", "step": "s"}, "non-empty `prefix`"),
        ({"prefix": "Breaking-API", "check": "docs", "step": "s"}, "must end in `:`"),
        ({"prefix": "A:", "check": "docs", "step": "s", "extra": "x"}, "unknown key"),
        ({"prefix": "A:", "check": 3, "step": "s"}, "non-empty `check`"),
    ],
)
def test_an_invalid_api_break_line_fails_at_load(entry, match):
    with pytest.raises(ValueError, match=match):
        stack.api_break_line(api_break_data(entry), "stack.yaml")


@pytest.mark.parametrize(
    ("data", "known", "unknown"),
    [
        ({"checks": {"t": "x"}, "stacking": True}, {"checks": {"t": "x"}, "stacking": True}, ()),
        (
            {"checks": {"t": "x"}, "zz_future": 1, "aa_future": 2},
            {"checks": {"t": "x"}},
            ("aa_future", "zz_future"),
        ),
        ({"checks": {"t": "x"}}, {"checks": {"t": "x"}}, ()),
        ({"zz_future": 1}, {}, ("zz_future",)),
    ],
    ids=["only-known", "mixed", "no-unknown", "only-unknown"],
)
def test_split_declared_keeps_the_known_keys_and_names_the_unknown_sorted(data, known, unknown):
    assert stack.split_declared(data, "x") == (known, unknown)


@pytest.mark.parametrize(
    "data", [None, {}, ["checks"], "checks"], ids=["none", "empty", "list", "str"]
)
def test_split_declared_rejects_what_declared_rejects_a_non_empty_mapping(data):
    with pytest.raises(ValueError, match="x: expected a non-empty mapping"):
        stack.split_declared(data, "x")


def test_declared_stays_strict_about_an_unknown_top_level_key():
    with pytest.raises(ValueError, match=r"unknown key\(s\) zz_future"):
        stack.checks({"checks": {"t": "x"}, "zz_future": 1}, "x")


def test_a_key_nested_under_a_section_stays_strict_after_a_split():
    known, _ = stack.split_declared(
        {"ci_dispatch": {"workflow": "a.yml", "zz": 1}, "ci": ["j"]}, "x"
    )
    with pytest.raises(ValueError, match="unknown key"):
        stack.ci_dispatch(known, "x")


def test_not_declared_is_a_stack_unreadable_and_still_a_value_error():
    refusal = stack.not_declared("x")
    assert type(refusal) is stack.NotDeclared
    assert isinstance(refusal, stack.StackUnreadable)
    assert isinstance(refusal, ValueError)
