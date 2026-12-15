"""Design sizes: what a diff takes over a module or function cap, marked when the reviewed head
already showed it, and the one fixed line when nothing is over."""

from agentic.core.process.domain import design_size as ds
from agentic.core.process.domain.design_size import Texts


def module_of(lines: int) -> str:
    return "x = 1\n" * lines


def function_of(name: str, lines: int, indent: str = "") -> str:
    body = "".join(f"{indent}    y = {n}\n" for n in range(lines - 1))
    return f"{indent}def {name}():\n{body}"


def one(base, head, reviewed=None, path="agentic/a.py") -> tuple[ds.Flag, ...]:
    return ds.flags([Texts(path, base, head, reviewed)])


def test_a_module_that_goes_over_the_cap_is_a_crossing():
    [flag] = one(module_of(ds.MODULE_LINES_MAX), module_of(ds.MODULE_LINES_MAX + 5))
    assert (flag.subject, flag.kind, flag.before, flag.after) == (
        ds.MODULE,
        ds.CROSSING,
        ds.MODULE_LINES_MAX,
        ds.MODULE_LINES_MAX + 5,
    )


def test_a_new_file_over_the_cap_is_a_crossing_with_no_before():
    [flag] = one(None, module_of(ds.MODULE_LINES_MAX + 1))
    assert (flag.kind, flag.before) == (ds.CROSSING, None)


def test_an_over_cap_module_that_grew_is_growth_and_one_that_did_not_is_nothing():
    over = ds.MODULE_LINES_MAX + 10
    [flag] = one(module_of(over), module_of(over + 3))
    assert (flag.kind, flag.before, flag.after) == (ds.GROWTH, over, over + 3)
    assert one(module_of(over), module_of(over)) == ()
    assert one(module_of(over), module_of(over - 4)) == ()


def test_a_module_at_or_under_the_cap_is_nothing():
    assert one(module_of(10), module_of(ds.MODULE_LINES_MAX)) == ()


def test_a_new_function_over_the_cap_is_a_crossing():
    [flag] = one("", function_of("big", ds.FUNCTION_LINES_MAX + 1))
    assert (flag.subject, flag.kind, flag.before, flag.after) == (
        "big",
        ds.CROSSING,
        None,
        ds.FUNCTION_LINES_MAX + 1,
    )


def test_a_function_that_grew_past_the_cap_is_a_crossing_and_an_over_cap_one_that_grew_is_growth():
    cap = ds.FUNCTION_LINES_MAX
    [crossing] = one(function_of("f", cap), function_of("f", cap + 2))
    assert (crossing.kind, crossing.before) == (ds.CROSSING, cap)
    [growth] = one(function_of("f", cap + 5), function_of("f", cap + 9))
    assert (growth.kind, growth.before, growth.after) == (ds.GROWTH, cap + 5, cap + 9)
    assert one(function_of("f", cap + 5), function_of("f", cap + 5)) == ()


def test_methods_are_named_by_qualname_and_a_nested_function_is_measured_apart():
    cap = ds.FUNCTION_LINES_MAX
    inner = function_of("inner", cap + 1, indent="        ")
    source = f"class K:\n    def m(self):\n{inner}"
    names = {flag.subject: flag.after for flag in one(None, source)}
    assert names == {"K.m.<locals>.inner": cap + 1, "K.m": cap + 2}


def test_a_decorator_line_is_not_part_of_the_function():
    cap = ds.FUNCTION_LINES_MAX
    source = "@staticmethod\n" + function_of("f", cap)
    assert one(None, source) == ()


def test_unparseable_source_is_unmeasured_for_functions_but_still_counted_in_lines():
    broken = "def f(:\n" + module_of(ds.MODULE_LINES_MAX)
    files = [Texts("agentic/a.py", module_of(3), broken, None)]
    [flag] = ds.flags(files)
    assert flag.subject == ds.MODULE
    assert ds.unparseable(files) == ("agentic/a.py",)
    assert "`agentic/a.py` (does not parse)" in ds.block(files)


def test_a_crossing_the_reviewed_head_already_showed_is_marked_even_if_it_grew_since():
    cap = ds.FUNCTION_LINES_MAX
    [flag] = one(function_of("f", cap), function_of("f", cap + 4), function_of("f", cap + 2))
    assert flag.reviewed
    [fresh] = one(function_of("f", cap), function_of("f", cap + 4), function_of("f", cap))
    assert not fresh.reviewed
    [none] = one(function_of("f", cap), function_of("f", cap + 4), None)
    assert not none.reviewed


def test_a_growth_is_marked_only_when_nothing_grew_since_the_reviewed_head():
    cap = ds.FUNCTION_LINES_MAX
    base = function_of("f", cap + 5)
    [same] = one(base, function_of("f", cap + 9), function_of("f", cap + 9))
    assert same.reviewed
    [moved] = one(base, function_of("f", cap + 12), function_of("f", cap + 9))
    assert not moved.reviewed


def test_the_block_lists_only_what_the_diff_takes_over_a_cap_with_figures_and_marks():
    cap = ds.FUNCTION_LINES_MAX
    files = [
        Texts("agentic/a.py", function_of("f", cap), function_of("f", cap + 1), None),
        Texts("agentic/b.py", function_of("g", 3), function_of("g", 5), None),
        Texts(
            "agentic/c.py",
            function_of("h", cap),
            function_of("h", cap + 1),
            function_of("h", cap + 1),
        ),
    ]
    text = ds.block(files, skipped=("agentic/z.py",))
    assert text.startswith(f"## {ds.HEADING}\n")
    assert f"{ds.MODULE_LINES_MAX} lines for a module and {cap} for a function" in text
    assert (
        f"- `agentic/a.py` function `f` crosses the cap of {cap} lines: {cap} -> {cap + 1}" in text
    )
    assert f"{cap} -> {cap + 1} ({ds.REVIEWED_MARK})" in text
    assert "agentic/b.py" not in text
    assert "`agentic/z.py` (past the file limit, not read)" in text


def test_the_block_with_nothing_over_is_one_fixed_line():
    text = ds.block([Texts("agentic/a.py", function_of("f", 3), function_of("f", 5), None)])
    assert text == (
        f"## {ds.HEADING}\n\nNo touched module or function is over a cap of "
        f"{ds.MODULE_LINES_MAX} lines for a module and {ds.FUNCTION_LINES_MAX} for a function."
    )
    assert ds.block([]) == text


def test_the_unavailable_block_claims_nothing():
    text = ds.unavailable()
    assert text.startswith(f"## {ds.HEADING}") and "Not measured" in text
    assert "No touched" not in text
