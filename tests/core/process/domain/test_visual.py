"""Which screens a diff makes due from `design.visual` (GH-1538). Every name, path and size
here is invented."""

from __future__ import annotations

from dataclasses import replace

import pytest

from agentic.core.process.domain import visual
from agentic.core.process.domain.design import Visual, VisualScreen, VisualSize


def _screen(name: str, *paths: str, states: tuple[str, ...] = ("idle", "busy")) -> VisualScreen:
    return VisualScreen(screen=name, paths=paths or (f"ui/{name}/**",), states=states)


def _declared(
    *screens: VisualScreen,
    paths: tuple[str, ...] = ("ui/**",),
    harness: tuple[str, ...] = ("ui/rig/**",),
    size: str = "narrow",
    theme: str = "dim",
) -> Visual:
    return Visual(
        paths=paths,
        sizes=(VisualSize(name=size, width=11, height=22),),
        themes=(theme,),
        capture="snap-it",
        criteria="notes/criteria.md",
        examples="notes/examples.md",
        screens=screens,
        harness=harness,
    )


def test_no_declaration_at_base_gives_an_empty_result():
    head = _declared(_screen("alpha"))

    result = visual.due({"ui/alpha/a.x": "added"}, None, head, ["ui/alpha/b.x"])

    assert result == visual.Due()


def test_a_missing_head_keeps_every_base_screen():
    base = _declared(_screen("alpha"), _screen("beta"))

    result = visual.due({"ui/shared/a.x": "modified"}, base, None, ["ui/shared/a.x"])

    assert [screen.screen for screen in result.sample] == ["alpha", "beta"]


@pytest.mark.parametrize("status", ["added", "modified", "type_changed", "deleted"])
def test_a_claimed_file_makes_its_screen_due_in_full_under_a_missing_head(status):
    base = _declared(_screen("alpha"), _screen("beta"))

    result = visual.due({"ui/alpha/a.x": status}, base, None, ["ui/beta/b.x"])

    assert result.full == (visual.DueScreen("alpha", ("idle", "busy")),)
    assert result.sample == ()
    assert result.unclaimed == ()


def test_only_files_under_the_base_paths_count():
    base = _declared(_screen("alpha"))
    head = _declared(_screen("alpha", "elsewhere/**"), paths=("ui/**", "elsewhere/**"))

    result = visual.due({"elsewhere/a.x": "added", "other/b.x": "modified"}, base, head, [])

    assert (result.full, result.sample, result.unclaimed) == ((), (), ())


def test_harness_is_reported_alone_even_under_the_paths_and_with_nothing_else_changed():
    base = _declared(_screen("alpha", "ui/**"), harness=("ui/rig/**", "tools/**"))
    changes: dict[str, visual.Status] = {
        "ui/rig/z.x": "added",
        "tools/a.x": "modified",
        "ui/rig/b.x": "deleted",
    }

    result = visual.due(changes, base, None, ["ui/rig/b.x"])

    assert result == replace(
        visual.due({}, base, None, []), harness=("tools/a.x", "ui/rig/b.x", "ui/rig/z.x")
    )
    assert (result.full, result.sample, result.unclaimed) == ((), (), ())


def test_an_added_file_claimed_at_head_makes_that_screen_due_in_full():
    base = _declared(_screen("alpha"))
    head = _declared(_screen("alpha"), _screen("beta", states=("lit",)))

    result = visual.due({"ui/beta/new.x": "added"}, base, head, [])

    assert result.full == (visual.DueScreen("beta", ("lit",)),)
    assert (result.sample, result.unclaimed) == ((), ())


def test_an_added_file_nobody_claims_is_reported_and_makes_nothing_due():
    base = _declared(_screen("alpha"))
    changes: dict[str, visual.Status] = {"ui/loose/b.x": "added", "ui/loose/a.x": "added"}

    result = visual.due(changes, base, base, [])

    assert result.unclaimed == ("ui/loose/a.x", "ui/loose/b.x")
    assert (result.full, result.sample) == ((), ())


def test_an_existing_file_nobody_claims_makes_every_screen_due_as_a_sample():
    base = _declared(_screen("alpha"), _screen("beta", states=("lit", "off")))
    head = _declared(
        _screen("gamma", states=("new", "old")), _screen("alpha"), _screen("delta", states=("lit",))
    )

    result = visual.due({"ui/shared/a.x": "modified"}, base, head, ["ui/shared/a.x"])

    assert result.sample == (
        visual.DueScreen("alpha", ("idle",)),
        visual.DueScreen("beta", ("lit",)),
        visual.DueScreen("gamma", ("new",)),
        visual.DueScreen("delta", ("lit",)),
    )
    assert (result.full, result.unclaimed) == ((), ())


def test_a_head_entry_cannot_claim_an_existing_file():
    base = _declared(_screen("alpha"))
    head = _declared(_screen("alpha"), _screen("beta", "ui/shared/**"))

    result = visual.due({"ui/shared/a.x": "modified"}, base, head, ["ui/shared/a.x"])

    assert result.full == ()
    assert [screen.screen for screen in result.sample] == ["alpha", "beta"]


def test_a_claimed_file_and_a_shared_file_give_one_screen_in_full_and_the_rest_sampled():
    base = _declared(_screen("alpha"), _screen("beta"), _screen("gamma"))
    changes: dict[str, visual.Status] = {"ui/beta/a.x": "modified", "ui/shared/a.x": "deleted"}

    result = visual.due(changes, base, base, ["ui/beta/a.x", "ui/shared/a.x"])

    assert [screen.screen for screen in result.full] == ["beta"]
    assert [screen.screen for screen in result.sample] == ["alpha", "gamma"]


def test_a_screen_in_both_declarations_comes_out_once_with_the_base_states_first():
    base = _declared(_screen("alpha", "ui/old/**", states=("b", "a")))
    head = _declared(_screen("alpha", "ui/new/**", states=("c", "a")))

    by_base_path = visual.due({"ui/old/x.x": "modified"}, base, head, ["ui/old/x.x"])
    by_head_path = visual.due({"ui/new/x.x": "added"}, base, head, [])
    existing = visual.due({"ui/new/x.x": "modified"}, base, head, ["ui/new/x.x"])

    merged = visual.DueScreen("alpha", ("b", "a", "c"))
    assert by_base_path.full == by_head_path.full == (merged,)
    assert existing.full == ()
    assert existing.sample == (visual.DueScreen("alpha", ("b",)),)


def test_screen_names_are_joined_exactly():
    base = _declared(_screen("alpha"))
    head = _declared(_screen("Alpha", "ui/alpha/**"))

    result = visual.due({"ui/alpha/x.x": "added"}, base, head, [])

    assert [screen.screen for screen in result.full] == ["alpha", "Alpha"]


@pytest.mark.parametrize(
    ("changes", "expected_full"),
    [
        ({"ui/alpha/a.x": "deleted"}, ["alpha"]),
        ({"ui/alpha/a.x": "deleted", "ui/alpha/b.x": "deleted"}, []),
        ({"ui/alpha/a.x": "modified"}, ["alpha"]),
    ],
    ids=["one-of-two-deleted", "both-deleted", "changed"],
)
def test_a_screen_removed_at_head_is_dropped_only_when_all_it_claimed_is_deleted(
    changes, expected_full
):
    base = _declared(_screen("alpha"), _screen("beta"))
    head = _declared(_screen("beta"))

    result = visual.due(changes, base, head, ["ui/alpha/a.x", "ui/alpha/b.x", "ui/beta/a.x"])

    assert [screen.screen for screen in result.full] == expected_full
    assert (result.sample, result.unclaimed) == ((), ())


@pytest.mark.parametrize(
    ("alpha_files", "sampled"),
    [(["ui/alpha/a.x"], ["beta"]), ([], ["alpha", "beta"])],
    ids=["all-deleted", "claimed-nothing"],
)
def test_a_dropped_screen_is_not_sampled_and_one_that_claimed_nothing_is_kept(alpha_files, sampled):
    base = _declared(_screen("alpha"), _screen("beta"))
    head = _declared(_screen("beta"))
    changes: dict[str, visual.Status] = {path: "deleted" for path in alpha_files}
    changes["ui/shared/a.x"] = "modified"

    result = visual.due(changes, base, head, [*alpha_files, "ui/shared/a.x"])

    assert [screen.screen for screen in result.sample] == sampled
    assert result.full == ()


def test_a_screen_still_declared_at_head_is_never_dropped():
    base = _declared(_screen("alpha"))

    result = visual.due({"ui/alpha/a.x": "deleted"}, base, base, ["ui/alpha/a.x"])

    assert result.full == (visual.DueScreen("alpha", ("idle", "busy")),)


@pytest.mark.parametrize(
    ("status", "states"),
    [("modified", ("gone", "kept", "added")), ("deleted", ("kept", "added"))],
    ids=["files-alive", "files-deleted"],
)
def test_a_state_removed_at_head_stays_unless_all_its_screen_files_are_deleted(status, states):
    base = _declared(_screen("alpha", states=("gone", "kept")), _screen("beta"))
    head = _declared(_screen("alpha", states=("added", "kept")), _screen("beta"))
    changes: dict[str, visual.Status] = {"ui/alpha/a.x": status, "ui/shared/a.x": "modified"}

    result = visual.due(changes, base, head, ["ui/alpha/a.x", "ui/shared/a.x"])

    assert result.full == (visual.DueScreen("alpha", states),)
    assert result.sample == (visual.DueScreen("beta", ("idle",)),)


@pytest.mark.parametrize(
    ("files", "deleted", "expected"),
    [
        (["ui/alpha/a.x", "ui/rig/alpha.x"], "ui/alpha/a.x", []),
        (["ui/rig/alpha.x"], "ui/rig/alpha.x", ["alpha"]),
        (["notes/alpha.x"], "notes/alpha.x", ["alpha"]),
    ],
    ids=["harness-left-beside", "only-harness", "outside-paths"],
)
def test_the_claimed_files_are_those_under_both_paths_and_outside_harness(files, deleted, expected):
    base = _declared(_screen("alpha", "ui/alpha/**", "ui/rig/**", "notes/**"), _screen("beta"))
    head = _declared(_screen("beta"))
    changes: dict[str, visual.Status] = {deleted: "deleted", "ui/shared/a.x": "modified"}

    result = visual.due(changes, base, head, files)

    assert [screen.screen for screen in result.sample] == [*expected, "beta"]
    assert result.full == ()


def test_a_new_file_of_a_dropped_screen_is_neither_due_nor_unclaimed():
    """Known limit (ADR-0123): claims are computed before drops."""
    base = _declared(_screen("alpha"), _screen("beta"))
    head = _declared(_screen("beta"))
    changes: dict[str, visual.Status] = {"ui/alpha/a.x": "deleted", "ui/alpha/new.x": "added"}

    result = visual.due(changes, base, head, ["ui/alpha/a.x"])

    assert (result.full, result.sample, result.unclaimed) == ((), (), ())


def test_sizes_and_themes_come_from_base_only():
    base = _declared(_screen("alpha"))
    head = _declared(_screen("alpha"), size="wide", theme="bright")

    result = visual.due({}, base, head, [])

    assert (result.sizes, result.themes) == (base.sizes, ("dim",))


def test_the_order_of_changes_and_base_files_does_not_change_the_result():
    base = _declared(_screen("alpha"), _screen("beta"), _screen("gamma"))
    head = _declared(_screen("delta"), _screen("gamma"))
    changes: list[tuple[str, visual.Status]] = [
        ("ui/beta/a.x", "deleted"),
        ("ui/gamma/a.x", "modified"),
        ("ui/shared/a.x", "modified"),
        ("ui/loose/b.x", "added"),
        ("ui/loose/a.x", "added"),
        ("ui/rig/b.x", "added"),
        ("ui/rig/a.x", "added"),
    ]
    base_files = ["ui/alpha/a.x", "ui/beta/a.x", "ui/gamma/a.x", "ui/shared/a.x"]

    forward = visual.due(dict(changes), base, head, base_files)
    backward = visual.due(dict(reversed(changes)), base, head, base_files[::-1])

    assert forward == backward
    assert [screen.screen for screen in forward.full] == ["gamma"]
    assert [screen.screen for screen in forward.sample] == ["alpha", "delta"]
    assert forward.unclaimed == ("ui/loose/a.x", "ui/loose/b.x")
    assert forward.harness == ("ui/rig/a.x", "ui/rig/b.x")


@pytest.mark.parametrize(
    ("path", "unclaimed"),
    [("ui/top.x", ("ui/top.x",)), ("ui/deep/top.x", ())],
    ids=["same-segment", "across-slash"],
)
def test_a_star_does_not_cross_a_slash(path, unclaimed):
    base = _declared(_screen("alpha"), paths=("ui/*",))

    assert visual.due({path: "added"}, base, base, []).unclaimed == unclaimed
