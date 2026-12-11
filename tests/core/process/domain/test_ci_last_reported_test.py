"""GH-1420: `ci.last_reported_test` and `ci.job_ids`, the two pure readers the hung job line of the
Developer excerpt stands on. The fixture is synthetic (no role has gh) until the real log of
apostrophe#1280 replaces it."""

from pathlib import Path

import pytest

from agentic.core.process.domain import ci

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "ci_logs"
KEY = "[chromium] › e2e/a.spec.ts:1:1 › a › one"


def line(mark: str, n: int, title: str, timing: str = "(1.0s)") -> str:
    return f"  {mark}  {n} [chromium] › e2e/{title} {timing}"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(
            "\n".join(line("✓", n, f"a.spec.ts:{n}:1 › t{n}") for n in (1, 2, 3)),
            "[chromium] › e2e/a.spec.ts:3:1 › t3",
            id="the last of three checks",
        ),
        pytest.param(
            line("✘", 1, "a.spec.ts:1:1 › old") + "\n" + line("✓", 2, "a.spec.ts:2:1 › new"),
            "[chromium] › e2e/a.spec.ts:2:1 › new",
            id="an old cross then a check gives the check",
        ),
        pytest.param(
            line("✓", 1, "a.spec.ts:1:1 › old") + "\n" + line("✘", 2, "a.spec.ts:2:1 › new"),
            "[chromium] › e2e/a.spec.ts:2:1 › new",
            id="a cross counts as reported",
        ),
        pytest.param("no tests here\n##[error]cancelled", None, id="none"),
        pytest.param("", None, id="empty"),
        pytest.param(
            line("✓", 1, "a.spec.ts:1:1 › t (retry #2)", "(2.5s)"),
            "[chromium] › e2e/a.spec.ts:1:1 › t",
            id="the timing goes once and a retry suffix after it",
        ),
        pytest.param(
            line("✓", 1, "a.spec.ts:1:1 › t (all)", "(300ms)"),
            "[chromium] › e2e/a.spec.ts:1:1 › t (all)",
            id="parentheses inside the title stay",
        ),
        pytest.param(
            line("✓", 1, "a.spec.ts:1:1 › " + "x" * 300),
            None,
            id="an id over the cap is refused, never cut",
        ),
        pytest.param(
            line("✓", 1, "a.spec.ts:1:1 › `x`"),
            None,
            id="an id with a forbidden sequence is refused",
        ),
        pytest.param(
            "job\tstep\t2026-12-01T10:00:00.0000000Z \x1b[32m" + line("✓", 1, "a.spec.ts:1:1 › g"),
            "[chromium] › e2e/a.spec.ts:1:1 › g",
            id="gh's prefix and ANSI are stripped",
        ),
        pytest.param(
            line("✓", 1, "a.spec.ts:1:1 › one")
            + "\n  1) [chromium] › e2e/b.spec.ts:5:5 › two ──────",
            "[chromium] › e2e/b.spec.ts › two",
            id="a numbered header later in the log is the last",
        ),
    ],
)
def test_last_reported_test(text: str, expected: str | None) -> None:
    assert ci.last_reported_test(text) == expected


def test_the_synthetic_cancelled_shard_ends_on_its_last_check() -> None:
    text = (FIXTURES / "e2e_shard_cancelled.log").read_text()
    assert ci.last_reported_test(text) == (
        "[chromium] › e2e/sales.spec.ts:30:5 › sales › filters by month (all)"
    )


def test_a_log_over_one_mib_keeps_the_check_at_its_end() -> None:
    filler = "noise noise noise noise\n" * 50_000
    assert len(filler) > 1024 * 1024
    assert ci.last_reported_test(filler + line("✓", 9, "z.spec.ts:1:1 › end")) == (
        "[chromium] › e2e/z.spec.ts:1:1 › end"
    )


@pytest.mark.parametrize(
    "link",
    [
        "https://github.com/o/r/actions/runs/123/job/456",
        "https://github.com/o/r/actions/runs/123/job/456?pr=7",
        "https://github.com/o/r/actions/runs/123/job/456/",
        "https://github.com/o/r/actions/runs/123/job/456#step:3:1",
        "https://github.com/o/r/actions/runs/123",
        "https://ci.example/status/9",
        "",
    ],
)
def test_job_ids_agrees_with_the_inline_search(link: str) -> None:
    found = ci.JOB_LINK.search(link)
    expected = None if found is None else (found.group(1), found.group(2))
    assert ci.job_ids(link) == expected


def test_job_ids_names_the_run_and_the_job() -> None:
    assert ci.job_ids("https://github.com/o/r/actions/runs/123/job/456?pr=7") == ("123", "456")
    assert ci.job_ids("https://github.com/o/r/actions/runs/123") is None
