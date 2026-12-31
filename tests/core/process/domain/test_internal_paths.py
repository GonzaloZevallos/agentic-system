"""GH-1457: the pure verdict of the internal task path (`domain/internal_paths.py`)."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from agentic.core.knowledge.domain.design_direction import DESIGN_DIRECTION, MOODBOARD_DIR
from agentic.core.process.domain import internal_paths as ip
from agentic.core.process.domain.design import Capture

# Paths of merged apostrophe pull requests, read with `gh api .../pulls/<n>/files`. A list
# marked "part" leaves out the other files of that diff; the statuses are the real ones.
PR_1729 = ("docs/product/onboarding.md", "docs/product/stock.md")
PR_1197 = ("DESIGN_STANDARDS.md", "web/src/styles/tokens.css")  # part, all modified
PR_824 = ("WRITING_STANDARDS.md", "docs/product/writing-standards.md")
PR_1727 = (DESIGN_DIRECTION, "web/src/components/feedback.ts")  # part, all modified
PR_1731 = (
    "web/src/screens/ventas/NewSaleSheetHost.landing.test.tsx",  # added
    "web/src/test/newSaleHost.tsx",  # modified
)
PR_1722 = (
    "CONTEXT.md",  # modified
    "app/sales/application/errors.py",  # modified
    "app/sales/domain/save_key.py",  # added
    "tests/sales/test_save_key_domain.py",  # added
)
PR_1707 = (  # all modified
    "app/results/application/read_panel.py",
    "app/results/domain/buckets.py",
    "app/results/domain/figures.py",
    "app/results/domain/period_figures.py",
    "tests/results/domain/test_gift_pending_by_unit.py",
    "tests/results/domain/test_sold_by_unit.py",
    "tests/results/test_period_figures.py",
    "tests/results/test_sold_by_unit_use_cases.py",
    "tests/results/test_units_in_figures.py",
)
PR_1754 = tuple(  # all modified
    f"web/e2e/{name}"
    for name in (
        "bulkBasis.spec.ts",
        "customers.spec.ts",
        "expenseLeaveOverSale.spec.ts",
        "helpers/sale.ts",
        "insets.spec.ts",
        "leaveWithBack.spec.ts",
        "nuevaVentaTelefono.spec.ts",
        "paymentMethods.spec.ts",
        "pressed.spec.ts",
        "sales.spec.ts",
        "tapBudget.spec.ts",
        "ventasLinea.spec.ts",
        "ventasTelefono.spec.ts",
    )
)
DELETED_TEST = "web/src/architecture/customerTypeaheadUnrouted.test.ts"
PR_1660 = (DELETED_TEST, "web/src/copy/sales.ts")  # part: a delete and a modify
RENAMED_FROM = "web/src/components/useDeferredBlur.test.tsx"
RENAMED_TO = "web/src/components/useDeferredBlur.test.ts"
PR_1576_CODE = "web/src/components/useDeferredBlur.ts"  # modified
PR_1576 = (RENAMED_TO, RENAMED_FROM, PR_1576_CODE)  # part: the rename as add plus delete
# The images and directories are real ones of apostrophe's tree.
CAPTURE_IMAGE = "docs/design/redesign/01-hoy.png"
COMPUTER_IMAGE = "docs/design/redesign/compu/01-hoy.png"
HOST = "web/src/test/newSaleHost.tsx"

ALLOW = ip.InternalAllow(
    tests=("tests/**", "web/e2e/**", "web/src/**/*.test.ts", "web/src/**/*.test.tsx"),
    other=("app/**", "docs/design/**", "web/src/**"),
)


def _allowing(pattern, *, as_tests=False):
    """`ALLOW` plus one more glob in one of its two lists."""
    if as_tests:
        return ip.InternalAllow((*ALLOW.tests, pattern), ALLOW.other)
    return ip.InternalAllow(ALLOW.tests, (*ALLOW.other, pattern))


def _design(*, prototype="scripts/design", image=CAPTURE_IMAGE, paths=("web/e2e/*.ts",), visual=()):
    return ip.design_veto(prototype, [Capture(image, "Home", paths)], visual)


@dataclass(frozen=True)
class Case:
    touched: tuple[str, ...] | None
    expected: object
    preexisting: tuple[str, ...] | None = ()
    veto: ip.Veto = ip.Veto()
    allow: ip.InternalAllow = ALLOW


REFUSED = {
    "empty": " ",
    "backslash": "app\\x",
    "absolute": "/app/**",
    "parent": "app/../web/**",
    "unclosed_bracket": "app/[x",
    "matches_all": "**",
    "wildcard_root": "**/*.py",
}

CASES = {
    "fixed-veto-product-docs": Case(PR_1729, ip.Visible(PR_1729[0], "veto"), PR_1729),
    "fixed-veto-design-standards": Case(PR_1197, ip.Visible(PR_1197[0], "veto"), PR_1197),
    "fixed-veto-writing-standards": Case(PR_824, ip.Visible(PR_824[0], "veto"), PR_824),
    "design-direction-file": Case(PR_1727, ip.Visible(DESIGN_DIRECTION, "veto"), PR_1727),
    # apostrophe has no moodboard file yet: the name is composed from knowledge's directory.
    "moodboard-file": Case(
        (f"{MOODBOARD_DIR}ref.md",), ip.Visible(f"{MOODBOARD_DIR}ref.md", "veto")
    ),
    "veto-wins-over-allow": Case(
        (HOST, CAPTURE_IMAGE), ip.Visible(CAPTURE_IMAGE, "veto"), (HOST,), veto=_design()
    ),
    "prototype-nested-file": Case(
        (COMPUTER_IMAGE,),
        ip.Visible(COMPUTER_IMAGE, "veto"),
        veto=_design(prototype="docs/design/redesign"),
    ),
    "prototype-dot-vetoes-everything": Case(
        (HOST,), ip.Visible(HOST, "veto"), veto=_design(prototype=".")
    ),
    "unlisted": Case(PR_1722, ip.Visible("CONTEXT.md", "unlisted"), PR_1722[:2]),
    "both-allow-lists-empty": Case(
        PR_1729[::-1],
        ip.Visible(PR_1729[0], "unlisted"),
        allow=ip.InternalAllow((), ()),
    ),
    "new-tests-with-code": Case(PR_1722, ip.Internal(), PR_1722[:2], allow=_allowing("CONTEXT.md")),
    "tests-rewritten-by-modify": Case(PR_1707, ip.Visible(PR_1707[4], "tests_rewritten"), PR_1707),
    "tests-rewritten-by-delete": Case(
        PR_1660, ip.Visible(DELETED_TEST, "tests_rewritten"), PR_1660
    ),
    "tests-rewritten-by-rename": Case(
        PR_1576, ip.Visible(RENAMED_FROM, "tests_rewritten"), (RENAMED_FROM, PR_1576_CODE)
    ),
    "pure-test-refactor": Case(PR_1754, ip.Internal(), PR_1754),
    "touched-unread": Case(None, ip.Unreadable()),
    "touched-empty": Case((), ip.Unreadable()),
    "preexisting-unread": Case(PR_1731, ip.Unreadable(), None),
    "preexisting-not-a-subset": Case(PR_1731, ip.Unreadable(), (CAPTURE_IMAGE,)),
    **{
        f"allow-other-refused-{reason}": Case(PR_1731, ip.Unreadable(), allow=_allowing(pattern))
        for reason, pattern in REFUSED.items()
    },
    "allow-tests-refused": Case(
        PR_1731, ip.Unreadable(), allow=_allowing(REFUSED["wildcard_root"], as_tests=True)
    ),
    "veto-glob-refused": Case(PR_1731, ip.Unreadable(), veto=_design(prototype="/abs")),
    "prototype-file": Case(
        ("scripts/design/screens.json",),
        ip.Visible("scripts/design/screens.json", "veto"),
        veto=_design(),
    ),
    "prototype-directory-itself": Case(
        ("scripts/design",), ip.Visible("scripts/design", "veto"), veto=_design()
    ),
    "capture-image": Case((CAPTURE_IMAGE,), ip.Visible(CAPTURE_IMAGE, "veto"), veto=_design()),
    "capture-paths-glob": Case(
        PR_1731, ip.Visible(PR_1731[0], "veto"), veto=_design(paths=("web/src/screens/*.tsx",))
    ),
    "capture-single-star-crosses-slash": Case(
        (HOST,), ip.Visible(HOST, "veto"), veto=_design(paths=("web/*.tsx",))
    ),
    "capture-paths-are-normalised": Case(
        (HOST,), ip.Visible(HOST, "veto"), veto=_design(paths=("./web/src//*.tsx",))
    ),
    "capture-without-paths-vetoes-everything": Case(
        (HOST,), ip.Visible(HOST, "veto"), veto=_design(paths=())
    ),
    "bracket-in-capture-image": Case(
        ("docs/design/home[1].png",),
        ip.Visible("docs/design/home[1].png", "veto"),
        veto=_design(image="docs/design/home[1].png"),
    ),
    "bracket-in-prototype": Case(
        ("design[v2]/Home.html",),
        ip.Visible("design[v2]/Home.html", "veto"),
        veto=_design(prototype="design[v2]"),
    ),
    # The globs of `design.visual`: its `paths`, then its `harness`.
    "visual-paths-glob": Case(
        ("app/lobby/view.py",),
        ip.Visible("app/lobby/view.py", "veto"),
        veto=_design(visual=("app/lobby/**", "app/shots/**")),
    ),
    "visual-harness-outside-paths": Case(
        ("app/shots/take.py",),
        ip.Visible("app/shots/take.py", "veto"),
        veto=_design(visual=("app/lobby/**", "app/shots/**")),
    ),
    "visual-single-star-stays-in-its-segment": Case(
        ("app/lobby/parts/view.py",), ip.Internal(), veto=_design(visual=("app/*",))
    ),
    "visual-bare-directory-matches-only-itself": Case(
        ("app/lobby/view.py",), ip.Internal(), veto=_design(visual=("app/lobby",))
    ),
    "no-visual-globs": Case(("app/lobby/view.py",), ip.Internal(), veto=_design(visual=())),
}


@pytest.mark.parametrize("case", [pytest.param(case, id=name) for name, case in CASES.items()])
def test_verdict(case):
    result = ip.verdict(case.allow, case.veto, case.touched, case.preexisting)
    assert result == case.expected
